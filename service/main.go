package main

import (
	"fmt"
	"log"
	"os"

	"github.com/joho/godotenv"
	"github.com/serpapi/serpapi-golang"
)

func main() {
	err := godotenv.Load()
	if err != nil {
		panic("Error laoding .env file")
	}

	SERPAPI_KEY := os.Getenv("SERPAPI_KEY")
	setting := serpapi.NewSerpApiClientSetting(SERPAPI_KEY)

	setting.Engine = "google"

	client := serpapi.NewClient(setting)
	parameter := map[string]string{
		"q":             "",
		"google_domain": "google.com",
		"hl":            "en",
		"gl":            "us",
		"tbs":           "qdr:d",
	}

	results, err := client.Search(parameter)
	if err != nil {
		log.Fatal(err)
	}

	fmt.Println(results)

}
