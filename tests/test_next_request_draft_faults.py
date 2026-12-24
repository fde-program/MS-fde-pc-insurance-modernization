"""NR-08 review F1, F2 and F7: writes that fail, with and without an error from SQLite.

Synthetic triggers break single writes. A draft must never exist without its complete audit
trail, and a run whose records could not be written gets them later, without a second run.
"""

from __future__ import annotations

import json
import shutil
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.db import connect
from app.main import create_app
from app.modernization import next_request_draft as draft
from app.modernization import next_request_store as store
from app.modernization.next_request_store import RunRefused
from app.seed import seed_database
from app.services.common import AuditNotStored, record_verified_audit
from scripts import purge_next_requests
from tests.next_request_draft_support import (
    ANSWERS,
    DRIVER_CLAIM,
    EMPTY_CLAIM,
    THROTTLED,
    VALID,
    WORST_CASE,
    attempts,
    audits,
    begin,
    complete,
    everything,
    execute,
    fail_audit,
    ledger,
    repair,
    runs,
    settings_for,
    suppress,
    switch_on,
)
from tests.next_request_fakes import isolate_network, reply, text_block, tool_block
from tests.next_request_scenarios import TEXTS

TOOL_REQUEST = reply(text_block(ANSWERS["B1"]), tool_block())
LATER = timedelta(seconds=91)


@pytest.fixture(scope="module")
def seeded(tmp_path_factory):
    path = tmp_path_factory.mktemp("seed") / "seeded.db"
    seed_database(path)
    return path


@pytest.fixture
def path(seeded, tmp_path, monkeypatch):
    isolate_network(monkeypatch, tmp_path)
    switch_on(monkeypatch)
    monkeypatch.setattr(draft.time, "sleep", lambda seconds: None)
    copy = tmp_path / "faults.db"
    shutil.copyfile(seeded, copy)
    return copy


def recover(path, **options):
    from app.modernization.next_request_audit import recover_audit

    return recover_audit(path, **options)


def trail(path) -> list[tuple]:
    """Every record of the newest run after its start: event and what it is about."""
    run_id = runs(path)[-1]["run_id"]
    found = []
    for row in audits(path):
        details = row["details"]
        event = row["action"].removeprefix("next_request.")
        if details.get("run_id") == run_id and event != "run_started":
            about = {
                "tool_call": "step", "model_call": "status", "run_finished": "failure_code",
                "security_stop": "reason",
            }[event]  # fmt: skip
            found.append((event, details[about]))
    return found


TOOLS = [("tool_call", 1), ("tool_call", 2)]


def assert_no_draft_exists(path) -> None:
    for run in runs(path):
        assert run["status"] != "DRAFT"
        assert run["note_text"] is run["phrase_ids_json"] is None


# F1: a write that SQLite drops without an error ---------------------------------------------


@pytest.mark.parametrize(
    ("condition", "calls"),
    [
        ("NEW.action = 'next_request.tool_call'", 0),
        ("NEW.details_json LIKE '%list_claim_evidence%'", 0),
        ("NEW.action = 'next_request.model_call'", 1),
        ("NEW.action = 'next_request.run_finished'", 1),
        ("1", 0),
    ],
    ids=["both tools", "second tool", "model call", "run finished", "everything"],
)
def test_a_silently_missing_record_never_gives_a_draft(path, condition, calls):
    run = begin(path)
    suppress(path, f"INSERT ON audit_log WHEN {condition}")
    code, client = complete(path, run, VALID)
    assert code == "audit_failed" and len(client.calls) == calls
    assert ledger(path) == ([(WORST_CASE, 1)] if calls else [])
    assert_no_draft_exists(path)
    [stored] = runs(path)
    assert (stored["status"], stored["failure_code"]) == ("NO_DRAFT", "audit_failed")


def test_a_silently_missing_security_record_is_never_called_recorded(path):
    run = begin(path)
    suppress(path, "INSERT ON audit_log WHEN NEW.action = 'next_request.security_stop'")
    code, client = complete(path, run, TOOL_REQUEST, VALID)
    assert code == "audit_failed" and len(client.calls) == 1
    assert "was recorded" not in draft.message_for(code)
    assert audits(path, "security_stop") == []
    assert_no_draft_exists(path)


def test_a_run_whose_start_record_is_dropped_does_not_start(path):
    suppress(path, "INSERT ON audit_log WHEN NEW.action = 'next_request.run_started'")
    before = everything(path)
    with pytest.raises(Exception, match="audit record"):
        begin(path)
    assert everything(path) == before


