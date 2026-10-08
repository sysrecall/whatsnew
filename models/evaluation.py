"""Structured job evaluation.

``LLMEvaluation`` is what Gemini must return. It is validated strictly
(``extra='forbid'``, bounded numbers, closed enums). The application then wraps it
in ``FinalEvaluation`` after deterministic scoring (see ``services/scoring.py``):
the model supplies *evidence and sub-scores*, the application owns the *decision*.

Design notes
------------
* Tri-state facts use ``Tri`` (yes/no/unknown) instead of ``bool | None`` so the
  model must say "unknown" explicitly, which the prompt tells it to prefer to guessing.
* Every score is 0-100 (one scale everywhere, no mixed 1-10 / 0-100).
* ``data_quality.inferred_fields`` separates facts stated in the posting from
  inference, and ``prompt_injection_detected`` surfaces hostile postings.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


Score = Field(ge=0, le=100)
ShortText = Field(max_length=400)


# ---------------------------------------------------------------- enums
class Tri(str, Enum):
    YES = "yes"
    NO = "no"
    UNKNOWN = "unknown"


class WorkMode(str, Enum):
    REMOTE = "remote"
    HYBRID = "hybrid"
    ONSITE = "onsite"
    UNKNOWN = "unknown"


class EmploymentType(str, Enum):
    FULL_TIME = "full_time"
    PART_TIME = "part_time"
    INTERNSHIP = "internship"
    APPRENTICESHIP = "apprenticeship"
    UNKNOWN = "unknown"


class ContractType(str, Enum):
    PERMANENT = "permanent"
    FIXED_TERM = "fixed_term"
    CONTRACT = "contract"
    FREELANCE = "freelance"
    UNKNOWN = "unknown"


class Seniority(str, Enum):
    INTERN = "intern"
    JUNIOR = "junior"
    MID = "mid"
    SENIOR = "senior"
    STAFF = "staff"
    PRINCIPAL = "principal"
    LEAD = "lead"
    MANAGER = "manager"
    EXECUTIVE = "executive"
    UNKNOWN = "unknown"


class SeniorityFit(str, Enum):
    BELOW = "below_candidate"  # role is more junior than the candidate wants
    MATCH = "match"
    ABOVE = "above_candidate"  # role is more senior than the candidate qualifies for
    UNKNOWN = "unknown"


class ExperienceFit(str, Enum):
    MEETS = "meets"
    STRETCH = "stretch"  # short of the requirement, but plausibly bridgeable
    UNDERQUALIFIED = "underqualified"
    OVERQUALIFIED = "overqualified"
    UNKNOWN = "unknown"


class EducationFit(str, Enum):
    MEETS = "meets"
    PARTIAL = "partial"
    NOT_MET = "not_met"
    NOT_REQUIRED = "not_required"
    UNKNOWN = "unknown"


class MustHaveStatus(str, Enum):
    ALL_MET = "all_met"
    MOSTLY_MET = "mostly_met"
    PARTIALLY_MET = "partially_met"
    NOT_MET = "not_met"
    UNKNOWN = "unknown"


class LocationCompatibility(str, Enum):
    COMPATIBLE = "compatible"
    PARTIAL = "partial"
    INCOMPATIBLE = "incompatible"
    UNKNOWN = "unknown"


class AuthCompatibility(str, Enum):
    COMPATIBLE = "compatible"
    INCOMPATIBLE = "incompatible"
    UNCLEAR = "unclear"


class SalaryPeriod(str, Enum):
    HOURLY = "hourly"
    DAILY = "daily"
    MONTHLY = "monthly"
    YEARLY = "yearly"
    UNKNOWN = "unknown"


class CompanySize(str, Enum):
    STARTUP = "startup_1_50"
    SMALL = "small_51_200"
    MEDIUM = "medium_201_1000"
    LARGE = "large_1001_10000"
    ENTERPRISE = "enterprise_10000_plus"
    UNKNOWN = "unknown"


class ApplicationDifficulty(str, Enum):
    EASY = "easy"
    MODERATE = "moderate"
    HARD = "hard"
    UNKNOWN = "unknown"


class Freshness(str, Enum):
    TODAY = "today"
    LAST_3_DAYS = "last_3_days"
    LAST_WEEK = "last_week"
    LAST_MONTH = "last_month"
    OLDER = "older"
    UNKNOWN = "unknown"


class PostingOpenStatus(str, Enum):
    OPEN = "open"
    CLOSED = "closed"
    UNKNOWN = "unknown"


class PostingCompleteness(str, Enum):
    COMPLETE = "complete"
    PARTIAL = "partial"
    SPARSE = "sparse"


class Severity(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class RedFlagCategory(str, Enum):
    SCAM_INDICATOR = "scam_indicator"
    UNREALISTIC_REQUIREMENTS = "unrealistic_requirements"
    VAGUE_DESCRIPTION = "vague_description"
    COMPENSATION_CONCERN = "compensation_concern"
    COMMISSION_OR_UNPAID = "commission_or_unpaid"
    WORK_AUTHORIZATION = "work_authorization"
    LOCATION_RESTRICTION = "location_restriction"
    EXCESSIVE_TRAVEL_OR_ON_CALL = "excessive_travel_or_on_call"
    MISLEADING_TITLE = "misleading_title"
    STAFFING_AGENCY = "staffing_agency"
    HIGH_TURNOVER_SIGNAL = "high_turnover_signal"
    OTHER = "other"


class PositiveCategory(str, Enum):
    STRONG_TECH_MATCH = "strong_tech_match"
    GROWTH_OPPORTUNITY = "growth_opportunity"
    COMPENSATION = "compensation"
    FLEXIBILITY = "flexibility"
    MISSION = "mission"
    BENEFITS = "benefits"
    TEAM_QUALITY = "team_quality"
    VISA_FRIENDLY = "visa_friendly"
    OTHER = "other"


class Decision(str, Enum):
    STRONG_MATCH = "strong_match"
    MATCH = "match"
    MAYBE = "maybe"
    WEAK_MATCH = "weak_match"
    REJECT = "reject"


class Priority(str, Enum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    NONE = "none"


class NextStep(str, Enum):
    APPLY_NOW = "apply_now"
    APPLY_SOON = "apply_soon"
    REVIEW_MANUALLY = "review_manually"
    MONITOR = "monitor"
    SKIP = "skip"


# ---------------------------------------------------------------- sections
class JobInfo(_Strict):
    title: str = Field(max_length=200)
    company: str | None = Field(default=None, max_length=200)
    location: str | None = Field(default=None, max_length=200)
    work_mode: WorkMode
    employment_type: EmploymentType
    contract_type: ContractType
    seniority_level: Seniority
    posted_date: str | None = Field(default=None, max_length=40)  # ISO date only if stated
    freshness: Freshness
    posting_status: PostingOpenStatus
    url: str | None = Field(default=None, max_length=2000)


class Requirements(_Strict):
    required_skills: list[str] = Field(max_length=40)
    preferred_skills: list[str] = Field(max_length=40)
    matched_required_skills: list[str] = Field(max_length=40)
    missing_required_skills: list[str] = Field(max_length=40)
    matched_preferred_skills: list[str] = Field(max_length=40)
    missing_preferred_skills: list[str] = Field(max_length=40)
    technology_stack: list[str] = Field(max_length=40)
    years_experience_required_min: float | None = Field(default=None, ge=0, le=50)
    years_experience_fit: ExperienceFit
    education_required: str | None = Field(default=None, max_length=120)
    education_fit: EducationFit
    must_have_status: MustHaveStatus


class CandidateFit(_Strict):
    skills_score: int = Score
    experience_score: int = Score
    technology_score: int = Score
    domain_score: int = Score
    role_relevance_score: int = Score
    seniority_fit: SeniorityFit
    nice_to_have_score: int = Score


class LocationAssessment(_Strict):
    compatibility: LocationCompatibility
    remote_allowed: Tri
    relocation_required: Tri
    onsite_days_per_week: int | None = Field(default=None, ge=0, le=7)
    evidence: str | None = Field(default=None, max_length=400)


class WorkAuthorization(_Strict):
    sponsorship_offered: Tri
    existing_authorization_required: Tri
    authorization_text: str | None = Field(default=None, max_length=500)  # quote from the posting
    candidate_compatibility: AuthCompatibility
    confidence: float = Field(ge=0, le=1)


class Compensation(_Strict):
    salary_found: bool
    salary_min: float | None = Field(default=None, ge=0)
    salary_max: float | None = Field(default=None, ge=0)
    currency: str | None = Field(default=None, max_length=8)
    period: SalaryPeriod
    meets_candidate_minimum: Tri
    equity_mentioned: bool
    benefits: list[str] = Field(max_length=20)


class CompanyInfo(_Strict):
    name: str | None = Field(default=None, max_length=200)
    size: CompanySize
    industry: str | None = Field(default=None, max_length=120)
    domain_tags: list[str] = Field(max_length=10)
    is_staffing_agency: Tri


class ApplicationInfo(_Strict):
    easy_apply: Tri
    application_url: str | None = Field(default=None, max_length=2000)
    difficulty: ApplicationDifficulty


class CareerAssessment(_Strict):
    growth_potential_score: int = Score
    role_quality_score: int = Score
    career_relevance_score: int = Score


class RedFlag(_Strict):
    category: RedFlagCategory
    severity: Severity
    description: str = Field(max_length=300)
    evidence: str | None = Field(default=None, max_length=300)


class PositiveSignal(_Strict):
    category: PositiveCategory
    description: str = Field(max_length=300)
    evidence: str | None = Field(default=None, max_length=300)


class Recommendation(_Strict):
    decision: Decision
    priority: Priority
    next_step: NextStep
    hard_blockers: list[str] = Field(max_length=10)
    reason: str = Field(max_length=500)  # one-two sentence reason, used in notifications
    explanation: str = Field(max_length=2500)  # fuller reasoning, facts vs inference


class DataQuality(_Strict):
    posting_completeness: PostingCompleteness
    inferred_fields: list[str] = Field(max_length=30)  # fields guessed rather than stated
    prompt_injection_detected: bool
    injection_note: str | None = Field(default=None, max_length=300)


class LLMEvaluation(_Strict):
    """Exactly what the model must return."""

    overall_score: int = Score
    confidence: float = Field(ge=0, le=1)

    job: JobInfo
    requirements: Requirements
    fit: CandidateFit
    location: LocationAssessment
    work_authorization: WorkAuthorization
    compensation: Compensation
    company: CompanyInfo
    application: ApplicationInfo
    career: CareerAssessment

    candidate_strengths: list[str] = Field(max_length=10)
    candidate_weaknesses: list[str] = Field(max_length=10)
    red_flags: list[RedFlag] = Field(max_length=15)
    positive_signals: list[PositiveSignal] = Field(max_length=15)

    recommendation: Recommendation
    data_quality: DataQuality


# ---------------------------------------------------------------- application-side result
class ScoreBreakdown(_Strict):
    weighted_score: int
    llm_overall_score: int
    final_score: int
    components: dict[str, int]
    adjustments: list[str]
    confidence: float


class FinalEvaluation(_Strict):
    """Deterministically-scored evaluation. This is what is persisted and acted on."""

    schema_version: int = 1
    match: bool
    match_score: int = Score
    confidence: float = Field(ge=0, le=1)
    decision: Decision
    priority: Priority
    scoring: ScoreBreakdown
    llm: LLMEvaluation

    job_id: str
    content_hash: str
    profile_hash: str
    prompt_version: str
    model: str
    attempts: int = 1
    evaluated_at: datetime
    similar_to_job_id: str | None = None  # app-detected duplicate (same company+title)
    reused_from_job_id: str | None = None  # evaluation copied from identical content

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")
