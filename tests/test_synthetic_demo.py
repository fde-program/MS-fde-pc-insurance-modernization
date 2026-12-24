"""NR-11: the synthetic demo. Its request lines, database, label and protected files.

Lines are switched on here with test-only values of ``lines``; the recorded approvals are in
scripts/synthetic_demo.py. The model is scripted: no network and no credentials.
"""

from __future__ import annotations

import ast
import gc
import json
import logging
import os
import re
import socket
import sqlite3
import subprocess
import sys
from contextlib import contextmanager
from dataclasses import replace
from datetime import date
from itertools import combinations
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from botocore.exceptions import ConnectionClosedError
from fastapi.testclient import TestClient

from app.auth import csrf_token
from app.config import PROJECT_ROOT, Settings
from app.main import (
    DEMO_INCOMPLETE_FORM,
    DEMO_LABEL,
    DEMO_UNEXPECTED_ERROR,
    SECURITY_HEADERS,
    create_app,
)
from app.modernization import next_request_draft as draft
from app.modernization import next_request_review as review
from app.modernization import next_request_rules as rules
from app.modernization.bedrock import BedrockGateway
from app.modernization.claim_brief import BRIEF_OFF_IN_DEMO
from app.modernization.embeddings import TitanEmbedder
from app.modernization.next_request_access import REFUSED_MESSAGE
from app.modernization.next_request_demo import MARK_KEY, MARK_VALUE, file_is_marked
from app.modernization.policy_logging import NEXT_REQUEST_LOGGER
from app.routes import web
from app.seed import ACTORS, CLAIMS, seed_database
from scripts import synthetic_demo
from scripts.synthetic_demo import DemoStopped, build_demo_app
from tests.conftest import choose_role
from tests.next_request_access_support import (
    FIRST_ADJUSTER,
    SECOND_ADJUSTER,
    SECOND_CLAIM,
    add_second_adjuster,
)
from tests.next_request_draft_support import (
    ANSWERS,
    DRIVER_CLAIM,
    EMPTY_CLAIM,
    LINE_IDS,
    after,
    audits,
    business_tables,
    everything,
    execute,
    fresh,
    ledger,
    rows,
    runs,
)
from tests.next_request_fakes import SETTINGS, isolate_network, reply, scripted_gateway, text_block
from tests.next_request_review_support import panel, words
from tests.next_request_scenarios import EXAMPLES, PARTNER, TEXTS

TICKET = PROJECT_ROOT / "docs" / "tickets" / "NR-11-enable-scenarios-for-synthetic-demo.md"
STRIP = '<p class="demo-bar" role="note"><strong>Synthetic demo</strong> Nothing is sent.</p>'
SUBSETS = [lines for size in range(4) for lines in combinations(LINE_IDS, size)]
OTHER_ROLES = ["maya.chen", "priya.nair", "theo.martin"]
CLOSED_CLAIMS = ["JVM-CL-250871", "JVM-CL-250902"]
DELETE_MARK = f"DELETE FROM app_meta WHERE key = '{MARK_KEY}'"  # noqa: S608
BROKEN_MARKS = {
    "removed": DELETE_MARK,
    "wrong value": f"UPDATE app_meta SET value = 'yes' WHERE key = '{MARK_KEY}'",  # noqa: S608
    "empty": f"UPDATE app_meta SET value = '' WHERE key = '{MARK_KEY}'",  # noqa: S608
}
NOT_AVAILABLE = ("error", draft.message_for(draft.SELECTION_NOT_AVAILABLE))
CONNECT = socket.socket.connect  # Windows needs it to create an event loop
REASON = "Synthetic reason: the customer already called."


class Demo:
    """A running demo in this process, with the assigned adjuster and a scripted model."""

    def __init__(self, app, client) -> None:
        self.app, self.client = app, client
        self.path = app.state.settings.database_path
        app.state.next_request_cooldown_seconds = 0  # the cooldown has its own tests

    def script(self, *items):
        self.app.state.next_request_gateway, model = scripted_gateway(*fresh(items))
        return model

    def post(self, address, actor_id=FIRST_ADJUSTER, **fields):
        token = csrf_token(self.app.state.settings.session_secret, actor_id)
        return self.client.post(address, data={"csrf": token, **fields}, follow_redirects=False)

    def prepare(self, number, line, actor_id=FIRST_ADJUSTER):
        return self.post(f"/claims/{number}/next-request", actor_id, line=line)

    def draft(self, number, line) -> str:
        """Prepare a draft through the page's own form target. Returns the run ID."""
        self.script(reply(text_block(ANSWERS[line])))
        assert outcome(self.prepare(number, line)) == ("notice", draft.DRAFT_SAVED_MESSAGE)
        return runs(self.path)[-1]["run_id"]

    def review(self, number, run_id, action, actor_id=FIRST_ADJUSTER, **fields):
        return self.post(f"/claims/{number}/next-request/{run_id}/{action}", actor_id, **fields)

    @property
    def partner(self) -> str:
        [row] = rows(
            self.path,
            "SELECT c.claim_number FROM claims c JOIN fnol_submissions f ON f.claim_id = c.id "
            "WHERE f.submission_id = ?",
            PARTNER,
        )
        return row["claim_number"]


@pytest.fixture
def start(tmp_path, monkeypatch):
    """Build and open a demo with the given lines switched on in this test only.

    ``app`` opens another application instead. There is no network once one is open.
    """
    opened = []
    isolate_network(monkeypatch, tmp_path)
    monkeypatch.setattr(draft.time, "sleep", lambda seconds: None)

    def _start(*lines, model=SETTINGS, app=None, raise_errors=True) -> Demo:
        gc.collect()  # connections of an earlier demo; the command starts in a new process
        with monkeypatch.context() as opening:
            opening.setattr(socket.socket, "connect", CONNECT)
            app = app or build_demo_app(tmp_path / "demo", model, lines)
            client = TestClient(app, raise_server_exceptions=raise_errors)
            client.__enter__()
        opened.append(client)
        choose_role(client, FIRST_ADJUSTER)
        return Demo(app, client)

    yield _start
    for client in opened:
        client.__exit__(None, None, None)


def outcome(response) -> tuple[str, str]:
    assert response.status_code == 303
    [(kind, [text])] = parse_qs(urlsplit(response.headers["location"]).query).items()
    return kind, text


def claim_for(line) -> str:
    return DRIVER_CLAIM if line == "A" else EMPTY_CLAIM


def controls(html) -> set[str]:
    """The lines the page lets the adjuster select."""
    return set(re.findall(r'name="line" value="(\w+)"', html))


