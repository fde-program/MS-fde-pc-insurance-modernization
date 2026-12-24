"""NR-08 second review F1 to F4: recovery states what happened, once, and holds up nothing else.

Synthetic data, a temporary database per test and no network, as in the other draft tests.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import threading
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app import main
from app.db import transaction
from app.modernization import next_request_audit as audit
from app.modernization import next_request_draft as draft
from app.modernization import next_request_store as store
from app.seed import seed_database
from scripts import purge_next_requests
from tests.next_request_draft_support import (
    ANSWERS,
    DRIVER_CLAIM,
    EMPTY_CLAIM,
    REASSIGN,
    ROLE_CHANGE,
    THROTTLED,
    VALID,
    WORST_CASE,
    Reader,
    after,
    attempts,
    audits,
    begin,
    complete,
    everything,
    execute,
    fail_audit,
    ledger,
    repair,
    rows,
    runs,
    settings_for,
    suppress,
    switch_on,
)
from tests.next_request_fakes import isolate_network, reply, text_block, tool_block

TOOL_REQUEST = reply(text_block(ANSWERS["B1"]), tool_block())
SNAPSHOT, EVIDENCE = "get_claim_snapshot", "list_claim_evidence"
LONG_AGO = "2026-01-01T00:00:00.000Z"
EVERY_AUDIT = "1"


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
    monkeypatch.setattr(draft, "_UNSTORED", {})
    copy = tmp_path / "recovery.db"
    shutil.copyfile(seeded, copy)
    return copy


def of_run(path, action, run) -> list[dict]:
    found = [row["details"] for row in audits(path, action)]
    return [details for details in found if details.get("run_id") == run.run_id]


def recover_until_quiet(path) -> list[tuple[int, int]]:
    """Several passes: what each wrote and left."""
    results = [audit.recover_audit(path) for _ in range(4)]
    return [(result.written, result.pending) for result in results]


def assert_row_and_trail_agree(path, run) -> None:
    """The newest record of every attempt and of the end says what the run's row says."""
    [row] = [item for item in runs(path) if item["run_id"] == run.run_id]
    stored = json.loads(row["attempts_json"])
    newest = {item["attempt"]: item for item in of_run(path, "model_call", run)}
    for item in stored:
        if item["status"] == "not_sent" and item["attempt"] not in newest:
            continue
        for name in ("status", "input_tokens", "output_tokens", "estimated_cost_usd"):
            assert newest[item["attempt"]][name] == item[name]
    assert len(newest) == sum(item["status"] != "not_sent" for item in stored)
    finished = of_run(path, "run_finished", run)[-1]
    assert finished["failure_code"] == (row["failure_code"] or "")
    assert finished["model_attempts"] == len(stored)
    assert finished["tool_executions"] == row["tool_executions"]
    costs = [item["estimated_cost_usd"] for item in stored]
    assert finished["attempts_with_unknown_cost"] == costs.count(None)
    total = None if None in costs else pytest.approx(sum(costs))
    assert finished["estimated_cost_usd"] == total


# F1: only the tool step that was reached, as it was -----------------------------------------


@pytest.mark.parametrize("silent", [False, True], ids=["error", "silent"])
@pytest.mark.parametrize(("name", "step"), [(SNAPSHOT, 1), (EVIDENCE, 2)])
def test_repeated_recovery_records_the_reached_tool_only(path, name, step, silent):
    condition = f"NEW.details_json LIKE '%{name}%'"
    run = begin(path)
    if silent:
        suppress(path, f"INSERT ON audit_log WHEN {condition}")
    else:
        fail_audit(path, condition)
    code, client = complete(path, run, VALID)
    assert code == "audit_failed" and client.calls == [] and ledger(path) == []
    assert len(of_run(path, "tool_call", run)) == step - 1
    repair(path)
    assert recover_until_quiet(path) == [(1, 0), (0, 0), (0, 0), (0, 0)]
    tools = of_run(path, "tool_call", run)
    assert [item["step"] for item in tools] == list(range(1, step + 1))
    # What the step really did, not a guess.
    last = tools[-1]
    assert (last["tool"], last["authorization"]) == (name, "allowed")
    assert last["execution_status"] == "ok"
    assert last["recovered"] is True and last["latency_ms"] >= 0
    assert runs(path)[0]["tool_executions"] == step
    assert of_run(path, "security_stop", run) == []
    assert_row_and_trail_agree(path, run)


DENIALS = {"reassigned": (REASSIGN, "not_assigned"), "role": (ROLE_CHANGE, "no_permission")}


