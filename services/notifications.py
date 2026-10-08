"""Phone notification providers (ntfy, Pushover, Telegram) behind one interface.

Providers only *send*. Deciding whether to send, deduplicating, retrying and
leasing live in the ``notifications`` outbox table + the notifier function, so a
provider outage can never fail job evaluation.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from core.config import Settings
from core.errors import ConfigError, PermanentError, TransientError


@dataclass
class Notification:
    title: str
    body: str
    url: str
    priority: str = "high"  # high | default


class Notifier(Protocol):
    name: str

    def send(self, n: Notification) -> str | None:
        """Send; return a provider message id if one exists. Raise Transient/PermanentError."""


def _money(payload: dict[str, Any]) -> str:
    comp = payload["full_evaluation"]["llm"]["compensation"]
    if not comp.get("salary_found"):
        return "not listed"

    def k(v: float | None) -> str:
        return "?" if v is None else (f"{v/1000:g}k" if v >= 1000 else f"{v:g}")

    cur = comp.get("currency") or ""
    per = comp.get("period", "unknown")
    return f"{k(comp.get('salary_min'))}-{k(comp.get('salary_max'))} {cur} {'' if per in ('yearly','unknown') else '/' + per}".strip()


def _visa(payload: dict[str, Any]) -> str:
    wa = payload["full_evaluation"]["llm"]["work_authorization"]
    if wa["candidate_compatibility"] == "incompatible":
        return "Not compatible"
    sp = wa["sponsorship_offered"]
    if sp == "yes":
        return "Sponsorship offered"
    if sp == "no":
        return "No sponsorship"
    return "Sponsorship unclear"


def format_notification(payload: dict[str, Any]) -> Notification:
    """Build the phone message from a DB payload (see Database.get_notification_payload)."""
    ev = payload["full_evaluation"]
    wm = (payload.get("work_mode") or ev["llm"]["job"]["work_mode"]).replace("_", " ").title()
    loc = payload.get("location")
    where = f"{wm} ({loc})" if loc and wm.lower() != "remote" else wm
    strong = payload["decision"] == "strong_match"
    head = "🔥 Strong Job Match" if strong else "✅ Job Match"
    body = (
        f"{payload['title']}\n{payload.get('company') or 'Unknown company'}\n\n"
        f"Match: {payload['match_score']}%\n"
        f"Visa: {_visa(payload)}\n"
        f"Location: {where}\n"
        f"Salary: {_money(payload)}\n\n"
        f"Why it matches:\n{payload.get('reason') or ''}\n\n"
        f"URL: {payload['url']}"
    )
    return Notification(title=head, body=body, url=payload["url"], priority="high" if strong else "default")


class NtfyNotifier:
    name = "ntfy"

    def __init__(self, s: Settings, client: httpx.Client | None = None):
        if not s.notification_target:
            raise ConfigError("NOTIFICATION_TARGET (ntfy topic) is required")
        self._url = f"{s.notification_server.rstrip('/')}/{s.notification_target}"
        self._token = s.notification_api_key
        self._client = client or httpx.Client(timeout=15.0)

    def send(self, n: Notification) -> str | None:
        headers = {
            "Title": n.title.encode("ascii", "ignore").decode().strip() or "Job match",
            "Priority": "high" if n.priority == "high" else "default",
            "Tags": "fire" if n.priority == "high" else "white_check_mark",
            "Click": n.url,
        }
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        res = _post(self._client, self._url, content=n.body.encode("utf-8"), headers=headers)
        try:
            return res.json().get("id")
        except ValueError:
            return None


class PushoverNotifier:
    name = "pushover"
    URL = "https://api.pushover.net/1/messages.json"

    def __init__(self, s: Settings, client: httpx.Client | None = None):
        if not (s.notification_api_key and s.notification_target):
            raise ConfigError("Pushover needs NOTIFICATION_API_KEY (app token) and NOTIFICATION_TARGET (user key)")
        self._token, self._user = s.notification_api_key, s.notification_target
        self._client = client or httpx.Client(timeout=15.0)

    def send(self, n: Notification) -> str | None:
        data = {"token": self._token, "user": self._user, "title": n.title, "message": n.body[:1024],
                "url": n.url, "url_title": "Open job", "priority": 1 if n.priority == "high" else 0}
        res = _post(self._client, self.URL, data=data)
        try:
            return res.json().get("request")
        except ValueError:
            return None


class TelegramNotifier:
    name = "telegram"

    def __init__(self, s: Settings, client: httpx.Client | None = None):
        if not (s.notification_api_key and s.notification_target):
            raise ConfigError("Telegram needs NOTIFICATION_API_KEY (bot token) and NOTIFICATION_TARGET (chat id)")
        self._url = f"https://api.telegram.org/bot{s.notification_api_key}/sendMessage"
        self._chat = s.notification_target
        self._client = client or httpx.Client(timeout=15.0)

    def send(self, n: Notification) -> str | None:
        res = _post(self._client, self._url, json={
            "chat_id": self._chat, "text": f"{n.title}\n\n{n.body}"[:4000], "disable_web_page_preview": True})
        try:
            return str(res.json()["result"]["message_id"])
        except (ValueError, KeyError):
            return None


class NoopNotifier:
    name = "none"

    def send(self, n: Notification) -> str | None:
        return "noop"


def _post(client: httpx.Client, url: str, **kw: Any) -> httpx.Response:
    try:
        res = client.post(url, **kw)
    except (httpx.TimeoutException, httpx.TransportError) as exc:
        raise TransientError(f"notification transport error: {exc!r}") from exc
    if res.status_code == 429 or res.status_code >= 500:
        raise TransientError(f"notification provider error {res.status_code}")
    if res.status_code >= 400:
        # Never include the URL (it may embed a bot token) in the error.
        raise PermanentError(f"notification provider rejected request ({res.status_code}): {res.text[:150]}")
    return res


def build_notifier(s: Settings, client: httpx.Client | None = None) -> Notifier:
    p = s.notification_provider
    if p in ("", "none"):
        return NoopNotifier()
    if p == "ntfy":
        return NtfyNotifier(s, client)
    if p == "pushover":
        return PushoverNotifier(s, client)
    if p == "telegram":
        return TelegramNotifier(s, client)
    raise ConfigError(f"unknown NOTIFICATION_PROVIDER {p!r} (use none|ntfy|pushover|telegram)")
