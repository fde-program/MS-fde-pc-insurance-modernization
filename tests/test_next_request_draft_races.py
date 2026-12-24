"""NR-08 review F3 to F6 and F9: what changes, or waits, at the worst possible moment."""

from __future__ import annotations

import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.auth import COOKIE_NAME, csrf_token
from app.db import connect
from app.domain import Actor, ClaimStatus, Role
from app.main import create_app
from app.modernization import next_request_draft as draft
from app.modernization.bedrock import build_next_request_gateway
from app.repositories import Repositories
from app.seed import seed_database
from app.services.claims import ClaimService
from tests.next_request_access_support import FIRST_ADJUSTER
from tests.next_request_draft_support import (
    ANSWERS,
    DRIVER_CLAIM,
    REASSIGN,
    ROLE_CHANGE,
    THROTTLED,
    VALID,
    WORST_CASE,
    Clock,
    Reader,
    after,
    assert_no_draft,
    attempts,
    audits,
    begin,
    complete,
    execute,
    fresh,
    ledger,
    runs,
    set_partner,
    settings_for,
    switch_on,
)
from tests.next_request_fakes import (
    SETTINGS,
    ScriptedClient,
    isolate_network,
    reply,
    scripted_gateway,
    text_block,
)

HOME_CLAIM = "JVM-CL-260014"  # under review with two verified records
ELI = Actor(FIRST_ADJUSTER, "Eli Brooks", Role.ADJUSTER, "Claims adjuster")


@pytest.fixture(scope="module")
def seeded(tmp_path_factory):
    path = tmp_path_factory.mktemp("seed") / "seeded.db"
    seed_database(path)
    return path


@pytest.fixture
def database(seeded, tmp_path):
    copy = tmp_path / "races.db"
    shutil.copyfile(seeded, copy)
    return copy


@pytest.fixture
def path(database, tmp_path, monkeypatch):
    isolate_network(monkeypatch, tmp_path)
    switch_on(monkeypatch)
    monkeypatch.setattr(draft.time, "sleep", lambda seconds: None)
    return database


@pytest.fixture
def clock(monkeypatch):
    return Clock(monkeypatch)


# F3: the deadline and the commit, in real time ----------------------------------------------


@pytest.mark.parametrize(("deadline_in", "code"), [(2.0, "deadline"), (8.0, "")])
def test_a_reader_that_delays_the_commit(path, monkeypatch, deadline_in, code):
    monkeypatch.setattr(draft, "MIN_ATTEMPT_SECONDS", 0)
    started = time.monotonic()
    run = replace(begin(path), deadline=started + deadline_in)
    reader = Reader(path, 3.0)
    committed = []
    real = draft._save

    def save(*args):
        reader.hold()
        try:
            return real(*args)
        finally:
            committed.append(time.monotonic() - started)

    monkeypatch.setattr(draft, "_save", save)
    found, _ = complete(path, run, VALID)
    returned = time.monotonic() - started
    reader.close()
    assert found == code
    [stored] = runs(path)
    if code:
        assert returned <= deadline_in + 1.0  # the whole operation, not only the save
        draft._store_kept_ends(path)  # the reader was still there at the deadline
        assert_no_draft(path, "deadline")
        assert committed[0] <= deadline_in + 0.25  # it stops waiting at the deadline
    else:
        assert stored["status"] == "DRAFT" and committed[0] >= 2.5
        # The stored latency holds the wait. It counts from 45 s before the deadline.
        waited = stored["latency_ms"] / 1000 - (45 - deadline_in)
        assert waited >= committed[0] - 0.5
    assert attempts(path)[0]["status"] == "ok"  # the real use is stored in any case


def test_time_lost_inside_the_save_counts(path, clock, monkeypatch):
    """The last look at the clock is after all work of the save, directly before its commit."""
    run = begin(path)
    after(monkeypatch, "save_draft", lambda: clock.set_left(run, 0.9))
    assert complete(path, run, VALID)[0] == "deadline"
    assert_no_draft(path, "deadline")


