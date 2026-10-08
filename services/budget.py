"""API call budgets (cost guard).

Every outbound request to a paid API first *reserves* a call in PostgreSQL. The reservation is
atomic across day/week/month limits and across all workers, so the cap holds no matter how many
instances scale out. Retries count: each HTTP attempt reserves its own call.

When a budget is spent:
* the client raises ``BudgetExceededError`` *before* making the request (no spend);
* search stops enqueuing and skips Firecrawl-bound work;
* the scraper defers the job without consuming an attempt (it is re-queued by ``maintenance``
  once the period rolls over or you raise the limit).
"""

from __future__ import annotations

from typing import Any, Mapping

from core.errors import BudgetExceededError


class BudgetGuard:
    def __init__(self, db: Any, provider: str, limits: Mapping[str, int]):
        self._db, self.provider = db, provider
        self.limits = {p: int(v) for p, v in limits.items() if v and int(v) > 0}

    @property
    def enabled(self) -> bool:
        return bool(self.limits)

    def reserve(self, n: int = 1) -> None:
        """Reserve ``n`` calls or raise ``BudgetExceededError`` (nothing is consumed on denial)."""
        if not self.enabled:
            return
        ok, period, used = self._db.reserve_budget(self.provider, n, self.limits)
        if not ok:
            raise BudgetExceededError(self.provider, period, self.limits[period], used[period])

    def remaining(self) -> int | None:
        """Calls left in the tightest period, or ``None`` when unlimited."""
        return self._db.budget_remaining(self.provider, self.limits) if self.enabled else None

    def exhausted(self) -> bool:
        r = self.remaining()
        return r is not None and r <= 0
