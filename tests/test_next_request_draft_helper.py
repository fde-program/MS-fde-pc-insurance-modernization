"""The life of the thread that calls the gateway: when it may start, what it holds, how its
result meets the request's own end, and that it ends (NR-08). Synthetic claims, temporary
databases, a scripted model. Threads are stopped at named points, not by chance."""

from __future__ import annotations

import gc
import json
import random
import shutil
import sqlite3
import threading
import time
from contextlib import closing
from dataclasses import replace

import pytest

from app.db import connect
from app.domain import Actor, ClaimStatus, Role
from app.modernization import next_request_audit as audit
from app.modernization import next_request_draft as draft
from app.modernization import next_request_store as store
from app.modernization.contracts import ModelRequest, ModelResult
from app.repositories import Repositories
from app.seed import seed_database
from app.services.claims import ClaimService
from tests.next_request_access_support import FIRST_ADJUSTER
from tests.next_request_draft_support import (
    ANSWERS,
    CLAIM_REF,
    DRIVER_CLAIM,
    EMPTY_CLAIM,
    REASSIGN,
    ROLE_CHANGE,
    VALID,
    WORST_CASE,
    Clock,
    Reader,
    attempts,
    audits,
    begin,
    everything,
    execute,
    fresh,
    ledger,
    provider_error,
    runs,
    set_partner,
    switch_on,
)
from tests.next_request_fakes import (
    isolate_network,
    reply,
    scripted_gateway,
    text_block,
    tool_block,
)

HOME_CLAIM = "JVM-CL-260014"  # under review with two verified records
ELI = Actor(FIRST_ADJUSTER, "Eli Brooks", Role.ADJUSTER, "Claims adjuster")
CONFLICTS = "UPDATE fnol_submissions SET conflict_count = {}"
MARKER = "synthetic private words of the model"
FREE_TEXT = reply(text_block(MARKER))
TOOL_REQUEST = reply(text_block(ANSWERS["B1"]), tool_block())
CALL_THREAD = "next-request-call"
REAL_THREAD = threading.Thread


def throttled():
    """A new error each time: a shared one keeps the frames, and so the prompt, of its calls."""
    return provider_error("ThrottlingException")


def helpers() -> list[threading.Thread]:
    return [thread for thread in threading.enumerate() if thread.name == CALL_THREAD]


def join_helpers() -> None:
    for thread in helpers():
        thread.join(20)
    assert helpers() == []


def pause(seconds: float) -> None:
    threading.Event().wait(seconds)


@pytest.fixture(scope="module")
def seeded(tmp_path_factory):
    path = tmp_path_factory.mktemp("seed") / "seeded.db"
    seed_database(path)
    return path


@pytest.fixture
def path(seeded, tmp_path, monkeypatch):
    isolate_network(monkeypatch, tmp_path)
    switch_on(monkeypatch)
    monkeypatch.setattr(draft, "RETRY_WAIT_SECONDS", (0.0, 0.0))
    monkeypatch.setattr(draft, "_UNSTORED", {})
    _OLDER[:] = model_objects()
    copy = tmp_path / "helper.db"
    shutil.copyfile(seeded, copy)
    yield copy
    while _GATEWAYS:  # also after a failed test, or its thread would disturb the next one
        _GATEWAYS.pop().release.set()
    join_helpers()  # every test: no thread stays behind


_GATEWAYS: list[Gateway] = []  # of the current test
_OLDER: list[ModelRequest | ModelResult] = []  # what was there before the current test


class Gateway:
    """The real gateway over a scripted client. ``held`` calls wait for ``release``."""

    def __init__(self, *script, held=()) -> None:
        _GATEWAYS.append(self)
        self.real, self.client = scripted_gateway(*fresh(script))
        self.held = held
        self.prepared = self.calls = 0
        self.entered, self.release = threading.Event(), threading.Event()

    def prepare(self) -> str:
        self.prepared += 1
        return self.real.prepare()

    def complete(self, request):
        self.calls += 1
        if self.calls in self.held:
            self.entered.set()
            assert self.release.wait(60)
        return self.real.complete(request)


