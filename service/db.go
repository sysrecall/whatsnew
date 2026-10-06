package main

import (
	"database/sql"
	"fmt"

	_ "github.com/ncruces/go-sqlite3/driver"
	_ "github.com/ncruces/go-sqlite3/embed"
)

// Job status lifecycle:
//
//	pending -------> scraped -------> judged
//	   |  \              |  \
//	   |   \             |   \
//	   v    (retry)      v    (retry)
//	scrape_failed      judge_failed
//
// scrape_failed and judge_failed rows are retried on later runs (up to
// their respective attempt caps), never re-inserted as pending, and never
// re-scraped/re-judged once they reach "judged".
const (
	StatusPending      = "pending"
	StatusScraped      = "scraped"
	StatusScrapeFailed = "scrape_failed"
	StatusJudged       = "judged"
	StatusJudgeFailed  = "judge_failed"
)

type JobRecord struct {
	URL            string
	Title          string
	Status         string
	ScrapedText    string
	JudgedOutput   string
	ScrapeAttempts int
	JudgeAttempts  int
	LastError      string
}

func openDB(path string) (*sql.DB, error) {
	db, err := sql.Open("sqlite3", "file:"+path+"?_journal=WAL&_busy_timeout=5000")
	if err != nil {
		return nil, fmt.Errorf("open db: %w", err)
	}

	// This is a single-process CLI tool; SQLite only allows one writer at a
	// time anyway, so keep the pool trivial rather than fighting SQLITE_BUSY.
	db.SetMaxOpenConns(1)

	const schema = `
	CREATE TABLE IF NOT EXISTS jobs (
		url             TEXT PRIMARY KEY,
		title           TEXT NOT NULL DEFAULT '',
		status          TEXT NOT NULL DEFAULT 'pending',
		scraped_text    TEXT NOT NULL DEFAULT '',
		judged_output   TEXT NOT NULL DEFAULT '',
		scrape_attempts INTEGER NOT NULL DEFAULT 0,
		judge_attempts  INTEGER NOT NULL DEFAULT 0,
		last_error      TEXT NOT NULL DEFAULT '',
		created_at      TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
		updated_at      TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
	);
	`
	if _, err := db.Exec(schema); err != nil {
		return nil, fmt.Errorf("create schema: %w", err)
	}

	return db, nil
}

// upsertPending records a newly-discovered url as pending. If the url
// already exists (in any status), it's left completely untouched - this is
// what makes a job already scraped/judged in a prior run never get redone
// just because search surfaces it again. Returns whether a new row was
// actually inserted.
func upsertPending(db *sql.DB, url, title string) (bool, error) {
	res, err := db.Exec(`
		INSERT INTO jobs (url, title, status)
		VALUES (?, ?, 'pending')
		ON CONFLICT(url) DO NOTHING
	`, url, title)
	if err != nil {
		return false, fmt.Errorf("upsert pending %s: %w", url, err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return false, err
	}
	return n > 0, nil
}

// jobsToScrape returns rows still needing a scrape attempt: freshly
// discovered ones, plus ones whose previous scrape failed and haven't hit
// the attempt cap yet.
func jobsToScrape(db *sql.DB, maxAttempts int) ([]JobRecord, error) {
	rows, err := db.Query(`
		SELECT url, title, status, scraped_text, judged_output, scrape_attempts, judge_attempts, last_error
		FROM jobs
		WHERE status IN (?, ?) AND scrape_attempts < ?
		ORDER BY created_at ASC
	`, StatusPending, StatusScrapeFailed, maxAttempts)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	return scanJobs(rows)
}

// jobsToJudge returns rows with usable scraped content that still need
// judging: freshly scraped ones, plus ones whose previous judge attempt
// failed and haven't hit the attempt cap yet.
func jobsToJudge(db *sql.DB, maxAttempts int) ([]JobRecord, error) {
	rows, err := db.Query(`
		SELECT url, title, status, scraped_text, judged_output, scrape_attempts, judge_attempts, last_error
		FROM jobs
		WHERE status IN (?, ?) AND judge_attempts < ?
		ORDER BY created_at ASC
	`, StatusScraped, StatusJudgeFailed, maxAttempts)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	return scanJobs(rows)
}

func markScraped(db *sql.DB, url, text string) error {
	_, err := db.Exec(`
		UPDATE jobs
		SET status = ?, scraped_text = ?, scrape_attempts = scrape_attempts + 1,
		    last_error = '', updated_at = CURRENT_TIMESTAMP
		WHERE url = ?
	`, StatusScraped, text, url)
	return err
}

func markScrapeFailed(db *sql.DB, url, reason string) error {
	_, err := db.Exec(`
		UPDATE jobs
		SET status = ?, scrape_attempts = scrape_attempts + 1,
		    last_error = ?, updated_at = CURRENT_TIMESTAMP
		WHERE url = ?
	`, StatusScrapeFailed, reason, url)
	return err
}

func markJudged(db *sql.DB, url, output string) error {
	_, err := db.Exec(`
		UPDATE jobs
		SET status = ?, judged_output = ?, judge_attempts = judge_attempts + 1,
		    last_error = '', updated_at = CURRENT_TIMESTAMP
		WHERE url = ?
	`, StatusJudged, output, url)
	return err
}

func markJudgeFailed(db *sql.DB, url, reason string) error {
	_, err := db.Exec(`
		UPDATE jobs
		SET status = ?, judge_attempts = judge_attempts + 1,
		    last_error = ?, updated_at = CURRENT_TIMESTAMP
		WHERE url = ?
	`, StatusJudgeFailed, reason, url)
	return err
}

// jobCounts returns a status -> count map, handy for a run summary.
func jobCounts(db *sql.DB) (map[string]int, error) {
	rows, err := db.Query(`SELECT status, COUNT(*) FROM jobs GROUP BY status`)
	if err != nil {
		return nil, err
	}
	defer rows.Close()

	counts := make(map[string]int)
	for rows.Next() {
		var status string
		var n int
		if err := rows.Scan(&status, &n); err != nil {
			return nil, err
		}
		counts[status] = n
	}
	return counts, rows.Err()
}

func scanJobs(rows *sql.Rows) ([]JobRecord, error) {
	var out []JobRecord
	for rows.Next() {
		var r JobRecord
		if err := rows.Scan(
			&r.URL, &r.Title, &r.Status, &r.ScrapedText, &r.JudgedOutput,
			&r.ScrapeAttempts, &r.JudgeAttempts, &r.LastError,
		); err != nil {
			return nil, err
		}
		out = append(out, r)
	}
	return out, rows.Err()
}