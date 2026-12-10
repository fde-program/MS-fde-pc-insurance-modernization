"""Legacy FNOL partner bridge, wire version 1.

The roadside and agency partners still submit first notice of loss
through the 2019 bridge contract: MMDDYYYY dates, Polaris loss-cause codes, a
shared `X-Bridge-Key` header that predates the role cookie, and the pinned
``fnol-ack/v1`` acknowledgement shape. The bridge retries aggressively and can
replay out of order, so every submission carries a ``submissionId`` the server
must dedupe on.

Compatibility obligation: the golden contract tests pin this wire shape.
Extracting intake into its own service must keep these payloads and
acknowledgements byte-compatible until every partner migrates.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from app.domain import DomainError
from app.repositories import Repositories
from app.services.claims import ClaimService
from app.services.common import record_audit, utc_now

MSG_VERSION = "fnol-ack/v1"
BRIDGE_ACTOR_ID = "fnol.bridge"
LOSS_CAUSE_CODES = {
    "WIND01": "Windstorm",
    "WATR02": "Water discharge",
    "AUTO03": "Vehicle collision",
    "FIRE04": "Fire",
    "HAIL05": "Hail",
}
REQUIRED_FIELDS = ("submissionId", "polNo", "dtIncident", "lossCause", "lossDesc", "lossLoc")


def to_v1_date(iso_date: str) -> str:
    return datetime.strptime(iso_date[:10], "%Y-%m-%d").strftime("%m%d%Y")


def from_v1_date(raw: str) -> str:
    return datetime.strptime(raw, "%m%d%Y").strftime("%Y-%m-%d")


def _error(status_code: int, err_cd: str, err_msg: str, **extra: Any) -> tuple[int, dict[str, Any]]:
    body = {"status": "REJECTED", "errCd": err_cd, "errMsg": err_msg, "msgVersion": MSG_VERSION}
    body.update(extra)
    return status_code, body


def _domain_error_code(exc: DomainError) -> str:
    message = str(exc)
    if "active policy" in message:
        return "NOPOLICY"
    if "outside the policy term" in message:
        return "BADTERM"
    return "VALIDATION"


@dataclass(slots=True)
class FnolBridgeService:
    repositories: Repositories
    claim_service: ClaimService

    def submit(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """Validate, dedupe, and record one v1 submission. Returns (status, v1 body)."""
        missing = [name for name in REQUIRED_FIELDS if not str(payload.get(name, "")).strip()]
        if missing:
            return _error(422, "MISSINGFLD", f"Required field(s) absent: {', '.join(missing)}.")
        cause = str(payload["lossCause"]).strip().upper()
        if cause not in LOSS_CAUSE_CODES:
            return _error(422, "BADCAUSE", f"Loss cause {cause!r} is not a Polaris cause code.")
        try:
            incident_date = from_v1_date(str(payload["dtIncident"]).strip())
        except ValueError:
            return _error(422, "BADDATE", "dtIncident must be MMDDYYYY.")

        submission_id = str(payload["submissionId"]).strip()
        payload_sha256 = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        now = utc_now()
        bridge_actor = self.repositories.get_actor(BRIDGE_ACTOR_ID)
        if bridge_actor is None:
            return _error(503, "NOBRIDGEACTOR", "The bridge service account is not seeded.")

        with self.repositories.write() as connection:
            existing = connection.execute(
                """
                SELECT s.*, c.claim_number, c.legacy_case_ref, c.created_at AS claim_created_at
                FROM fnol_submissions s JOIN claims c ON c.id = s.claim_id
                WHERE s.submission_id = ?
                """,
                (submission_id,),
            ).fetchone()
            if existing is not None:
                if existing["payload_sha256"] == payload_sha256:
                    connection.execute(
                        "UPDATE fnol_submissions SET received_count = received_count + 1, "
                        "last_received_at = ? WHERE id = ?",
                        (now, existing["id"]),
                    )
                    return 200, {
                        "status": "DUPLICATE",
                        "claimNo": existing["claim_number"],
                        "caseRef": existing["legacy_case_ref"],
                        "dtReceived": to_v1_date(existing["claim_created_at"]),
                        "msgVersion": MSG_VERSION,
                    }
                connection.execute(
                    "UPDATE fnol_submissions SET conflict_count = conflict_count + 1, "
                    "last_received_at = ? WHERE id = ?",
                    (now, existing["id"]),
                )
                record_audit(
                    connection,
                    actor_id=BRIDGE_ACTOR_ID,
                    action="fnol_v1.conflict",
                    entity_type="fnol_submission",
                    entity_id=submission_id,
                    details={
                        "claim_number": existing["claim_number"],
                        "recorded_sha256": existing["payload_sha256"],
                        "received_sha256": payload_sha256,
                    },
                    created_at=now,
                )
                status, body = _error(
                    409,
                    "PAYLOADDRIFT",
                    "This submissionId was already accepted with different content; "
                    "the original claim stands.",
                    claimNo=existing["claim_number"],
                )
                body["status"] = "CONFLICT"
                return status, body

            try:
                claim_number = self.claim_service.create_claim(
                    actor=bridge_actor,
                    policy_number=str(payload["polNo"]).strip(),
                    incident_date=incident_date,
                    loss_type=LOSS_CAUSE_CODES[cause],
                    summary=str(payload["lossDesc"]).strip(),
                    location=str(payload["lossLoc"]).strip(),
                    connection=connection,
                )
            except DomainError as exc:
                return _error(422, _domain_error_code(exc), str(exc))
            claim = connection.execute(
                "SELECT id, legacy_case_ref, created_at FROM claims WHERE claim_number = ?",
                (claim_number,),
            ).fetchone()
            connection.execute(
                """
                INSERT INTO fnol_submissions(
                    submission_id, payload_sha256, claim_id, first_received_at, last_received_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (submission_id, payload_sha256, claim["id"], now, now),
            )
            return 201, {
                "status": "ACCEPTED",
                "claimNo": claim_number,
                "caseRef": claim["legacy_case_ref"],
                "dtReceived": to_v1_date(claim["created_at"]),
                "msgVersion": MSG_VERSION,
            }
