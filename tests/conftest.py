import copy
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.config import Settings  # noqa: E402
from models.candidate_profile import CandidateProfile  # noqa: E402


def make_settings(**overrides) -> Settings:
    env = {
        "BRAVE_API_KEY": "brave-test", "FIRECRAWL_API_KEY": "fc-test", "GEMINI_API_KEY": "gem-test",
        "BRAVE_MIN_INTERVAL_SECONDS": "0", "NOTIFICATION_PROVIDER": "ntfy", "NOTIFICATION_TARGET": "topic",
        "MIN_SCRAPED_CHARS": "50",
    }
    env.update({k: str(v) for k, v in overrides.items()})
    return Settings.from_env(env)


@pytest.fixture
def settings() -> Settings:
    return make_settings()


@pytest.fixture
def profile() -> CandidateProfile:
    return CandidateProfile(
        about="Backend engineer", skills=["Python", "SQL"], technologies=["PostgreSQL"],
        excluded_companies=["Evil Corp"], excluded_roles=["Sales"], minimum_salary=100000,
        preferred_companies=["Great Co"],
    )


_BASE_EVAL = {
    "overall_score": 88, "confidence": 0.9,
    "job": {"title": "Backend Engineer", "company": "Example Corp", "location": "New York, NY",
            "work_mode": "remote", "employment_type": "full_time", "contract_type": "permanent",
            "seniority_level": "mid", "posted_date": None, "freshness": "unknown", "posting_status": "open",
            "url": "https://example.com/jobs/1"},
    "requirements": {"required_skills": ["Python"], "preferred_skills": [], "matched_required_skills": ["Python"],
                     "missing_required_skills": [], "matched_preferred_skills": [], "missing_preferred_skills": [],
                     "technology_stack": ["Python"], "years_experience_required_min": 3,
                     "years_experience_fit": "meets", "education_required": None, "education_fit": "unknown",
                     "must_have_status": "all_met"},
    "fit": {"skills_score": 90, "experience_score": 85, "technology_score": 90, "domain_score": 80,
            "role_relevance_score": 90, "seniority_fit": "match", "nice_to_have_score": 70},
    "location": {"compatibility": "compatible", "remote_allowed": "yes", "relocation_required": "no",
                 "onsite_days_per_week": None, "evidence": None},
    "work_authorization": {"sponsorship_offered": "unknown", "existing_authorization_required": "unknown",
                           "authorization_text": None, "candidate_compatibility": "unclear", "confidence": 0.5},
    "compensation": {"salary_found": True, "salary_min": 150000, "salary_max": 190000, "currency": "USD",
                     "period": "yearly", "meets_candidate_minimum": "yes", "equity_mentioned": False, "benefits": []},
    "company": {"name": "Example Corp", "size": "unknown", "industry": None, "domain_tags": [],
                "is_staffing_agency": "no"},
    "application": {"easy_apply": "unknown", "application_url": None, "difficulty": "unknown"},
    "career": {"growth_potential_score": 80, "role_quality_score": 85, "career_relevance_score": 90},
    "candidate_strengths": ["Python"], "candidate_weaknesses": [],
    "red_flags": [], "positive_signals": [],
    "recommendation": {"decision": "strong_match", "priority": "high", "next_step": "apply_now",
                       "hard_blockers": [], "reason": "Strong Python backend match.", "explanation": "Stated facts."},
    "data_quality": {"posting_completeness": "complete", "inferred_fields": [],
                     "prompt_injection_detected": False, "injection_note": None},
}


@pytest.fixture
def eval_dict():
    """A valid LLMEvaluation payload; deep-copied per test so tests may mutate it."""
    return copy.deepcopy(_BASE_EVAL)


@pytest.fixture(scope="session")
def pg_dsn():
    dsn = os.environ.get("TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("TEST_DATABASE_URL not set (real-Postgres tests skipped)")
    import psycopg
    from psycopg.conninfo import conninfo_to_dict

    dbname = conninfo_to_dict(dsn).get("dbname") or dsn.rsplit("/", 1)[-1].split("?")[0]
    if "test" not in dbname.lower():  # this fixture DROPs the public schema - never run it on a real DB
        pytest.exit(f"refusing to run: TEST_DATABASE_URL database {dbname!r} must contain 'test'", returncode=2)

    mdir = Path(__file__).resolve().parent.parent / "migrations"
    migrations = [f.read_text() for f in sorted(mdir.glob("[0-9][0-9][0-9]_*.sql"))]
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
        for m in migrations:
            c.execute(m)
    return dsn


@pytest.fixture
def db(pg_dsn):
    import psycopg

    from services.database import Database

    with psycopg.connect(pg_dsn, autocommit=True) as c:
        c.execute("TRUNCATE jobs, evaluations, notifications, job_events, api_usage RESTART IDENTITY CASCADE")
    d = Database(make_settings(DATABASE_CONNECTION_STRING=pg_dsn))
    yield d
    d.close()
