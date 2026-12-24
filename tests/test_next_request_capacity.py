"""How many next-request drafts one server process prepares at the same time.

A draft holds its request thread for up to 45 s, so without a limit many drafts at once would
leave no thread for the other pages (review of PR 36). Every draft here has a scripted model.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from urllib.parse import parse_qs, urlsplit

import pytest
from botocore.exceptions import ReadTimeoutError

from app.auth import csrf_token
from app.config import MAX_DRAFTS_VARIABLE, Settings
from app.main import create_app
from app.modernization import next_request_draft as draft
from app.modernization.next_request_access import ClaimAccess, Denial
from tests.conftest import choose_role
from tests.next_request_access_support import FIRST_ADJUSTER
from tests.next_request_draft_support import (
    DRIVER_CLAIM,
    EMPTY_CLAIM,
    THROTTLED,
    VALID,
    audits,
    fresh,
    ledger,
    runs,
    settings_for,
    switch_on,
)
from tests.next_request_fakes import isolate_network, scripted_gateway

BUSY = ("error", "AI drafting is busy. Please try again shortly.")
SAVED = ("notice", draft.DRAFT_SAVED_MESSAGE)
THIRD_CLAIM = "JVM-CL-260014"
WAIT = 20  # seconds; only a broken test waits this long


@pytest.fixture
def path(app):
    return app.state.settings.database_path


@pytest.fixture
def adjuster(app, path, client, monkeypatch, tmp_path):
    """The assigned adjuster. Every line is switched on, in this test only."""
    isolate_network(monkeypatch, tmp_path)
    monkeypatch.setattr(draft.time, "sleep", lambda seconds: None)
    switch_on(monkeypatch)
    app.state.settings = settings_for(path)
    choose_role(client, FIRST_ADJUSTER)
    return client


def script(app, *items):
    app.state.next_request_gateway, model = scripted_gateway(*fresh(items))
    return model


def limit(app, path, number) -> None:
    """The slots that an application with this setting has."""
    settings = replace(settings_for(path), max_concurrent_drafts=number)
    app.state.next_request_slots = create_app(settings).state.next_request_slots


def post(client, claim_number=DRIVER_CLAIM, line="B1") -> tuple[str, str]:
    data = {"csrf": csrf_token("test-only-secret", FIRST_ADJUSTER), "line": line}
    url = f"/claims/{claim_number}/next-request"
    response = client.post(url, data=data, follow_redirects=False)
    assert response.status_code == 303
    [(kind, [text])] = parse_qs(urlsplit(response.headers["location"]).query).items()
    return kind, text


def free_slots(app) -> int:
    slots, count = app.state.next_request_slots, 0
    while slots.acquire(blocking=False):
        count += 1
    for _ in range(count):
        slots.release()
    return count


class Gate:
    """Holds every started run right before its tools and its model call."""

    def __init__(self, monkeypatch) -> None:
        self.started = threading.Semaphore(0)
        self.opened = threading.Event()
        real = draft.prepare_draft

        def held(*args, **kwargs):
            self.started.release()
            assert self.opened.wait(WAIT)
            return real(*args, **kwargs)

        monkeypatch.setattr(draft, "prepare_draft", held)

    def wait_for(self, count) -> None:
        for _ in range(count):
            assert self.started.acquire(timeout=WAIT)


# The setting --------------------------------------------------------------------------------


@pytest.mark.parametrize("raw", [None, "", "  "])
def test_the_default_is_four(monkeypatch, raw):
    monkeypatch.delenv(MAX_DRAFTS_VARIABLE, raising=False)
    if raw is not None:
        monkeypatch.setenv(MAX_DRAFTS_VARIABLE, raw)
    assert MAX_DRAFTS_VARIABLE == "LOSS_DESK_MAX_CONCURRENT_DRAFTS"
    assert Settings.from_env().max_concurrent_drafts == Settings().max_concurrent_drafts == 4


@pytest.mark.parametrize(("raw", "number"), [("1", 1), ("7", 7), (" 12 ", 12)])
def test_the_environment_sets_the_limit(monkeypatch, tmp_path, raw, number):
    monkeypatch.setenv(MAX_DRAFTS_VARIABLE, raw)
    settings = replace(Settings.from_env(), database_path=tmp_path / "unused.db")
    assert free_slots(create_app(settings)) == number


@pytest.mark.parametrize("raw", ["0", "-1", "+4", "2.5", "1e3", "1_0", "four", "4 5", "\u0664"])
def test_an_invalid_value_stops_the_start(monkeypatch, raw):
    monkeypatch.setenv(MAX_DRAFTS_VARIABLE, raw)
    with pytest.raises(ValueError, match=f"^{MAX_DRAFTS_VARIABLE} must be a whole number"):
        create_app()


@pytest.mark.parametrize("value", [0, -1, True, 2.0, "4", None])
def test_settings_refuse_an_invalid_limit(value):
    with pytest.raises(ValueError, match=MAX_DRAFTS_VARIABLE):
        Settings(max_concurrent_drafts=value)


# Capacity -----------------------------------------------------------------------------------


def test_the_default_limit_refuses_the_fifth_draft(app, path, adjuster, caplog):
    model = script(app, VALID)
    for _ in range(4):
        assert app.state.next_request_slots.acquire(blocking=False)
    with caplog.at_level(logging.WARNING, logger="loss_desk.next_request"):
        assert post(adjuster) == BUSY
    assert runs(path) == [] and ledger(path) == [] and audits(path) == [] and model.calls == []
    [line] = [item.getMessage() for item in caplog.records if "at_capacity" in item.getMessage()]
    assert line.startswith("next_request event=drafts_at_capacity claim=claim-")
    assert DRIVER_CLAIM not in line
    app.state.next_request_slots.release()
    assert post(adjuster) == SAVED  # at once: the refusal used no cooldown


def test_a_custom_limit_holds_for_simultaneous_drafts(app, path, adjuster, monkeypatch):
    limit(app, path, 2)
    model = script(app, VALID, VALID, VALID)
    gate = Gate(monkeypatch)
    with ThreadPoolExecutor(2) as pool:
        try:
            running = [pool.submit(post, adjuster, item) for item in (DRIVER_CLAIM, EMPTY_CLAIM)]
            gate.wait_for(2)
            assert post(adjuster, THIRD_CLAIM) == BUSY
            assert len(runs(path)) == 2 and model.calls == []
            assert adjuster.get(f"/claims/{THIRD_CLAIM}").status_code == 200  # other pages work
        finally:
            gate.opened.set()
        assert [item.result(WAIT) for item in running] == [SAVED, SAVED]
    assert free_slots(app) == 2
    assert post(adjuster, THIRD_CLAIM) == SAVED


def test_the_limits_of_one_claim_still_hold_with_free_slots(app, path, adjuster, monkeypatch):
    script(app, VALID, VALID)
    gate = Gate(monkeypatch)
    with ThreadPoolExecutor(1) as pool:
        try:
            running = pool.submit(post, adjuster)
            gate.wait_for(1)
            assert post(adjuster) == ("error", draft.message_for("cooldown"))
            app.state.next_request_cooldown_seconds = 0
            assert post(adjuster) == ("error", draft.message_for("run_in_progress"))
        finally:
            gate.opened.set()
        assert running.result(WAIT) == SAVED
    assert len(runs(path)) == 1 and free_slots(app) == 4


# Every way out gives the slot back -----------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "answers", "code"),
    [
        ("B1", [VALID], ""),
        ("Z9", [], "selection_unknown"),
        ("B1", [THROTTLED, THROTTLED], "throttled"),
        ("B1", [ReadTimeoutError(endpoint_url="https://example.test")], "timeout"),
        ("B1", [RuntimeError("synthetic")], "unexpected_error"),
    ],
    ids=["draft", "refused selection", "throttled twice", "provider timeout", "model error"],
)
def test_a_finished_request_frees_its_slot(app, path, adjuster, line, answers, code):
    limit(app, path, 1)
    script(app, *answers)
    assert post(adjuster, line=line) == (("error", draft.message_for(code)) if code else SAVED)
    assert free_slots(app) == 1


def test_a_run_past_its_deadline_frees_its_slot(app, path, adjuster, monkeypatch):
    def too_late(*args):
        raise draft._Stop(draft.DEADLINE)

    limit(app, path, 1)
    script(app)
    monkeypatch.setattr(draft, "_ask_model", too_late)
    assert post(adjuster) == ("error", draft.message_for("deadline"))
    assert free_slots(app) == 1


def test_a_start_that_fails_frees_its_slot(app, path, adjuster, monkeypatch):
    def locked(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    limit(app, path, 1)
    script(app)
    monkeypatch.setattr(draft, "begin_run", locked)
    assert post(adjuster) == ("error", draft.message_for("database_error"))
    assert free_slots(app) == 1


def test_access_lost_at_the_start_frees_its_slot(app, path, adjuster, monkeypatch):
    def lost(*args, **kwargs):
        actor = app.state.repositories.get_actor(FIRST_ADJUSTER)
        raise draft.AccessRefused(ClaimAccess(actor, denial=Denial.NOT_ASSIGNED))

    limit(app, path, 1)
    script(app)
    monkeypatch.setattr(draft, "begin_run", lost)
    data = {"csrf": csrf_token("test-only-secret", FIRST_ADJUSTER), "line": "B1"}
    assert adjuster.post(f"/claims/{DRIVER_CLAIM}/next-request", data=data).status_code == 403
    assert free_slots(app) == 1


def test_an_error_nobody_expected_frees_its_slot(app, path, adjuster, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("synthetic")

    limit(app, path, 1)
    script(app)
    monkeypatch.setattr(draft, "prepare_draft", broken)
    with pytest.raises(RuntimeError, match="synthetic"):
        post(adjuster)
    assert free_slots(app) == 1
