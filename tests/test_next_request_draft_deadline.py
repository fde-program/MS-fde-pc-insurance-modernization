"""The whole run ends at its deadline, whatever the gateway does, and nothing of the model's
answer outlives it (NR-08). Synthetic claims, temporary databases, a scripted model."""

from __future__ import annotations

import gc
import json
import logging
import shutil
import threading
import time
from dataclasses import replace
from types import SimpleNamespace

import pytest

from app.modernization import next_request_audit as audit
from app.modernization import next_request_draft as draft
from app.modernization import next_request_store as store
from app.modernization.contracts import ModelResult
from app.seed import seed_database
from scripts import purge_next_requests
from tests.next_request_draft_support import (
    ANSWERS,
    CLAIM_REF,
    EMPTY_CLAIM,
    VALID,
    WORST_CASE,
    Reader,
    attempts,
    audits,
    begin,
    complete,
    execute,
    fail_audit,
    fresh,
    ledger,
    repair,
    rows,
    runs,
    suppress,
    switch_on,
)
from tests.next_request_fakes import (
    isolate_network,
    reply,
    scripted_gateway,
    text_block,
    tool_block,
)

MARKER = "synthetic private words of the model"
FREE_TEXT = reply(text_block(MARKER))
TOOL_REQUEST = reply(text_block(ANSWERS["B1"] + MARKER), tool_block())
TOLERANCE = 0.8  # work without waiting, on a busy test computer


@pytest.fixture(scope="module")
def seeded(tmp_path_factory):
    path = tmp_path_factory.mktemp("seed") / "seeded.db"
    seed_database(path)
    return path


@pytest.fixture
def path(seeded, tmp_path, monkeypatch):
    isolate_network(monkeypatch, tmp_path)
    switch_on(monkeypatch)
    monkeypatch.setattr(draft, "_UNSTORED", {})
    copy = tmp_path / "deadline.db"
    shutil.copyfile(seeded, copy)
    yield copy
    while _GATEWAYS:  # also after a failed test, or its thread would disturb the next one
        let_go(_GATEWAYS.pop())


_GATEWAYS: list[Slow] = []  # of the current test


class Slow:
    """The real gateway over a scripted client; one of its steps does not return in time."""

    def __init__(self, step: str, raw=VALID) -> None:
        _GATEWAYS.append(self)
        self.real, self.client = scripted_gateway(*fresh((raw,)))
        self.step = step
        self.entered, self.release = threading.Event(), threading.Event()

    def _wait(self, step: str) -> None:
        if step == self.step:
            self.entered.set()
            self.release.wait(60)

    def prepare(self) -> str:
        self._wait("prepare")
        return self.real.prepare()

    def complete(self, request):
        self._wait("complete")
        return self.real.complete(request)


def finish(path, run, gateway) -> tuple[str, float]:
    """The code, and how long after the run's deadline the request was answered."""
    code = draft.prepare_draft(path, run, gateway, claim_ref=CLAIM_REF)
    return code, time.monotonic() - run.deadline


def let_go(gateway) -> None:
    """The provider answers after all; wait until its thread has stored what it brought."""
    gateway.release.set()
    for thread in threading.enumerate():
        if thread.name == draft.CALL_THREAD:
            thread.join(30)
            assert not thread.is_alive()


def short(path, monkeypatch, seconds=2.0):
    """A run with little time left, for the cases that are not about the 25 s minimum."""
    monkeypatch.setattr(draft, "MIN_ATTEMPT_SECONDS", 0)
    return replace(begin(path), deadline=time.monotonic() + seconds)


def details(path, action) -> list[dict]:
    return [row["details"] for row in audits(path, action)]


def answers_in_memory() -> list[str]:
    """Every model result in this process that still holds the model's words."""
    gc.collect()
    found = [item for item in gc.get_objects() if isinstance(item, ModelResult)]
    return [item.output_text for item in found if MARKER in item.output_text]


# The deadline, with the normal minimum of 25 s ----------------------------------------------


def test_a_slow_client_creation_ends_when_no_attempt_could_start_any_more(path):
    run = replace(begin(path), deadline=time.monotonic() + draft.MIN_ATTEMPT_SECONDS + 1.0)
    gateway = Slow("prepare")
    code, late_by = finish(path, run, gateway)
    assert code == "deadline"
    assert late_by < TOLERANCE - draft.MIN_ATTEMPT_SECONDS
    assert ledger(path) == [] and attempts(path) == []
    assert (runs(path)[0]["status"], runs(path)[0]["failure_code"]) == ("NO_DRAFT", "deadline")
    before = rows(path, "SELECT * FROM next_request_runs"), audits(path)
    let_go(gateway)  # the client is there now; the run stays over
    assert (rows(path, "SELECT * FROM next_request_runs"), audits(path)) == before
    assert gateway.client.calls == []
    assert complete(path, begin(path), VALID)[0] == ""


