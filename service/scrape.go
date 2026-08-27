package main

import (
	"bytes"
	"encoding/json"
	"net/http"
)

type ScrapeRequest struct {
	Queries  []string `json:"queries"`
	MaxPages int      `json:"maxPages,omitempty"`
}

type ScrapeResponse struct {
	Results []struct {
		Qeury   string `json:"query"`
		Results []struct {
			Title string `json:"title"`
			URL   string `json:"url"`
		} `json:"results"`
	} `json:"results"`
}

func Scrape(queries []string, maxPages int) (*ScrapeResponse, error) {
	body, _ := json.Marshal(ScrapeRequest{Queries: queries, MaxPages: maxPages})
	res, err := http.Post("http://localhost:3465/scrape", "application/json", bytes.NewReader(body))
	if err != nil {
		return nil, err
	}
	defer res.Body.Close()

	var result ScrapeResponse
	if err := json.NewDecoder(res.Body).Decode(&result); err != nil {
		return nil, err
	}

	return &result, nil
}
