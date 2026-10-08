import pytest

from core.errors import PermanentError, RateLimitedError, TransientError
from core.retry import compute_delay, retry_call


def test_backoff_grows_and_is_capped():
    d = [compute_delay(n, 1, 8, jitter=0, rng=lambda: 0.5) for n in range(1, 7)]
    assert d == [1, 2, 4, 8, 8, 8]


def test_retries_transient_then_succeeds():
    calls, sleeps = [], []

    def fn():
        calls.append(1)
        if len(calls) < 3:
            raise TransientError("boom")
        return "ok"

    assert retry_call(fn, attempts=4, sleep=sleeps.append, base_delay=1, on_retry=lambda *a: None) == "ok"
    assert len(calls) == 3 and len(sleeps) == 2


def test_permanent_error_not_retried():
    calls = []

    def fn():
        calls.append(1)
        raise PermanentError("no")

    with pytest.raises(PermanentError):
        retry_call(fn, attempts=5, sleep=lambda s: None)
    assert len(calls) == 1


def test_exhaustion_reraises_last_error():
    with pytest.raises(TransientError):
        retry_call(lambda: (_ for _ in ()).throw(TransientError("x")), attempts=2, sleep=lambda s: None,
                   on_retry=lambda *a: None)


def test_retry_after_honoured_but_capped():
    sleeps = []
    n = {"c": 0}

    def fn():
        n["c"] += 1
        if n["c"] == 1:
            raise RateLimitedError("slow", retry_after=7)
        return 1

    retry_call(fn, attempts=2, base_delay=0.1, sleep=sleeps.append, on_retry=lambda *a: None)
    assert sleeps[0] >= 7

    def huge():
        raise RateLimitedError("slow", retry_after=3600)

    with pytest.raises(RateLimitedError):  # re-raised immediately so the queue handles the delay
        retry_call(huge, attempts=3, sleep=sleeps.append, max_retry_after=30)