def test_a_run_starts_when_it_gets_the_lock(path):
    """The cooldown and the 90 s count from the real start, not from the request's arrival."""
    with closing(connect(path)) as other, ThreadPoolExecutor(1) as pool:
        other.execute("BEGIN IMMEDIATE")
        waiting = pool.submit(begin, path)
        threading.Event().wait(0.6)  # time.sleep is switched off here
        released = datetime.now(UTC)
        other.rollback()
        waiting.result(10)
    started = datetime.fromisoformat(runs(path)[0]["started_at"])
    assert started >= released - timedelta(milliseconds=2)


def test_a_late_run_does_not_replace_an_older_draft(path, monkeypatch):
    complete(path, begin(path), VALID)
    execute(path, "UPDATE next_request_runs SET started_at = '2026-12-01T00:00:00.000Z'")
    before = runs(path)[0]
    monkeypatch.setattr(draft, "MIN_ATTEMPT_SECONDS", 0)
    run = replace(begin(path), deadline=time.monotonic() + 2.5)
    reader = Reader(path, 4.0)
    assert complete(path, run, VALID, hooks=[reader.hold])[0] == "audit_failed"
    reader.close()
    assert runs(path)[0] == before and before["status"] == "DRAFT"


# F4: creating the client --------------------------------------------------------------------

DURING_SETUP = {
    "role withdrawn": (ROLE_CHANGE, "not_authorized"),
    "reassigned": (REASSIGN, "not_authorized"),
    "conflict": ("UPDATE fnol_submissions SET conflict_count = 1", "stale"),
    "decided": ("UPDATE claims SET status = 'READY_DECISION'", "stale"),
}


def gateway_that(action, *script):
    """The real gateway; ``action`` runs while its client is being created."""
    client = ScriptedClient(fresh(script))

    def factory(region, endpoint_url):
        action()
        return client

    return build_next_request_gateway(SETTINGS, client_factory=factory), client


@pytest.mark.parametrize("change", DURING_SETUP)
def test_a_change_while_the_client_is_created_sends_nothing(path, change):
    set_partner(path, 0)
    sql, code = DURING_SETUP[change]
    run = begin(path)
    gateway, client = gateway_that(lambda: execute(path, sql), VALID)
    assert draft.prepare_draft(path, run, gateway) == code
    assert_no_draft(path, code, calls=0, client=client)
    assert ledger(path) == []


def test_time_lost_while_the_client_is_created_counts(path, clock):
    run = begin(path)
    clock.set_left(run, 25.1)
    gateway, client = gateway_that(lambda: clock.set_left(run, 24.1), VALID)
    assert draft.prepare_draft(path, run, gateway) == "deadline"
    assert_no_draft(path, "deadline", calls=0, client=client)
    assert ledger(path) == []


def test_a_client_that_cannot_be_created_is_not_charged_or_retried(path):
    created = []

    def fail():
        created.append(1)
        raise RuntimeError(f"synthetic {DRIVER_CLAIM}")

    gateway, client = gateway_that(fail, VALID)
    assert draft.prepare_draft(path, begin(path), gateway) == "unexpected_error"
    assert_no_draft(path, "unexpected_error", calls=0, client=client)
    assert ledger(path) == [] and created == [1] and audits(path, "model_call") == []


# F5: a claim that stops being eligible during the run ---------------------------------------


def to_ready_for_decision(path) -> None:
    """The application's own transition, as an adjuster would do it in another tab."""
    ClaimService(Repositories(path)).transition(
        actor=ELI, claim_number=HOME_CLAIM, target=ClaimStatus.READY_DECISION,
        note="Synthetic transition for a test.",
    )  # fmt: skip


INELIGIBLE = {
    "ready for decision": to_ready_for_decision,
    "manual review": lambda path: execute(path, "UPDATE evidence SET category = 'odd'"),
    "facts changed": lambda path: execute(path, "UPDATE evidence SET status = 'REJECTED'"),
}


