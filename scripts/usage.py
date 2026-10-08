"""Show API call usage against your budgets (this day / ISO week / month, UTC).

    python scripts/usage.py
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.config import Settings  # noqa: E402
from services.database import Database  # noqa: E402


def main() -> int:
    s = Settings.from_env(os.environ)
    db = Database(s)
    limits = {"firecrawl": s.firecrawl_limits, "brave": s.brave_limits}
    used = {(r["provider"], r["period"]): r["calls"] for r in db.usage_snapshot()}
    print(f"{'provider':10} {'period':6} {'used':>7} {'limit':>7} {'left':>7}")
    for prov, lims in limits.items():
        for period in ("day", "week", "month"):
            u, lim = used.get((prov, period), 0), lims[period]
            print(f"{prov:10} {period:6} {u:7d} {lim or 'none':>7} {(lim - u) if lim else '-':>7}")
    print(f"\njobs waiting for the scraper: {db.count_pending_scrapes()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
