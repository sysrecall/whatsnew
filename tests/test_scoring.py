import pytest

from models.evaluation import Decision, LLMEvaluation
from services import scoring
from tests.conftest import make_settings


def final(eval_dict, profile, settings=None, **kw):
    llm = LLMEvaluation.model_validate(eval_dict)
    return scoring.finalize(llm, profile, settings or make_settings(), job_id="j", content_hash="h",
                            prompt_version="1", model="m", **kw)


def test_strong_match_scores_and_decision(eval_dict, profile):
    f = final(eval_dict, profile)
    # weighted: .3*90 + .2*85 + .15*90 + .15*90 + .1*80 + .1*90 = 88
    assert f.scoring.weighted_score == 88 and f.match_score == 88
    assert f.decision == Decision.STRONG_MATCH and f.match and f.priority.value == "high"
    assert f.scoring.adjustments == []


@pytest.mark.parametrize("score,decision", [(100, "strong_match"), (85, "strong_match"), (84, "match"), (70, "match"),
                                            (69, "maybe"), (55, "maybe"), (54, "weak_match"), (40, "weak_match"),
                                            (39, "reject"), (0, "reject")])
def test_decision_thresholds(score, decision):
    assert scoring.decision_for(score, make_settings()).value == decision


def test_thresholds_are_configurable():
    s = make_settings(THRESHOLD_STRONG_MATCH=95, THRESHOLD_MATCH=90)
    assert scoring.decision_for(92, s) == Decision.MATCH


@pytest.mark.parametrize("mutate,cap,reason", [
    (lambda d: d["requirements"].update(must_have_status="not_met"), 40, "must_have_requirements_not_met"),
    (lambda d: d["requirements"].update(must_have_status="partially_met"), 69, "partially_met"),
    (lambda d: d["work_authorization"].update(candidate_compatibility="incompatible"), 30, "work_authorization"),
    (lambda d: d["location"].update(compatibility="incompatible"), 40, "location_incompatible"),
    (lambda d: d["compensation"].update(meets_candidate_minimum="no"), 55, "salary_below"),
    (lambda d: d["fit"].update(seniority_fit="above_candidate"), 59, "more_senior"),
    (lambda d: d["job"].update(posting_status="closed"), 0, "posting_closed"),
    (lambda d: d["data_quality"].update(prompt_injection_detected=True), 49, "prompt_injection"),
    (lambda d: d["recommendation"].update(hard_blockers=["needs clearance"]), 54, "hard_blockers"),
    (lambda d: d["red_flags"].append({"category": "scam_indicator", "severity": "high", "description": "x", "evidence": None}), 20, "scam"),
    (lambda d: d["red_flags"].append({"category": "other", "severity": "high", "description": "x", "evidence": None}), 69, "high_severity"),
])
def test_hard_caps(eval_dict, profile, mutate, cap, reason):
    mutate(eval_dict)
    f = final(eval_dict, profile)
    assert f.match_score == cap
    assert any(reason in a for a in f.scoring.adjustments)
    assert f.llm.overall_score == 88  # the model's own number is preserved for audit


def test_model_cannot_talk_around_profile_rules(eval_dict, profile):
    eval_dict["company"]["name"] = "EVIL Corp, Inc."
    f = final(eval_dict, profile)
    assert f.match_score == 0 and f.decision == Decision.REJECT and not f.match
    eval_dict["company"]["name"] = "Fine Ltd"
    eval_dict["job"]["title"] = "Sales Engineer"
    assert final(eval_dict, profile).match_score == 20


def test_preferred_company_bonus_and_clamp(eval_dict, profile):
    eval_dict["company"]["name"] = "Great Co"
    assert final(eval_dict, profile).match_score == 93
    for k in eval_dict["fit"]:
        if k.endswith("_score"):
            eval_dict["fit"][k] = 100
    eval_dict["career"]["career_relevance_score"] = 100
    assert final(eval_dict, profile).match_score == 100


def test_low_confidence_cannot_be_strong_and_disagreement_lowers_confidence(eval_dict, profile):
    eval_dict["confidence"] = 0.3
    f = final(eval_dict, profile)
    assert f.decision == Decision.MATCH and f.match_score == 84
    eval_dict["confidence"], eval_dict["overall_score"] = 0.9, 40
    f = final(eval_dict, profile)
    assert f.confidence == 0.75 and any("confidence_reduced" in a for a in f.scoring.adjustments)


def test_derived_columns(eval_dict, profile):
    f = final(eval_dict, profile)
    assert scoring.salary_result(f) == "150000-190000 USD yearly meets_minimum=yes"
    assert "compatibility=unclear" in scoring.visa_result(f)
    eval_dict["compensation"].update(salary_found=False)
    assert scoring.salary_result(final(eval_dict, profile)) == "not_found"


# ------------------------------------------------------------------ notification threshold
def test_notification_threshold(eval_dict, profile):
    f = final(eval_dict, profile)  # 88
    assert scoring.should_notify(f, make_settings(MATCH_NOTIFICATION_THRESHOLD=85)) == (True, "threshold_met")
    ok, why = scoring.should_notify(f, make_settings(MATCH_NOTIFICATION_THRESHOLD=90))
    assert not ok and "below_threshold" in why
    assert scoring.should_notify(f, make_settings(), is_duplicate=True) == (False, "duplicate_posting")
    eval_dict["requirements"]["must_have_status"] = "not_met"
    ok, why = scoring.should_notify(final(eval_dict, profile), make_settings(MATCH_NOTIFICATION_THRESHOLD=0))
    assert not ok and why.startswith("decision_")
