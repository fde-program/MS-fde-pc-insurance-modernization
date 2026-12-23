"""Add tables that an existing database does not have yet, and change nothing else (NR-05).

Usage:
    uv run python -m scripts.upgrade_schema

For a database whose data must stay. An ordinary start is not a safe upgrade: when the
database's seed marker is missing or differs from the current one, it deletes all rows and
seeds again. This command only creates missing tables and indexes in the database that
LOSS_DESK_DB names, never seeds, and says which kind of start keeps the data.

A database whose existing tables lack columns is refused and left as it is.

Exit codes: 0 done, 1 failed or not compatible.
"""

from __future__ import annotations

import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from app.config import Settings
from app.db import SCHEMA, connect, initialize
from app.seed import SEED_VERSION


def _columns(connection: sqlite3.Connection) -> dict[str, set[str]]:
    tables = connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    return {
        name: {row[1] for row in connection.execute(f"PRAGMA table_info({name})")}
        for (name,) in tables
    }


def outdated_tables(path: Path) -> list[str]:
    """Existing tables that lack a column of the current schema."""
    with closing(sqlite3.connect(":memory:")) as fresh:
        fresh.executescript(SCHEMA)
        expected = _columns(fresh)
    with closing(connect(path)) as connection:
        current = _columns(connection)
    return sorted(name for name in expected if expected[name] - current.get(name, expected[name]))


def main() -> int:
    path = Settings.from_env().database_path
    if not path.is_file():
        print(f"No database at {path}. Nothing was created.")
        return 1
    try:
        outdated = outdated_tables(path)
        if outdated:
            print(f"Not compatible: {path}\nOutdated tables: {', '.join(outdated)}. No change.")
            return 1
        initialize(path)
        with closing(connect(path)) as connection:
            row = connection.execute(
                "SELECT value FROM app_meta WHERE key = 'seed_version'"
            ).fetchone()
    except sqlite3.Error as exc:
        print(f"Upgrade failed for {path}: {type(exc).__name__}. Existing data was not changed.")
        return 1
    print(f"Tables are up to date: {path}. Existing data was not changed.")
    if row is not None and row["value"] == SEED_VERSION:
        print("Seed marker is current: an ordinary start keeps the data.")
    else:
        print(
            "WARNING: the seed marker is missing or different. An ordinary start would DELETE "
            "this data and seed again. Always start this database with LOSS_DESK_SEED=0."
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
