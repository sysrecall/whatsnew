"""Structured JSON logging with a per-job correlation context.

Each log line is a single JSON object so Application Insights can query it with
``parse_json(message)``. A ``contextvars`` context carries ``job_id`` (the
correlation id), ``run_id``, ``stage`` and ``delivery_count`` into every line
emitted while a message is being processed - no need to pass them around.

Secrets are never logged: any field whose name looks like a credential is redacted.
"""

from __future__ import annotations

import contextlib
import contextvars
import json
import logging
import time
from datetime import datetime, timezone
from typing import Any, Iterator

_context: contextvars.ContextVar[dict[str, Any]] = contextvars.ContextVar("log_context", default={})

_logger = logging.getLogger("jobpipeline")

# Field names ending in one of these are treated as credentials. Suffix matching (not
# substring) so benign fields like "evaluation_key" or "prompt_tokens" stay readable.
_SECRET_SUFFIXES = ("api_key", "apikey", "access_token", "auth_token", "secret", "password", "authorization", "connection_string")


def _redact(fields: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for name, value in fields.items():
        lowered = name.lower()
        if lowered == "token" or lowered.endswith(_SECRET_SUFFIXES):
            out[name] = "***"
        else:
            out[name] = value
    return out


@contextlib.contextmanager
def bind_context(**fields: Any) -> Iterator[None]:
    """Attach correlation fields to every log line inside the ``with`` block."""
    merged = {**_context.get(), **{k: v for k, v in fields.items() if v is not None}}
    token = _context.set(merged)
    try:
        yield
    finally:
        _context.reset(token)


def current_context() -> dict[str, Any]:
    return dict(_context.get())


def log_event(event: str, *, level: str = "INFO", **fields: Any) -> None:
    payload = {
        "event": event,
        "ts": datetime.now(timezone.utc).isoformat(),
        **_context.get(),
        **_redact(fields),
    }
    _logger.log(getattr(logging, level.upper(), logging.INFO), json.dumps(payload, default=str, ensure_ascii=False))


class Stopwatch:
    """``with Stopwatch() as sw: ...; sw.elapsed_ms``"""

    def __enter__(self) -> "Stopwatch":
        self._start = time.perf_counter()
        self.elapsed_ms = 0
        return self

    def __exit__(self, *exc: object) -> None:
        self.elapsed_ms = int((time.perf_counter() - self._start) * 1000)

    def lap_ms(self) -> int:
        return int((time.perf_counter() - self._start) * 1000)


def configure_logging(level: str = "INFO") -> None:
    """Idempotent. On Azure the host attaches handlers; locally we add a stream handler."""
    _logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    if not logging.getLogger().handlers and not _logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(message)s"))
        _logger.addHandler(handler)