@pytest.mark.parametrize("fault", ["security_stop", "tool_call"])
@pytest.mark.parametrize("change", DENIALS)
@pytest.mark.parametrize("step", [1, 2])
def test_a_denied_tool_keeps_its_denial_and_security_stop(path, monkeypatch, fault, change, step):
    sql, reason = DENIALS[change]
    condition = {
        "security_stop": "NEW.action = 'next_request.security_stop'",
        "tool_call": f"NEW.details_json LIKE '%{(SNAPSHOT, EVIDENCE)[step - 1]}%'",
    }[fault]
    run = begin(path)
    fail_audit(path, condition)
    if step == 1:
        execute(path, sql)
    else:
        from app.modernization import next_request_tools as tools

        real = tools._run_tool

        def then_withdraw(*args):
            result = real(*args)
            if args[2] == 1:
                execute(path, sql)
            return result

        monkeypatch.setattr(tools, "_run_tool", then_withdraw)
    code, client = complete(path, run, VALID)
    assert code == "audit_failed" and client.calls == [] and ledger(path) == []
    assert "was recorded" not in draft.message_for(code)
    repair(path)
    assert recover_until_quiet(path)[1:] == [(0, 0)] * 3
    tools_found = of_run(path, "tool_call", run)
    assert [item["step"] for item in tools_found] == list(range(1, step + 1))
    denied = tools_found[-1]
    assert (denied["authorization"], denied["reason"]) == ("denied", reason)
    assert denied["execution_status"] == "blocked"
    [stop] = of_run(path, "security_stop", run)
    assert stop["reason"] == "not_authorized"
    [stored] = runs(path)
    assert (stored["status"], stored["failure_code"]) == ("NO_DRAFT", "audit_failed")
    assert stored["tool_executions"] == step - 1  # a blocked tool did not run
    assert_row_and_trail_agree(path, run)


def test_access_that_could_not_be_read_is_not_called_a_security_stop(path, monkeypatch):
    from app.modernization import next_request_tools as tools

    def unreadable(*args):
        raise sqlite3.OperationalError("synthetic")

    run = begin(path)
    fail_audit(path, "NEW.action = 'next_request.tool_call'")
    monkeypatch.setattr(tools, "authorize_claim", unreadable)
    assert complete(path, run, VALID)[0] == "audit_failed"
    repair(path)
    assert recover_until_quiet(path) == [(1, 0), (0, 0), (0, 0), (0, 0)]
    [tool] = of_run(path, "tool_call", run)
    assert (tool["reason"], tool["execution_status"]) == ("check_failed", "blocked")
    assert of_run(path, "security_stop", run) == []


@pytest.mark.parametrize("step", [1, 2])
def test_a_run_abandoned_after_a_blocked_tool_counts_what_ran(path, monkeypatch, step):
    """The denial is on record but the end could not be stored; the recovery closes the run."""
    run = begin(path)
    if step == 1:
        execute(path, REASSIGN)
    else:
        from app.modernization import next_request_tools as tools

        real = tools._run_tool

        def then_withdraw(*args):
            result = real(*args)
            if args[2] == 1:
                execute(path, REASSIGN)
            return result

        monkeypatch.setattr(tools, "_run_tool", then_withdraw)
    suppress(path, "UPDATE OF status ON next_request_runs")
    assert complete(path, run, VALID)[0] == "security_stop"
    draft._UNSTORED.clear()  # the process ends
    repair(path)
    audit.recover_audit(path, now=datetime.now(UTC) + timedelta(seconds=91))
    [stored] = runs(path)
    assert (stored["status"], stored["failure_code"]) == ("NO_DRAFT", "security_stop")
    assert stored["tool_executions"] == step - 1
    assert_row_and_trail_agree(path, run)


# F2: an answer that arrives after its run was closed ----------------------------------------


def give_up(path):
    """Another process closes the run after 90 s while the model is still answering."""
    execute(path, "UPDATE next_request_runs SET started_at = ?", LONG_AGO)
    assert audit.recover_audit(path).closed == 1


LATE = {
    "tool request": (TOOL_REQUEST, "security_stop", "security_stop", "unexpected_tool_request"),
    "valid answer": (VALID, "run_not_active", "did_not_finish", "ok"),
    "provider error": (THROTTLED, "run_not_active", "did_not_finish", "throttled"),
}


