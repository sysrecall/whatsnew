package main

import (
	"bytes"
	"encoding/json"
	"net/http"
)

type ScrapeRequest struct {
	Urls []string `json:"urls"`
}

type ScrapeResponse struct {
	Results []struct {
		Url    string `json:"url"`
		Result string `json:"result"`
	} `json:"results"`
}

func Scrape(urls []string) (*ScrapeResponse, error) {
	body, _ := json.Marshal(ScrapeRequest{Urls: urls})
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