def snapshot(folder: Path) -> dict[str, tuple]:
    """Every file below a folder, with its content and modified time."""
    return {
        str(file.relative_to(folder)): (
            file.stat().st_mtime_ns,
            file.read_bytes() if file.is_file() else None,
        )
        for file in sorted(folder.rglob("*"))
    }


# Criterion 1: only the lines with a recorded activation approval ----------------------------


def ticket_approvals() -> dict[str, str]:
    """The approval table of the ticket: line -> date, for the approved lines only."""
    table = re.findall(
        r"^\| (\w+) \| [^|]+ \| Confirmed \| ([^|]+) \| ([^|]+) \|$",
        TICKET.read_text(encoding="utf-8"),
        re.M,
    )
    assert [line for line, _, _ in table] == list(LINE_IDS)
    approved = {}
    for line, activation, day in table:
        assert activation in ("Pending", "Approved"), "unknown state in the approval table"
        if activation == "Approved":
            approved[line] = date.fromisoformat(day).isoformat()
    return approved


def test_the_activated_lines_are_exactly_the_approvals_recorded_in_the_ticket():
    assert ticket_approvals() == synthetic_demo.ACTIVATED_LINES


def test_the_activated_demo_runs_every_scenario_to_its_review(start):
    """The recorded activations themselves, not test-only lines, with a scripted model."""
    demo = start(*synthetic_demo.ACTIVATED_LINES)
    assert demo.app.state.settings.demo_lines == set(LINE_IDS)
    assert re.search(r"Lines on +A, B1, B2\n", synthetic_demo.guide(demo.app))
    before = business_tables(demo.path)
    for line, action in (("A", "approve"), ("B1", "approve"), ("B2", "reject")):
        run_id = demo.draft(claim_for(line), line)
        run = runs(demo.path)[-1]
        assert (run["note_text"], run["status"]) == (TEXTS[line], "DRAFT")  # a person decides
        kind, _ = outcome(demo.review(claim_for(line), run_id, action, reason=REASON))
        assert kind == "notice"
    assert [run["status"] for run in runs(demo.path)] == ["APPROVED", "APPROVED", "REJECTED"]
    assert business_tables(demo.path) == before
    assert rules.APPROVED_LINES == frozenset()  # the normal application has none


@pytest.mark.parametrize("active", SUBSETS, ids=lambda lines: "+".join(lines) or "none")
def test_each_line_is_on_only_if_it_was_activated(start, active):
    demo = start(*active)
    assert controls(panel(demo.client, DRIVER_CLAIM)) == set(active)
    for line in LINE_IDS:
        html = panel(demo.client, claim_for(line))
        before = everything(demo.path)
        model = demo.script(reply(text_block(ANSWERS[line])))
        response = demo.prepare(claim_for(line), line)
        if line in active:
            assert outcome(response) == ("notice", draft.DRAFT_SAVED_MESSAGE)
            assert len(model.calls) == 1
        else:
            assert "Pending approval" in html
            assert outcome(response) == NOT_AVAILABLE
            assert model.calls == [] and everything(demo.path) == before
    assert {json.loads(run["explanation_json"])["line"] for run in runs(demo.path)} == set(active)
    assert len(ledger(demo.path)) == len({claim_for(line) for line in active})


# Criterion 2: the normal application is not changed -----------------------------------------


def test_the_normal_application_enables_nothing_even_on_the_demo_database(start, monkeypatch):
    demo = start(*LINE_IDS)
    run_id = demo.draft(EMPTY_CLAIM, "B1")
    for name in ("DEMO_LINES", "APPROVED_LINES", "SYNTHETIC_DEMO", "NEXT_REQUEST_PREVIEW"):
        monkeypatch.setenv(f"LOSS_DESK_{name}", "A,B1,B2")
    monkeypatch.setenv("LOSS_DESK_ENV", "synthetic demo")
    monkeypatch.setenv("LOSS_DESK_DB", str(demo.path))
    settings = Settings.from_env()
    assert settings.demo_lines is None and settings.database_path == demo.path
    assert rules.APPROVED_LINES == frozenset()
    normal = start(app=create_app(settings))
    priced = replace(SETTINGS, database_path=demo.path)
    normal.app.state.settings = replace(priced, session_secret=settings.session_secret)
    model = normal.script(reply(text_block(ANSWERS["B1"])))
    before = everything(demo.path)
    for example in EXAMPLES:
        number = demo.partner if example.claim_number == PARTNER else example.claim_number
        html = panel(normal.client, number)
        assert controls(html) == set()
        assert ("Pending approval" in html) == bool(example.offered)
        for line in LINE_IDS:
            assert outcome(normal.prepare(number, line)) == NOT_AVAILABLE
    assert model.calls == [] and runs(demo.path) == before["next_request_runs"]
    stale = ("error", review.MESSAGES[review.Result.STALE])
    assert outcome(normal.review(EMPTY_CLAIM, run_id, "approve")) == stale
    assert STRIP not in normal.client.get("/claims").text
    assert normal.client.get("/api/docs").status_code == 200


def test_only_the_demo_command_gives_lines_to_the_settings():
    """A call that builds or copies settings with ``demo_lines`` would be a second switch."""
    found = []
    for source in (*(PROJECT_ROOT / "app").rglob("*.py"), *(PROJECT_ROOT / "scripts").glob("*.py")):
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and any(key.arg == "demo_lines" for key in node.keywords):
                name = getattr(node.func, "id", getattr(node.func, "attr", ""))
                if name in ("Settings", "cls", "replace"):
                    found.append(source.name)
    assert found == ["synthetic_demo.py"]
    assert "demo_lines" not in (PROJECT_ROOT / "run.py").read_text(encoding="utf-8")


@pytest.mark.parametrize("broken", BROKEN_MARKS)
def test_lines_do_not_count_on_a_database_without_the_mark(start, broken):
    demo = start(*LINE_IDS)
    execute(demo.path, BROKEN_MARKS[broken])
    model = demo.script(reply(text_block(ANSWERS["B1"])))
    before = everything(demo.path)
    for line in LINE_IDS:
        html = panel(demo.client, claim_for(line))
        assert controls(html) == set() and "Pending approval" in html
        assert outcome(demo.prepare(claim_for(line), line)) == NOT_AVAILABLE
    assert model.calls == [] and everything(demo.path) == before


def test_a_database_that_lost_its_settings_table_prepares_nothing(start):
    demo = start(*LINE_IDS)
    execute(demo.path, "DROP TABLE app_meta")
    model = demo.script(reply(text_block(ANSWERS["B1"])))
    page = demo.client.get(f"/claims/{EMPTY_CLAIM}")
    assert page.status_code == 200 and controls(page.text) == set()
    kind, _ = outcome(demo.prepare(EMPTY_CLAIM, "B1"))
    assert kind == "error" and model.calls == [] and runs(demo.path) == []