@pytest.mark.parametrize("answer", LATE)
def test_a_late_result_becomes_the_runs_effective_result(path, answer):
    raw, code, stored_code, status = LATE[answer]
    run = begin(path)
    found, client = complete(path, run, raw, VALID, hooks=[lambda: give_up(path)])
    assert found == code and len(client.calls) == 1
    [stored] = runs(path)
    assert (stored["status"], stored["failure_code"]) == ("NO_DRAFT", stored_code)
    assert stored["note_text"] is stored["phrase_ids_json"] is None
    [attempt] = attempts(path)
    assert attempt["status"] == status
    assert attempt["input_tokens"] == (None if raw is THROTTLED else 300)
    # The first records stay; the later ones say that they replace them.
    calls = of_run(path, "model_call", run)
    assert [(item["status"], item.get("late", False)) for item in calls] == [
        ("outcome_unknown", False), (status, True),
    ]  # fmt: skip
    ends = of_run(path, "run_finished", run)
    assert [item.get("late", False) for item in ends][:1] == [False]
    assert len(of_run(path, "security_stop", run)) == (answer == "tool request")
    assert_row_and_trail_agree(path, run)
    assert ledger(path) == [(WORST_CASE, 1)]
    before = everything(path)
    assert recover_until_quiet(path) == [(0, 0)] * 4 and everything(path) == before


@pytest.mark.parametrize("silent", [False, True], ids=["error", "silent"])
@pytest.mark.parametrize("condition", [
    "NEW.action = 'next_request.security_stop'", "NEW.action = 'next_request.model_call'",
    "NEW.action = 'next_request.run_finished'", EVERY_AUDIT,
])  # fmt: skip
def test_a_late_security_stop_survives_an_audit_failure(path, condition, silent):
    run = begin(path)

    def close_then_break():
        give_up(path)
        if silent:
            suppress(path, f"INSERT ON audit_log WHEN {condition}")
        else:
            fail_audit(path, condition)

    code, client = complete(path, run, TOOL_REQUEST, VALID, hooks=[close_then_break])
    assert code == "audit_failed" and len(client.calls) == 1
    assert "was recorded" not in draft.message_for(code)
    [stored] = runs(path)
    assert (stored["status"], stored["failure_code"]) == ("NO_DRAFT", "audit_failed")
    [attempt] = attempts(path)
    assert (attempt["status"], attempt["input_tokens"]) == ("unexpected_tool_request", 300)
    assert audit.recover_audit(path).pending >= 1
    repair(path)
    assert recover_until_quiet(path)[1:] == [(0, 0)] * 3
    [stop] = of_run(path, "security_stop", run)
    assert (stop["reason"], stop["execution_status"]) == ("unexpected_tool_request", "blocked")
    assert len(of_run(path, "model_call", run)) == 2
    assert_row_and_trail_agree(path, run)
    assert complete(path, run, VALID)[0] == store.RUN_NOT_ACTIVE  # still over


def test_a_late_result_of_the_retry_leaves_the_first_attempt_alone(path):
    run = begin(path)
    code, _ = complete(path, run, THROTTLED, TOOL_REQUEST, hooks=[None, lambda: give_up(path)])
    assert code == "security_stop"
    assert [item["status"] for item in attempts(path)] == ["throttled", "unexpected_tool_request"]
    assert len(of_run(path, "model_call", run)) == 3
    assert_row_and_trail_agree(path, run)


def test_a_late_result_never_touches_a_newer_run(path):
    old = begin(path)

    def start_newer():
        give_up(path)
        complete(path, begin(path), VALID)

    code, _ = complete(path, old, TOOL_REQUEST, hooks=[start_newer])
    assert code == "security_stop"
    first, second = runs(path)
    assert (first["status"], second["status"]) == ("NO_DRAFT", "DRAFT")
    assert_row_and_trail_agree(path, old)


@pytest.mark.parametrize("status", ["DRAFT", "REJECTED", "APPROVED", "SUPERSEDED"])
def test_only_an_abandoned_run_can_be_amended(path, status):
    run = begin(path)
    complete(path, run, VALID)
    execute(path, "UPDATE next_request_runs SET status = ?", status)
    before = everything(path)
    result = draft._no_result("unexpected_tool_request", (300, 20))
    for progress in (draft._Progress(unsaved=(1, result, 5)), draft._Progress()):
        draft._end_without_draft(path, run, "", "audit_failed", "", progress)
    assert everything(path) == before


