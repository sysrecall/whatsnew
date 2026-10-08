import httpx
import pytest

from core.errors import ConfigError, PermanentError, TransientError
from models.evaluation import LLMEvaluation
from services import scoring
from services.notifications import (
    NoopNotifier, NtfyNotifier, Notification, PushoverNotifier, TelegramNotifier, build_notifier, format_notification,
)
from tests.conftest import make_settings


@pytest.fixture
def payload(eval_dict, profile):
    f = scoring.finalize(LLMEvaluation.model_validate(eval_dict), profile, make_settings(), job_id="j",
                         content_hash="h", prompt_version="1", model="m")
    return {"job_id": "j", "url": "https://example.com/jobs/1", "title": "Backend Engineer", "company": "Example Corp",
            "location": "New York, NY", "work_mode": "remote", "match_score": f.match_score, "decision": f.decision.value,
            "reason": "Strong Python backend match.", "full_evaluation": f.to_dict()}


def test_message_format(payload):
    n = format_notification(payload)
    assert n.title == "🔥 Strong Job Match" and n.priority == "high"
    for line in ["Backend Engineer", "Example Corp", "Match: 88%", "Visa: Sponsorship unclear", "Location: Remote",
                 "Salary: 150k-190k USD", "Why it matches:", "Strong Python backend match.", "URL: https://example.com/jobs/1"]:
        assert line in n.body, line


def test_regular_match_uses_softer_title(payload):
    payload["decision"] = "match"
    assert format_notification(payload).title == "✅ Job Match"


def test_ntfy_request(payload):
    seen = {}

    def handler(req):
        seen.update(url=str(req.url), headers=req.headers, body=req.read().decode())
        return httpx.Response(200, json={"id": "abc"})

    n = NtfyNotifier(make_settings(NOTIFICATION_API_KEY="tok"), httpx.Client(transport=httpx.MockTransport(handler)))
    assert n.send(format_notification(payload)) == "abc"
    assert seen["url"] == "https://ntfy.sh/topic" and seen["headers"]["authorization"] == "Bearer tok"
    assert seen["headers"]["title"] == "Strong Job Match" and "Match: 88%" in seen["body"]


def test_pushover_and_telegram(payload):
    reqs = []

    def handler(req):
        reqs.append(req)
        return httpx.Response(200, json={"request": "r1", "result": {"message_id": 7}})

    c = httpx.Client(transport=httpx.MockTransport(handler))
    note = format_notification(payload)
    assert PushoverNotifier(make_settings(NOTIFICATION_API_KEY="app", NOTIFICATION_TARGET="user"), c).send(note) == "r1"
    assert b"token=app" in reqs[0].read()
    assert TelegramNotifier(make_settings(NOTIFICATION_API_KEY="bot", NOTIFICATION_TARGET="42"), c).send(note) == "7"
    assert "/botbot/sendMessage" in str(reqs[1].url)


def test_provider_errors_are_classified_and_never_leak_secrets():
    c = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    with pytest.raises(TransientError):
        TelegramNotifier(make_settings(NOTIFICATION_API_KEY="SECRET", NOTIFICATION_TARGET="1"), c).send(Notification("t", "b", "u"))
    c = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(401, text="unauthorized")))
    with pytest.raises(PermanentError) as ei:
        TelegramNotifier(make_settings(NOTIFICATION_API_KEY="SECRET", NOTIFICATION_TARGET="1"), c).send(Notification("t", "b", "u"))
    assert "SECRET" not in str(ei.value)


def test_factory():
    assert isinstance(build_notifier(make_settings(NOTIFICATION_PROVIDER="none")), NoopNotifier)
    assert isinstance(build_notifier(make_settings(NOTIFICATION_PROVIDER="ntfy")), NtfyNotifier)
    with pytest.raises(ConfigError):
        build_notifier(make_settings(NOTIFICATION_PROVIDER="carrier-pigeon"))
    with pytest.raises(ConfigError):
        build_notifier(make_settings(NOTIFICATION_PROVIDER="pushover", NOTIFICATION_API_KEY=""))
