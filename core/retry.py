"""Small, dependency-free retry helper with exponential backoff and jitter.

Kept in-house (instead of tenacity) so retry behaviour is trivially testable
by injecting ``sleep`` and ``rng``.
"""

from __future__ import annotations

import logging
import random
import time
from typing import Callable, TypeVar

from core.errors import RateLimitedError, TransientError

T = TypeVar("T")
logger = logging.getLogger("pipeline.retry")


def compute_delay(
    attempt: int,
    base_delay: float,
    max_delay: float,
    jitter: float = 0.25,
    rng: Callable[[], float] = random.random,
) -> float:
    """Exponential backoff: base * 2**(attempt-1), capped, with +/- jitter."""
    raw = min(max_delay, base_delay * (2 ** (attempt - 1)))
    spread = raw * jitter
    return max(0.0, raw - spread + (2 * spread * rng()))


def retry_call(
    fn: Callable[[], T],
    *,
    attempts: int = 3,
    base_delay: float = 1.0,
    max_delay: float = 30.0,
    retry_on: tuple[type[BaseException], ...] = (TransientError,),
    max_retry_after: float = 30.0,
    on_retry: Callable[[int, BaseException, float], None] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    rng: Callable[[], float] = random.random,
) -> T:
    """Call ``fn`` up to ``attempts`` times.

    ``RateLimitedError.retry_after`` is honoured, but capped by ``max_retry_after``
    so a hostile/buggy ``Retry-After`` can never hold a function instance (and a
    queue message lock) hostage. If the cap would be exceeded the error is
    re-raised so the *queue* handles the longer delay instead of the function.
    """
    if attempts < 1:
        raise ValueError("attempts must be >= 1")

    last_exc: BaseException | None = None
    for attempt in range(1, attempts + 1):
        try:
            return fn()
        except retry_on as exc:  # type: ignore[misc]
            last_exc = exc
            if attempt >= attempts:
                break
            delay = compute_delay(attempt, base_delay, max_delay, rng=rng)
            if isinstance(exc, RateLimitedError) and exc.retry_after:
                if exc.retry_after > max_retry_after:
                    raise
                delay = max(delay, exc.retry_after)
            if on_retry:
                on_retry(attempt, exc, delay)
            else:
                logger.warning(
                    "retrying after error",
                    extra={"attempt": attempt, "delay": round(delay, 2), "error": str(exc)},
                )
            sleep(delay)
    assert last_exc is not None
    raise last_exc