@pytest.mark.parametrize("status", ["RUNNING", "DRAFT", "REJECTED", "APPROVED", "SUPERSEDED"])
def test_the_status_alone_protects_every_other_run(path, status):
    """Also when an attempt's outcome is unknown, as in no real run with this status."""
    run = begin(path)
    complete(path, run, VALID, hooks=[lambda: give_up(path)])
    unknown = json.dumps([json.loads(runs(path)[0]["attempts_json"])[0] | {
        "status": "outcome_unknown",
    }])  # fmt: skip
    execute(path, "UPDATE next_request_runs SET status = ?, attempts_json = ?", status, unknown)
    before = everything(path)
    late = (1, draft._no_result("unexpected_tool_request", (300, 20)), 5)
    with pytest.raises(store.RunRefused), transaction(path) as connection:
        audit.amend_closed_run(connection, run, attempt=late, failure_code="security_stop")
    assert everything(path) == before


def test_a_known_result_is_never_replaced(path):
    run = begin(path)
    complete(path, run, TOOL_REQUEST, hooks=[lambda: give_up(path)])
    before = everything(path)
    second = (1, draft._no_result("timeout", (None, None)), 5)
    with pytest.raises(store.RunRefused), transaction(path) as connection:
        audit.amend_closed_run(connection, run, attempt=second)
    assert everything(path) == before


def test_an_attempt_that_was_never_sent_is_corrected_too(path, monkeypatch):
    """Closed between the charge and the call: its use is known to be zero."""
    run = begin(path)
    after(monkeypatch, "charge_attempt", lambda: (give_up(path), execute(path, REASSIGN)))
    code, client = complete(path, run, VALID)
    assert code == "not_authorized" and client.calls == []
    assert attempts(path)[0]["status"] == "not_sent"
    [stored] = runs(path)
    assert (stored["status"], stored["failure_code"]) == ("NO_DRAFT", "did_not_finish")
    assert of_run(path, "run_finished", run)[-1]["estimated_cost_usd"] == 0
    assert recover_until_quiet(path) == [(0, 0)] * 4


# A known end that the recovery closed first ------------------------------------------------


ONLY_THE_END = {
    # what is stored already when the database is locked: (script, hook before the end, code)
    "wrong answer": ((reply(text_block("{}")),), None, "answer_shape"),
    "provider error twice": ((THROTTLED, THROTTLED), None, "throttled"),
    "claim changed": ((VALID,), REASSIGN, "not_authorized"),
    "security stop": ((TOOL_REQUEST,), None, "security_stop"),
    "tool refused": ((), REASSIGN, "security_stop"),
}


def end_kept(path, monkeypatch, case):
    """A request that is over. Everything is stored but its end, which waits in memory."""
    script, change, code = ONLY_THE_END[case]
    monkeypatch.setattr(draft, "MIN_ATTEMPT_SECONDS", 0)
    run = replace(begin(path), deadline=time.monotonic() + 2.0)
    if change:
        if script:
            after(monkeypatch, "check_answer", lambda: execute(path, change))
        else:
            execute(path, change)
    held = Reader(path, 30.0, begin="BEGIN EXCLUSIVE")
    real = draft._end_without_draft
    monkeypatch.setattr(
        draft, "_end_without_draft", lambda *a, **k: held.used or held.hold() or real(*a, **k)
    )
    assert complete(path, run, *script)[0] == code
    monkeypatch.setattr(draft, "_end_without_draft", real)
    held.close()
    assert runs(path)[0]["status"] == "RUNNING" and of_run(path, "run_finished", run) == []
    [(*_, progress)] = draft._UNSTORED.values()
    assert progress.unsaved is None and progress.unrecorded_tool is None
    return run, code, progress.ended


def assert_end(path, run, code, ended) -> None:
    """The row and the newest record hold the request's own reason, time and latency."""
    row, end = runs(path)[0], of_run(path, "run_finished", run)[-1]
    assert (row["status"], row["failure_code"]) == ("NO_DRAFT", code) and row["note_text"] is None
    assert (row["finished_at"], row["latency_ms"]) == (store.stamp(ended[0]), ended[1])
    assert (end["outcome"], end["failure_code"]) == ("NO_DRAFT", code)
    assert (end["occurred_at"], end["latency_ms"]) == (store.stamp(ended[0]), ended[1])
    assert end["late"] is True
    assert_row_and_trail_agree(path, run)