@pytest.fixture
def scheduler(monkeypatch):
    """The operating system lets the chosen helper threads wait before they run at all."""

    class Scheduler:
        late: tuple[int, ...] = ()
        count = 0
        waiting, run = threading.Event(), threading.Event()

    state = Scheduler()

    class Thread(REAL_THREAD):
        def run(self) -> None:
            if self.name == CALL_THREAD:
                state.count += 1
                if state.count in state.late:
                    state.waiting.set()
                    assert state.run.wait(60)
            super().run()

    state.waiting.clear()
    state.run.clear()
    monkeypatch.setattr(threading, "Thread", Thread)
    yield state
    state.run.set()


def finish(path, run, gateway) -> str:
    return draft.prepare_draft(path, run, gateway, claim_ref=CLAIM_REF)


def short(path, monkeypatch, seconds=2.0):
    """A run with little time left, for the cases that are not about the 25 s minimum."""
    monkeypatch.setattr(draft, "MIN_ATTEMPT_SECONDS", 0)
    return replace(begin(path), deadline=time.monotonic() + seconds)


def details(path, action) -> list[dict]:
    return [row["details"] for row in audits(path, action)]


def model_objects() -> list[ModelRequest | ModelResult]:
    gc.collect()
    return [item for item in gc.get_objects() if isinstance(item, ModelRequest | ModelResult)]


def in_memory() -> tuple[int, int]:
    """Prompts, and model results that still hold the model's words, made by this test.

    Other test files keep some of their own for as long as the process lives.
    """
    older = {id(item) for item in _OLDER}  # still held there, so no new object has their ID
    found = [item for item in model_objects() if id(item) not in older]
    answers = [item for item in found if isinstance(item, ModelResult) and item.output_text]
    return sum(isinstance(item, ModelRequest) for item in found), len(answers)


def assert_settled(path, status, code) -> None:
    """The first run is over, its newest records say what its row says, and nothing is left."""
    first = runs(path)[0]
    assert (first["status"], first["failure_code"]) == ("NO_DRAFT", code)
    assert first["note_text"] is None
    stored = json.loads(first["attempts_json"])
    assert stored[-1]["status"] == status
    mine = [item for item in audits(path) if item["details"]["run_id"] == first["run_id"]]
    calls = [item["details"] for item in mine if item["action"] == "next_request.model_call"]
    ends = [item["details"] for item in mine if item["action"] == "next_request.run_finished"]
    stops = [item for item in mine if item["action"] == "next_request.security_stop"]
    if status == "not_sent":
        assert len(calls) == len(stored) - 1
    else:
        assert calls[-1]["status"] == status
        assert calls[-1]["input_tokens"] == stored[-1]["input_tokens"]
        # Each result once: at most the unknown one and the one that replaces it.
        assert len(calls) == len({(item["attempt"], item["status"]) for item in calls})
    assert ends[-1]["failure_code"] == code and ends[-1]["latency_ms"] == first["latency_ms"]
    assert len(stops) == (code == "security_stop")
    assert ledger(path)[0] == (WORST_CASE * len(stored), len(stored))
    assert draft._UNSTORED == {} and audit.recover_audit(path) == audit.Recovery()


# B1: a thread that is scheduled late --------------------------------------------------------


@pytest.mark.parametrize("attempt", [1, 2])
def test_a_call_that_never_started_is_called_off_for_good(path, scheduler, attempt):
    """With the normal limits: the request does not even wait for the 44th second."""
    assert (store.RUN_DEADLINE_SECONDS, draft.MIN_ATTEMPT_SECONDS) == (45, 25)
    run = replace(begin(path), deadline=time.monotonic() + 26.0)
    scheduler.late = (1 + attempt,)  # the first thread creates the client
    gateway = Gateway(*[throttled(), VALID][2 - attempt :])
    assert finish(path, run, gateway) == "deadline"
    assert scheduler.waiting.is_set()
    assert -25.0 <= time.monotonic() - run.deadline < -24.0
    assert gateway.calls == attempt - 1
    last = attempts(path)[-1]
    assert (last["status"], last["input_tokens"], last["estimated_cost_usd"]) == ("not_sent", 0, 0)
    assert len(details(path, "model_call")) == attempt - 1  # none for a call that was not made
    assert_settled(path, "not_sent", "deadline")
    assert in_memory()[0] == 0  # the prompt is gone although the thread never ran
    before = everything(path)
    scheduler.run.set()
    join_helpers()
    assert gateway.calls == attempt - 1 and everything(path) == before


