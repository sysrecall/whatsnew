package main

import (
	"fmt"
	"os"
)

func main() {
	// 1. search for a query
	query := "test"
	result := SearchApi(query)

	// 1.5 transform result to []string (list of urls)
	var urls []string

	organicResults, ok := result["organic_results"].([]any)
	if !ok {
		panic("malformed results")
	}

	for _, item := range organicResults {
		resultItem, ok := item.(map[string]any)
		if !ok {
			continue
		}

		if link, ok := resultItem["link"].(string); ok {
			urls = append(urls, link)
		}
	}

	// 2. scrape all pages from results -> page contents
	scrapeResult, err := Scrape(urls)
	if err != nil {
		panic(err)
	}

	// 3. match against profile with llm api call
	profile, err := os.ReadFile("profile.md")
	if err != nil {
		panic(err)
	}

	for _, res := range scrapeResult.Results {
		output, err := llmJudge(string(profile), res.Result)

		if err != nil {
			panic(err)
		}
		fmt.Printf("%#v", output)
	}

	// 4. score and display
}