def test_a_mark_removed_before_the_model_call_stops_the_run(start, monkeypatch):
    demo = start(*LINE_IDS)
    model = demo.script(reply(text_block(ANSWERS["B1"])))
    after(monkeypatch, "run_tools", lambda: execute(demo.path, DELETE_MARK))
    stale = ("error", draft.message_for(draft.STALE))
    assert outcome(demo.prepare(EMPTY_CLAIM, "B1")) == stale
    assert model.calls == [] and ledger(demo.path) == []
    assert [(run["status"], run["note_text"]) for run in runs(demo.path)] == [("NO_DRAFT", None)]


def test_a_mark_removed_during_the_model_call_saves_no_draft(start, monkeypatch):
    demo = start(*LINE_IDS)
    model = demo.script(reply(text_block(ANSWERS["B1"])))
    after(monkeypatch, "check_answer", lambda: execute(demo.path, DELETE_MARK))
    stale = ("error", draft.message_for(draft.STALE))
    assert outcome(demo.prepare(EMPTY_CLAIM, "B1")) == stale
    assert len(model.calls) == 1
    assert [(run["status"], run["note_text"]) for run in runs(demo.path)] == [("NO_DRAFT", None)]


def test_a_mark_removed_before_a_retry_stops_the_run(start, monkeypatch):
    demo = start(*LINE_IDS)
    lost = ConnectionClosedError(endpoint_url="https://gateway.example.test")
    model = demo.script(lost, reply(text_block(ANSWERS["B1"])))
    monkeypatch.setattr(draft.time, "sleep", lambda seconds: execute(demo.path, DELETE_MARK))
    stale = ("error", draft.message_for(draft.STALE))
    assert outcome(demo.prepare(EMPTY_CLAIM, "B1")) == stale
    assert len(model.calls) == 1 and [attempts for _, attempts in ledger(demo.path)] == [1]
    assert [(run["status"], run["note_text"]) for run in runs(demo.path)] == [("NO_DRAFT", None)]


@pytest.mark.parametrize(("action", "fields"), [("approve", {}), ("reject", {"reason": REASON})])
def test_a_mark_removed_before_the_review_refuses_it(start, action, fields):
    demo = start(*LINE_IDS)
    run_id = demo.draft(EMPTY_CLAIM, "B1")
    execute(demo.path, DELETE_MARK)
    stale = ("error", review.MESSAGES[review.Result.STALE])
    assert outcome(demo.review(EMPTY_CLAIM, run_id, action, **fields)) == stale
    assert runs(demo.path)[0]["status"] == "DRAFT"


# Criterion 3: nothing but A, B1 and B2 ------------------------------------------------------


@pytest.mark.parametrize("line", ["C1", "PHOTO", "a", "", "part 4"])
def test_no_other_line_can_be_enabled_or_submitted(start, tmp_path, line):
    with pytest.raises(DemoStopped):
        build_demo_app(tmp_path / "other", SETTINGS, ["A", line])
    assert not (tmp_path / "other").exists()
    demo = start(*LINE_IDS)
    model = demo.script(reply(text_block(ANSWERS["B1"])))
    unknown = ("error", draft.message_for(draft.SELECTION_UNKNOWN))
    assert outcome(demo.prepare(DRIVER_CLAIM, line)) == unknown
    assert model.calls == [] and runs(demo.path) == []


# Criteria 4, 5 and 7: exact text, free choice, and a review that changes nothing else -------


@pytest.mark.parametrize("line", LINE_IDS)
@pytest.mark.parametrize("action", ["approve", "reject"])
def test_a_request_from_selection_to_review(start, line, action):
    demo = start(line)  # this line alone
    number = claim_for(line)
    before = business_tables(demo.path)
    run_id = demo.draft(number, line)
    [run] = runs(demo.path)
    assert run["note_text"] == TEXTS[line]
    assert (run["status"], run["reviewed_by"]) == ("DRAFT", None)  # selecting is not approving
    html = panel(demo.client, number)
    assert f"<blockquote>{TEXTS[line]}</blockquote>" in html
    assert "Approve draft" in html and "Reject draft" in html
    trace = html[html.index("data-trace=") :]
    for step in ("Read the claim snapshot", "List the evidence on file"):
        assert step in trace
    assert re.search(r"Tool executions</dt><dd>2<", trace)

    if action == "reject":
        missing = ("error", review.MESSAGES[review.Result.REASON_MISSING])
        assert outcome(demo.review(number, run_id, "reject", reason="  ")) == missing
        assert runs(demo.path)[0]["status"] == "DRAFT"
        response = demo.review(number, run_id, "reject", reason=REASON)
        expected, status = review.Result.REJECTED, "REJECTED"
    else:
        response = demo.review(number, run_id, "approve")
        expected, status = review.Result.APPROVED, "APPROVED"
    assert outcome(response) == ("notice", review.MESSAGES[expected])
    [run] = runs(demo.path)
    assert (run["status"], run["reviewed_by"]) == (status, FIRST_ADJUSTER)
    assert run["note_text"] == TEXTS[line]
    assert business_tables(demo.path) == before  # the claim, its events and the payments
    assert not demo.app.state.settings.outbox_ledger_path.exists()


def test_the_exact_texts_are_those_of_the_ticket():
    ticket = TICKET.read_text(encoding="utf-8")
    for line in LINE_IDS:
        assert f'"{TEXTS[line]}"' in ticket and rules.base_text(line) == TEXTS[line]


@pytest.mark.parametrize(("waiting", "offered"), [(0, False), (1, True), (2, False)])
def test_the_follow_up_needs_exactly_one_waiting_driver_statement(start, waiting, offered):
    demo = start(*LINE_IDS)
    if waiting == 0:
        execute(demo.path, "UPDATE evidence SET status = 'VERIFIED' WHERE status = 'RECEIVED'")
    if waiting == 2:
        execute(
            demo.path,
            "INSERT INTO evidence(claim_id, evidence_number, title, category, body, source, "
            "status, added_by, created_at, sha256) SELECT claim_id, 'JVM-EV-990001', title, "
            "category, body, source, status, added_by, created_at, sha256 FROM evidence "
            "WHERE evidence_number = 'JVM-EV-260043'",
        )
    html = panel(demo.client, DRIVER_CLAIM)
    assert ("A" in controls(html)) is offered
    model = demo.script(reply(text_block(ANSWERS["A"])))
    kind, text = outcome(demo.prepare(DRIVER_CLAIM, "A"))
    assert ((kind, text) != NOT_AVAILABLE) is offered and len(model.calls) == int(offered)
    if offered:
        assert json.loads(runs(demo.path)[0]["explanation_json"])["audience"] == "evidence reviewer"