@pytest.mark.parametrize(("left", "code"), [(25.0, ""), (24.999, "deadline"), (-0.6, "deadline")])
def test_the_thread_looks_at_the_clock_itself(path, monkeypatch, scheduler, left, code):
    """The request still waits: only the thread can notice."""
    run = begin(path)
    clock = Clock(monkeypatch)
    run = replace(run, deadline=clock.now + 45)
    scheduler.late = (2,)
    gateway = Gateway(VALID)
    found, steps = [], []

    class Step(draft._Step):
        def result(self, latest):
            steps.append(self)
            return super().result(latest)

    monkeypatch.setattr(draft, "_Step", Step)
    request = REAL_THREAD(target=lambda: found.append(finish(path, run, gateway)))
    request.start()
    assert scheduler.waiting.wait(10)
    while len(steps) < 2 or not steps[1]._changed._waiters:  # until the request waits
        pause(0.01)
    clock.now = run.deadline - left
    scheduler.run.set()
    request.join(10)
    assert found == [code]
    assert gateway.calls == (code == "") and ledger(path) == [(WORST_CASE, 1)]
    if code:
        assert_settled(path, "not_sent", "deadline")


def test_a_client_is_not_created_after_the_request_gave_up(path, scheduler):
    run = replace(begin(path), deadline=time.monotonic() + 25.5)
    scheduler.late = (1,)
    gateway = Gateway(VALID)
    assert finish(path, run, gateway) == "deadline"
    scheduler.run.set()
    join_helpers()
    assert gateway.prepared == gateway.calls == 0
    assert ledger(path) == [] and attempts(path) == []


def test_a_step_starts_or_is_called_off_and_ends_in_one_place():
    """Both sides at the same moment, many times: never both, never neither."""
    chance = random.Random(8)  # noqa: S311 - only varies the timing
    seen = set()
    for _ in range(400):
        ran, late = [], []

        wait = chance.choice([0, 0, 0.001, 0.002])

        def work(ran=ran, wait=wait):
            ran.append(1)
            pause(wait)
            return "outcome"

        now = time.monotonic()
        start_by = now + chance.choice([-0.001, 0, 0.0001, 0.0003, 0.002])
        step = draft._Step(work, start_by, lambda outcome, late=late: lambda: late.append(outcome))
        try:
            got = [step.result(start_by + chance.choice([0, 0.001, 0.002]))]
        except draft._Stop:
            got = []
        started = step.started
        join_helpers()
        assert len(ran) == started == step.started
        assert len(got) + len(late) == started
        seen.add((started, bool(got)))
    assert seen == {(True, True), (True, False), (False, False)}


# B4: a claim that changes before the thread is scheduled --------------------------------------


def to_ready_for_decision(path) -> None:
    """The application's own transition, as an adjuster would do it in another tab."""
    ClaimService(Repositories(path)).transition(
        actor=ELI, claim_number=HOME_CLAIM, target=ClaimStatus.READY_DECISION,
        note="Synthetic transition for a test.",
    )  # fmt: skip


def sql(statement):
    return lambda path: execute(path, statement)


# name: (claim, partner conflicts at the start or None, change, expected code)
CHANGES = {
    "ready for decision": (HOME_CLAIM, None, to_ready_for_decision, "stale"),
    "evidence changed": (HOME_CLAIM, None, sql("UPDATE evidence SET status = 'REJECTED'"), "stale"),
    "reassigned": (DRIVER_CLAIM, None, sql(REASSIGN), "not_authorized"),
    "role changed": (DRIVER_CLAIM, None, sql(ROLE_CHANGE), "not_authorized"),
    "flag raised": (DRIVER_CLAIM, 0, sql(CONFLICTS.format("1")), "stale"),
    "flag reason": (DRIVER_CLAIM, 1, sql(CONFLICTS.format("'many'")), "stale"),
    "flag cleared": (DRIVER_CLAIM, 1, sql(CONFLICTS.format("0")), "stale"),
    "line switched off": (DRIVER_CLAIM, None, None, "stale"),
    "nothing": (DRIVER_CLAIM, 1, lambda path: None, ""),
}