@pytest.mark.parametrize("change", INELIGIBLE)
def test_a_claim_that_became_ineligible_before_the_tools(path, change):
    run = begin(path, HOME_CLAIM)
    INELIGIBLE[change](path)
    code, client = complete(path, run, VALID)
    assert code == "stale" and ledger(path) == []
    assert_no_draft(path, "stale", calls=0, client=client)


@pytest.mark.parametrize("change", INELIGIBLE)
@pytest.mark.parametrize(
    ("step", "call", "calls", "charges"),
    [("run_tools", 1, 0, 0), ("charge_attempt", 1, 0, 1), (None, 1, 1, 1),
     ("charge_attempt", 2, 1, 2)],
    ids=["after the tools", "first charge", "first call", "second charge"],
)  # fmt: skip
def test_no_attempt_starts_on_an_ineligible_claim(
    path, monkeypatch, change, step, call, calls, charges
):
    run = begin(path, HOME_CLAIM)
    hooks = []
    if step:
        after(monkeypatch, step, lambda: INELIGIBLE[change](path), call=call)
    else:
        hooks = [lambda: INELIGIBLE[change](path)]
    code, client = complete(path, run, THROTTLED, VALID, hooks=hooks)
    assert code == "stale"
    assert_no_draft(path, "stale", calls=calls, client=client)
    assert ledger(path) == ([(charges * WORST_CASE, charges)] if charges else [])


@pytest.mark.parametrize("when", ["before", "retry"])
def test_a_line_that_is_no_longer_offered_or_switched_on_is_not_sent(path, monkeypatch, when):
    """Neither change alters the fingerprint, so the selection itself is checked."""
    title = "UPDATE evidence SET title = 'Witness statement'"
    for change in (lambda: execute(path, title), lambda: switch_on(monkeypatch, "B2")):
        execute(path, "UPDATE evidence SET title = 'Driver statement' WHERE category='statement'")
        execute(path, "UPDATE next_request_runs SET started_at = '2026-12-01T00:00:00.000Z'")
        switch_on(monkeypatch)
        run = begin(path, line_id="A")
        good = reply(text_block(ANSWERS["A"]))
        if when == "before":
            change()
            code, client = complete(path, run, good)
        else:
            code, client = complete(path, run, THROTTLED, good, hooks=[change])
        assert code == "stale"
        assert_no_draft(path, "stale", calls=0 if when == "before" else 1, client=client)


# F9: every safeguard holds for the retry too ------------------------------------------------

ON_RETRY = {
    "role": (0, lambda path: execute(path, ROLE_CHANGE), "not_authorized"),
    "assignment": (0, lambda path: execute(path, REASSIGN), "not_authorized"),
    "conflict": (
        0, lambda path: execute(path, "UPDATE fnol_submissions SET conflict_count = 1"), "stale",
    ),
    "reason only": (
        1, lambda path: execute(path, "UPDATE fnol_submissions SET conflict_count = -1"), "stale",
    ),
}  # fmt: skip


@pytest.mark.parametrize("change", ON_RETRY)
def test_a_change_during_the_second_charge_stops_the_retry(path, monkeypatch, change):
    count, action, code = ON_RETRY[change]
    set_partner(path, count)
    run = begin(path)
    after(monkeypatch, "charge_attempt", lambda: action(path), call=2)
    found, client = complete(path, run, THROTTLED, VALID)
    assert found == code
    assert_no_draft(path, code, calls=1, client=client)
    assert ledger(path) == [(2 * WORST_CASE, 2)]
    assert [item["status"] for item in attempts(path)] == ["throttled", "not_sent"]
    assert len(audits(path, "model_call")) == 1


@pytest.mark.parametrize("change", ON_RETRY)
def test_a_change_during_the_first_call_or_the_wait_stops_the_retry(path, change):
    count, action, code = ON_RETRY[change]
    set_partner(path, count)
    run = begin(path)
    found, client = complete(path, run, THROTTLED, VALID, hooks=[lambda: action(path)])
    assert found == code and ledger(path) == [(WORST_CASE, 1)]
    assert_no_draft(path, code, calls=1, client=client)


