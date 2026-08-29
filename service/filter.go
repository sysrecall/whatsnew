package main

import "strings"

func filter(result map[string]any) map[string]string {
	links := make(map[string]string)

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

		titleLower := strings.ToLower(title)

		isBlacklisted := false
		for _, keyword := range blacklisted {
			if strings.Contains(titleLower, keyword) {
				isBlacklisted = true
				break
			}
		}

		if !isBlacklisted {
			if link, ok := job["link"].(string); ok {
				links[title] = link
			}
		}
	}

	return links
}