def test_the_adjuster_chooses_the_document_after_seeing_what_is_on_file(start):
    demo = start(*LINE_IDS)
    html = panel(demo.client, "JVM-CL-260014")
    choices = re.findall(r'<input type="radio"[^>]*>', html)
    assert len(choices) == 2 and not any("checked" in choice for choice in choices)
    assert html.index("Already on file") < html.index('data-area="customer"')
    assert html.index("JVM-EV-260041") < html.index('data-area="customer"')
    assert "Neither document is mandatory" in html
    for word in ("missing", "recommended", "must send"):
        assert word not in words(html).lower()


# Criterion 6: claims without a request ------------------------------------------------------


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE claims SET status = 'READY_DECISION'",
        "UPDATE claims SET status = 'APPROVED'",
        "UPDATE claims SET status = 'DENIED'",
        "UPDATE claims SET status = 'odd'",
        "UPDATE evidence SET category = 'unknown'",
        "UPDATE claims SET coverage_snapshot_json = '[]'",
    ],
)
def test_a_claim_that_needs_no_request_or_a_person_offers_none(start, change):
    demo = start(*LINE_IDS)
    execute(demo.path, change)
    model = demo.script(reply(text_block(ANSWERS["B1"])))
    if "coverage" not in change:  # the page itself cannot show coverage of that form
        assert controls(panel(demo.client, DRIVER_CLAIM)) == set()
    for line in LINE_IDS:
        assert outcome(demo.prepare(DRIVER_CLAIM, line))[0] == "error"
    assert model.calls == [] and runs(demo.path) == [] and ledger(demo.path) == []


@pytest.mark.parametrize("number", CLOSED_CLAIMS)
def test_the_seeded_decided_claims_offer_none(start, number):
    demo = start(*LINE_IDS)
    html = panel(demo.client, number)
    assert controls(html) == set() and "No request needed." in html


# Criteria 8 and 9: access, audit and logs ---------------------------------------------------


@pytest.mark.parametrize("actor_id", [*OTHER_ROLES, SECOND_ADJUSTER])
def test_nobody_but_the_assigned_adjuster_can_use_a_draft(start, actor_id):
    demo = start(*LINE_IDS)
    run_id = demo.draft(EMPTY_CLAIM, "B1")
    add_second_adjuster(demo.path)  # in this test only: the demo has one adjuster
    model = demo.script(reply(text_block(ANSWERS["B1"])))
    choose_role(demo.client, actor_id)
    page = demo.client.get(f"/claims/{EMPTY_CLAIM}")
    assert not panel(demo.client, EMPTY_CLAIM) and TEXTS["B1"] not in page.text
    stored, business = runs(demo.path), business_tables(demo.path)
    for response in (
        demo.prepare(EMPTY_CLAIM, "B1", actor_id),
        demo.review(EMPTY_CLAIM, run_id, "approve", actor_id),
        demo.review(EMPTY_CLAIM, run_id, "reject", actor_id, reason=REASON),
    ):
        assert response.status_code == 403 and REFUSED_MESSAGE in response.text
        assert EMPTY_CLAIM not in response.text and TEXTS["B1"] not in response.text
        assert STRIP in response.text
    denied = [row for row in audits(demo.path) if row["actor_id"] == actor_id]
    refusal = "not_assigned" if actor_id == SECOND_ADJUSTER else "no_permission"
    number = {"claim_number": EMPTY_CLAIM}
    denial = ("next_request.denied", EMPTY_CLAIM, number | {"reason": refusal})
    refused = number | {"run_id": run_id, "reason": "not_authorized"}
    review_refusal = ("next_request.review_refused", EMPTY_CLAIM, refused)
    assert [(row["action"], row["entity_id"], row["details"]) for row in denied] == [
        denial,  # the preparation
        *(denial, review_refusal),  # the approval
        *(denial, review_refusal),  # the rejection
    ]
    assert model.calls == []
    assert runs(demo.path) == stored and business_tables(demo.path) == business


def test_the_audit_and_the_logs_hold_the_steps_and_no_text(start, caplog):
    caplog.set_level(logging.DEBUG)
    logging.getLogger(NEXT_REQUEST_LOGGER).addHandler(caplog.handler)
    try:
        demo = start(*LINE_IDS)
        first = demo.draft(EMPTY_CLAIM, "B1")
        demo.review(EMPTY_CLAIM, first, "approve")
        second = demo.draft(DRIVER_CLAIM, "A")
        demo.review(DRIVER_CLAIM, second, "reject", reason=REASON)
    finally:
        logging.getLogger(NEXT_REQUEST_LOGGER).removeHandler(caplog.handler)
    for run_id, number, end in (
        (first, EMPTY_CLAIM, "approved"),
        (second, DRIVER_CLAIM, "rejected"),
    ):
        trail = [row for row in audits(demo.path) if row["details"].get("run_id") == run_id]
        assert [row["action"].removeprefix("next_request.") for row in trail] == [
            "run_started", "tool_call", "tool_call", "model_call", "run_finished", end,
        ]  # fmt: skip
        assert {(row["actor_id"], row["entity_id"]) for row in trail} == {(FIRST_ADJUSTER, number)}
    recorded = json.dumps(audits(demo.path))
    for text in (*TEXTS.values(), REASON):
        assert text not in recorded
    own = [item.getMessage() for item in caplog.records if item.name.startswith("loss_desk")]
    assert any("run_finished" in line or "event=" in line for line in own)
    for line in own:
        assert "JVM-CL-" not in line and REASON not in line
        assert not any(text in line for text in TEXTS.values())


@pytest.mark.parametrize("actor_id", [FIRST_ADJUSTER, "maya.chen"])
def test_claim_brief_answers_are_off_and_leave_no_claim_number_in_the_logs(
    start, monkeypatch, caplog, actor_id
):
    """Its log line holds the claim number and its cost is in no ledger, so it is never run."""
    caplog.set_level(logging.DEBUG)

    def never(*args, **kwargs):
        raise AssertionError("the Claim Brief asked for a model")

    monkeypatch.setattr(web, "generate_answers", never)
    monkeypatch.setattr(BedrockGateway, "complete", never)
    demo = start(*LINE_IDS)  # with a complete model configuration
    assert demo.app.state.next_request_gateway is not None
    assert demo.app.state.brief_gateway is None
    choose_role(demo.client, actor_id)
    before = everything(demo.path)
    page = demo.client.get(f"/claims/{DRIVER_CLAIM}").text
    assert "Claim brief: recorded facts" in page and "Evidence: 0 of 1 verified" in page
    answer = demo.post(f"/claims/{DRIVER_CLAIM}/brief", actor_id)
    assert answer.status_code == 200
    for html in (page, answer.text):
        assert BRIEF_OFF_IN_DEMO in html and STRIP in html
        assert "Generate AI answers" not in html and "data-brief-ask" not in html
    assert business_tables(demo.path) == {
        name: found for name, found in before.items() if name in business_tables(demo.path)
    }
    logged = [item.getMessage() for item in caplog.records if item.name.startswith("loss_desk")]
    assert not any("claim_brief" in line or "JVM-CL-" in line for line in logged)


