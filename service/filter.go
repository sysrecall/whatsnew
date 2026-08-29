package main

import "strings"

type JobListing struct {
	Title string
	Link  string
}

func filter(result map[string]any) []JobListing {
	var listings []JobListing

	blacklisted := []string{"senior", "staff", "principal", "lead", "sr.", "founding"}

	organicResults, ok := result["organic_results"].([]any)
	if !ok {
		return listings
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

		titleLower := strings.ToLower(title)

		isBlacklisted := false
		for _, keyword := range blacklisted {
			if strings.Contains(titleLower, keyword) {
				isBlacklisted = true
				break
			}
		}

		if isBlacklisted {
			continue
		}

		link, ok := job["link"].(string)
		if !ok {
			continue
		}

		listings = append(listings, JobListing{Title: title, Link: link})
	}

	return listings
}
