"""Retry with exponential backoff + jitter, and a tiny in-process rate limiter."""

from __future__ import annotations

import random
import threading
import time
from typing import Callable, TypeVar

from services.errors import RetryableError
from services.logging_utils import log_event

T = TypeVar("T")


def compute_delay(
    attempt: int,
    *,
    base_delay: float,
    max_delay: float,
    jitter: float,
    retry_after: float | None = None,
    rng: Callable[[], float] = random.random,
) -> float:
    """Delay before retry number ``attempt`` (1-based)."""
    delay = min(max_delay, base_delay * (2 ** (attempt - 1)))
    if retry_after is not None:
        delay = max(delay, retry_after)
    # +/- jitter fraction so parallel workers don't retry in lock-step
    delay *= 1 + jitter * (2 * rng() - 1)
    return max(0.0, delay)


def retry_call(
    fn: Callable[[], T],
    *,
    attempts: int,
    base_delay: float = 1.0,
    max_delay: float = 30.0,
    jitter: float = 0.25,
    retry_after_cap: float = 60.0,
    operation: str = "operation",
    sleep: Callable[[float], None] = time.sleep,
    rng: Callable[[], float] = random.random,
) -> T:
    """Call ``fn`` up to ``attempts`` times, retrying only ``RetryableError``.

    If the server asks us to wait longer than ``retry_after_cap`` we stop retrying
    in-process and re-raise, so the queue-level retry (visibility timeout / lock
    expiry) handles the long wait instead of tying up a worker.
    """
    if attempts < 1:
        raise ValueError("attempts must be >= 1")
    for attempt in range(1, attempts + 1):
        try:
            return fn()
        except RetryableError as exc:
            if attempt >= attempts:
                log_event("retry.exhausted", level="WARNING", operation=operation, attempts=attempts, error=str(exc))
                raise
            if exc.retry_after is not None and exc.retry_after > retry_after_cap:
                log_event(
                    "retry.retry_after_too_long",
                    level="WARNING",
                    operation=operation,
                    retry_after=exc.retry_after,
                )
                raise
            delay = compute_delay(
                attempt,
                base_delay=base_delay,
                max_delay=max_delay,
                jitter=jitter,
                retry_after=exc.retry_after,
                rng=rng,
            )
            log_event(
                "retry.scheduled",
                level="WARNING",
                operation=operation,
                attempt=attempt,
                max_attempts=attempts,
                delay_seconds=round(delay, 2),
                error=str(exc),
            )
            sleep(delay)
    raise AssertionError("unreachable")  # pragma: no cover


class RateLimiter:
    """Thread-safe minimum-interval limiter (per worker process).

    Cross-instance limits are enforced by capping Function App instance count and
    trigger concurrency (see README "Cost and concurrency controls").
    """

    def __init__(
        self,
        max_per_second: float,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self._interval = 0.0 if max_per_second <= 0 else 1.0 / max_per_second
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._next_allowed = 0.0

    def wait(self) -> float:
        """Block until a call is permitted. Returns the time slept."""
        if self._interval == 0.0:
            return 0.0
        with self._lock:
            now = self._clock()
            slot = max(now, self._next_allowed)
            self._next_allowed = slot + self._interval
            wait_for = slot - now
        if wait_for > 0:
            self._sleep(wait_for)
        return max(0.0, wait_for)
