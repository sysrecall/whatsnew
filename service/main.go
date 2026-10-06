package main

import (
	"fmt"
	"log/slog"
	"os"
	"strings"
	"time"

	"github.com/BurntSushi/toml"
)

type Config struct {
	Profile string   `toml:"profile"`
	Queries []string `toml:"queries"`
}

const (
	dbPath            = "jobs.db"
	maxSearchPages    = 5
	maxScrapeAttempts = 3
	maxJudgeAttempts  = 3
	minScrapedContent = 200 // below this, a scrape is treated as failed
)

func main() {
	// slog's default handler is a text handler writing to stderr, so
	// progress/metrics land on stderr while the actual judged output
	// (below, via fmt) stays on stdout.
	runStart := time.Now()

	db, err := openDB(dbPath)
	if err != nil {
		panic(err)
	}
	defer db.Close()

	// 1. search - record every listing found as "pending". Urls already in
	// the db (any status) are left untouched, so re-discovering a job you
	// already scraped/judged never redoes that work.
	configFile, err := os.ReadFile("config.toml")
	if err != nil {
		panic(err)
	}

	var config Config
	if _, err := toml.Decode(string(configFile), &config); err != nil {
		panic(err)
	}

	slog.Info("config loaded", "queries", len(config.Queries))

	searchStart := time.Now()
	newListings := 0
	for i, query := range config.Queries {
		queryStart := time.Now()
		result := SearchApi(query, maxSearchPages)

		rawResults, _ := result["organic_results"].([]any)
		listings := filter(result)

		added := 0
		for _, listing := range listings {
			inserted, err := upsertPending(db, listing.Link, listing.Title)
			if err != nil {
				slog.Error("failed to record listing", "url", listing.Link, "error", err)
				continue
			}
			if inserted {
				added++
			}
		}
		newListings += added

		slog.Info("search query complete",
			"index", i+1,
			"total", len(config.Queries),
			"query", query,
			"raw", len(rawResults),
			"filtered", len(listings),
			"new", added,
			"duration", time.Since(queryStart).Round(time.Millisecond),
		)
	}
	slog.Info("search phase done",
		"new_listings", newListings,
		"queries", len(config.Queries),
		"duration", time.Since(searchStart).Round(time.Millisecond),
	)

	// 2. scrape anything pending or previously failed-but-retryable
	toScrape, err := jobsToScrape(db, maxScrapeAttempts)
	if err != nil {
		panic(err)
	}

	if len(toScrape) == 0 {
		slog.Info("scrape phase skipped: nothing to scrape")
	} else {
		scrapeStart := time.Now()

		urls := make([]string, len(toScrape))
		for i, j := range toScrape {
			urls[i] = j.URL
		}

		scrapeResult, err := Scrape(urls)
		if err != nil {
			panic(err)
		}

		succeeded, failed := 0, 0
		for _, res := range scrapeResult.Results {
			if len(strings.TrimSpace(res.Result)) < minScrapedContent {
				failed++
				reason := fmt.Sprintf("scraped content too short (%d chars)", len(res.Result))
				if err := markScrapeFailed(db, res.Url, reason); err != nil {
					slog.Error("failed to record scrape failure", "url", res.Url, "error", err)
				}
				continue
			}

			succeeded++
			if err := markScraped(db, res.Url, res.Result); err != nil {
				slog.Error("failed to record scrape success", "url", res.Url, "error", err)
			}
		}

		slog.Info("scrape phase done",
			"attempted", len(urls),
			"succeeded", succeeded,
			"failed", failed,
			"duration", time.Since(scrapeStart).Round(time.Millisecond),
		)
	}

	// 3. judge anything scraped or previously failed-but-retryable
	profile, err := os.ReadFile("profile.md")
	if err != nil {
		panic(err)
	}

	toJudge, err := jobsToJudge(db, maxJudgeAttempts)
	if err != nil {
		panic(err)
	}

	if len(toJudge) == 0 {
		slog.Info("judge phase skipped: nothing to judge")
	} else {
		judgeStart := time.Now()
		succeeded, failed := 0, 0

		for i, j := range toJudge {
			itemStart := time.Now()
			output, err := llmJudge(string(profile), j.ScrapedText)

			if err != nil {
				failed++
				if markErr := markJudgeFailed(db, j.URL, err.Error()); markErr != nil {
					slog.Error("failed to record judge failure", "url", j.URL, "error", markErr)
				}
				slog.Error("judge item failed, will retry on a later run",
					"index", i+1, "total", len(toJudge), "url", j.URL, "error", err,
				)
				continue
			}

			succeeded++
			if err := markJudged(db, j.URL, output); err != nil {
				slog.Error("failed to record judge success", "url", j.URL, "error", err)
			}

			slog.Info("judge item complete",
				"index", i+1,
				"total", len(toJudge),
				"url", j.URL,
				"chars_scraped", len(j.ScrapedText),
				"duration", time.Since(itemStart).Round(time.Millisecond),
			)
			fmt.Printf("%v\n\n", output)
		}

		slog.Info("judge phase done",
			"attempted", len(toJudge),
			"succeeded", succeeded,
			"failed", failed,
			"duration", time.Since(judgeStart).Round(time.Millisecond),
		)
	}

	if counts, err := jobCounts(db); err != nil {
		slog.Warn("failed to compute job counts", "error", err)
	} else {
		slog.Info("job table summary",
			"pending", counts[StatusPending],
			"scraped", counts[StatusScraped],
			"scrape_failed", counts[StatusScrapeFailed],
			"judged", counts[StatusJudged],
			"judge_failed", counts[StatusJudgeFailed],
		)
	}

	slog.Info("run complete", "duration", time.Since(runStart).Round(time.Millisecond))
}