@pytest.mark.parametrize("case", ONLY_THE_END)
def test_a_known_end_replaces_the_unknown_one_of_the_recovery(path, monkeypatch, case):
    run, code, ended = end_kept(path, monkeypatch, case)
    others = [row for row in audits(path) if row["action"] != "next_request.run_finished"]
    money, stored = ledger(path), runs(path)[0]["attempts_json"]
    give_up(path)
    row = runs(path)[0]
    provisional = "security_stop" if code == "security_stop" else "did_not_finish"
    assert (row["failure_code"], row["latency_ms"]) == (provisional, None)
    draft._store_kept_ends(path)
    assert draft._UNSTORED == {}
    assert_end(path, run, code, ended)
    assert len(of_run(path, "run_finished", run)) == 2  # the first one stays
    # Only the end was corrected, once.
    before = everything(path)
    assert [row for row in audits(path) if row["action"] != "next_request.run_finished"] == others
    assert ledger(path) == money and runs(path)[0]["attempts_json"] == stored
    draft._store_kept_ends(path)
    assert recover_until_quiet(path) == [(0, 0)] * 4 and everything(path) == before
    assert complete(path, run, VALID)[0] == store.RUN_NOT_ACTIVE  # still over


@pytest.mark.parametrize("case", ["wrong answer", "security stop"])
def test_a_known_end_is_kept_until_the_database_takes_it(path, monkeypatch, case):
    run, code, ended = end_kept(path, monkeypatch, case)
    give_up(path)
    before = everything(path)
    monkeypatch.setattr(draft, "LOCK_WAIT_MS", 200)
    held = Reader(path, 30.0, begin="BEGIN EXCLUSIVE")
    held.hold()
    draft._store_kept_ends(path)
    held.close()
    assert len(draft._UNSTORED) == 1 and everything(path) == before
    monkeypatch.setattr(draft, "LOCK_WAIT_MS", 2000)
    draft._store_kept_ends(path)
    assert draft._UNSTORED == {}
    assert_end(path, run, code, ended)


@pytest.mark.parametrize("silent", [False, True], ids=["error", "silent"])
def test_the_record_of_a_known_end_follows_when_the_audit_log_works_again(
    path, monkeypatch, silent
):
    run, code, ended = end_kept(path, monkeypatch, "wrong answer")
    give_up(path)
    if silent:
        suppress(path, "INSERT ON audit_log")
    else:
        fail_audit(path, EVERY_AUDIT)
    draft._store_kept_ends(path)
    row = runs(path)[0]  # the row takes it already
    assert (row["failure_code"], row["latency_ms"]) == (code, ended[1])
    assert audit.recover_audit(path).pending == 1
    repair(path)
    assert recover_until_quiet(path) == [(1, 0), (0, 0), (0, 0), (0, 0)]
    assert_end(path, run, code, ended)


def test_a_reason_alone_does_not_change_a_closed_run(path):
    run = begin(path)
    give_up(path)
    before = everything(path)
    with pytest.raises(store.RunRefused), transaction(path) as connection:
        audit.amend_closed_run(connection, run, attempt=None, failure_code="security_stop")
    assert everything(path) == before


def test_a_known_end_does_not_replace_a_stop_on_record(path, monkeypatch):
    """A stop that the recovery took from the run's records counts, whatever the request says."""
    run, _, ended = end_kept(path, monkeypatch, "security stop")
    give_up(path)
    with transaction(path) as connection:
        audit.amend_closed_run(
            connection, run, attempt=None, failure_code="audit_failed", ended=ended
        )
    row = runs(path)[0]
    assert (row["failure_code"], row["latency_ms"]) == ("security_stop", ended[1])


# Model calls: the row, the records and the save agree on their number -----------------------


@pytest.mark.parametrize("tamper", [
    "DELETE FROM audit_log WHERE action = 'next_request.model_call' "
    "AND details_json LIKE '%\"attempt\": 1%'",
    "INSERT INTO audit_log(actor_id, action, entity_type, entity_id, details_json, created_at) "
    "SELECT actor_id, action, entity_type, entity_id, details_json, created_at FROM audit_log "
    "WHERE action = 'next_request.model_call' AND details_json LIKE '%\"attempt\": 2%'",
    "UPDATE audit_log SET details_json = replace(details_json, '\"attempt\": 1', '\"attempt\": 2') "
    "WHERE action = 'next_request.model_call'",
], ids=["one missing", "one twice", "wrong number"])  # fmt: skip
def test_a_draft_needs_exactly_one_record_for_each_call(path, monkeypatch, tamper):
    run = begin(path)
    after(monkeypatch, "check_answer", lambda: execute(path, tamper))
    code, client = complete(path, run, THROTTLED, VALID)
    assert code == "audit_failed" and len(client.calls) == 2
    assert runs(path)[0]["status"] == "NO_DRAFT"


