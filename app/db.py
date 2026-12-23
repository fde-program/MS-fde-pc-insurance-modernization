from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS app_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS actors (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    role TEXT NOT NULL,
    title TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'person'
);

CREATE TABLE IF NOT EXISTS policies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    policy_number TEXT NOT NULL UNIQUE,
    holder_name TEXT NOT NULL,
    property_address TEXT NOT NULL,
    effective_date TEXT NOT NULL,
    expiry_date TEXT NOT NULL,
    status TEXT NOT NULL,
    coverage_json TEXT NOT NULL,
    mirror_updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS claims (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    claim_number TEXT NOT NULL UNIQUE,
    policy_id INTEGER NOT NULL REFERENCES policies(id),
    incident_date TEXT NOT NULL,
    loss_type TEXT NOT NULL,
    summary TEXT NOT NULL,
    location TEXT NOT NULL,
    coverage_snapshot_json TEXT NOT NULL,
    status TEXT NOT NULL,
    assigned_actor_id TEXT REFERENCES actors(id),
    created_by TEXT NOT NULL REFERENCES actors(id),
    created_at TEXT NOT NULL,
    decision TEXT,
    decision_reason TEXT,
    decided_at TEXT,
    legacy_case_ref TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS evidence (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    claim_id INTEGER NOT NULL REFERENCES claims(id),
    evidence_number TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    category TEXT NOT NULL,
    body TEXT NOT NULL,
    source TEXT NOT NULL,
    status TEXT NOT NULL,
    added_by TEXT NOT NULL REFERENCES actors(id),
    created_at TEXT NOT NULL,
    verified_by TEXT REFERENCES actors(id),
    verified_at TEXT,
    sha256 TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS claim_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    claim_id INTEGER NOT NULL REFERENCES claims(id),
    event_type TEXT NOT NULL,
    from_status TEXT,
    to_status TEXT,
    note TEXT NOT NULL,
    actor_id TEXT NOT NULL REFERENCES actors(id),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    actor_id TEXT NOT NULL REFERENCES actors(id),
    action TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    details_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS fnol_submissions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    submission_id TEXT NOT NULL UNIQUE,
    payload_sha256 TEXT NOT NULL,
    claim_id INTEGER NOT NULL REFERENCES claims(id),
    received_count INTEGER NOT NULL DEFAULT 1,
    conflict_count INTEGER NOT NULL DEFAULT 0,
    first_received_at TEXT NOT NULL,
    last_received_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS mirror_extracts (
    sequence INTEGER PRIMARY KEY,
    extract_file TEXT NOT NULL,
    extract_sha256 TEXT NOT NULL,
    generated_at TEXT NOT NULL,
    applied_at TEXT NOT NULL,
    row_count INTEGER NOT NULL,
    applied_count INTEGER NOT NULL,
    rejected_count INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS mirror_import_rejects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sequence INTEGER NOT NULL,
    line_number INTEGER NOT NULL,
    raw_line TEXT NOT NULL,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS payment_instructions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    instruction_id TEXT NOT NULL UNIQUE,
    message_version TEXT NOT NULL,
    claim_id INTEGER NOT NULL REFERENCES claims(id),
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    dispatch_attempts INTEGER NOT NULL DEFAULT 0,
    dispatched_at TEXT
);

CREATE TABLE IF NOT EXISTS backfill_jobs (
    job_name TEXT PRIMARY KEY,
    description TEXT NOT NULL,
    started_at TEXT NOT NULL,
    completed_at TEXT,
    processed_count INTEGER NOT NULL,
    remaining_count INTEGER NOT NULL,
    notes TEXT NOT NULL
);

-- Next-request assistant (Week 3, app/modernization/next_request_store.py).
-- The text and review columns are filled by NR-08 and NR-09.
CREATE TABLE IF NOT EXISTS next_request_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL UNIQUE,
    claim_id INTEGER NOT NULL REFERENCES claims(id),
    actor_id TEXT NOT NULL REFERENCES actors(id),
    status TEXT NOT NULL CHECK (
        status IN ('RUNNING', 'NO_DRAFT', 'DRAFT', 'APPROVED', 'REJECTED', 'SUPERSEDED')
    ),
    failure_code TEXT,
    explanation_json TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    attempts_json TEXT NOT NULL DEFAULT '[]',
    tool_executions INTEGER NOT NULL DEFAULT 0,
    latency_ms INTEGER,
    phrase_ids_json TEXT,
    note_text TEXT,
    rejection_reason TEXT,
    reviewed_by TEXT REFERENCES actors(id),
    reviewed_at TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT
);

-- Worst-case charges in millionths of a US dollar. Never reduced and never purged.
CREATE TABLE IF NOT EXISTS next_request_cost_ledger (
    claim_id INTEGER PRIMARY KEY REFERENCES claims(id),
    charged_microusd INTEGER NOT NULL DEFAULT 0 CHECK (charged_microusd >= 0),
    attempts INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_next_request_runs_claim ON next_request_runs(claim_id);
CREATE INDEX IF NOT EXISTS idx_claims_policy ON claims(policy_id);
CREATE INDEX IF NOT EXISTS idx_claims_status ON claims(status);
CREATE INDEX IF NOT EXISTS idx_evidence_claim ON evidence(claim_id);
CREATE INDEX IF NOT EXISTS idx_events_claim ON claim_events(claim_id);
"""


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=10, check_same_thread=False)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    # On every connection, not only the cleanup's: an ordinary update moves a row and would
    # otherwise leave its old text readable in the file after the row itself is purged.
    connection.execute("PRAGMA secure_delete = ON")
    return connection


def initialize(path: Path) -> None:
    with connect(path) as connection:
        connection.executescript(SCHEMA)


@contextmanager
def transaction(path: Path) -> Iterator[sqlite3.Connection]:
    connection = connect(path)
    try:
        connection.execute("BEGIN IMMEDIATE")
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()
