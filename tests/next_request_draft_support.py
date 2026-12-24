"""Helpers for the draft-run tests (NR-08): lines switched on in the test only, a scripted
model behind the real gateway and parser, temporary databases and no network."""

from __future__ import annotations

import copy
import json
import sqlite3
import threading
from contextlib import closing
from dataclasses import replace
from types import SimpleNamespace

from botocore.exceptions import ClientError

from app.db import connect, transaction
from app.modernization import next_request_draft as draft
from app.modernization import next_request_rules as rules
from app.modernization import next_request_store as store
from tests.next_request_access_support import FIRST_ADJUSTER
from tests.next_request_fakes import SETTINGS, answer, reply, scripted_gateway, text_block

DRIVER_CLAIM = "JVM-CL-260015"  # one driver statement waits for verification
EMPTY_CLAIM = "JVM-CL-260016"  # no evidence
WORST_CASE = 408  # micro-USD at the test prices, see tests/test_next_request_store.py
LINE_IDS = ("A", "B1", "B2")
ANSWERS = {"A": answer("A", "A1", ()), "B1": answer("B1"), "B2": answer("B2")}
VALID = reply(text_block(ANSWERS["B1"]))
CLAIM_REF = "claim-0123456789abcdef"
REASSIGN = "UPDATE claims SET assigned_actor_id = 'maya.chen'"
ROLE_CHANGE = "UPDATE actors SET role = 'service_rep' WHERE id = 'eli.brooks'"


def settings_for(path):
    return replace(SETTINGS, database_path=path, session_secret="test-only-secret")  # noqa: S106


def switch_on(monkeypatch, *line_ids) -> None:
    monkeypatch.setattr(rules, "APPROVED_LINES", frozenset(line_ids or LINE_IDS))


def provider_error(code: str = "", status: int = 400) -> ClientError:
    return ClientError(
        {
            "Error": {"Code": code, "Message": f"synthetic {DRIVER_CLAIM}"},
            "ResponseMetadata": {"HTTPStatusCode": status},
        },
        "Converse",
    )


THROTTLED = provider_error("ThrottlingException")


def fresh(script) -> list:
    """The script with a new, equal error for each planned one.

    An error keeps the frames of the call it was raised in, and so the prompt. One that is
    raised again and again, or lives as long as the module, would keep all of them.
    """
    return [copy.copy(item) if isinstance(item, Exception) else item for item in script]


def begin(path, claim_number=DRIVER_CLAIM, line_id="B1", actor_id=FIRST_ADJUSTER):
    """Start a run without a cooldown, which has its own tests."""
    settings = settings_for(path)
    return draft.begin_run(settings, actor_id, claim_number, line_id, cooldown_seconds=0)


def complete(path, run, *script, hooks=()):
    """Finish a started run against a script. ``hooks`` run during the model calls, in order."""
    gateway, client = scripted_gateway(*fresh(script))
    actions = list(hooks)

    def call(request):
        result = gateway.complete(request)
        if actions and (action := actions.pop(0)):
            action()
        return result

    # Everything but the call itself is the real gateway's.
    model = SimpleNamespace(complete=call, prepare=gateway.prepare)
    code = draft.prepare_draft(path, run, model, claim_ref=CLAIM_REF)
    return code, client


def execute(path, sql, *values) -> None:
    with transaction(path) as connection:
        connection.execute(sql, values)


def rows(path, sql, *values) -> list[dict]:
    with closing(connect(path)) as connection:
        return [dict(row) for row in connection.execute(sql, values)]


def runs(path) -> list[dict]:
    return rows(path, "SELECT * FROM next_request_runs ORDER BY id")


def attempts(path) -> list[dict]:
    return json.loads(runs(path)[-1]["attempts_json"])


def ledger(path) -> list[tuple[int, int]]:
    found = rows(path, "SELECT * FROM next_request_cost_ledger")
    return [(row["charged_microusd"], row["attempts"]) for row in found]


def audits(path, action="") -> list[dict]:
    found = rows(path, "SELECT * FROM audit_log WHERE action LIKE 'next_request.%' ORDER BY id")
    found = [row | {"details": json.loads(row["details_json"])} for row in found]
    return [row for row in found if action in ("", row["action"].removeprefix("next_request."))]