def test_the_normal_application_keeps_its_claim_brief(tmp_path):
    app = create_app(replace(SETTINGS, database_path=tmp_path / "normal.db"))
    assert app.state.brief_gateway is not None


def test_a_policy_question_makes_no_model_call_in_the_demo(start, monkeypatch, caplog):
    """The demo has no vector cache, so a question is never sent to the embedding model."""
    caplog.set_level(logging.DEBUG)

    def never(*args, **kwargs):
        raise AssertionError("the policy search asked for a model")

    monkeypatch.setattr(TitanEmbedder, "embed", never)
    demo = start()
    answer = demo.post(f"/claims/{DRIVER_CLAIM}/policy-wording", question="Is hail covered?")
    assert answer.status_code == 200 and STRIP in answer.text
    logged = [item.getMessage() for item in caplog.records if item.name.startswith("loss_desk")]
    assert not any("JVM-CL-" in line for line in logged)


# Criterion 10: a partner claim --------------------------------------------------------------


def test_a_partner_claim_needs_the_intake_confirmation(start):
    demo = start(*LINE_IDS)
    number = demo.partner
    assert "Partner intake needs your review" in panel(demo.client, number)
    run_id = demo.draft(number, "B2")
    html = panel(demo.client, number)
    assert 'name="intake_confirmed"' in html and "checked" not in html
    refused = ("error", review.MESSAGES[review.Result.INTAKE_NOT_CONFIRMED])
    assert outcome(demo.review(number, run_id, "approve")) == refused
    assert runs(demo.path)[0]["status"] == "DRAFT"
    done = demo.review(number, run_id, "approve", intake_confirmed="yes")
    assert outcome(done) == ("notice", review.MESSAGES[review.Result.APPROVED])


# Criterion 11: synthetic data and the label -------------------------------------------------


def test_the_demo_starts_with_the_seed_and_the_recorded_submissions_only(start):
    demo = start()
    fixture = PROJECT_ROOT / "fixtures" / "fnol_v1" / "surge_wind_event.jsonl"
    recorded = {json.loads(line)["submissionId"] for line in fixture.read_text().splitlines()}
    partner = rows(
        demo.path,
        "SELECT f.submission_id, c.claim_number FROM fnol_submissions f "
        "JOIN claims c ON c.id = f.claim_id",
    )
    assert {row["submission_id"] for row in partner} <= recorded and len(partner) == 3
    numbers = {row["claim_number"] for row in rows(demo.path, "SELECT claim_number FROM claims")}
    seeded = {claim["claim_number"] for claim in CLAIMS}
    assert numbers == seeded | {row["claim_number"] for row in partner}
    actors = {row["id"] for row in rows(demo.path, "SELECT id FROM actors")}
    assert actors == {actor[0] for actor in ACTORS}
    assert runs(demo.path) == [] and ledger(demo.path) == []
    assert file_is_marked(demo.path)


def test_every_page_says_synthetic_demo_and_that_nothing_is_sent(start):
    demo = start(*LINE_IDS)
    policy = rows(demo.path, "SELECT policy_number FROM policies")[0]["policy_number"]
    pages = [
        "/", "/policies", f"/policies/{policy}", "/claims", "/claims/new", "/system",
        f"/claims/{DRIVER_CLAIM}", f"/claims/{demo.partner}", "/claims/JVM-CL-000000",
        "/no-such-page",
    ]  # fmt: skip
    for actor_id in (FIRST_ADJUSTER, *OTHER_ROLES):
        choose_role(demo.client, actor_id)
        for page in pages:
            assert demo.client.get(page).text.count(STRIP) == 1, (actor_id, page)
    for page in ("/api/docs", "/openapi.json"):
        assert demo.client.get(page).status_code == 404  # they cannot carry the label
    assert STRIP in demo.client.get("/openapi.json").text
    demo.client.cookies.clear()
    assert STRIP in demo.client.get("/welcome").text
    assert STRIP in demo.client.get(f"/claims/{DRIVER_CLAIM}").text  # 401 without a role


FORMS = {
    "choose a role": "/session",
    "leave": "/session/clear",
    "new claim": "/claims",
    "evidence": f"/claims/{DRIVER_CLAIM}/evidence",
    "evidence review": "/evidence/JVM-EV-260043/review",
    "claim status": f"/claims/{DRIVER_CLAIM}/transition",
}


@pytest.mark.parametrize("form", FORMS)
def test_an_incomplete_form_gives_a_labelled_page(start, form):
    demo = start()
    before = everything(demo.path)
    response = demo.client.post(FORMS[form], data={"note": "typed-text-marker"})
    assert response.status_code == 422
    assert response.headers["content-type"].startswith("text/html")
    assert response.text.count(STRIP) == 1 and DEMO_INCOMPLETE_FORM in response.text
    assert "typed-text-marker" not in response.text and "Field required" not in response.text
    for header, value in SECURITY_HEADERS.items():
        assert response.headers[header] == value
    assert everything(demo.path) == before


def fail(*args, **kwargs):
    raise RuntimeError(f"synthetic secret detail {DRIVER_CLAIM}")


def test_an_unexpected_error_gives_a_labelled_page(start, monkeypatch):
    demo = start(raise_errors=False)
    monkeypatch.setattr(demo.app.state.repositories, "get_claim", fail)
    response = demo.client.get(f"/claims/{DRIVER_CLAIM}")
    assert response.status_code == 500
    assert response.headers["content-type"].startswith("text/html")
    assert response.text.count(STRIP) == 1 and DEMO_UNEXPECTED_ERROR in response.text
    assert "secret detail" not in response.text and DRIVER_CLAIM not in response.text
    for header, value in SECURITY_HEADERS.items():
        assert response.headers[header] == value