def held_back(path, scheduler, attempt, *, claim=DRIVER_CLAIM, left=None):
    """A charged attempt whose thread waits for the operating system. The request goes on."""
    run = begin(path, claim)
    if left:
        run = replace(run, deadline=time.monotonic() + left)
    scheduler.late = (1 + attempt,)  # the first thread creates the client
    gateway, found = Gateway(*[throttled(), VALID][2 - attempt :]), []
    request = REAL_THREAD(target=lambda: found.append(finish(path, run, gateway)))
    request.start()
    assert scheduler.waiting.wait(10)
    assert ledger(path) == [(attempt * WORST_CASE, attempt)] and gateway.calls == attempt - 1

    def go_on() -> str:
        scheduler.run.set()
        request.join(20)
        join_helpers()
        return found[0]

    return gateway, go_on


def assert_not_sent(path, gateway, attempt, code) -> None:
    """Charged, but never sent: the gateway was not entered for this attempt."""
    assert gateway.calls == len(gateway.client.calls) == attempt - 1
    stored = attempts(path)
    assert len(stored) == attempt
    last = stored[-1]
    assert (last["status"], last["input_tokens"], last["estimated_cost_usd"]) == ("not_sent", 0, 0)
    assert_settled(path, "not_sent", code)
    assert in_memory() == (0, 0)


@pytest.mark.parametrize("attempt", [1, 2])
@pytest.mark.parametrize("change", CHANGES)
def test_a_change_before_the_thread_runs_sends_nothing(
    path, monkeypatch, scheduler, change, attempt
):
    """After both charge and scheduling, with more than 40 s left: only the thread can notice."""
    claim, conflicts, action, code = CHANGES[change]
    if conflicts is not None:
        set_partner(path, conflicts)
    gateway, go_on = held_back(path, scheduler, attempt, claim=claim)
    action(path) if action else switch_on(monkeypatch, "A")
    assert go_on() == code
    if code:
        assert_not_sent(path, gateway, attempt, code)
    else:
        assert gateway.calls == attempt and runs(path)[0]["status"] == "DRAFT"
        assert ledger(path) == [(attempt * WORST_CASE, attempt)]


@pytest.mark.parametrize("attempt", [1, 2])
def test_a_change_committed_while_the_thread_waits_for_the_database(path, scheduler, attempt):
    gateway, go_on = held_back(path, scheduler, attempt)
    with closing(connect(path)) as writer:
        writer.execute("BEGIN EXCLUSIVE")
        writer.execute(REASSIGN)
        scheduler.run.set()
        pause(0.5)
        assert gateway.calls == attempt - 1 and len(helpers()) == 1
        writer.commit()
    assert go_on() == "not_authorized"
    assert_not_sent(path, gateway, attempt, "not_authorized")


@pytest.mark.parametrize("attempt", [1, 2])
def test_no_call_after_the_thread_waited_too_long_for_the_database(path, scheduler, attempt):
    """The request gives up at 25 s; the thread, still at its check, never starts the call."""
    gateway, go_on = held_back(path, scheduler, attempt, left=27.0)
    held = Reader(path, 3.5, begin="BEGIN EXCLUSIVE")
    held.hold()
    code = go_on()
    held.close()
    assert code == "deadline"
    assert_not_sent(path, gateway, attempt, "deadline")


@pytest.mark.parametrize("attempt", [1, 2])
@pytest.mark.parametrize("problem", ["time", "error"])
def test_the_threads_own_check_decides(path, monkeypatch, scheduler, attempt, problem):
    """Its reads take the last seconds, or fail, while the request still waits."""
    clock = Clock(monkeypatch)
    real = draft._require_eligible
    gateway, go_on = held_back(path, scheduler, attempt)

    def wrapped(connection, run):
        real(connection, run)
        if threading.current_thread().name == CALL_THREAD:
            if problem == "error":
                raise sqlite3.OperationalError("synthetic")
            clock.set_left(run, 24.9)

    monkeypatch.setattr(draft, "_require_eligible", wrapped)
    code = "deadline" if problem == "time" else "database_error"
    assert go_on() == code
    assert_not_sent(path, gateway, attempt, code)


