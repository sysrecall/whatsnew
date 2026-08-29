package main

import (
	"fmt"
	"log/slog"
	"os"
	"time"

	"github.com/BurntSushi/toml"
)

type Config struct {
	Profile string   `toml:"profile"`
	Queries []string `toml:"queries"`
}

func main() {
	runStart := time.Now()

	// 1. search for a query
	configFile, err := os.ReadFile("config.toml")
	if err != nil {
		panic(err)
	}

	var config Config
	_, err = toml.Decode(string(configFile), &config)
	if err != nil {
		panic(err)
	}

	slog.Info("config loaded", "queries", len(config.Queries))

	seen := make(map[string]bool)
	var urls []string

	const maxSearchPages = 4

	searchStart := time.Now()
	for i, query := range config.Queries {
		queryStart := time.Now()
		result := SearchApi(query, maxSearchPages)

		rawResults, _ := result["organic_results"].([]any)
		listings := filter(result)

		added := 0
		for _, listing := range listings {
			if !seen[listing.Link] {
				seen[listing.Link] = true
				urls = append(urls, listing.Link)
				added++
			}
		}

		slog.Info("search query complete",
			"index", i+1,
			"total", len(config.Queries),
			"query", query,
			"raw", len(rawResults),
			"filtered", len(listings),
			"new_unique", added,
			"duration", time.Since(queryStart).Round(time.Millisecond),
		)
	}
	slog.Info("search phase done",
		"unique_urls", len(urls),
		"queries", len(config.Queries),
		"duration", time.Since(searchStart).Round(time.Millisecond),
	)

	// 2. scrape all pages from results
	scrapeStart := time.Now()
	scrapeResult, err := Scrape(urls)
	if err != nil {
		panic(err)
	}
	slog.Info("scrape phase done",
		"fetched", len(scrapeResult.Results),
		"requested", len(urls),
		"duration", time.Since(scrapeStart).Round(time.Millisecond),
	)

	// 3. match against profile with llm api call
	judgeStart := time.Now()
	for i, res := range scrapeResult.Results {
		itemStart := time.Now()
		output, err := llmJudge(string(config.Profile), res.Result)

		if err != nil {
			panic(err)
		}

		slog.Info("judge item complete",
			"index", i+1,
			"total", len(scrapeResult.Results),
			"url", res.Url,
			"chars_scraped", len(res.Result),
			"duration", time.Since(itemStart).Round(time.Millisecond),
		)
		fmt.Printf("%v\n\n", output)
	}
	slog.Info("judge phase done",
		"postings_evaluated", len(scrapeResult.Results),
		"duration", time.Since(judgeStart).Round(time.Millisecond),
	)

	slog.Info("run complete", "duration", time.Since(runStart).Round(time.Millisecond))
}
