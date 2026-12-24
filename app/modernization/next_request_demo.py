"""The mark of a synthetic demo database, and the lines that count on one (NR-11).

``APPROVED_LINES`` stays empty: it is the operational list. The demo command
(scripts/synthetic_demo.py) hands its approved lines to the application in
``Settings.demo_lines``, which no environment variable can set. They count only while the open
database carries the mark, and the mark is read again, in the same transaction, wherever a
selection is checked. So neither the setting nor the marked file switches a line on alone.
"""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Collection
from contextlib import closing
from pathlib import Path

MARK_KEY = "database_purpose"
MARK_VALUE = "synthetic-demo"
_READ_MARK = "SELECT value FROM app_meta WHERE key = ?"


def write_mark(connection: sqlite3.Connection) -> None:
    connection.execute(
        "INSERT OR REPLACE INTO app_meta(key, value) VALUES (?, ?)", (MARK_KEY, MARK_VALUE)
    )


def _is_marked(connection: sqlite3.Connection) -> bool:
    row = connection.execute(_READ_MARK, (MARK_KEY,)).fetchone()
    return row is not None and row[0] == MARK_VALUE


def file_is_marked(path: Path) -> bool:
    """Whether a file is a marked demo database. It is never changed, whatever it is.

    ``immutable`` keeps SQLite from locking the file, from creating files beside it and from
    rolling back a journal it finds there. Anything that cannot be read has no mark.
    """
    uri = f"{Path(os.path.abspath(path)).as_uri()}?mode=ro&immutable=1"
    try:
        with closing(sqlite3.connect(uri, uri=True)) as connection:
            return _is_marked(connection)
    except sqlite3.Error:
        return False


def enabled_lines(
    connection: sqlite3.Connection, requested: Collection[str] | None
) -> frozenset[str]:
    """The demo's lines if this database carries the mark now, else none.

    ``requested`` is ``Settings.demo_lines``: None in the normal application, which therefore
    enables nothing, also when it opens the demo database.
    """
    if not requested or not _is_marked(connection):
        return frozenset()
    return frozenset(requested)
