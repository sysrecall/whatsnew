"""Structured logging.

Every record is emitted as one JSON object in the log *message*. The Azure
Functions host forwards the message to Application Insights ``traces``, where it
can be queried with ``parse_json(message)`` (see docs/OBSERVABILITY.md for KQL).

Every event carries ``job_id`` (the deterministic correlation id), ``stage`` and
``event`` so a single job can be followed from discovery to notification.
"""

from __future__ import annotations

import json
import logging
import time
from contextlib import contextmanager
from datetime import date, datetime
from typing import Any, Iterator

_SENSITIVE = ("key", "token", "secret", "password", "connection_string")


def _default(o: Any) -> Any:
    if isinstance(o, (datetime, date)):
        return o.isoformat()
    if isinstance(o, (set, frozenset)):
        return sorted(o)
    return str(o)


def _redact(fields: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in fields.items():
        if any(s in k.lower() for s in _SENSITIVE):
            out[k] = "***"
        else:
            out[k] = v
    return out


def log_event(
    logger: logging.Logger,
    event: str,
    *,
    stage: str,
    job_id: str | None = None,
    level: int = logging.INFO,
    **fields: Any,
) -> None:
    """Emit one structured event."""
    payload = {"event": event, "stage": stage, "job_id": job_id, **_redact(fields)}
    payload = {k: v for k, v in payload.items() if v is not None}
    logger.log(level, json.dumps(payload, default=_default, separators=(",", ":")))


@contextmanager
def timed() -> Iterator[dict[str, float]]:
    """``with timed() as t: ...`` then read ``t['ms']``."""
    box: dict[str, float] = {}
    start = time.perf_counter()
    try:
        yield box
    finally:
        box["ms"] = round((time.perf_counter() - start) * 1000, 1)


class StageLogger:
    """Thin convenience wrapper binding stage (and optionally job_id)."""

    def __init__(self, stage: str, job_id: str | None = None, name: str | None = None):
        self.stage = stage
        self.job_id = job_id
        self._logger = logging.getLogger(name or f"pipeline.{stage}")

    def bind(self, job_id: str) -> "StageLogger":
        return StageLogger(self.stage, job_id, self._logger.name)

    def info(self, event: str, **fields: Any) -> None:
        log_event(self._logger, event, stage=self.stage, job_id=self.job_id, **fields)

    def warning(self, event: str, **fields: Any) -> None:
        log_event(
            self._logger, event, stage=self.stage, job_id=self.job_id,
            level=logging.WARNING, **fields,
        )

    def error(self, event: str, **fields: Any) -> None:
        log_event(
            self._logger, event, stage=self.stage, job_id=self.job_id,
            level=logging.ERROR, **fields,
        )
