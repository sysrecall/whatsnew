package main

import "fmt"

type Job struct {
	Position                int      `json:"position"`
	Title                   string   `json:"title"`
	Source                  string   `json:"source"`
	Date                    string   `json:"date"`
	DisplayedLink           string   `json:"displayed_link"`
	Link                    string   `json:"link"`
	Snippet                 string   `json:"snippet"`
	SnippetHighlightedWords []string `json:"snippet_highlighted_words"`
}

func main() {
	// profile, err := os.ReadFile("profile.md")
	// if err != nil {
	// 	panic(err)
	// }

	// // output, err := llmJudge(string(profile), post)

	// if err != nil {
	// 	panic(err)
	// }

	output, err := Scrape([]string{"google"}, 1)
	if err != nil {
		panic(err)
	}

	fmt.Printf("%#v", output)
}