@pytest.mark.parametrize("attempt", [1, 2])
def test_no_transaction_is_open_during_the_call(path, attempt):
    gateway = Gateway(*[throttled(), VALID][2 - attempt :], held=(attempt,))
    run, found = begin(path), []
    request = REAL_THREAD(target=lambda: found.append(finish(path, run, gateway)))
    request.start()
    assert gateway.entered.wait(10)
    with closing(sqlite3.connect(path, timeout=0)) as other:
        other.execute("BEGIN EXCLUSIVE")  # refused while anyone reads or writes
        other.rollback()
    gateway.release.set()
    request.join(20)
    assert found == [""]


# B3: what the thread holds ------------------------------------------------------------------


def test_only_codes_wait_for_the_database(path, monkeypatch):
    """The provider has answered, the request is over, the database is locked."""
    run = short(path, monkeypatch)
    gateway = Gateway(FREE_TEXT, held=(1,))
    assert finish(path, run, gateway) == "deadline"
    assert in_memory() == (1, 0)  # a call under way needs its prompt
    held = Reader(path, 30.0, begin="BEGIN EXCLUSIVE")
    held.hold()
    storing = threading.Event()
    real = draft._end_without_draft
    monkeypatch.setattr(draft, "_end_without_draft", lambda *a, **k: storing.set() or real(*a, **k))
    gateway.release.set()
    assert storing.wait(10)
    pause(0.3)
    assert len(helpers()) == 1 and in_memory() == (0, 0)
    held.close()
    join_helpers()
    assert_settled(path, "ok", "deadline")


def test_only_codes_wait_for_the_request(path, monkeypatch):
    """The answer comes while the request still stores its own end."""
    run = short(path, monkeypatch)
    gateway = Gateway(FREE_TEXT, held=(1,))
    real, prompts = draft._end_without_draft, []

    def wrapped(*args, **kwargs):
        if threading.current_thread().name != CALL_THREAD:
            gateway.release.set()
            pause(0.3)
            [helper] = helpers()
            prompts.append(in_memory())
            assert helper.is_alive()
        return real(*args, **kwargs)

    monkeypatch.setattr(draft, "_end_without_draft", wrapped)
    assert finish(path, run, gateway) == "deadline"
    join_helpers()
    # The request is not over and may hold its own prompt. The answer is gone already.
    assert prompts == [(1, 0)] and in_memory() == (0, 0)
    assert_settled(path, "ok", "deadline")


@pytest.mark.parametrize("raw", [VALID, TOOL_REQUEST, FREE_TEXT, None])
def test_nothing_is_held_after_an_answer_in_time(path, raw):
    finish(path, begin(path), Gateway(raw) if raw else Gateway(throttled(), VALID))
    join_helpers()
    assert in_memory() == (0, 0)


# M1 and the orderings of the request's end, a late answer and a kept end ---------------------


def test_the_latency_is_the_requests_when_both_wait_for_the_database(path, monkeypatch):
    """The answer comes after the request began to store its end and before it gives up."""
    run = short(path, monkeypatch, 2.0)
    began = run.deadline - store.RUN_DEADLINE_SECONDS
    gateway = Gateway(TOOL_REQUEST, held=(1,))
    held = Reader(path, 30.0, begin="BEGIN EXCLUSIVE")
    real = draft._end_without_draft

    def wrapped(*args, **kwargs):
        if not held.used:
            held.hold()
            gateway.release.set()
            pause(0.2)
        return real(*args, **kwargs)

    monkeypatch.setattr(draft, "_end_without_draft", wrapped)
    assert finish(path, run, gateway) == "deadline"
    took_ms = (time.monotonic() - began) * 1000
    over = store.stamp(None)
    assert time.monotonic() < run.deadline + 0.5
    pause(1.5)
    held.close()
    join_helpers()
    first = runs(path)[0]
    assert took_ms - 500 < first["latency_ms"] <= took_ms + 1
    assert first["finished_at"] <= over
    end = details(path, "run_finished")[-1]
    assert (end["latency_ms"], end["occurred_at"]) == (first["latency_ms"], first["finished_at"])
    assert_settled(path, "unexpected_tool_request", "security_stop")


