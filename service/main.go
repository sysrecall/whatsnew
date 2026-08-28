package main

import "fmt"

func main() {
	// profile, err := os.ReadFile("profile.md")
	// if err != nil {
	// 	panic(err)
	// }

	// // output, err := llmJudge(string(profile), post)

	// if err != nil {
	// 	panic(err)
	// }

	query := "test"

	res := SearchApi(query)

	fmt.Printf("%#v", res)
}