def test_a_slow_answer_does_not_hold_the_request_past_the_deadline(path):
    """The one slow test: a real attempt with the normal limits."""
    assert (store.RUN_DEADLINE_SECONDS, draft.MIN_ATTEMPT_SECONDS) == (45, 25)
    run = replace(begin(path), deadline=time.monotonic() + draft.MIN_ATTEMPT_SECONDS + 1.0)
    gateway = Slow("complete")
    code, late_by = finish(path, run, gateway)
    assert gateway.entered.is_set() and code == "deadline"
    assert late_by < 0  # with time left to store the end
    [stored] = runs(path)
    assert (stored["status"], stored["failure_code"]) == ("NO_DRAFT", "deadline")
    assert ledger(path) == [(WORST_CASE, 1)]
    let_go(gateway)
    assert runs(path)[0]["status"] == "NO_DRAFT" and runs(path)[0]["note_text"] is None
    assert attempts(path)[0]["status"] == "ok"


@pytest.mark.parametrize("blocker", ["BEGIN", "BEGIN EXCLUSIVE"])
@pytest.mark.parametrize("hold_at", ["claim_run", "charge_attempt"])
def test_the_first_write_and_the_charge_wait_until_the_deadline_only(
    path, monkeypatch, hold_at, blocker
):
    run = short(path, monkeypatch)
    held = Reader(path, 20.0, begin=blocker)
    real = getattr(draft, hold_at)

    def wrapped(*args, **kwargs):
        held.hold()
        return real(*args, **kwargs)

    monkeypatch.setattr(draft, hold_at, wrapped)
    code, client = complete(path, run, VALID)
    assert time.monotonic() - run.deadline < TOLERANCE
    held.close()
    assert code == "database_error" and client.calls == [] and ledger(path) == []


# What the request leaves behind, and what a late answer adds --------------------------------


def test_the_run_is_complete_and_the_claim_free_while_the_provider_still_works(path, monkeypatch):
    run = short(path, monkeypatch)
    gateway = Slow("complete")
    assert finish(path, run, gateway)[0] == "deadline"
    [attempt] = attempts(path)
    assert attempt["status"] == "outcome_unknown"
    assert attempt["input_tokens"] is attempt["estimated_cost_usd"] is None
    [call] = details(path, "model_call")
    assert (call["attempt"], call["status"]) == (1, "outcome_unknown")
    [end] = details(path, "run_finished")
    assert (end["failure_code"], end["attempts_with_unknown_cost"]) == ("deadline", 1)
    assert audit.recover_audit(path) == audit.Recovery()
    newer = begin(path)
    assert complete(path, newer, VALID)[0] == ""
    let_go(gateway)
    assert [row["status"] for row in runs(path)] == ["NO_DRAFT", "DRAFT"]
    assert audit.recover_audit(path) == audit.Recovery()


@pytest.mark.parametrize("condition", ["", "NEW.action = 'next_request.security_stop'"])
def test_a_late_tool_request_is_still_a_security_stop(path, monkeypatch, condition):
    run = short(path, monkeypatch)
    gateway = Slow("complete", TOOL_REQUEST)
    assert finish(path, run, gateway)[0] == "deadline"
    if condition:
        fail_audit(path, condition)
    let_go(gateway)
    [stored] = runs(path)
    code = "audit_failed" if condition else "security_stop"
    assert (stored["status"], stored["failure_code"]) == ("NO_DRAFT", code)
    [attempt] = attempts(path)
    assert (attempt["status"], attempt["input_tokens"]) == ("unexpected_tool_request", 300)
    assert len(details(path, "security_stop")) == (0 if condition else 1)
    repair(path)
    audit.recover_audit(path)
    [stop] = details(path, "security_stop")
    assert (stop["reason"], stop["execution_status"]) == ("unexpected_tool_request", "blocked")
    calls = details(path, "model_call")
    assert [(item["status"], item.get("late", False)) for item in calls] == [
        ("outcome_unknown", False), ("unexpected_tool_request", True),
    ]  # fmt: skip
    assert details(path, "run_finished")[-1]["failure_code"] == code
    assert ledger(path) == [(WORST_CASE, 1)]
    assert audit.recover_audit(path) == audit.Recovery()