def kept(path, monkeypatch, gateway):
    """A request that is over, whose end is kept, while the provider still works."""
    run = short(path, monkeypatch)
    held = Reader(path, 30.0, begin="BEGIN EXCLUSIVE")
    real = draft._end_without_draft
    monkeypatch.setattr(
        draft, "_end_without_draft", lambda *a, **k: held.used or held.hold() or real(*a, **k)
    )
    assert finish(path, run, gateway) == "deadline"
    monkeypatch.setattr(draft, "_end_without_draft", real)
    held.close()
    [(*_, progress)] = draft._UNSTORED.values()
    return progress.ended[1]


@pytest.mark.parametrize("first", ["late answer", "kept end"])
def test_a_late_answer_and_a_new_start_store_the_end_once(path, monkeypatch, first):
    """One is stopped just before it stores the end; then the other one comes."""
    gateway = Gateway(TOOL_REQUEST, held=(1,))
    latency_ms = kept(path, monkeypatch, gateway)
    real = draft._store_end
    inside, go_on = threading.Event(), threading.Event()

    def wrapped(*args, **kwargs):
        if not inside.is_set():
            inside.set()
            assert go_on.wait(20)
        return real(*args, **kwargs)

    monkeypatch.setattr(draft, "_store_end", wrapped)
    starter = REAL_THREAD(target=draft._store_kept_ends, args=(path,))
    if first == "late answer":
        gateway.release.set()
        assert inside.wait(10)
        starter.start()
        starter.join(5)
        assert not starter.is_alive()  # a new run does not wait for it
    else:
        starter.start()
        assert inside.wait(10)
        gateway.release.set()
        pause(0.3)
        assert len(helpers()) == 1
    go_on.set()
    starter.join(20)
    join_helpers()
    assert runs(path)[0]["latency_ms"] == latency_ms
    assert_settled(path, "unexpected_tool_request", "security_stop")


def test_a_new_start_does_not_wait_for_an_end_that_is_in_work(path, monkeypatch):
    gateway = Gateway(VALID, held=(1,))
    kept(path, monkeypatch, gateway)
    [(*_, progress)] = draft._UNSTORED.values()
    with progress.lock:
        starter = REAL_THREAD(target=draft._store_kept_ends, args=(path,), daemon=True)
        starter.start()
        starter.join(5)
        assert not starter.is_alive()
        assert len(draft._UNSTORED) == 1 and runs(path)[0]["status"] == "RUNNING"
    draft._store_kept_ends(path)  # the lock is free again after each use
    draft._store_kept_ends(path)
    assert not progress.lock.locked()
    assert_settled(path, "outcome_unknown", "deadline")
    gateway.release.set()


@pytest.mark.parametrize("answered", [True, False])
def test_the_recovery_does_not_lose_the_requests_time(path, monkeypatch, answered):
    """Another process closes the run while its end waits in this one."""
    gateway = Gateway(TOOL_REQUEST, held=(1,))
    latency_ms = kept(path, monkeypatch, gateway)
    [(*_, progress)] = draft._UNSTORED.values()
    execute(path, "UPDATE next_request_runs SET started_at = '2026-01-01T00:00:00.000Z'")
    assert audit.recover_audit(path).closed == 1
    assert runs(path)[0]["latency_ms"] is None
    if answered:
        gateway.release.set()
        join_helpers()
    draft._store_kept_ends(path)
    first = runs(path)[0]
    assert first["latency_ms"] == latency_ms
    assert first["finished_at"] == store.stamp(progress.ended[0])
    if answered:
        assert_settled(path, "unexpected_tool_request", "security_stop")
    else:
        assert_settled(path, "outcome_unknown", "deadline")
        gateway.release.set()


