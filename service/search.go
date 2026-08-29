package main

import (
	"log"
	"os"
	"strconv"

	"bytes"
	"encoding/json"
	"net/http"

	"github.com/joho/godotenv"
	"github.com/serpapi/serpapi-golang"
)

const resultsPerPage = 10

func SearchApi(query string, maxNumPages int) map[string]any {
	err := godotenv.Load()
	if err != nil {
		panic("Error laoding .env file")
	}

	SERPAPI_KEY := os.Getenv("SERPAPI_KEY")
	setting := serpapi.NewSerpApiClientSetting(SERPAPI_KEY)

	setting.Engine = "google"

	client := serpapi.NewClient(setting)

	var allResults []any

	for page := range maxNumPages {
		parameter := map[string]string{
			"q":             query,
			"hl":            "en",
			"gl":            "us",
			"tbs":           "qdr:d",
			"google_domain": "google.com",
			"start":         strconv.Itoa(page * resultsPerPage),
		}

		result, err := client.Search(parameter)
		if err != nil {
			log.Fatal(err)
		}

		organicResults, ok := result["organic_results"].([]any)
		if !ok || len(organicResults) == 0 {
			break
		}

		allResults = append(allResults, organicResults...)

		if len(organicResults) < resultsPerPage {
			break
		}
	}

	return map[string]any{"organic_results": allResults}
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