def test_an_unexpected_error_in_the_page_itself_is_labelled_too(start, monkeypatch):
    demo = start(raise_errors=False)
    monkeypatch.setattr(demo.app.state.repositories, "list_actors", fail)
    response = demo.client.get("/claims")
    assert (response.status_code, response.text) == (
        500, f"{DEMO_LABEL} {DEMO_UNEXPECTED_ERROR}",
    )  # fmt: skip


def test_an_error_page_that_cannot_be_built_is_labelled_too(start, monkeypatch):
    demo = start()

    def locked():
        raise sqlite3.OperationalError("synthetic failure")

    monkeypatch.setattr(demo.app.state.repositories, "list_actors", locked)
    text = demo.client.get("/claims/JVM-CL-000000").text
    assert text == "Synthetic demo. Nothing is sent. Claim not found."


def test_the_api_and_the_normal_application_keep_their_error_answers(start, app, monkeypatch):
    """The same requests to both: only the browser pages of the demo differ."""
    demo = start(raise_errors=False)
    normal = start(app=app, raise_errors=False)
    invalid = f"/api/claims/{DRIVER_CLAIM}/retrieval"
    for path in ("/api/no-such-address", invalid):
        first, second = demo.client.get(path), normal.client.get(path)
        assert (first.status_code, first.text) == (second.status_code, second.text)
        assert STRIP not in first.text
    monkeypatch.setattr(demo.app.state.repositories, "get_claim", fail)
    monkeypatch.setattr(normal.app.state.repositories, "get_claim", fail)
    path = f"/api/claims/{DRIVER_CLAIM}"
    first, second = demo.client.get(path), normal.client.get(path)
    assert first.status_code == second.status_code == 500
    assert first.text == second.text == "Internal Server Error"
    assert normal.client.get(f"/claims/{DRIVER_CLAIM}").text == "Internal Server Error"
    unlabelled = normal.client.post("/session")
    assert unlabelled.status_code == 422 and unlabelled.json()["detail"][0]["type"] == "missing"
    assert normal.client.get("/openapi.json").status_code == 200


def test_the_demo_has_its_own_session(start):
    demo = start()
    assert [cookie.name for cookie in demo.client.cookies.jar] == [synthetic_demo.SESSION_COOKIE]
    assert synthetic_demo.SESSION_COOKIE != Settings().session_cookie
    settings = demo.app.state.settings
    assert Settings().session_secret != settings.session_secret
    assert Settings().bridge_key != settings.bridge_key


# Criteria 12 and 13: the files the demo must not touch --------------------------------------


@pytest.fixture
def working(tmp_path) -> Path:
    """Stand-ins for the working files, in a folder of their own."""
    folder = tmp_path / "working"
    seed_database(folder / "loss-desk.db")
    (folder / "outbox-dispatch.log").write_text("keep")
    (folder / "policy-vectors.sqlite3").write_text("keep")
    return folder


PROCESS = """
import json, os, sys
seen = []
def watch(event, arguments):
    if event in ("open", "sqlite3.connect", "os.remove", "os.rename", "os.truncate"):
        seen.append(str(arguments[0]))
sys.addaudithook(watch)
from pathlib import Path
from scripts import synthetic_demo as demo
assert "app.main" not in sys.modules
demo.DEMO_DIR, demo.PORT = Path(sys.argv[1]), int(sys.argv[2])
started = {}
def run(server, sockets):
    started.update(config=server.config, sockets=[item.getsockname() for item in sockets])
demo.uvicorn.Server.run = run
code = demo.main()
from app import main
state = started["config"].app.state
print(json.dumps({
    "code": code,
    "seen": seen,
    "left": [name for name in os.environ if name.startswith("LOSS_DESK_")],
    "aws": os.environ.get("AWS_PROFILE"),
    "access_log": started["config"].access_log,
    "sockets": started["sockets"],
    "lines": sorted(state.settings.demo_lines),
    "paths": [str(state.settings.database_path), str(state.settings.outbox_ledger_path),
              str(state.settings.policy_vector_cache_path)],
    "model": [state.settings.model_provider, state.settings.bedrock_model_id],
    "gateway": state.next_request_gateway is not None,
    "module_lines": main.app.state.settings.demo_lines,
}))
"""


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def run_process(tmp_path, working) -> subprocess.CompletedProcess:
    """The real start-up path in a fresh process; every path setting leads to a working file."""
    env = {
        **os.environ,
        "LOSS_DESK_DB": str(working / "loss-desk.db"),
        "LOSS_DESK_OUTBOX_LEDGER": str(working / "outbox-dispatch.log"),
        "LOSS_DESK_POLICY_VECTOR_CACHE": str(working / "policy-vectors.sqlite3"),
        "LOSS_DESK_DEMO_LINES": "A,B1,B2",
        "LOSS_DESK_MODEL_PROVIDER": "bedrock",
        "LOSS_DESK_BEDROCK_MODEL_ID": "example.synthetic-model-v1",
        "LOSS_DESK_BEDROCK_INPUT_USD_PER_1K": "0.00006",
        "LOSS_DESK_BEDROCK_OUTPUT_USD_PER_1K": "0.00024",
        "FDE_GATEWAY_BASE_URL": "https://gateway.example.test/fde",
        "AWS_REGION": "us-east-1",
        "AWS_PROFILE": "kept-as-it-is",
    }
    return subprocess.run(  # noqa: S603
        [sys.executable, "-c", PROCESS, str(tmp_path / "demo"), str(free_port())],
        cwd=PROJECT_ROOT, env=env, capture_output=True, text=True, timeout=120,
    )  # fmt: skip


def test_the_command_never_touches_the_working_files(tmp_path, working):
    before = snapshot(working)
    done = run_process(tmp_path, working)
    assert done.returncode == 0, done.stderr
    result = json.loads(done.stdout.splitlines()[-1])
    assert result["code"] == 0 and result["left"] == [] and result["aws"] == "kept-as-it-is"
    assert snapshot(working) == before
    touched = {os.path.normcase(os.path.abspath(name)) for name in result["seen"] if name}
    defaults = Settings()
    for file in (
        *working.iterdir(),
        defaults.database_path,
        defaults.outbox_ledger_path,
        defaults.policy_vector_cache_path,
    ):
        assert os.path.normcase(os.path.abspath(file)) not in touched
    assert {Path(name).parent for name in result["paths"]} == {tmp_path / "demo"}
    assert any("demo.db" in name for name in touched)  # the watcher works
    assert result["model"] == ["bedrock", "example.synthetic-model-v1"] and result["gateway"]
    assert result["lines"] == sorted(synthetic_demo.ACTIVATED_LINES)
    assert result["module_lines"] is None and result["access_log"] is False
    assert [host for host, _ in result["sockets"]] == ["127.0.0.1"]
    assert "Synthetic demo. Synthetic data only. Nothing is sent." in done.stdout