def test_a_late_answer_that_must_be_kept_too_keeps_the_time(path, monkeypatch):
    gateway = Gateway(TOOL_REQUEST, held=(1,))
    latency_ms = kept(path, monkeypatch, gateway)
    monkeypatch.setattr(store, "MOST_WAIT_MS", 200)
    held = Reader(path, 30.0, begin="BEGIN EXCLUSIVE")
    held.hold()
    gateway.release.set()
    join_helpers()
    assert len(draft._UNSTORED) == 1 and in_memory() == (0, 0)
    held.close()
    monkeypatch.setattr(store, "MOST_WAIT_MS", 10_000)
    pause(0.5)
    begin(path, EMPTY_CLAIM)
    first = runs(path)[0]
    assert first["latency_ms"] == latency_ms
    assert json.loads(first["attempts_json"])[0]["input_tokens"] == 300
    assert draft._UNSTORED == {} and len(details(path, "security_stop")) == 1


@pytest.mark.parametrize("is_kept", [False, True])
def test_late_answer_recovery_and_new_start_at_once(path, monkeypatch, is_kept):
    """Whatever comes first, the result counts once and the run stays over."""
    gateway = Gateway(TOOL_REQUEST, held=(1,))
    if is_kept:
        kept(path, monkeypatch, gateway)
    else:
        assert finish(path, short(path, monkeypatch), gateway) == "deadline"
    # Old enough for the recovery to close it.
    execute(path, "UPDATE next_request_runs SET started_at = '2026-01-01T00:00:00.000Z'")
    barrier = threading.Barrier(4)

    def at_once(action):
        barrier.wait()
        action()

    actions = [
        lambda: audit.recover_audit(path),
        lambda: draft._store_kept_ends(path),
        lambda: begin(path, EMPTY_CLAIM),
        gateway.release.set,
    ]
    threads = [REAL_THREAD(target=at_once, args=(action,)) for action in actions]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    join_helpers()
    audit.recover_audit(path)
    assert_settled(path, "unexpected_tool_request", "security_stop")


def test_a_late_answer_of_the_retry_counts_once(path, monkeypatch):
    gateway = Gateway(throttled(), TOOL_REQUEST, held=(2,))
    assert finish(path, short(path, monkeypatch), gateway) == "deadline"
    assert gateway.entered.is_set()
    gateway.release.set()
    join_helpers()
    assert [item["status"] for item in attempts(path)] == ["throttled", "unexpected_tool_request"]
    assert_settled(path, "unexpected_tool_request", "security_stop")


# The end of the thread ----------------------------------------------------------------------


@pytest.mark.parametrize("late", [False, True])
def test_an_error_of_the_gateway_ends_the_thread_and_counts(path, monkeypatch, late):
    gateway = Gateway(held=(1,))

    def complete(request):
        raise RuntimeError(MARKER)

    monkeypatch.setattr(gateway.real, "complete", complete)
    if not late:
        gateway.release.set()
    code = finish(path, short(path, monkeypatch), gateway)
    assert code == ("deadline" if late else "unexpected_error")
    gateway.release.set()
    join_helpers()
    assert_settled(path, "unexpected_error", code)
    assert MARKER.encode() not in path.read_bytes()


def test_a_thread_that_is_stopped_leaves_the_outcome_unknown(path, monkeypatch):
    gateway = Gateway(held=(1,))

    def complete(request):
        raise SystemExit(MARKER)

    monkeypatch.setattr(gateway.real, "complete", complete)
    assert finish(path, short(path, monkeypatch), gateway) == "deadline"
    gateway.release.set()
    join_helpers()
    assert_settled(path, "outcome_unknown", "deadline")


def test_a_late_result_that_cannot_be_stored_does_not_keep_its_thread(path, monkeypatch):
    """The thread stops waiting for the database; its codes wait in memory."""
    gateway = Gateway(VALID, held=(1,))
    assert finish(path, short(path, monkeypatch), gateway) == "deadline"
    before = runs(path)[0]
    monkeypatch.setattr(store, "MOST_WAIT_MS", 300)
    held = Reader(path, 30.0, begin="BEGIN EXCLUSIVE")
    held.hold()
    started = time.monotonic()
    gateway.release.set()
    join_helpers()
    assert time.monotonic() - started < 5
    held.close()
    begin(path, EMPTY_CLAIM)
    first = runs(path)[0]  # the request had stored its end and its time itself
    assert (first["latency_ms"], first["finished_at"]) == (
        before["latency_ms"], before["finished_at"],
    )  # fmt: skip
    assert_settled(path, "ok", "deadline")