@pytest.mark.parametrize("answer_first", [True, False])
def test_a_late_answer_and_a_kept_end_come_together(path, monkeypatch, answer_first):
    """The database is locked at the deadline too, so the request could not store its end."""
    run = short(path, monkeypatch)
    gateway = Slow("complete", TOOL_REQUEST)
    held = Reader(path, 20.0, begin="BEGIN EXCLUSIVE")
    hold = threading.Timer(0.5, held.hold)
    hold.start()
    code, late_by = finish(path, run, gateway)
    assert code == "deadline" and late_by < TOLERANCE
    assert runs_unlocked(held, path)[0]["status"] == "RUNNING"
    threading.Event().wait(0.7)
    if answer_first:
        let_go(gateway)
        begin(path, EMPTY_CLAIM)
    else:
        begin(path, EMPTY_CLAIM)
        let_go(gateway)
    first = runs(path)[0]
    assert (first["status"], first["failure_code"]) == ("NO_DRAFT", "security_stop")
    assert json.loads(first["attempts_json"])[0]["input_tokens"] == 300
    assert len(details(path, "security_stop")) == 1
    assert first["latency_ms"] <= (store.RUN_DEADLINE_SECONDS + late_by) * 1000 + 1
    assert draft._UNSTORED == {} and audit.recover_audit(path) == audit.Recovery()


def runs_unlocked(held, path):
    held.close()
    return runs(path)


def test_a_late_answer_waits_in_memory_if_the_database_is_locked_then(path, monkeypatch):
    run = short(path, monkeypatch)
    gateway = Slow("complete", TOOL_REQUEST)
    assert finish(path, run, gateway)[0] == "deadline"
    monkeypatch.setattr(store, "MOST_WAIT_MS", 300)
    held = Reader(path, 20.0, begin="BEGIN EXCLUSIVE")
    held.hold()
    let_go(gateway)
    assert len(draft._UNSTORED) == 1 and answers_in_memory() == []
    held.close()
    begin(path, EMPTY_CLAIM)
    assert json.loads(runs(path)[0]["attempts_json"])[0]["status"] == "unexpected_tool_request"
    assert len(details(path, "security_stop")) == 1
    assert draft._UNSTORED == {}


def test_a_late_answer_is_dropped_before_its_use_waits_for_the_database(path, monkeypatch):
    run = short(path, monkeypatch)
    gateway = Slow("complete", FREE_TEXT)
    assert finish(path, run, gateway)[0] == "deadline"
    waiting = threading.Event()
    real = draft._store_late_result

    def wrapped(*args):
        waiting.set()
        real(*args)

    monkeypatch.setattr(draft, "_store_late_result", wrapped)
    held = Reader(path, 20.0, begin="BEGIN EXCLUSIVE")
    held.hold()
    gateway.release.set()
    assert waiting.wait(5)
    threading.Event().wait(0.3)
    assert any(thread.name == draft.CALL_THREAD for thread in threading.enumerate())
    assert answers_in_memory() == []
    held.close()
    let_go(gateway)
    assert attempts(path)[0]["status"] == "ok" and attempts(path)[0]["input_tokens"] == 300


def test_a_thread_that_cannot_start_sends_nothing(path, monkeypatch):
    run = begin(path)
    real = threading.Thread.start

    def start(thread):
        if thread.name == draft.CALL_THREAD and ledger(path):
            raise RuntimeError("synthetic: no more threads")
        real(thread)

    monkeypatch.setattr(threading.Thread, "start", start)
    code, client = complete(path, run, VALID)
    assert code == "unexpected_error" and client.calls == []
    assert attempts(path)[0]["status"] == "not_sent"


@pytest.mark.parametrize("error", [TimeoutError, ValueError])
def test_an_error_while_the_client_is_created_is_not_a_deadline(path, error):
    def prepare():
        raise error("synthetic")

    gateway = SimpleNamespace(prepare=prepare, complete=None)
    assert finish(path, begin(path), gateway)[0] == "unexpected_error"
    assert ledger(path) == []


# The model's words are gone when the request is over ----------------------------------------


@pytest.mark.parametrize("raw", [FREE_TEXT, TOOL_REQUEST], ids=["free text", "tool request"])
@pytest.mark.parametrize("fault", ["attempt record", "locked database"])
def test_no_answer_is_kept_when_it_cannot_be_recorded(path, monkeypatch, caplog, fault, raw):
    caplog.set_level(logging.DEBUG, "loss_desk.next_request")
    run = short(path, monkeypatch)
    held = Reader(path, 20.0, begin="BEGIN EXCLUSIVE")

    def break_it():
        if fault == "attempt record":
            suppress(path, "UPDATE ON next_request_runs")
        else:
            held.hold()

    code, _ = complete(path, run, raw, hooks=[break_it])
    assert code == "audit_failed"
    [(*_, progress)] = draft._UNSTORED.values()
    number, result, _ = progress.unsaved
    assert (number, result.output_text, result.reported_units) == (1, "", (300, 20))
    assert answers_in_memory() == [] and MARKER not in repr(draft._UNSTORED)
    held.close()
    repair(path)
    begin(path, EMPTY_CLAIM)  # stores the end from what was kept
    stored = json.loads(runs(path)[0]["attempts_json"])[0]
    assert (stored["input_tokens"], stored["output_tokens"]) == (300, 20)
    assert len(details(path, "security_stop")) == (raw is TOOL_REQUEST)
    assert draft._UNSTORED == {}
    assert MARKER not in caplog.text and MARKER.encode() not in path.read_bytes()