@pytest.mark.parametrize(
    "tamper",
    [
        "DELETE FROM audit_log WHERE action = 'next_request.tool_call'",
        "DELETE FROM audit_log WHERE details_json LIKE '%list_claim_evidence%'",
        "UPDATE audit_log SET details_json = replace(details_json, '\"ok\"', '\"error\"') "
        "WHERE details_json LIKE '%get_claim_snapshot%'",
        "UPDATE audit_log SET details_json = replace(details_json, "
        "'list_claim_evidence', 'get_claim_snapshot')",
        "INSERT INTO audit_log(actor_id, action, entity_type, entity_id, details_json, created_at)"
        " SELECT actor_id, action, entity_type, entity_id, details_json, created_at"
        " FROM audit_log WHERE details_json LIKE '%list_claim_evidence%'",
        "DELETE FROM audit_log WHERE action = 'next_request.run_started'",
    ],
    ids=["no tools", "one tool", "failed tool", "same tool twice", "three records", "no start"],
)
def test_the_save_checks_the_two_tool_records_itself(path, tamper):
    code, _ = complete(path, begin(path), VALID, hooks=[lambda: execute(path, tamper)])
    assert code == "audit_failed"
    assert_no_draft_exists(path)


RECORD = {
    "actor_id": "eli.brooks", "action": "next_request.synthetic", "entity_type": "claim",
    "entity_id": DRIVER_CLAIM, "details": {"step": 1}, "created_at": "2026-12-23T10:00:00Z",
}  # fmt: skip


def test_an_equal_older_record_does_not_hide_a_dropped_one(path):
    with closing(connect(path)) as connection:
        record_verified_audit(connection, **RECORD)
        connection.execute(
            "CREATE TEMP TRIGGER t BEFORE INSERT ON audit_log BEGIN SELECT RAISE(IGNORE); END"
        )
        with pytest.raises(AuditNotStored):
            record_verified_audit(connection, **RECORD)


@pytest.mark.parametrize("change", ["DELETE FROM audit_log", "UPDATE audit_log SET actor_id='x'"])
def test_a_record_that_is_changed_while_it_is_written_is_not_accepted(path, change):
    with closing(connect(path)) as connection:
        connection.execute("PRAGMA foreign_keys = OFF")
        connection.execute(
            f"CREATE TEMP TRIGGER t AFTER INSERT ON audit_log BEGIN {change} WHERE id = NEW.id; END"
        )
        with pytest.raises(AuditNotStored):
            record_verified_audit(connection, **RECORD)


# F2: records that could not be written ------------------------------------------------------

ALL = "1"
FAULTS = {
    # fault: (condition, model replies, code, records without the fault repaired)
    "security stop": (
        "NEW.action = 'next_request.security_stop'", (TOOL_REQUEST,), "audit_failed",
        [*TOOLS, ("model_call", "unexpected_tool_request"), ("run_finished", "audit_failed")],
    ),
    "model call": (
        "NEW.action = 'next_request.model_call'", (VALID,), "audit_failed",
        [*TOOLS, ("run_finished", "audit_failed")],
    ),
    "end of a security stop": (
        "NEW.action = 'next_request.run_finished'", (TOOL_REQUEST,), "security_stop",
        [*TOOLS, ("model_call", "unexpected_tool_request"),
         ("security_stop", "unexpected_tool_request")],
    ),
    "end of a good run": (
        "NEW.action = 'next_request.run_finished'", (VALID,), "audit_failed",
        [*TOOLS, ("model_call", "ok")],
    ),
    "end of a failed run": (
        "NEW.action = 'next_request.run_finished'", (THROTTLED, reply()), "malformed_response",
        [*TOOLS, ("model_call", "throttled"), ("model_call", "malformed_response")],
    ),
}  # fmt: skip


