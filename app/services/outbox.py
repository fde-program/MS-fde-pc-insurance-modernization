"""Transactional payment outbox.

An approved claim must eventually produce exactly one payment at the payments
platform, but the Loss Desk only guarantees the first half: the instruction row
is written in the same transaction as the human decision, and a local
dispatcher delivers it at-least-once to a ledger file. Delivery can be
interrupted between the ledger append and the status update, so the consumer
contract (``payment-instruction/v1``) requires idempotent handling keyed on
``instructionId``. The ledger file stands in for a broker; no event streaming is
wired in yet.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.db import transaction
from app.services.common import next_number, utc_now

MESSAGE_VERSION = "payment-instruction/v1"


def enqueue_payment_instruction(
    connection: Any,
    *,
    claim_id: int,
    claim_number: str,
    policy_number: str,
    legacy_case_ref: str,
    amount_cents: int,
    approved_at: str,
) -> str:
    """Write the instruction inside the caller's open decision transaction."""
    instruction_id = next_number(
        connection, table="payment_instructions", column="instruction_id", prefix="JVM-PI-"
    )
    payload = {
        "msgVersion": MESSAGE_VERSION,
        "instructionId": instruction_id,
        "claimNo": claim_number,
        "polNo": policy_number,
        "legacyCaseRef": legacy_case_ref,
        "amtCents": amount_cents,
        "currency": "USD",
        "approvedAt": approved_at,
    }
    connection.execute(
        """
        INSERT INTO payment_instructions(
            instruction_id, message_version, claim_id, payload_json, status, created_at
        ) VALUES (?, ?, ?, ?, 'PENDING', ?)
        """,
        (
            instruction_id,
            MESSAGE_VERSION,
            claim_id,
            json.dumps(payload, sort_keys=True),
            approved_at,
        ),
    )
    return instruction_id


@dataclass(slots=True)
class DispatchResult:
    dispatched: list[str] = field(default_factory=list)
    interrupted_after: str | None = None

    @property
    def count(self) -> int:
        return len(self.dispatched)


def dispatch_pending(
    database_path: Path, ledger_path: Path, *, crash_after: int | None = None
) -> DispatchResult:
    """Deliver PENDING instructions to the ledger file, oldest first.

    Each delivery appends the ledger line first and only then marks the row
    DISPATCHED, in separate transactions. ``crash_after=N`` aborts after the
    Nth append and before its status update, which is exactly the failure
    window a restart must survive: the re-run appends that instruction again,
    so the ledger can hold duplicates and consumers must dedupe on
    ``instructionId``.
    """
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    result = DispatchResult()
    with transaction(database_path) as connection:
        rows = connection.execute(
            "SELECT id, instruction_id, payload_json, dispatch_attempts "
            "FROM payment_instructions WHERE status = 'PENDING' ORDER BY id"
        ).fetchall()
        pending = [dict(row) for row in rows]
    for row in pending:
        now = utc_now()
        with transaction(database_path) as connection:
            connection.execute(
                "UPDATE payment_instructions SET dispatch_attempts = dispatch_attempts + 1 "
                "WHERE id = ?",
                (row["id"],),
            )
        ledger_line = {
            "deliveredAt": now,
            "attempt": row["dispatch_attempts"] + 1,
            "payload": json.loads(row["payload_json"]),
        }
        with ledger_path.open("a", encoding="utf-8") as ledger:
            ledger.write(json.dumps(ledger_line, sort_keys=True) + "\n")
        result.dispatched.append(row["instruction_id"])
        if crash_after is not None and len(result.dispatched) >= crash_after:
            result.interrupted_after = row["instruction_id"]
            return result
        with transaction(database_path) as connection:
            connection.execute(
                "UPDATE payment_instructions SET status = 'DISPATCHED', dispatched_at = ? "
                "WHERE id = ?",
                (now, row["id"]),
            )
    return result
