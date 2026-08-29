package main

import (
	"fmt"
	"os"

	"github.com/BurntSushi/toml"
)

type Config struct {
	Profile string   `toml:"profile"`
	Queries []string `toml:"queries"`
}

func main() {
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

	// run every configured query and apply the blacklist filter to each
	// result set, de-duping urls across queries
	seen := make(map[string]bool)
	var urls []string

	for _, query := range config.Queries {
		result := SearchApi(query, 4)

		filtered := filter(result)

		for _, link := range filtered {
			if !seen[link] {
				seen[link] = true
				urls = append(urls, link)
			}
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
		fmt.Printf("%v", output)
	}

	// 4. score and display
}
