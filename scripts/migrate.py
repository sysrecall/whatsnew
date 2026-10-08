"""Apply SQL migrations in ``migrations/`` in filename order.

    python scripts/migrate.py                # uses DATABASE_CONNECTION_STRING
    python scripts/migrate.py --dry-run

Applied versions are tracked in ``schema_migrations``; each file runs in one
transaction, so a failed migration leaves the database unchanged.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import psycopg

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dsn", default=os.environ.get("DATABASE_CONNECTION_STRING", ""))
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    if not args.dsn:
        print("DATABASE_CONNECTION_STRING (or --dsn) is required", file=sys.stderr)
        return 2

    files = sorted(MIGRATIONS_DIR.glob("*.sql"))
    with psycopg.connect(args.dsn, autocommit=True) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            "version TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT now())"
        )
        applied = {r[0] for r in conn.execute("SELECT version FROM schema_migrations")}
        pending = [f for f in files if f.stem not in applied]
        if not pending:
            print("database is up to date")
            return 0
        for f in pending:
            print(("would apply " if args.dry_run else "applying ") + f.name)
            if args.dry_run:
                continue
            with conn.transaction():
                conn.execute(f.read_text(encoding="utf-8"))
                conn.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (f.stem,))
    print("done")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
