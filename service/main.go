package main

import (
	"fmt"
	"log"
	"os"
	"strings"

	"github.com/joho/godotenv"
	"github.com/serpapi/serpapi-golang"
)

func main() {
	query := `( site:jobs.lever.co OR site:boards.greenhouse.io OR site:job-boards.greenhouse.io OR site:jobs.ashbyhq.com OR site:myworkdayjobs.com OR site:smartrecruiters.com OR site:icims.com OR site:taleo.net OR site:jobs.jobvite.com OR site:recruitee.com OR site:workable.com OR site:teamtailor.com OR site:applytojob.com OR site:bamboohr.com OR site:personio.com OR site:personio.de OR site:ats.rippling.com OR site:comeet.com OR site:breezy.hr OR site:pinpointhq.com OR site:join.com ) ( intitle:"engineer" OR intitle:"developer" OR intitle:"software" ) ( "Golang" OR "Go developer" OR "Go engineer" OR "Rust" OR "TypeScript" OR "JavaScript" ) ( "work from anywhere" OR "remote worldwide" OR "remote anywhere" OR "remote globally" OR "fully distributed" OR "global remote" OR "distributed team" OR "remote-first" ) (eligible to work in your country of reside) -"no longer accepting applications" -"position has been filled" -"job has expired"`

	result := search(query)

	fmt.Println(result)

}

func search(query string) map[string]any {
	err := godotenv.Load()
	if err != nil {
		panic("Error laoding .env file")
	}

	SERPAPI_KEY := os.Getenv("SERPAPI_KEY")
	setting := serpapi.NewSerpApiClientSetting(SERPAPI_KEY)

	setting.Engine = "google"

	client := serpapi.NewClient(setting)
	parameter := map[string]string{
		"q":             query,
		"google_domain": "google.com",
		"hl":            "en",
		"gl":            "us",
		"tbs":           "qdr:d",
	}

	result, err := client.Search(parameter)
	if err != nil {
		log.Fatal(err)
	}

	return result
}

func filter(result map[string]any) []string {
	var links []string

	blacklisted := []string{"senior", "staff", "principal"}

	organicResults, ok := result["organic_results"].([]any)
	if !ok {
		return links
	}

	for _, item := range organicResults {
		job, ok := item.(map[string]any)

		if !ok {
			continue
		}

		title, ok := job["title"].(string)
		if !ok {
			continue
		}

		title = strings.ToLower(title)

		isBlacklisted := false
		for _, keyword := range blacklisted {
			if strings.Contains(title, keyword) {
				isBlacklisted = true
				break
			}
		}

		if !isBlacklisted {
			if link, ok := job["link"].(string); ok {
				links = append(links, link)
			}
		}
	}

	return links
}