@pytest.mark.parametrize("hold_at", ["check_answer", "_end_without_draft"])
def test_no_answer_is_kept_when_only_the_end_cannot_be_stored(path, monkeypatch, hold_at):
    run = short(path, monkeypatch)
    held = Reader(path, 20.0, begin="BEGIN EXCLUSIVE")
    real = getattr(draft, hold_at)

    def wrapped(*args, **kwargs):
        if not held.used:
            held.hold()
        return real(*args, **kwargs)

    monkeypatch.setattr(draft, hold_at, wrapped)
    assert complete(path, run, FREE_TEXT)[0] == "answer_shape"
    assert len(draft._UNSTORED) == 1 and answers_in_memory() == []
    held.close()
    begin(path, EMPTY_CLAIM)
    assert runs(path)[0]["failure_code"] == "answer_shape"
    assert MARKER.encode() not in path.read_bytes()


# The run's latency is that of the run -------------------------------------------------------


@pytest.mark.parametrize("fault", ["attempt record", "locked database"])
def test_a_kept_end_keeps_its_own_time(path, monkeypatch, caplog, fault):
    run = short(path, monkeypatch, 1.5)
    held = Reader(path, 20.0, begin="BEGIN EXCLUSIVE")

    def break_it():
        if fault == "attempt record":
            suppress(path, "UPDATE ON next_request_runs")
        else:
            held.hold()

    began = run.deadline - store.RUN_DEADLINE_SECONDS
    complete(path, run, VALID, hooks=[break_it])
    ended_ms = (time.monotonic() - began) * 1000
    ended_at = store.stamp(None)
    held.close()
    repair(path)
    threading.Event().wait(1.5)  # nobody starts a run for a while
    again = Reader(path, 20.0, begin="BEGIN EXCLUSIVE")
    again.hold()
    monkeypatch.setattr(draft, "LOCK_WAIT_MS", 200)
    draft._store_kept_ends(path)  # it fails once more
    again.close()
    assert len(draft._UNSTORED) == 1
    begin(path, EMPTY_CLAIM)
    first = runs(path)[0]
    assert first["latency_ms"] <= ended_ms + 1
    assert first["finished_at"] <= ended_at
    end = audits(path, "run_finished")[0]
    assert end["details"]["latency_ms"] == first["latency_ms"]
    assert end["details"]["occurred_at"] == first["finished_at"]
    assert store.stamp(None) > ended_at  # the record itself was written later
    assert f"latency_ms={first['latency_ms']} " in caplog.text


def test_a_kept_end_without_an_audit_problem_says_when_it_happened(path, monkeypatch):
    run = short(path, monkeypatch, 1.5)
    held = Reader(path, 20.0, begin="BEGIN EXCLUSIVE")
    monkeypatch.setattr(draft, "check_answer", lambda *_: held.hold() or 1 / 0)
    assert complete(path, run, VALID)[0] == "unexpected_error"
    held.close()
    begin(path, EMPTY_CLAIM)
    [end] = details(path, "run_finished")
    first = runs(path)[0]
    assert end["occurred_at"] == first["finished_at"]
    assert end["latency_ms"] == first["latency_ms"]
    assert audit.recover_audit(path) == audit.Recovery()


# The cleanup command ------------------------------------------------------------------------


@pytest.mark.parametrize("arguments", [[], ["--dry-run"]])
def test_the_command_fails_when_the_affected_runs_cannot_be_determined(
    path, monkeypatch, capsys, arguments
):
    """The recovery before it worked."""
    complete(path, begin(path), VALID)
    execute(path, "UPDATE next_request_runs SET started_at = '2025-01-01T00:00:00.000Z'")
    monkeypatch.setenv("LOSS_DESK_DB", str(path))
    real = audit._unfinished
    calls = []

    def fail_the_check(*args, **kwargs):
        calls.append(args)
        if len(calls) > (not arguments):
            raise ValueError(f"synthetic {MARKER}")
        return real(*args, **kwargs)

    monkeypatch.setattr(audit, "_unfinished", fail_the_check)
    assert purge_next_requests.main(arguments) == 1
    out = capsys.readouterr().out
    assert "could not be determined" in out and MARKER not in out
    [kept] = runs(path)
    assert (kept["note_text"] is None) == (not arguments)
    monkeypatch.setattr(audit, "_unfinished", real)
    assert purge_next_requests.main([]) == 0
    assert runs(path) == []