@pytest.mark.parametrize("script", [(VALID,), (THROTTLED, VALID), (THROTTLED, TOOL_REQUEST)])
def test_the_number_of_calls_is_the_same_everywhere(path, script):
    run = begin(path)
    _, client = complete(path, run, *script)
    assert len(client.calls) == len(script) == len(attempts(path))
    assert len(of_run(path, "model_call", run)) == len(script) == ledger(path)[0][1]
    assert of_run(path, "run_finished", run)[0]["model_attempts"] == len(script)
    assert_row_and_trail_agree(path, run)


# F3: the whole operation, in real time ------------------------------------------------------

DEADLINE_IN = 2.0
TOLERANCE = 1.0  # work without waiting, on a busy test computer; the block lasts far longer


def timed(path, monkeypatch, *script, hold_at, blocker, seconds=8.0):
    """Complete a run while ``blocker`` holds the database from ``hold_at`` on."""
    monkeypatch.setattr(draft, "MIN_ATTEMPT_SECONDS", 0)
    held = Reader(path, seconds, begin=blocker)
    hooks = []
    if hold_at == "call":
        hooks = [held.hold]
    elif hold_at == "start":
        held.hold()
    else:
        real = getattr(draft, hold_at)

        def wrapped(*args, **kwargs):
            if not held.used:
                held.hold()
            return real(*args, **kwargs)

        monkeypatch.setattr(draft, hold_at, wrapped)
    return held, hooks, script


@pytest.mark.parametrize("blocker", ["BEGIN", "BEGIN IMMEDIATE", "BEGIN EXCLUSIVE"])
@pytest.mark.parametrize("hold_at", ["call", "_save", "_end_without_draft"])
def test_the_whole_operation_ends_at_the_deadline(path, monkeypatch, blocker, hold_at):
    raw = reply() if hold_at == "_end_without_draft" else VALID
    run = replace(begin(path), deadline=time.monotonic() + DEADLINE_IN)
    held, hooks, script = timed(path, monkeypatch, raw, hold_at=hold_at, blocker=blocker)
    code, client = complete(path, run, *script, hooks=hooks)
    late_by = time.monotonic() - run.deadline
    assert late_by < TOLERANCE
    held.close()
    assert code == {
        "call": "audit_failed", "_save": "deadline", "_end_without_draft": "malformed_response",
    }[hold_at]  # fmt: skip
    # Nothing is lost: the next start on any claim stores the end, with what the call used.
    assert runs(path)[0]["status"] == "RUNNING"
    begin(path, EMPTY_CLAIM)
    first = runs(path)[0]
    assert (first["status"], first["failure_code"]) == ("NO_DRAFT", code)
    assert json.loads(first["attempts_json"])[0]["input_tokens"] == 300
    assert_row_and_trail_agree(path, run)
    assert draft._UNSTORED == {}


def test_the_recovery_after_a_stored_end_stops_at_the_deadline_too(path, monkeypatch):
    run = replace(begin(path), deadline=time.monotonic() + DEADLINE_IN)
    monkeypatch.setattr(audit, "LOCK_WAIT_MS", 6000)
    fail_audit(path, "NEW.action = 'next_request.model_call'")
    held, _, _ = timed(path, monkeypatch, hold_at="_recover", blocker="BEGIN EXCLUSIVE")
    assert complete(path, run, VALID)[0] == "audit_failed"
    assert held.used and time.monotonic() - run.deadline < TOLERANCE
    held.close()
    assert runs(path)[0]["failure_code"] == "audit_failed"  # stored before the wait
    repair(path)
    begin(path)
    assert_row_and_trail_agree(path, run)


def test_a_security_stop_that_waited_for_the_deadline_is_recorded_later(path, monkeypatch):
    run = replace(begin(path), deadline=time.monotonic() + DEADLINE_IN)
    held, hooks, script = timed(
        path, monkeypatch, TOOL_REQUEST, hold_at="call", blocker="BEGIN EXCLUSIVE"
    )
    code, _ = complete(path, run, *script, hooks=hooks)
    assert code == "audit_failed" and time.monotonic() - run.deadline < TOLERANCE
    held.close()
    assert of_run(path, "security_stop", run) == []
    begin(path)  # the same claim is free at once, not after 90 s
    assert len(of_run(path, "security_stop", run)) == 1
    assert_row_and_trail_agree(path, run)