def everything(path) -> dict[str, list[dict]]:
    names = rows(path, "SELECT name FROM sqlite_master WHERE type = 'table'")
    return {row["name"]: rows(path, f"SELECT * FROM {row['name']}") for row in names}  # noqa: S608


def business_tables(path) -> dict[str, list[dict]]:
    """Every table except the assistant's two, the audit log and SQLite's own counters."""
    own = {"next_request_runs", "next_request_cost_ledger", "audit_log", "sqlite_sequence"}
    return {name: found for name, found in everything(path).items() if name not in own}


def fail_audit(path, condition: str) -> None:
    """Make the matching audit inserts fail inside the database."""
    execute(
        path,
        f"CREATE TRIGGER stop BEFORE INSERT ON audit_log WHEN {condition} "
        "BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END",
    )


def suppress(path, event: str, name="silent") -> None:
    """Make SQLite ignore the matching writes without any error, e.g. "INSERT ON audit_log"."""
    execute(path, f"CREATE TRIGGER {name} BEFORE {event} BEGIN SELECT RAISE(IGNORE); END")


def repair(path) -> None:
    """Remove every injected fault."""
    for row in rows(path, "SELECT name FROM sqlite_master WHERE type = 'trigger'"):
        execute(path, f"DROP TRIGGER {row['name']}")


def locked_out(path) -> bool:
    """True when another connection cannot write at this moment."""
    with closing(sqlite3.connect(path, timeout=0)) as other:
        try:
            other.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError:
            return True
        other.rollback()
        return False


def assert_no_draft(path, code, *, calls=None, client=None) -> dict:
    """The newest run ended without a draft and with this code; returns its stored row."""
    run = runs(path)[-1]
    assert (run["status"], run["failure_code"]) == ("NO_DRAFT", code)
    assert run["note_text"] is run["phrase_ids_json"] is None
    finished = [
        row["details"]
        for row in audits(path, "run_finished")
        if row["details"]["run_id"] == run["run_id"]
    ]
    assert [(row["outcome"], row["failure_code"]) for row in finished] == [("NO_DRAFT", code)]
    if client is not None:
        assert len(client.calls) == calls
    return run


class Reader:
    """Another connection that holds the database: by default with an open read, which keeps
    SQLite from committing."""

    def __init__(self, path, seconds: float, *, begin="BEGIN") -> None:
        self.connection = connect(path)
        self.begin = begin
        self.used = False
        self.timer = threading.Timer(seconds, self.release)

    def hold(self) -> None:
        self.used = True
        self.connection.execute(self.begin)
        self.connection.execute("SELECT COUNT(*) FROM claims").fetchone()
        self.timer.start()

    def release(self) -> None:
        self.connection.rollback()

    def close(self) -> None:
        """Release now, if it is still held."""
        if self.used:
            self.timer.cancel()
            self.timer.join()
            self.release()
        self.connection.close()


class Clock:
    """Replaces the clock of the draft module and the store, and records the waits."""

    def __init__(self, monkeypatch) -> None:
        self.now = 1000.0
        self.waits = []
        fake = SimpleNamespace(monotonic=lambda: self.now, sleep=self.wait)
        monkeypatch.setattr(draft, "time", fake)
        monkeypatch.setattr(store, "time", fake)

    def wait(self, seconds) -> None:
        self.waits.append(seconds)
        self.now += seconds

    def set_left(self, run, seconds) -> None:
        self.now = run.deadline - seconds


def after(monkeypatch, name, action, *, call=1) -> None:
    """Run ``action`` right after the given call of a function the draft module uses."""
    real = getattr(draft, name)
    count = 0

    def wrapped(*args, **kwargs):
        nonlocal count
        result = real(*args, **kwargs)
        count += 1
        if count == call:
            action()
        return result

    monkeypatch.setattr(draft, name, wrapped)


def set_partner(path, count) -> None:
    partner = "UPDATE claims SET created_by = 'fnol.bridge' WHERE claim_number = ?"
    execute(path, partner, DRIVER_CLAIM)
    execute(
        path,
        "INSERT INTO fnol_submissions(submission_id, payload_sha256, claim_id, conflict_count, "
        "first_received_at, last_received_at) SELECT 'RB-7700', 'synthetic', id, ?, "
        "'2026-12-01', '2026-12-01' FROM claims WHERE claim_number = ?",
        count,
        DRIVER_CLAIM,
    )