@pytest.mark.parametrize("silent", [False, True], ids=["error", "silent"])
@pytest.mark.parametrize("fault", FAULTS)
def test_missing_records_are_kept_apart_and_written_later(path, fault, silent):
    condition, script, code, written = FAULTS[fault]
    run = begin(path)
    if silent:
        suppress(path, f"INSERT ON audit_log WHEN {condition}")
    else:
        fail_audit(path, condition)
    found, client = complete(path, run, *script)
    assert found == code
    # The run has ended in the run store, with what each call used, whatever the audit does.
    [stored] = runs(path)
    assert (stored["status"], stored["failure_code"]) == ("NO_DRAFT", code)
    assert [item["status"] for item in attempts(path)].count("started") == 0
    assert attempts(path)[-1]["input_tokens"] == 300
    assert trail(path) == written
    assert_no_draft_exists(path)

    repair(path)
    before = everything(path)
    result = recover(path)
    assert result.written == 1 and result.pending == 0
    after = everything(path)
    statuses = [item["status"] for item in attempts(path)]
    expected = [*TOOLS, *[("model_call", status) for status in statuses]]
    expected += [("run_finished", code)]
    if "unexpected_tool_request" in statuses:
        expected.append(("security_stop", "unexpected_tool_request"))
    assert sorted(trail(path), key=str) == sorted(expected, key=str)
    [late] = after["audit_log"][len(before["audit_log"]) :]
    assert json.loads(late["details_json"])["recovered"] is True
    assert late["actor_id"] == run.actor_id and late["entity_id"] == DRIVER_CLAIM
    # Nothing ran again: no tool, no model call, no charge, no other change.
    assert len(client.calls) == len(script)
    for table in set(after) - {"audit_log", "sqlite_sequence"}:
        assert after[table] == before[table]
    again = recover(path)
    assert (again.closed, again.written) == (0, 0) and everything(path) == after


@pytest.mark.parametrize("silent", [False, True], ids=["error", "silent"])
def test_an_audit_outage_after_the_answer_loses_nothing(path, silent):
    """Every audit write fails while the model answers with a tool request."""
    run = begin(path)

    def outage():
        if silent:
            suppress(path, "INSERT ON audit_log")
        else:
            fail_audit(path, ALL)

    code, client = complete(path, run, TOOL_REQUEST, VALID, hooks=[outage])
    assert code == "audit_failed" and len(client.calls) == 1
    [stored] = runs(path)
    assert (stored["status"], stored["failure_code"]) == ("NO_DRAFT", "audit_failed")
    assert trail(path) == TOOLS
    assert recover(path).pending == 3  # still down: nothing is claimed
    repair(path)
    assert recover(path).written == 3
    assert trail(path)[2:] == [
        ("model_call", "unexpected_tool_request"),
        ("security_stop", "unexpected_tool_request"),
        ("run_finished", "audit_failed"),
    ]
    [call] = audits(path, "model_call")
    assert (call["details"]["input_tokens"], call["details"]["attempt"]) == (300, 1)
    [stop] = audits(path, "security_stop")
    assert (stop["details"]["tool"], stop["details"]["execution_status"]) == (
        "unregistered", "blocked",
    )  # fmt: skip


def test_a_tool_that_ran_without_a_record_gets_one_later(path):
    run = begin(path)
    fail_audit(path, "NEW.details_json LIKE '%list_claim_evidence%'")
    code, client = complete(path, run, VALID)
    assert code == "audit_failed" and client.calls == []
    repair(path)
    recover(path)
    last = audits(path)[-1]["details"]
    assert (last["tool"], last["step"], last["recovered"]) == ("list_claim_evidence", 2, True)
    assert last["execution_status"] == "ok" and last["latency_ms"] >= 0


def test_a_stopped_run_can_never_be_continued(path):
    """The review's replay: the stop was recorded, the end was not, and the audit came back."""
    run = begin(path)
    fail_audit(path, "NEW.action = 'next_request.run_finished'")
    assert complete(path, run, TOOL_REQUEST)[0] == "security_stop"
    repair(path)
    code, client = complete(path, run, VALID)
    assert code == store.RUN_NOT_ACTIVE and client.calls == []
    assert_no_draft_exists(path)
    assert len(audits(path, "tool_call")) == 2 and ledger(path) == [(WORST_CASE, 1)]


def test_a_stopped_run_that_could_not_even_be_closed_is_never_continued(path):
    run = begin(path)
    fail_run_end = "UPDATE OF status ON next_request_runs"
    suppress(path, fail_run_end)
    assert complete(path, run, TOOL_REQUEST)[0] == "security_stop"
    assert runs(path)[0]["status"] == "RUNNING"
    repair(path)
    code, client = complete(path, run, VALID)
    assert code == store.RUN_NOT_ACTIVE and client.calls == []
    assert len(audits(path, "tool_call")) == 2 and ledger(path) == [(WORST_CASE, 1)]
    assert recover(path).closed == 0  # it could still be working
    assert recover(path, now=datetime.now(UTC) + LATER).closed == 1
    [stored] = runs(path)
    assert (stored["status"], stored["failure_code"]) == ("NO_DRAFT", "security_stop")
    assert trail(path)[-1] == ("run_finished", "security_stop")


