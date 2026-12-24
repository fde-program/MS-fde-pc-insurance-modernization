from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from typing import Any


def utc_now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class AuditNotStored(sqlite3.DatabaseError):
    """An audit record that is not in the database, with or without an error from SQLite."""


def record_audit(
    connection: Any,
    *,
    actor_id: str,
    action: str,
    entity_type: str,
    entity_id: str,
    details: dict[str, Any],
    created_at: str | None = None,
) -> None:
    connection.execute(
        """
        INSERT INTO audit_log(
            actor_id, action, entity_type, entity_id, details_json, created_at
        ) VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            actor_id,
            action,
            entity_type,
            entity_id,
            json.dumps(details, sort_keys=True),
            created_at or utc_now(),
        ),
    )


def record_verified_audit(connection: sqlite3.Connection, **record: Any) -> None:
    """``record_audit``, and then proof that the record is there. Raises ``AuditNotStored``.

    SQLite can drop or change a write without an error, for example through a trigger. A
    caller whose work depends on the record must roll back when this raises.
    """
    record["created_at"] = record.get("created_at") or utc_now()
    before = connection.total_changes
    try:
        record_audit(connection, **record)
        if connection.total_changes == before:
            raise AuditNotStored("The audit record was not stored.")
        stored = connection.execute(
            "SELECT actor_id, action, entity_type, entity_id, details_json, created_at "
            "FROM audit_log WHERE id = last_insert_rowid()"
        ).fetchone()
    except AuditNotStored:
        raise
    except sqlite3.Error as exc:
        raise AuditNotStored("The audit record was not stored.") from exc
    expected = (
        record["actor_id"],
        record["action"],
        record["entity_type"],
        record["entity_id"],
        json.dumps(record["details"], sort_keys=True),
        record["created_at"],
    )
    if stored is None or tuple(stored) != expected:
        raise AuditNotStored("The audit record was not stored as written.")


def next_number(connection: Any, *, table: str, column: str, prefix: str) -> str:
    allowed = {
        ("claims", "claim_number"): 260000,
        ("evidence", "evidence_number"): 260000,
        ("payment_instructions", "instruction_id"): 0,
    }
    if (table, column) not in allowed:
        raise ValueError("Unsupported number sequence.")
    row = connection.execute(
        f"SELECT {column} FROM {table} ORDER BY id DESC LIMIT 1"  # noqa: S608
    ).fetchone()
    last = int(row[column].split("-")[-1]) if row else allowed[(table, column)]
    return f"{prefix}{last + 1:06d}"
