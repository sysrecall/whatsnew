"""Deterministic scoring and decision logic.

The LLM provides evidence and sub-scores. This module turns them into the final score
and decision, so that:

* the same evaluation always yields the same decision (testable, explainable);
* hard rules from the candidate profile (excluded companies/roles, minimum salary,
  work authorization) cannot be "talked around" by the model or by a posting;
* thresholds are configuration, not prompt text.

Every adjustment is recorded in ``scoring.adjustments`` so a notification (or a
non-notification) can always be explained.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Callable

from core.config import Settings
from models.candidate_profile import CandidateProfile
from models.evaluation import (
    AuthCompatibility,
    Decision,
    FinalEvaluation,
    LLMEvaluation,
    LocationCompatibility,
    MustHaveStatus,
    PostingOpenStatus,
    Priority,
    ScoreBreakdown,
    SeniorityFit,
    Severity,
    RedFlagCategory,
    Tri,
)
from services.deduplication import normalize_company

# Weights of the sub-scores in the deterministic score. Sum need not be 1.
WEIGHTS: dict[str, float] = {
    "skills": 0.30,
    "experience": 0.20,
    "technology": 0.15,
    "role_relevance": 0.15,
    "domain": 0.10,
    "career_relevance": 0.10,
}

PREFERRED_COMPANY_BONUS = 5
LLM_DISAGREEMENT_THRESHOLD = 25


def weighted_score(llm: LLMEvaluation) -> tuple[int, dict[str, int]]:
    comps = {
        "skills": llm.fit.skills_score,
        "experience": llm.fit.experience_score,
        "technology": llm.fit.technology_score,
        "role_relevance": llm.fit.role_relevance_score,
        "domain": llm.fit.domain_score,
        "career_relevance": llm.career.career_relevance_score,
    }
    total_w = sum(WEIGHTS.values())
    score = sum(WEIGHTS[k] * v for k, v in comps.items()) / total_w
    return round(score), comps


def decision_for(score: int, settings: Settings) -> Decision:
    if score >= settings.threshold_strong_match:
        return Decision.STRONG_MATCH
    if score >= settings.threshold_match:
        return Decision.MATCH
    if score >= settings.threshold_maybe:
        return Decision.MAYBE
    if score >= settings.threshold_weak_match:
        return Decision.WEAK_MATCH
    return Decision.REJECT


def priority_for(decision: Decision) -> Priority:
    return {
        Decision.STRONG_MATCH: Priority.HIGH,
        Decision.MATCH: Priority.MEDIUM,
        Decision.MAYBE: Priority.LOW,
    }.get(decision, Priority.NONE)


def _title_hits(title: str, keywords: list[str]) -> list[str]:
    t = title.lower()
    return [k for k in keywords if k and k.lower() in t]


def finalize(
    llm: LLMEvaluation,
    profile: CandidateProfile,
    settings: Settings,
    *,
    job_id: str,
    content_hash: str,
    prompt_version: str,
    model: str,
    attempts: int = 1,
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
) -> FinalEvaluation:
    base, comps = weighted_score(llm)
    score = base
    confidence = llm.confidence
    adjustments: list[str] = []

    caps: list[tuple[int, str]] = []

    def cap(limit: int, reason: str) -> None:
        caps.append((limit, reason))

    # ---- hard rules from the profile --------------------------------------------------
    company_norm = normalize_company(llm.company.name or llm.job.company)
    excluded = {normalize_company(c) for c in profile.excluded_companies if c}
    if company_norm and company_norm in excluded:
        cap(0, f"excluded_company:{company_norm}")
    bad_role = _title_hits(llm.job.title, profile.excluded_roles)
    if bad_role:
        cap(20, f"excluded_role_keyword:{','.join(bad_role)}")

    # ---- facts the model extracted ------------------------------------------------------
    if llm.job.posting_status == PostingOpenStatus.CLOSED:
        cap(0, "posting_closed")
    if llm.requirements.must_have_status == MustHaveStatus.NOT_MET:
        cap(40, "must_have_requirements_not_met")
    elif llm.requirements.must_have_status == MustHaveStatus.PARTIALLY_MET:
        cap(69, "must_have_requirements_partially_met")
    if llm.work_authorization.candidate_compatibility == AuthCompatibility.INCOMPATIBLE:
        cap(30, "work_authorization_incompatible")
    if llm.location.compatibility == LocationCompatibility.INCOMPATIBLE:
        cap(40, "location_incompatible")
    if llm.compensation.meets_candidate_minimum == Tri.NO:
        cap(55, "salary_below_candidate_minimum")
    if llm.fit.seniority_fit == SeniorityFit.ABOVE:
        cap(59, "role_more_senior_than_candidate")
    if any(f.category == RedFlagCategory.SCAM_INDICATOR and f.severity != Severity.LOW for f in llm.red_flags):
        cap(20, "scam_indicator")
    elif any(f.severity == Severity.HIGH for f in llm.red_flags):
        cap(69, "high_severity_red_flag")
    if llm.data_quality.prompt_injection_detected:
        cap(49, "posting_contains_prompt_injection")
    if llm.recommendation.hard_blockers:
        cap(54, "model_reported_hard_blockers")

    # ---- bonuses ---------------------------------------------------------------------
    preferred = {normalize_company(c) for c in profile.preferred_companies if c}
    if company_norm and company_norm in preferred:
        score = min(100, score + PREFERRED_COMPANY_BONUS)
        adjustments.append(f"preferred_company_bonus:+{PREFERRED_COMPANY_BONUS}")

    # ---- model self-consistency ----------------------------------------------------------
    if abs(base - llm.overall_score) > LLM_DISAGREEMENT_THRESHOLD:
        confidence = max(0.0, round(confidence - 0.15, 3))
        adjustments.append(f"confidence_reduced:model_overall={llm.overall_score}_vs_weighted={base}")
    if confidence < settings.min_confidence_for_strong:
        cap(settings.threshold_strong_match - 1, "low_confidence_cannot_be_strong")

    for limit, reason in caps:
        if score > limit:
            adjustments.append(f"capped_at_{limit}:{reason}")
            score = limit
    score = max(0, min(100, score))

    decision = decision_for(score, settings)
    return FinalEvaluation(
        match=decision in (Decision.STRONG_MATCH, Decision.MATCH),
        match_score=score,
        confidence=round(confidence, 3),
        decision=decision,
        priority=priority_for(decision),
        scoring=ScoreBreakdown(
            weighted_score=base,
            llm_overall_score=llm.overall_score,
            final_score=score,
            components=comps,
            adjustments=adjustments,
            confidence=round(confidence, 3),
        ),
        llm=llm,
        job_id=job_id,
        content_hash=content_hash,
        profile_hash=profile.profile_hash(),
        prompt_version=prompt_version,
        model=model,
        attempts=attempts,
        evaluated_at=now(),
    )


# --------------------------------------------------------------- derived columns / notification
def visa_result(ev: FinalEvaluation) -> str:
    wa = ev.llm.work_authorization
    return (
        f"compatibility={wa.candidate_compatibility.value};"
        f"sponsorship={wa.sponsorship_offered.value};"
        f"authorization_required={wa.existing_authorization_required.value}"
    )


def salary_result(ev: FinalEvaluation) -> str:
    c = ev.llm.compensation
    if not c.salary_found:
        return "not_found"
    lo = f"{c.salary_min:g}" if c.salary_min is not None else "?"
    hi = f"{c.salary_max:g}" if c.salary_max is not None else "?"
    return f"{lo}-{hi} {c.currency or ''} {c.period.value} meets_minimum={c.meets_candidate_minimum.value}".strip()


def should_notify(ev: FinalEvaluation, settings: Settings, *, is_duplicate: bool = False) -> tuple[bool, str]:
    """Return (notify, reason). The reason is logged either way."""
    if is_duplicate:
        return False, "duplicate_posting"
    if not ev.match:
        return False, f"decision_{ev.decision.value}"
    if ev.match_score < settings.match_notification_threshold:
        return False, f"score_{ev.match_score}_below_threshold_{settings.match_notification_threshold}"
    return True, "threshold_met"