def test_a_result_that_was_kept_is_stored_after_another_process_closed_the_run(path, monkeypatch):
    run = replace(begin(path), deadline=time.monotonic() + DEADLINE_IN)
    held, hooks, script = timed(
        path, monkeypatch, TOOL_REQUEST, hold_at="call", blocker="BEGIN EXCLUSIVE"
    )
    assert complete(path, run, *script, hooks=hooks)[0] == "audit_failed"
    held.close()
    give_up(path)
    assert attempts(path)[0]["status"] == "outcome_unknown"
    begin(path, EMPTY_CLAIM)
    first = runs(path)[0]
    assert (first["status"], first["failure_code"]) == ("NO_DRAFT", "audit_failed")
    assert len(of_run(path, "security_stop", run)) == 1
    assert_row_and_trail_agree(path, run)


def test_the_check_before_an_attempt_waits_only_while_it_could_still_start(path, monkeypatch):
    run = replace(begin(path), deadline=time.monotonic() + 3.0)
    held, _, _ = timed(path, monkeypatch, hold_at="_require_ready", blocker="BEGIN EXCLUSIVE")
    monkeypatch.setattr(draft, "MIN_ATTEMPT_SECONDS", 2.0)
    code, client = complete(path, run, VALID)
    assert time.monotonic() - run.deadline < TOLERANCE
    held.close()
    assert code == "deadline" and client.calls == [] and ledger(path) == []


def test_no_time_is_spent_waiting_for_a_retry_that_cannot_start(path, monkeypatch):
    run = begin(path)
    waits = []
    monkeypatch.setattr(draft.time, "sleep", waits.append)
    monkeypatch.setattr(draft, "MIN_ATTEMPT_SECONDS", 44.5)
    code, client = complete(path, run, THROTTLED, VALID)
    assert code == "deadline" and waits == [] and len(client.calls) == 1


# F4: cleanup --------------------------------------------------------------------------------


def expired_and_held(path) -> tuple[store.RunContext, store.RunContext]:
    """A complete run over a year old, and one that lacks its last record, on two claims."""
    done = begin(path)
    complete(path, done, VALID)
    held = begin(path, EMPTY_CLAIM)
    fail_audit(path, "NEW.action = 'next_request.run_finished'")
    complete(path, held, reply())
    execute(path, "UPDATE next_request_runs SET started_at = '2025-01-01T00:00:00.000Z'")
    execute(path, "UPDATE next_request_runs SET note_text = 'synthetic expired text'")
    return done, held


def left(path) -> list[tuple[str, str | None]]:
    return [(row["run_id"], row["note_text"]) for row in runs(path)]


def start(path) -> None:
    app = SimpleNamespace(
        state=SimpleNamespace(settings=settings_for(path), next_request_costs=store.CostCheck(1))
    )
    main._prepare_next_request(app)


def test_a_start_deletes_every_expired_run_except_the_one_it_needs(path):
    _, held = expired_and_held(path)
    start(path)
    assert left(path) == [(held.run_id, None)]
    repair(path)
    start(path)
    assert left(path) == [] and len(of_run(path, "run_finished", held)) == 1


def test_the_command_does_the_same_and_reports_what_it_kept(path, monkeypatch, capsys):
    monkeypatch.setenv("LOSS_DESK_DB", str(path))
    _, held = expired_and_held(path)
    before = everything(path)
    assert purge_next_requests.main(["--dry-run"]) == 0
    shown = capsys.readouterr().out
    assert "Run rows: 1\n" in shown and "Kept until their audit records are written: 1" in shown
    assert everything(path) == before
    assert purge_next_requests.main([]) == 1
    assert "Run rows: 1\n" in capsys.readouterr().out
    assert left(path) == [(held.run_id, None)]


def test_a_recent_run_that_waits_for_recovery_holds_nothing(path):
    expired_and_held(path)
    execute(
        path, "UPDATE next_request_runs SET started_at = ? WHERE failure_code IS NOT NULL",
        store.stamp(datetime.now(UTC)),
    )  # fmt: skip
    start(path)
    assert [row["status"] for row in runs(path)] == ["NO_DRAFT"]


def failing(error=sqlite3.OperationalError):
    def fail(*args, **kwargs):
        raise error(f"synthetic {DRIVER_CLAIM}")

    return fail


@pytest.mark.parametrize("error", [sqlite3.OperationalError, sqlite3.DatabaseError, ValueError])
def test_cleanup_goes_on_when_the_recovery_fails(path, monkeypatch, caplog, capsys, error):
    """At a start and by command: text is cleared and only the affected run is kept."""
    _, held = expired_and_held(path)
    second = path.with_name("second.db")
    shutil.copyfile(path, second)
    monkeypatch.setattr(main, "recover_audit", failing(error))
    start(path)
    assert left(path) == [(held.run_id, None)]
    assert f"event=audit_recovery_failed error={error.__name__}" in caplog.text
    monkeypatch.setattr(purge_next_requests, "recover_audit", failing(error))
    monkeypatch.setenv("LOSS_DESK_DB", str(second))
    assert purge_next_requests.main([]) == 1
    assert left(second) == [(held.run_id, None)]
    assert DRIVER_CLAIM not in caplog.text + capsys.readouterr().out


