"""Polaris policy-administration mirror import.

Juniper Vale's policies live in the Polaris policy administration
system. The Loss Desk owns only a nightly read-only mirror, fed by a
pipe-delimited extract that still carries Polaris conventions: MMDDYYYY dates,
``LAST, FIRST`` uppercase names, single-letter status codes, and integer-cent
amounts keyed by mainframe coverage codes.

Inherited import rules this module enforces:

- Extract sequences are contiguous. A stale or gapped sequence rejects the
  whole file; re-applying the exact file already recorded for a sequence is an
  idempotent no-op.
- A trailer count that disagrees with the shipped rows rejects the whole file
  (classic truncated-transfer defense).
- A malformed row is quarantined with its reason and never blocks the healthy
  rows around it.
- Claims never read the live mirror. Coverage is frozen onto each claim at
  first notice, so a mirror update (including cancellation) changes future
  validation only.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from app.db import transaction

STATUS_CODES = {"A": "ACTIVE", "C": "CANCELLED", "X": "EXPIRED"}
COVERAGE_CODES = {
    "DWEL": "dwelling",
    "OS": "other_structures",
    "PAL": "personal_auto_liability",
}
DEDUCTIBLE_CODES = {"DED": "deductible", "CDED": "collision_deductible"}


class RowError(ValueError):
    """One extract row is unusable and belongs in quarantine."""


@dataclass(slots=True)
class ImportResult:
    extract_file: str
    sequence: int
    status: str  # applied | idempotent | rejected
    reason: str = ""
    row_count: int = 0
    applied_count: int = 0
    rejects: list[tuple[int, str, str]] = field(default_factory=list)


def parse_polaris_date(raw: str) -> str:
    try:
        return datetime.strptime(raw, "%m%d%Y").strftime("%Y-%m-%d")
    except ValueError as exc:
        raise RowError(f"Date {raw!r} is not MMDDYYYY.") from exc


def parse_polaris_name(raw: str) -> str:
    if "," not in raw:
        raise RowError(f"Name {raw!r} is not in Polaris LAST, FIRST layout.")
    last, first = (part.strip() for part in raw.split(",", 1))
    if not last or not first:
        raise RowError(f"Name {raw!r} is missing a segment.")
    return f"{first.title()} {last.title()}"


def _normalize_address(raw: str) -> str:
    text = raw.strip().title()
    head, sep, tail = text.rpartition(" ")
    if sep and len(tail) == 2:
        return f"{head} {tail.upper()}"
    return text


def _parse_amount_pairs(raw: str, codes: dict[str, str], kind: str) -> dict[str, int]:
    amounts: dict[str, int] = {}
    if not raw.strip():
        return amounts
    for pair in raw.split(";"):
        code, _, cents_text = pair.partition("=")
        code = code.strip().upper()
        if code not in codes:
            raise RowError(f"Unknown Polaris {kind} code {code!r}.")
        if not cents_text.isdigit():
            raise RowError(f"{kind.title()} amount for {code!r} is not integer cents.")
        amounts[codes[code]] = int(cents_text) // 100
    return amounts


def parse_policy_row(fields: list[str]) -> dict[str, object]:
    if len(fields) != 9:
        raise RowError(f"Expected 9 fields, found {len(fields)}.")
    _, policy_number, name, address, effective, expiry, status_code, cov_raw, ded_raw = fields
    if not policy_number.startswith("JVM-"):
        raise RowError(f"Policy number {policy_number!r} is outside the JVM block.")
    if status_code not in STATUS_CODES:
        raise RowError(f"Unknown Polaris status code {status_code!r}.")
    coverage = {"schema_version": 2}
    coverage.update(_parse_amount_pairs(cov_raw, COVERAGE_CODES, "coverage"))
    coverage.update(_parse_amount_pairs(ded_raw, DEDUCTIBLE_CODES, "deductible"))
    return {
        "policy_number": policy_number,
        "holder_name": parse_polaris_name(name),
        "property_address": _normalize_address(address),
        "effective_date": parse_polaris_date(effective),
        "expiry_date": parse_polaris_date(expiry),
        "status": STATUS_CODES[status_code],
        "coverage_json": json.dumps(coverage, sort_keys=True),
    }


def _parse_header(line: str) -> tuple[int, str, int]:
    parts = line.rstrip("\n").split("|")
    if len(parts) != 5 or parts[0] != "H" or parts[1] != "POLEXTR":
        raise RowError("Header is not an H|POLEXTR record.")
    if not parts[2].isdigit() or not parts[4].isdigit():
        raise RowError("Header sequence or row count is not numeric.")
    generated = datetime.strptime(parts[3], "%Y%m%dT%H%M%SZ")
    return int(parts[2]), generated.strftime("%Y-%m-%dT%H:%M:%SZ"), int(parts[4])


def _reject_file(connection, *, result: ImportResult, reason: str, applied_at: str) -> ImportResult:
    result.status = "rejected"
    result.reason = reason
    connection.execute(
        """
        INSERT INTO mirror_import_rejects(sequence, line_number, raw_line, reason, created_at)
        VALUES (?, 0, ?, ?, ?)
        """,
        (result.sequence, result.extract_file, reason, applied_at),
    )
    return result


def import_extract(database_path: Path, extract_path: Path) -> ImportResult:
    """Apply one Polaris extract under the inherited sequence and trailer rules."""
    from app.services.common import utc_now

    raw_bytes = extract_path.read_bytes()
    extract_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    lines = raw_bytes.decode("utf-8").splitlines()
    result = ImportResult(extract_file=extract_path.name, sequence=0, status="rejected")
    applied_at = utc_now()

    with transaction(database_path) as connection:
        if not lines:
            return _reject_file(
                connection, result=result, reason="Extract file is empty.", applied_at=applied_at
            )
        try:
            sequence, generated_at, declared_rows = _parse_header(lines[0])
        except (RowError, ValueError) as exc:
            return _reject_file(
                connection, result=result, reason=f"Bad header: {exc}", applied_at=applied_at
            )
        result.sequence = sequence

        last_row = connection.execute(
            "SELECT sequence, extract_sha256 FROM mirror_extracts ORDER BY sequence DESC LIMIT 1"
        ).fetchone()
        last_sequence = last_row["sequence"] if last_row else 0
        if sequence <= last_sequence:
            recorded = connection.execute(
                "SELECT extract_sha256 FROM mirror_extracts WHERE sequence = ?", (sequence,)
            ).fetchone()
            if recorded and recorded["extract_sha256"] == extract_sha256:
                result.status = "idempotent"
                result.reason = f"Sequence {sequence} already applied with identical content."
                return result
            return _reject_file(
                connection,
                result=result,
                reason=(
                    f"Stale extract: sequence {sequence} is not after "
                    f"last applied sequence {last_sequence}."
                ),
                applied_at=applied_at,
            )
        if sequence != last_sequence + 1:
            return _reject_file(
                connection,
                result=result,
                reason=(
                    f"Sequence gap: extract {sequence} cannot follow {last_sequence}; "
                    "request the missing nightly files from Polaris operations."
                ),
                applied_at=applied_at,
            )

        body = lines[1:]
        if not body or not body[-1].startswith("T|"):
            return _reject_file(
                connection, result=result, reason="Missing T| trailer.", applied_at=applied_at
            )
        trailer = body[-1].split("|")
        policy_lines = body[:-1]
        if len(trailer) != 2 or not trailer[1].isdigit() or int(trailer[1]) != len(policy_lines):
            return _reject_file(
                connection,
                result=result,
                reason=(
                    f"Trailer count {trailer[1] if len(trailer) > 1 else '?'} does not match "
                    f"{len(policy_lines)} shipped rows; transfer may be truncated."
                ),
                applied_at=applied_at,
            )
        if declared_rows != len(policy_lines):
            return _reject_file(
                connection,
                result=result,
                reason=f"Header row count {declared_rows} does not match shipped rows.",
                applied_at=applied_at,
            )

        result.row_count = len(policy_lines)
        for line_number, line in enumerate(policy_lines, start=2):
            fields = line.split("|")
            try:
                if fields[0] != "P":
                    raise RowError(f"Record type {fields[0]!r} is not P.")
                parsed = parse_policy_row(fields)
            except RowError as exc:
                result.rejects.append((line_number, line, str(exc)))
                connection.execute(
                    """
                    INSERT INTO mirror_import_rejects(
                        sequence, line_number, raw_line, reason, created_at
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (sequence, line_number, line, str(exc), applied_at),
                )
                continue
            connection.execute(
                """
                INSERT INTO policies(
                    policy_number, holder_name, property_address, effective_date,
                    expiry_date, status, coverage_json, mirror_updated_at
                ) VALUES (:policy_number, :holder_name, :property_address, :effective_date,
                          :expiry_date, :status, :coverage_json, :mirror_updated_at)
                ON CONFLICT(policy_number) DO UPDATE SET
                    holder_name = excluded.holder_name,
                    property_address = excluded.property_address,
                    effective_date = excluded.effective_date,
                    expiry_date = excluded.expiry_date,
                    status = excluded.status,
                    coverage_json = excluded.coverage_json,
                    mirror_updated_at = excluded.mirror_updated_at
                """,
                {**parsed, "mirror_updated_at": generated_at},
            )
            result.applied_count += 1

        connection.execute(
            """
            INSERT INTO mirror_extracts(
                sequence, extract_file, extract_sha256, generated_at, applied_at,
                row_count, applied_count, rejected_count
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                sequence,
                extract_path.name,
                extract_sha256,
                generated_at,
                applied_at,
                result.row_count,
                result.applied_count,
                len(result.rejects),
            ),
        )
        result.status = "applied"
        result.reason = f"Applied {result.applied_count} of {result.row_count} rows."
    return result
