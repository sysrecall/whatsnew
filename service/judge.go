package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"time"

	"github.com/joho/godotenv"
)

func llmJudge(profile string, jobDescription string) (string, error) {
	prompt := fmt.Sprintf(`You are evaluating whether a job posting is a good fit for a candidate.

	CANDIDATE PROFILE:
	%s

	JOB POSTING:
	`+"```%s```"+`

	Evaluate the match and answer:
	1. Overall fit (strong / moderate / weak) and why.
	2. Which required skills/experience the candidate clearly meets.
	3. Which required skills/experience the candidate is missing or weak on.
	4. Any hard blockers (visa/work authorization, location, years of experience, required tech stack the candidate has zero exposure to).
	5. If the candidate applies, which 2-3 points from their background should they lead with in a cover letter or outreach message.
	6. A realistic assessment: is this worth the candidate's time to apply, and why or why not.

	Be direct and honest. Do not inflate the fit to be encouraging.`, profile, jobDescription)

	if err := godotenv.Load(); err != nil {
		return "", fmt.Errorf("error loading .env file: %w", err)
	}

	apiKey := os.Getenv("GEMINI_API_KEY")
	if apiKey == "" {
		return "", errors.New("GEMINI_API_KEY is not set")
	}

	url := "https://generativelanguage.googleapis.com/v1beta/interactions"

	payload := map[string]any{
		"model": "gemini-3.6-flash",
		"input": prompt,
		"response_format": map[string]any{
			"type":      "text",
			"mime_type": "application/json",
			"schema": map[string]any{
				"type": "object",
				"properties": map[string]any{
					"overall_fit": map[string]any{
						"type":        "string",
						"enum":        []string{"strong", "moderate", "weak"},
						"description": "Overall fit assessment between the candidate and the job posting.",
					},
					"fit_reasoning": map[string]any{
						"type":        "string",
						"description": "Brief explanation for why the overall fit rating was chosen.",
					},
					"matched_requirements": map[string]any{
						"type":        "array",
						"items":       map[string]any{"type": "string"},
						"description": "Required skills or experience from the job posting that the candidate clearly meets.",
					},
					"missing_requirements": map[string]any{
						"type":        "array",
						"items":       map[string]any{"type": "string"},
						"description": "Required skills or experience from the job posting that the candidate is missing or weak on.",
					},
					"hard_blockers": map[string]any{
						"type":        "array",
						"items":       map[string]any{"type": "string"},
						"description": "Non-negotiable blockers such as visa/work authorization, location requirements, minimum years of experience, or required tech stack the candidate has zero exposure to.",
					},
					"talking_points": map[string]any{
						"type":        "array",
						"items":       map[string]any{"type": "string"},
						"description": "2-3 points from the candidate's background they should lead with in a cover letter or outreach message, if applying.",
					},
					"worth_applying": map[string]any{
						"type":        "boolean",
						"description": "Whether applying is a realistic, worthwhile use of the candidate's time.",
					},
					"worth_applying_reasoning": map[string]any{
						"type":        "string",
						"description": "Honest, direct explanation for the worth_applying assessment. Should not inflate the fit to be encouraging.",
					},
				},
				"required": []string{
					"overall_fit",
					"fit_reasoning",
					"matched_requirements",
					"missing_requirements",
					"hard_blockers",
					"talking_points",
					"worth_applying",
					"worth_applying_reasoning",
				},
			},
		},
	}

	payloadJSON, err := json.Marshal(payload)
	if err != nil {
		return "", fmt.Errorf("unable to encode payload into JSON: %w", err)
	}

	client := &http.Client{
		Timeout: 10 * time.Minute,
	}

	req, err := http.NewRequest(
		http.MethodPost,
		url,
		bytes.NewBuffer(payloadJSON),
	)
	if err != nil {
		return "", fmt.Errorf("unable to create request: %w", err)
	}

	req.Header.Set("x-goog-api-key", apiKey)
	req.Header.Set("Content-Type", "application/json")

	res, err := client.Do(req)
	if err != nil {
		return "", fmt.Errorf("request failed: %w", err)
	}
	defer res.Body.Close()

	body, err := io.ReadAll(res.Body)
	if err != nil {
		return "", fmt.Errorf("unable to read response: %w", err)
	}

	if res.StatusCode < 200 || res.StatusCode >= 300 {
		return "", fmt.Errorf(
			"API returned %s: %s",
			res.Status,
			string(body),
		)
	}

	var data struct {
		ID     string `json:"id"`
		Status string `json:"status"`
		Steps  []struct {
			Type    string `json:"type"`
			Content []struct {
				Type string `json:"type"`
				Text string `json:"text"`
			} `json:"content"`
		} `json:"steps"`
	}

	if err = json.Unmarshal(body, &data); err != nil {
		return "", fmt.Errorf("unable to decode response: %w", err)
	}

	for _, step := range data.Steps {
		if step.Type != "model_output" {
			continue
		}

		for _, content := range step.Content {
			if content.Type == "text" {
				return content.Text, nil
			}
		}
	}

	return "", errors.New("no model output found in response")
}
