from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.auth import actor_from_row
from app.db import connect, transaction
from app.domain import Actor


class Repositories:
    def __init__(self, database_path: Path) -> None:
        self.database_path = database_path

    def get_actor(self, actor_id: str) -> Actor | None:
        with connect(self.database_path) as connection:
            row = connection.execute("SELECT * FROM actors WHERE id = ?", (actor_id,)).fetchone()
        return actor_from_row(row)

    def list_actors(self, *, kind: str = "person") -> list[Actor]:
        with connect(self.database_path) as connection:
            rows = connection.execute(
                "SELECT * FROM actors WHERE kind = ? ORDER BY rowid", (kind,)
            ).fetchall()
        return [actor_from_row(row) for row in rows if row is not None]

    def dashboard(self) -> dict[str, Any]:
        with connect(self.database_path) as connection:
            status_rows = connection.execute(
                "SELECT status, COUNT(*) AS count FROM claims GROUP BY status"
            ).fetchall()
            evidence_rows = connection.execute(
                "SELECT status, COUNT(*) AS count FROM evidence GROUP BY status"
            ).fetchall()
            recent = connection.execute(
                """
                SELECT c.claim_number, c.loss_type, c.status, c.incident_date,
                       p.holder_name, p.policy_number
                FROM claims c JOIN policies p ON p.id = c.policy_id
                ORDER BY c.created_at DESC LIMIT 5
                """
            ).fetchall()
        return {
            "claim_counts": {row["status"]: row["count"] for row in status_rows},
            "evidence_counts": {row["status"]: row["count"] for row in evidence_rows},
            "recent_claims": [dict(row) for row in recent],
        }

    def list_policies(self, query: str = "") -> list[dict[str, Any]]:
        like = f"%{query.strip()}%"
        with connect(self.database_path) as connection:
            rows = connection.execute(
                """
                SELECT p.*, COUNT(c.id) AS claim_count
                FROM policies p LEFT JOIN claims c ON c.policy_id = p.id
                WHERE ? = '%%' OR p.policy_number LIKE ? OR p.holder_name LIKE ?
                    OR p.property_address LIKE ?
                GROUP BY p.id
                ORDER BY p.policy_number
                """,
                (like, like, like, like),
            ).fetchall()
        return [self._policy(row) for row in rows]

    def get_policy(self, policy_number: str) -> dict[str, Any] | None:
        with connect(self.database_path) as connection:
            row = connection.execute(
                "SELECT * FROM policies WHERE policy_number = ?", (policy_number,)
            ).fetchone()
            claims = connection.execute(
                """
                SELECT claim_number, incident_date, loss_type, status, created_at
                FROM claims WHERE policy_id = (SELECT id FROM policies WHERE policy_number = ?)
                ORDER BY created_at DESC
                """,
                (policy_number,),
            ).fetchall()
        if row is None:
            return None
        policy = self._policy(row)
        policy["claims"] = [dict(item) for item in claims]
        return policy

    def list_claims(self, query: str = "", status_filter: str = "") -> list[dict[str, Any]]:
        like = f"%{query.strip()}%"
        with connect(self.database_path) as connection:
            rows = connection.execute(
                """
                SELECT c.*, p.policy_number, p.holder_name, p.property_address,
                       a.name AS assigned_name,
                       COUNT(e.id) AS evidence_count,
                       SUM(CASE WHEN e.status = 'VERIFIED' THEN 1 ELSE 0 END) AS verified_count
                FROM claims c
                JOIN policies p ON p.id = c.policy_id
                LEFT JOIN actors a ON a.id = c.assigned_actor_id
                LEFT JOIN evidence e ON e.claim_id = c.id
                WHERE (? = '%%' OR c.claim_number LIKE ? OR p.policy_number LIKE ?
                    OR p.holder_name LIKE ? OR c.loss_type LIKE ?)
                  AND (? = '' OR c.status = ?)
                GROUP BY c.id
                ORDER BY
                  CASE c.status
                    WHEN 'READY_DECISION' THEN 1
                    WHEN 'EVIDENCE_REQUIRED' THEN 2
                    WHEN 'UNDER_REVIEW' THEN 3
                    WHEN 'SUBMITTED' THEN 4
                    ELSE 5
                  END,
                  c.incident_date DESC
                """,
                (like, like, like, like, like, status_filter, status_filter),
            ).fetchall()
        return [self._claim(row) for row in rows]

    def get_claim(self, claim_number: str) -> dict[str, Any] | None:
        with connect(self.database_path) as connection:
            return self.read_claim(connection, claim_number)

    @classmethod
    def read_claim(cls, connection: Any, claim_number: str) -> dict[str, Any] | None:
        """``get_claim`` on the caller's connection, inside its transaction."""
        row = connection.execute(
            """
            SELECT c.*, p.policy_number, p.holder_name, p.property_address,
                   p.effective_date, p.expiry_date, p.mirror_updated_at,
                   p.status AS policy_status, p.coverage_json AS policy_coverage_json,
                   a.name AS assigned_name, a.title AS assigned_title
            FROM claims c
            JOIN policies p ON p.id = c.policy_id
            LEFT JOIN actors a ON a.id = c.assigned_actor_id
            WHERE c.claim_number = ?
            """,
            (claim_number,),
        ).fetchone()
        if row is None:
            return None
        evidence = connection.execute(
            """
            SELECT e.*, added.name AS added_name, verified.name AS verified_name
            FROM evidence e
            JOIN actors added ON added.id = e.added_by
            LEFT JOIN actors verified ON verified.id = e.verified_by
            WHERE e.claim_id = ? ORDER BY e.created_at DESC
            """,
            (row["id"],),
        ).fetchall()
        events = connection.execute(
            """
            SELECT ce.*, a.name AS actor_name, a.title AS actor_title
            FROM claim_events ce JOIN actors a ON a.id = ce.actor_id
            WHERE ce.claim_id = ? ORDER BY ce.created_at DESC, ce.id DESC
            """,
            (row["id"],),
        ).fetchall()
        claim = cls._claim(row)
        claim["evidence"] = [dict(item) for item in evidence]
        claim["events"] = [dict(item) for item in events]
        claim["verified_count"] = sum(1 for item in evidence if item["status"] == "VERIFIED")
        return claim

    def get_evidence(self, evidence_number: str) -> dict[str, Any] | None:
        with connect(self.database_path) as connection:
            row = connection.execute(
                """
                SELECT e.*, c.claim_number FROM evidence e
                JOIN claims c ON c.id = e.claim_id
                WHERE e.evidence_number = ?
                """,
                (evidence_number,),
            ).fetchone()
        return dict(row) if row else None

    def list_audit(self, limit: int = 50) -> list[dict[str, Any]]:
        with connect(self.database_path) as connection:
            rows = connection.execute(
                """
                SELECT al.*, a.name AS actor_name, a.title AS actor_title
                FROM audit_log al JOIN actors a ON a.id = al.actor_id
                ORDER BY al.created_at DESC, al.id DESC LIMIT ?
                """,
                (limit,),
            ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["details"] = json.loads(item.pop("details_json"))
            result.append(item)
        return result

    def operations(self) -> dict[str, Any]:
        """Operational posture for the system page: mirror, bridge, outbox, backfill."""
        with connect(self.database_path) as connection:
            extract = connection.execute(
                "SELECT * FROM mirror_extracts ORDER BY sequence DESC LIMIT 1"
            ).fetchone()
            reject_total = connection.execute(
                "SELECT COUNT(*) AS count FROM mirror_import_rejects"
            ).fetchone()["count"]
            recent_rejects = connection.execute(
                "SELECT * FROM mirror_import_rejects ORDER BY id DESC LIMIT 5"
            ).fetchall()
            policy_count = connection.execute("SELECT COUNT(*) AS count FROM policies").fetchone()[
                "count"
            ]
            outbox = connection.execute(
                """
                SELECT
                    SUM(CASE WHEN status = 'PENDING' THEN 1 ELSE 0 END) AS pending,
                    SUM(CASE WHEN status = 'DISPATCHED' THEN 1 ELSE 0 END) AS dispatched,
                    SUM(dispatch_attempts) AS attempts
                FROM payment_instructions
                """
            ).fetchone()
            oldest_pending = connection.execute(
                "SELECT instruction_id, created_at FROM payment_instructions "
                "WHERE status = 'PENDING' ORDER BY id LIMIT 1"
            ).fetchone()
            bridge = connection.execute(
                """
                SELECT COUNT(*) AS submissions,
                       COALESCE(SUM(received_count - 1), 0) AS duplicate_retries,
                       COALESCE(SUM(conflict_count), 0) AS conflicts
                FROM fnol_submissions
                """
            ).fetchone()
            backfills = connection.execute(
                "SELECT * FROM backfill_jobs ORDER BY job_name"
            ).fetchall()
        return {
            "mirror": {
                "extract": dict(extract) if extract else None,
                "policy_count": policy_count,
                "reject_total": reject_total,
                "recent_rejects": [dict(row) for row in recent_rejects],
            },
            "outbox": {
                "pending": outbox["pending"] or 0,
                "dispatched": outbox["dispatched"] or 0,
                "attempts": outbox["attempts"] or 0,
                "oldest_pending": dict(oldest_pending) if oldest_pending else None,
            },
            "bridge": dict(bridge),
            "backfills": [dict(row) for row in backfills],
        }

    def claim_policy_context(self, claim_number: str) -> dict[str, Any] | None:
        """Policy number, date of loss and frozen coverage only; no holder details."""
        with connect(self.database_path) as connection:
            row = connection.execute(
                """
                SELECT c.claim_number, c.incident_date, c.coverage_snapshot_json, p.policy_number
                FROM claims c JOIN policies p ON p.id = c.policy_id
                WHERE c.claim_number = ?
                """,
                (claim_number,),
            ).fetchone()
        if row is None:
            return None
        return {
            "claim_number": row["claim_number"],
            "policy_number": row["policy_number"],
            "incident_date": row["incident_date"],
            "coverage_snapshot": json.loads(row["coverage_snapshot_json"]),
        }

    @staticmethod
    def _policy(row: Any) -> dict[str, Any]:
        item = dict(row)
        item["coverage"] = json.loads(item.pop("coverage_json"))
        return item

    @staticmethod
    def _claim(row: Any) -> dict[str, Any]:
        item = dict(row)
        item["coverage_snapshot"] = json.loads(item.pop("coverage_snapshot_json"))
        return item

    def write(self):
        return transaction(self.database_path)