def test_a_started_run_is_worked_on_once(path):
    """Two callers with the same run: one works, the other changes nothing."""
    run = begin(path)
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: complete(path, run, VALID), range(2)))
    assert sorted(code for code, _ in results) == ["", store.RUN_NOT_ACTIVE]
    assert sum(len(client.calls) for _, client in results) == 1
    assert len(audits(path, "tool_call")) == 2 and ledger(path) == [(WORST_CASE, 1)]
    assert runs(path)[0]["status"] == "DRAFT"


def crash(path, run) -> None:
    """The process dies while the model answers."""

    def die(request):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        draft.prepare_draft(path, run, SimpleNamespace(complete=die, prepare=lambda: ""))


def test_a_run_whose_process_died_is_closed_and_recorded(path):
    run = begin(path)
    crash(path, run)
    assert (runs(path)[0]["status"], attempts(path)[0]["status"]) == ("RUNNING", "started")
    before = everything(path)
    recover(path)
    assert everything(path) == before  # younger than 90 s: it may still be working
    result = recover(path, now=datetime.now(UTC) + LATER)
    assert (result.closed, result.written, result.pending) == (1, 2, 0)
    [stored] = runs(path)
    assert (stored["status"], stored["failure_code"]) == ("NO_DRAFT", "did_not_finish")
    assert trail(path) == [
        *TOOLS, ("model_call", "outcome_unknown"), ("run_finished", "did_not_finish"),
    ]  # fmt: skip
    [call] = audits(path, "model_call")
    assert call["details"]["input_tokens"] is call["details"]["estimated_cost_usd"] is None
    assert ledger(path) == [(WORST_CASE, 1)]


def age(path) -> None:
    execute(path, "UPDATE next_request_runs SET started_at = '2026-11-01T00:00:00.000Z'")


def test_the_next_start_of_the_application_completes_the_trail(path, monkeypatch):
    crash(path, begin(path))
    age(path)
    run = begin(path, EMPTY_CLAIM)  # another claim, still working
    monkeypatch.undo()  # the test client's event loop needs a local socket
    with TestClient(create_app(replace(settings_for(path), seed_on_start=False))):
        pass
    first, second = runs(path)
    assert (first["status"], second["status"]) == ("NO_DRAFT", "RUNNING")
    ended = [row["details"]["run_id"] for row in audits(path, "run_finished")]
    assert ended == [first["run_id"]] and second["run_id"] == run.run_id


def test_a_start_with_the_audit_still_down_keeps_the_rows(path, monkeypatch, caplog):
    """The row is a year old, but its missing record can only be written from it."""
    run = begin(path)
    fail_audit(path, "NEW.action = 'next_request.run_finished'")
    complete(path, run, reply())
    execute(path, "UPDATE next_request_runs SET started_at = '2025-01-01T00:00:00.000Z'")
    monkeypatch.undo()  # the test client's event loop needs a local socket
    app = create_app(replace(settings_for(path), seed_on_start=False))
    with TestClient(app):
        assert len(runs(path)) == 1
    assert "event=audit_recovery closed=0 written=0 pending=1" in caplog.text
    repair(path)
    with TestClient(app):
        assert runs(path) == [] and len(audits(path, "run_finished")) == 1


def test_the_next_run_on_the_claim_completes_the_trail(path):
    run = begin(path)
    fail_audit(path, "NEW.action = 'next_request.run_finished'")
    complete(path, run, reply())
    repair(path)
    execute(path, "UPDATE next_request_runs SET started_at = '2026-12-01T00:00:00.000Z'")
    complete(path, begin(path), VALID)
    outcomes = [row["details"]["outcome"] for row in audits(path, "run_finished")]
    assert outcomes == ["NO_DRAFT", "DRAFT"]


def test_the_daily_cleanup_completes_the_trail_before_it_deletes(path, monkeypatch, capsys):
    run = begin(path)
    fail_audit(path, "NEW.action = 'next_request.run_finished'")
    complete(path, run, reply())
    execute(path, "UPDATE next_request_runs SET started_at = '2025-01-01T00:00:00.000Z'")
    monkeypatch.setenv("LOSS_DESK_DB", str(path))
    assert purge_next_requests.main(["--dry-run"]) == 0
    assert audits(path, "run_finished") == []
    assert purge_next_requests.main([]) == 1  # the audit is still down: nothing is deleted
    assert (
        len(runs(path)) == 1
        and "Kept until their audit records are written: 1" in capsys.readouterr().out
    )
    repair(path)
    assert purge_next_requests.main([]) == 0
    assert runs(path) == [] and len(audits(path, "run_finished")) == 1


