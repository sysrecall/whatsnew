package main

import (
	"log"
	"os"

	"bytes"
	"encoding/json"
	"net/http"

	"github.com/joho/godotenv"
	"github.com/serpapi/serpapi-golang"
)

func SearchApi(query string) map[string]any {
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
		"hl":            "en",
		"gl":            "us",
		"tbs":           "qdr:d",
		"google_domain": "google.com",
	}

	result, err := client.Search(parameter)
	if err != nil {
		log.Fatal(err)
	}

	return result
}

type PlaywrightSearchRequest struct {
	Queries  []string `json:"queries"`
	MaxPages int      `json:"maxPages,omitempty"`
}

type PlaywrightSearchResponse struct {
	Results []struct {
		Qeury   string `json:"query"`
		Results []struct {
			Title string `json:"title"`
			URL   string `json:"url"`
		} `json:"results"`
	} `json:"results"`
}

func SearchPlaywright(queries []string, maxPages int) (*PlaywrightSearchResponse, error) {
	body, _ := json.Marshal(PlaywrightSearchRequest{Queries: queries, MaxPages: maxPages})
	res, err := http.Post("http://localhost:3465/search", "application/json", bytes.NewReader(body))
	if err != nil {
		return nil, err
	}
	defer res.Body.Close()

	var result PlaywrightSearchResponse
	if err := json.NewDecoder(res.Body).Decode(&result); err != nil {
		return nil, err
	}

	return &result, nil
}
