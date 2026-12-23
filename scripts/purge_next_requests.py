"""Delete expired next-request assistant data (NR-05). Meant to run daily.

Usage:
    uv run python -m scripts.purge_next_requests --dry-run   # counts only, changes nothing
    uv run python -m scripts.purge_next_requests             # deletes

Clears draft texts and rejection reasons 90 days after the run and deletes run rows after
one year, in the database that LOSS_DESK_DB names. Claims, evidence, audit records and the
cost ledger are never touched. The application does the same at every start.

Exit codes: 0 done, 1 failed, 2 bad arguments.
"""

from __future__ import annotations

import argparse
import sqlite3
import sys

from app.config import Settings
from app.modernization.next_request_store import purge_expired


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0], allow_abbrev=False)
    parser.add_argument("--dry-run", action="store_true", help="show counts, change nothing")
    dry_run = parser.parse_args(argv).dry_run
    path = Settings.from_env().database_path
    try:
        result = purge_expired(path, dry_run=dry_run)
    except (OSError, sqlite3.Error) as exc:
        print(f"Cleanup failed for {path}: {type(exc).__name__}. Nothing was deleted.")
        return 1
    print(
        f"{'Dry run, nothing changed' if dry_run else 'Cleaned'}: {path}\n"
        f"Draft texts and rejection reasons: {result.texts}\nRun rows: {result.runs}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