def test_two_recoveries_at_once_write_each_record_once(path):
    run = begin(path)
    complete(path, run, TOOL_REQUEST, hooks=[lambda: fail_audit(path, ALL)])
    repair(path)
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda _: recover(path), range(4)))
    assert sum(result.written for result in results) == 3
    assert len(trail(path)) == 5


@pytest.mark.parametrize(
    ("fault", "event", "outcome"),
    [
        (None, "run_ended", "audit=complete"),
        ("INSERT ON audit_log WHEN NEW.action = 'next_request.run_finished'", "run_ended",
         "audit=pending"),
        ("UPDATE OF status ON next_request_runs", "run_end_not_stored", "reason="),
    ],
)  # fmt: skip
def test_the_technical_log_tells_the_three_endings_apart(path, caplog, fault, event, outcome):
    run = begin(path)
    if fault:
        suppress(path, fault)
    complete(path, run, reply())
    lines = [item.getMessage() for item in caplog.records if run.run_id in item.getMessage()]
    [line] = [line for line in lines if "event=run_end" in line]
    assert f"event={event} " in line and outcome in line
    assert runs(path)[0]["status"] == ("RUNNING" if event == "run_end_not_stored" else "NO_DRAFT")
    assert DRIVER_CLAIM not in caplog.text


# F7: updates that SQLite drops without an error ---------------------------------------------


@pytest.mark.parametrize(
    "event",
    [
        "UPDATE OF note_text ON next_request_runs",
        "UPDATE OF phrase_ids_json ON next_request_runs",
        "UPDATE OF status ON next_request_runs WHEN NEW.status = 'DRAFT'",
        "UPDATE OF status ON next_request_runs WHEN NEW.status = 'SUPERSEDED'",
    ],
)
def test_a_dropped_update_never_leaves_half_a_draft(path, event):
    complete(path, begin(path), VALID)
    older = runs(path)[0]
    execute(path, "UPDATE next_request_runs SET started_at = '2026-12-01T00:00:00.000Z'")
    run = begin(path, line_id="B2")
    suppress(path, event)
    code, _ = complete(path, run, reply(text_block(ANSWERS["B2"])))
    assert code == draft.DATABASE_ERROR
    first, second = runs(path)
    assert (first["status"], first["note_text"]) == ("DRAFT", older["note_text"])
    assert (second["status"], second["note_text"], second["phrase_ids_json"]) == (
        "NO_DRAFT", None, None,
    )  # fmt: skip
    assert [row["details"]["outcome"] for row in audits(path, "run_finished")] == [
        "DRAFT", "NO_DRAFT",
    ]  # fmt: skip


@pytest.mark.parametrize("change", ["note_text = NULL", "status = 'RUNNING'", "note_text = 'x'"])
def test_a_draft_that_is_stored_differently_is_not_kept(path, change):
    run = begin(path)
    execute(
        path,
        "CREATE TRIGGER other AFTER UPDATE OF status ON next_request_runs "  # noqa: S608
        f"WHEN NEW.status = 'DRAFT' BEGIN UPDATE next_request_runs SET {change}; END",
    )
    assert complete(path, run, VALID)[0] == draft.DATABASE_ERROR
    [stored] = runs(path)
    assert (stored["status"], stored["note_text"]) == ("NO_DRAFT", None)


def test_a_charge_whose_attempt_is_not_stored_is_taken_back(path):
    run = begin(path)
    suppress(path, "UPDATE OF attempts_json ON next_request_runs")
    code, client = complete(path, run, VALID)
    assert code == draft.DATABASE_ERROR and client.calls == []
    assert ledger(path) == [] and attempts(path) == []


def test_a_normal_save_is_complete(path):
    assert complete(path, begin(path), VALID)[0] == ""
    [stored] = runs(path)
    assert (stored["status"], stored["note_text"]) == ("DRAFT", TEXTS["B1"])
    assert json.loads(stored["phrase_ids_json"]) == ["L1", "C1"]
    with pytest.raises(RunRefused):
        store.charge_attempt(path, store.RunContext(
            run_id=stored["run_id"], claim_id=stored["claim_id"], claim_number=DRIVER_CLAIM,
            actor_id=stored["actor_id"], line_id="B1", fingerprint="", deadline=0,
            attempt_microusd=1,
        ))  # fmt: skip