def test_a_second_charge_that_took_too_long_stops_the_retry(path, clock, monkeypatch):
    run = begin(path)
    after(monkeypatch, "charge_attempt", lambda: clock.set_left(run, 24.9), call=2)
    code, client = complete(path, run, THROTTLED, VALID)
    assert code == "deadline"
    assert_no_draft(path, code, calls=1, client=client)
    assert attempts(path)[1]["status"] == "not_sent"


@pytest.mark.parametrize("change", ON_RETRY)
def test_a_change_during_the_second_call_prevents_the_draft(path, change):
    count, action, code = ON_RETRY[change]
    set_partner(path, count)
    run = begin(path)
    hooks = [None, lambda: action(path)]
    found, client = complete(path, run, THROTTLED, VALID, hooks=hooks)
    assert found == code
    assert_no_draft(path, code, calls=2, client=client)
    assert [item["status"] for item in attempts(path)] == ["throttled", "ok"]


# F6: requests at the same moment ------------------------------------------------------------


@pytest.fixture
def servers(database):
    """Four applications on one database, like four server processes, with their models.

    Name this before ``path``: starting them needs a local socket.
    """
    with ExitStack() as stack:
        started = []
        for _ in range(4):
            app = create_app(replace(settings_for(database), seed_on_start=False))
            client = stack.enter_context(TestClient(app))
            app.state.next_request_gateway, model = scripted_gateway(*[VALID] * 4)
            client.cookies.set(COOKIE_NAME, FIRST_ADJUSTER)
            started.append((client, model))
        yield started


def post(client, line="B1") -> str:
    data = {"csrf": csrf_token("test-only-secret", FIRST_ADJUSTER), "line": line}
    url = f"/claims/{DRIVER_CLAIM}/next-request"
    return client.post(url, data=data, follow_redirects=False).headers["location"]


def test_the_cooldown_holds_across_application_instances(servers, path):
    (first, one), (second, two) = servers[:2]
    assert "notice=" in post(first)
    assert "Please%20wait" in post(second)
    assert len(one.calls) + len(two.calls) == 1 and len(runs(path)) == 1
    execute(path, "UPDATE next_request_runs SET started_at = '2026-12-01T00:00:00.000Z'")
    assert "notice=" in post(second)


@pytest.mark.parametrize("refused_first", [False, True])
def test_simultaneous_requests_start_one_run(servers, path, monkeypatch, refused_first):
    """All requests pass the guard before the first starts; each starts after the last ended."""
    barrier, turn = threading.Barrier(4), threading.Lock()
    real_begin, real_prepare = draft.begin_run, draft.prepare_draft
    holding = threading.local()

    def begin_in_turn(*args, **kwargs):
        barrier.wait(10)
        turn.acquire()
        holding.now = True
        try:
            return real_begin(*args, **kwargs)
        except BaseException:
            holding.now = False
            turn.release()
            raise

    def prepare_in_turn(*args, **kwargs):
        try:
            return real_prepare(*args, **kwargs)
        finally:
            if holding.now:
                turn.release()

    monkeypatch.setattr(draft, "begin_run", begin_in_turn)
    monkeypatch.setattr(draft, "prepare_draft", prepare_in_turn)
    lines = ["Z9" if refused_first and not number else "B1" for number in range(4)]
    with ThreadPoolExecutor(4) as pool:
        answers = list(pool.map(post, [client for client, _ in servers], lines))
    assert sum("notice=" in answer for answer in answers) == 1
    assert sum("Please%20wait" in answer for answer in answers) == (2 if refused_first else 3)
    assert [run["status"] for run in runs(path)] == ["DRAFT"]
    assert ledger(path) == [(WORST_CASE, 1)]
    assert sum(len(model.calls) for _, model in servers) == 1


def test_a_database_that_is_held_for_reading_only_delays_nothing_else(path):
    """No draft connection stays open after a run."""
    complete(path, begin(path), VALID)
    with closing(connect(path)) as connection:
        connection.execute("PRAGMA busy_timeout = 0")
        connection.execute("BEGIN EXCLUSIVE")
        connection.rollback()
