package main

import (
	"log"
	"os"

	"github.com/joho/godotenv"
	"github.com/serpapi/serpapi-golang"
)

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