def test_the_demo_has_its_own_folder_and_port():
    from scripts import next_request_preview

    defaults = Settings()
    assert synthetic_demo.DEMO_DIR != defaults.database_path.parent
    assert synthetic_demo.DEMO_DIR != next_request_preview.PREVIEW_DIR
    assert synthetic_demo.PORT not in (8765, next_request_preview.PORT)


def place_copy(database: Path) -> None:
    seed_database(database)


def place_wrong_mark(database: Path) -> None:
    seed_database(database)
    execute(database, "INSERT INTO app_meta VALUES (?, 'other')", MARK_KEY)


def place_interrupted_copy(database: Path) -> None:
    """A database with a journal that SQLite would roll back if it opened the file normally."""
    seed_database(database)
    database.with_name("demo.db-journal").write_bytes(b"\xd9\xd5\x05\xf9\x20\xa1\x63\xd7" * 64)


LEDGER = Settings().outbox_ledger_path
UNMARKED = {
    "copy of the working database": place_copy,
    "other mark": place_wrong_mark,
    "interrupted copy": place_interrupted_copy,
    "not a database": lambda database: database.write_bytes(b"not a database" * 500),
    "empty file": lambda database: database.touch(),
    "folder": lambda database: database.mkdir(),
}


def stop_main(monkeypatch, capsys, folder: Path) -> str:
    """Run the command on this folder; it must stop. Returns its message."""
    monkeypatch.setattr(synthetic_demo, "DEMO_DIR", folder)
    monkeypatch.setattr(synthetic_demo, "PORT", free_port())
    monkeypatch.setattr(synthetic_demo, "remove_application_variables", lambda environ: None)
    monkeypatch.setattr(synthetic_demo.uvicorn.Server, "run", lambda *a, **k: pytest.fail("ran"))
    assert synthetic_demo.main() == 1
    return capsys.readouterr().err


def forbid_opening(monkeypatch) -> None:
    """From here on nothing may open a database or delete a file."""

    def never(*args, **kwargs):
        pytest.fail("a file was opened or deleted")

    monkeypatch.setattr(sqlite3, "connect", never)
    monkeypatch.setattr(Path, "unlink", never)


@pytest.mark.parametrize("kind", UNMARKED)
def test_an_unmarked_file_stops_the_command_and_stays(tmp_path, monkeypatch, capsys, kind):
    folder = tmp_path / "demo"
    folder.mkdir()
    UNMARKED[kind](folder / "demo.db")
    before = snapshot(folder)
    message = stop_main(monkeypatch, capsys, folder)
    assert "nothing shows" in message or "is not a marked demo database" in message
    assert "Nothing was changed" in message
    assert str(folder) in message and snapshot(folder) == before


def mark(database: Path) -> None:
    seed_database(database)
    execute(database, "INSERT INTO app_meta VALUES (?, ?)", MARK_KEY, MARK_VALUE)


@pytest.mark.parametrize("end", synthetic_demo.JOURNALS)
@pytest.mark.parametrize("database", ["marked", "absent"])
def test_a_file_beside_the_database_is_never_deleted(tmp_path, monkeypatch, capsys, end, database):
    """The mark of the database says nothing about who owns the file beside it."""
    folder = tmp_path / "demo"
    folder.mkdir()
    if database == "marked":
        mark(folder / "demo.db")
    (folder / f"demo.db{end}").write_bytes(b"not the demo's")
    before = snapshot(folder)
    forbid_opening(monkeypatch)
    message = stop_main(monkeypatch, capsys, folder)
    assert f"demo.db{end}" in message and "Nothing was changed" in message
    assert snapshot(folder) == before


@pytest.mark.parametrize("name", ["demo.db", "demo.db-journal", "outbox.log", "no-cache.sqlite3"])
@pytest.mark.parametrize(
    "variable", ["LOSS_DESK_DB", "LOSS_DESK_OUTBOX_LEDGER", "LOSS_DESK_POLICY_VECTOR_CACHE"]
)
def test_a_demo_path_that_is_a_working_path_stops_the_command(
    tmp_path, monkeypatch, capsys, name, variable
):
    folder = tmp_path / "demo"
    folder.mkdir()
    mark(folder / "demo.db")
    (folder / name).touch()
    monkeypatch.setenv(variable, str(tmp_path / "other" / ".." / "demo" / name))
    before = snapshot(folder)
    forbid_opening(monkeypatch)
    message = stop_main(monkeypatch, capsys, folder)
    assert "is also a working file" in message and variable in message
    assert snapshot(folder) == before


def test_the_default_working_paths_are_protected_without_any_variable(tmp_path):
    own = synthetic_demo.demo_settings(tmp_path / "demo", SETTINGS, ())
    synthetic_demo.check_places(own, SETTINGS)
    elsewhere = replace(SETTINGS, database_path=tmp_path / "other.db")
    with pytest.raises(DemoStopped, match="working file"):
        synthetic_demo.check_places(replace(own, outbox_ledger_path=LEDGER), elsewhere)


def link_folder(link: Path, target: Path) -> None:
    """A Windows junction, which needs no privilege, or a symbolic link elsewhere."""
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


def test_a_demo_folder_that_leads_elsewhere_stops_the_command(
    tmp_path, working, monkeypatch, capsys
):
    mark(working / "demo.db")  # even a marked file there is not the demo's
    link_folder(tmp_path / "demo", working)
    before = snapshot(working)
    forbid_opening(monkeypatch)
    message = stop_main(monkeypatch, capsys, tmp_path / "demo")
    assert "is a link" in message and snapshot(working) == before


def test_a_linked_parent_folder_does_not_hide_a_working_file(
    tmp_path, working, monkeypatch, capsys
):
    """``.local`` itself may be a link. The real places are compared, not the names."""
    (working / "demo").mkdir()
    mark(working / "demo" / "demo.db")
    link_folder(tmp_path / "local", working)
    monkeypatch.setenv("LOSS_DESK_DB", str(working / "demo" / "demo.db"))
    before = snapshot(working)
    forbid_opening(monkeypatch)
    message = stop_main(monkeypatch, capsys, tmp_path / "local" / "demo")
    assert "is also a working file" in message and snapshot(working) == before