def test_text_is_cleared_when_not_even_the_affected_runs_are_known(path, monkeypatch):
    done, held = expired_and_held(path)
    monkeypatch.setattr(main, "recover_audit", failing())
    monkeypatch.setattr(audit, "_unfinished", failing())
    start(path)
    assert left(path) == [(done.run_id, None), (held.run_id, None)]


def test_one_unreadable_run_does_not_hold_up_the_others(path):
    done, held = expired_and_held(path)
    repair(path)
    broken = begin(path, "JVM-CL-260014")
    complete(path, broken, reply())
    execute(
        path,
        "UPDATE next_request_runs SET attempts_json = 'not json', "
        "started_at = '2025-01-01T00:00:00.000Z' WHERE run_id = ?",
        broken.run_id,
    )
    result = audit.recover_audit(path)
    assert (result.written, result.pending) == (1, 1)
    start(path)
    assert left(path) == [(broken.run_id, None)]


def test_an_abandoned_run_that_cannot_be_closed_is_kept(path):
    run = begin(path)
    execute(path, "UPDATE next_request_runs SET started_at = '2025-01-01T00:00:00.000Z'")
    suppress(path, "UPDATE OF status ON next_request_runs")
    start(path)
    assert [row["run_id"] for row in runs(path)] == [run.run_id]


def test_a_locked_database_costs_a_recovery_one_wait(path):
    expired_and_held(path)
    for claim in (DRIVER_CLAIM, "JVM-CL-260014"):
        complete(path, begin(path, claim), reply())
    repair(path)
    held = Reader(path, 6.0, begin="BEGIN IMMEDIATE")
    held.hold()
    started = time.monotonic()
    assert audit.recover_audit(path).pending == 3
    assert time.monotonic() - started < audit.LOCK_WAIT_MS / 1000 + 1
    held.close()


def test_abandoned_runs_cost_a_locked_recovery_one_wait_too(path):
    for claim in (DRIVER_CLAIM, EMPTY_CLAIM, "JVM-CL-260014"):
        begin(path, claim)
    execute(path, "UPDATE next_request_runs SET started_at = ?", LONG_AGO)
    held = Reader(path, 8.0, begin="BEGIN IMMEDIATE")
    held.hold()
    started = time.monotonic()
    result = audit.recover_audit(path)
    assert time.monotonic() - started < audit.LOCK_WAIT_MS / 1000 + 1
    held.close()
    assert result.closed == 0 and result.pending >= 3
    assert audit.recover_audit(path).closed == 3


# NR-11: lines that a later, separate demo switches on one by one ----------------------------


@pytest.mark.parametrize("line", ["A", "B1", "B2"])
def test_one_line_can_be_used_while_the_others_stay_off(path, monkeypatch, line):
    switch_on(monkeypatch, line)
    for other in {"A", "B1", "B2"} - {line}:
        with pytest.raises(store.RunRefused, match=draft.SELECTION_NOT_AVAILABLE):
            begin(path, line_id=other)
    assert runs(path) == []
    assert complete(path, begin(path, line_id=line), reply(text_block(ANSWERS[line])))[0] == ""
    # The normal application on the same database: nothing can start, and the trail is complete.
    switch_on(monkeypatch, "none")
    assert audit.recover_audit(path) == audit.Recovery()
    with pytest.raises(store.RunRefused, match=draft.SELECTION_NOT_AVAILABLE):
        begin(path, line_id=line)
    assert rows(path, "SELECT status FROM next_request_runs") == [{"status": "DRAFT"}]


def test_threads_do_not_store_a_kept_end_twice(path, monkeypatch):
    run = replace(begin(path), deadline=time.monotonic() + DEADLINE_IN)
    held, hooks, script = timed(path, monkeypatch, VALID, hold_at="call", blocker="BEGIN EXCLUSIVE")
    complete(path, run, *script, hooks=hooks)
    held.close()
    workers = [threading.Thread(target=draft._store_kept_ends, args=(path,)) for _ in range(4)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
    assert len(of_run(path, "run_finished", run)) == 1
    assert_row_and_trail_agree(path, run)