@pytest.mark.parametrize("name", ["demo.db", "demo.db-wal", "outbox.log", "no-cache.sqlite3"])
def test_a_second_name_of_a_working_file_stops_the_command(
    tmp_path, working, monkeypatch, capsys, name
):
    folder = tmp_path / "demo"
    folder.mkdir()
    os.link(working / "loss-desk.db", folder / name)
    before = snapshot(working)
    forbid_opening(monkeypatch)
    message = stop_main(monkeypatch, capsys, folder)
    assert "has a second name" in message and snapshot(working) == before
    assert (folder / name).samefile(working / "loss-desk.db")


def test_a_symbolic_link_to_a_file_stops_the_command(tmp_path, working, monkeypatch, capsys):
    folder = tmp_path / "demo"
    folder.mkdir()
    link = folder / "demo.db"
    try:
        link.symlink_to(working / "loss-desk.db")
    except OSError:  # Windows without the privilege: the same answer from the system
        link.touch()
        real = os.path.islink
        monkeypatch.setattr(os.path, "islink", lambda path: Path(path) == link or real(path))
    before = snapshot(working)
    forbid_opening(monkeypatch)
    message = stop_main(monkeypatch, capsys, folder)
    assert "is a link" in message and snapshot(working) == before


def test_a_file_in_the_place_of_the_demo_folder_stops_the_command(tmp_path, monkeypatch, capsys):
    (tmp_path / "demo").write_text("keep")
    forbid_opening(monkeypatch)
    assert "is not a folder" in stop_main(monkeypatch, capsys, tmp_path / "demo")
    assert (tmp_path / "demo").read_text() == "keep"


@contextmanager
def unreadable(file: Path):
    """Nobody else can open the file: held without sharing on Windows, no rights elsewhere."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        gc.collect()  # a connection of the set-up would keep the file from being held alone
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateFileW.restype = wintypes.HANDLE
        read, share_nothing, open_existing = 0x80000000, 0, 3
        handle = kernel.CreateFileW(str(file), read, share_nothing, None, open_existing, 0, None)
        assert handle != wintypes.HANDLE(-1).value, ctypes.get_last_error()
        try:
            yield
        finally:
            kernel.CloseHandle(wintypes.HANDLE(handle))
    else:
        file.chmod(0)
        try:
            yield
        finally:
            file.chmod(0o600)


def test_a_file_that_cannot_be_read_stops_the_command(tmp_path, monkeypatch, capsys):
    """Even a marked database: what cannot be read shows no mark."""
    folder = tmp_path / "demo"
    folder.mkdir()
    mark(folder / "demo.db")
    before = snapshot(folder)
    with unreadable(folder / "demo.db"):
        with pytest.raises(PermissionError):
            (folder / "demo.db").read_bytes()
        message = stop_main(monkeypatch, capsys, folder)
    assert "or cannot be read" in message and snapshot(folder) == before


def test_partner_submissions_with_other_results_stop_the_command(tmp_path, monkeypatch, capsys):
    from scripts import pressure

    recorded = pressure.replay_surge
    monkeypatch.setattr(pressure, "replay_surge", lambda settings: recorded(settings)[:-1])
    message = stop_main(monkeypatch, capsys, tmp_path / "demo")
    assert "did not give the expected results" in message
    assert file_is_marked(tmp_path / "demo" / "demo.db")  # so the next start can replace it


def test_starting_again_replaces_the_marked_database(start, tmp_path):
    demo = start(*LINE_IDS)
    demo.draft(EMPTY_CLAIM, "B1")
    demo.client.__exit__(None, None, None)
    (tmp_path / "demo" / "notes.txt").write_text("keep")
    again = start()
    assert runs(again.path) == [] and file_is_marked(again.path)
    assert (tmp_path / "demo" / "notes.txt").read_text() == "keep"


def test_a_demo_database_in_use_stops_the_command(start, monkeypatch):
    demo = start()
    before = everything(demo.path)

    def in_use(self, missing_ok=False):
        raise PermissionError("synthetic: in use")

    monkeypatch.setattr(Path, "unlink", in_use)
    with pytest.raises(DemoStopped, match="in use"):
        synthetic_demo.clear_place(demo.path)
    assert everything(demo.path) == before


def test_a_second_demo_stops_before_it_changes_anything(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(synthetic_demo, "DEMO_DIR", tmp_path / "demo")
    monkeypatch.setattr(synthetic_demo, "remove_application_variables", lambda environ: None)
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        monkeypatch.setattr(synthetic_demo, "PORT", other.getsockname()[1])
        assert synthetic_demo.main() == 1
    assert "is in use" in capsys.readouterr().err and not (tmp_path / "demo").exists()


def test_reading_the_mark_changes_nothing(tmp_path):
    database = tmp_path / "a b#c%20.db"  # characters with a meaning in a database address
    seed_database(database)
    before = snapshot(tmp_path)
    assert not file_is_marked(database) and snapshot(tmp_path) == before
    execute(database, "INSERT INTO app_meta VALUES (?, ?)", MARK_KEY, MARK_VALUE)
    assert file_is_marked(database)
    assert not file_is_marked(tmp_path / "absent.db") and not (tmp_path / "absent.db").exists()


# The AI unavailable -------------------------------------------------------------------------


def test_without_a_gateway_the_demo_shows_the_facts_and_no_control(start):
    demo = start(*LINE_IDS, model=Settings())
    html = panel(demo.client, DRIVER_CLAIM)
    assert controls(html) == set() and "Prepare draft" not in html
    message = draft.message_for(draft.NOT_CONFIGURED)
    assert message in words(html) and "JVM-EV-260043" in html
    assert outcome(demo.prepare(DRIVER_CLAIM, "A")) == ("error", message)
    assert runs(demo.path) == [] and ledger(demo.path) == []
    assert "unavailable: no FDE gateway configured" in synthetic_demo.guide(demo.app)


def test_a_gateway_that_cannot_be_reached_gives_a_plain_message_and_no_draft(start):
    demo = start(*LINE_IDS)
    lost = ConnectionClosedError(endpoint_url="https://gateway.example.test")
    model = demo.script(lost, lost)
    kind, text = outcome(demo.prepare(EMPTY_CLAIM, "B1"))
    assert kind == "error" and text.startswith("No AI draft:") and len(model.calls) == 2
    assert [(run["status"], run["note_text"]) for run in runs(demo.path)] == [("NO_DRAFT", None)]
    html = panel(demo.client, EMPTY_CLAIM)
    assert "Already on file" in html and text in words(html)


def test_the_guide_names_the_lines_and_the_partner_claim(start):
    demo = start("B1")
    text = synthetic_demo.guide(demo.app)
    assert f"/claims/{demo.partner}#next-request" in text
    assert "Lines on       B1\n" in text and "real model calls" in text
    assert SECOND_CLAIM not in text
    assert "none: every request shows Pending approval" in synthetic_demo.guide(start().app)
