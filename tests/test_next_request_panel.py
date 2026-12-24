"""NR-04: the "Next request" panel on the claim page, and its isolated demo preview."""

from __future__ import annotations

import json
import os
import re
import socket
import sqlite3
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

from app.config import PROJECT_ROOT, Settings
from app.db import connect, transaction
from app.main import create_app
from app.modernization.policy_privacy import ClaimPseudonymizer
from app.routes import web
from scripts import next_request_preview
from tests.conftest import choose_role, csrf_from
from tests.next_request_access_support import (
    FIRST_ADJUSTER,
    FIRST_CLAIM,
    SECOND_ADJUSTER,
    SECOND_CLAIM,
    add_second_adjuster,
    assign,
)
from tests.next_request_scenarios import EXAMPLES, TEXTS, claim_number_for

PANEL_RE = re.compile(r'<section class="next-request".*?</section>', re.S)
DRIVER_CLAIM = "JVM-CL-260015"
DECIDED_CLAIM = "JVM-CL-250902"
OTHER_ROLES = ["maya.chen", "priya.nair", "theo.martin"]
# Words and markers that only the panel produces. None may reach anybody else.
ASSISTANT_ONLY = (
    "next-request", "next_request", "data-line", "preview_line", "Next request",
    "Internal step", "Customer request", "Already on file", "Pending approval",
    "Follow-up on the driver statement", *TEXTS.values(),
)  # fmt: skip


def panel(client, claim_number, **params) -> str:
    response = client.get(f"/claims/{claim_number}", params=params)
    assert response.status_code == 200
    found = PANEL_RE.search(response.text)
    return found.group(0) if found else ""


def words(html: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


def tables(path) -> dict[str, list[tuple]]:
    with sqlite3.connect(path) as connection:
        names = [
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        ]
        return {name: connection.execute(f"SELECT * FROM {name}").fetchall() for name in names}  # noqa: S608


@pytest.fixture
def adjuster(client):
    choose_role(client, FIRST_ADJUSTER)
    return client


@pytest.fixture
def preview(tmp_path):
    app = next_request_preview.build_preview_app(tmp_path / "preview")
    with TestClient(app) as client:
        choose_role(client, FIRST_ADJUSTER)
        yield client


# Criterion 11: who sees it ----------------------------------------------------------------


def test_only_the_assigned_adjuster_sees_the_panel(app, client):
    path = app.state.settings.database_path
    add_second_adjuster(path)
    before = tables(path)
    for actor_id, claim_number, visible in (
        (FIRST_ADJUSTER, FIRST_CLAIM, True),
        (SECOND_ADJUSTER, SECOND_CLAIM, True),
        (FIRST_ADJUSTER, SECOND_CLAIM, False),
        (SECOND_ADJUSTER, FIRST_CLAIM, False),
        *[(actor, FIRST_CLAIM, False) for actor in OTHER_ROLES],
    ):
        client.cookies.clear()
        client.cookies.set("loss_desk_actor", actor_id)
        page = client.get(f"/claims/{claim_number}")
        assert page.status_code == 200  # the claim page itself is unchanged
        assert ("data-next-request" in page.text) is visible, (actor_id, claim_number)
        record = client.get(f"/api/claims/{claim_number}")
        assert record.status_code == 200
        for marker in ASSISTANT_ONLY:
            assert marker not in record.text, marker  # the claim API never carries findings
            assert visible or marker not in page.text, (marker, actor_id)
    assert tables(path) == before  # opening a page records nothing


def test_the_panel_sits_between_the_brief_and_the_policy_wording(client):
    def sections(html):
        names = "claim-brief|next-request|policy-wording|claim-survey"
        return re.findall(rf'<section class="({names})"', html)

    choose_role(client, FIRST_ADJUSTER)
    url = f"/claims/{DRIVER_CLAIM}"
    page = client.get(url)
    question = {"csrf": csrf_from(page), "question": "Is wind damage covered?"}
    answered = client.post(f"{url}/policy-wording", data=question)
    assert answered.status_code == 200
    for html in (page.text, answered.text):
        assert sections(html) == ["claim-brief", "next-request", "policy-wording", "claim-survey"]
    choose_role(client, "maya.chen")
    assert sections(client.get(url).text) == ["claim-brief", "policy-wording", "claim-survey"]


def test_reassignment_removes_the_panel(app, adjuster):
    path = app.state.settings.database_path
    add_second_adjuster(path)
    assert panel(adjuster, FIRST_CLAIM)
    assign(path, FIRST_CLAIM, SECOND_ADJUSTER)
    assert not panel(adjuster, FIRST_CLAIM)


def test_an_access_check_that_fails_hides_the_panel(adjuster, monkeypatch, caplog):
    def broken(*args):
        raise sqlite3.OperationalError(f"locked {FIRST_CLAIM}")

    monkeypatch.setattr(web, "authorize_claim", broken)
    assert not panel(adjuster, FIRST_CLAIM)
    message = [item.getMessage() for item in caplog.records if "panel_access" in item.getMessage()]
    assert message and FIRST_CLAIM not in message[0]


def test_an_error_while_building_the_panel_keeps_the_page(adjuster, monkeypatch, caplog):
    """The panel's own failure only. A database that cannot be read at all still fails the
    claim page before the panel is built, as it did before NR-04.
    """

    def broken(*args, **kwargs):
        raise RuntimeError(f"unreadable {FIRST_CLAIM}")

    monkeypatch.setattr(web, "next_request_panel", broken)
    assert "Records could not be read. Try again." in panel(adjuster, FIRST_CLAIM)
    message = [item.getMessage() for item in caplog.records if "panel_unavail" in item.getMessage()]
    assert message and FIRST_CLAIM not in message[0]


# Criteria 8, 9, 12 and 13: the normal application -------------------------------------------


@pytest.mark.parametrize("example", EXAMPLES, ids=lambda item: item.claim_number)
def test_the_normal_panel_switches_nothing_on(adjuster, example):
    html = panel(adjuster, claim_number_for(adjuster, example), preview_line="B1")
    assert f'data-outcome="{example.outcome}"' in html
    assert ("Pending approval" in html) is (example.outcome == "open")
    for control in ("<form", "<button", "<input", "Demo preview", *TEXTS.values()):
        assert control not in html
    assert 'data-line="A"' in html if "A" in example.offered else 'data-line="A"' not in html


def test_evidence_on_file_comes_before_the_choice(adjuster):
    html = panel(adjuster, DRIVER_CLAIM)
    text = words(html)
    assert html.index("Already on file") < html.index('data-area="customer"')
    assert "Driver statement JVM-EV-260043 &middot; Statement &middot; added 2026-10-27" in text
    assert re.search(r'data-on-file="JVM-EV-260043".*?status--received">Received<', html)
    statement, estimate = re.findall(r'<small id="on-file-B\d">(.*?)</small>', html)
    assert words(statement) == "On file: JVM-EV-260043 Received"
    assert estimate == "None on file"


def test_the_internal_step_and_the_customer_request_are_separate(adjuster):
    html = panel(adjuster, DRIVER_CLAIM)
    internal, customer = html.split('data-area="customer"')
    assert "The evidence reviewer acts" in internal and 'data-line="A"' in internal
    assert "You choose the document" in customer and 'data-line="A"' not in customer


@pytest.mark.parametrize("claim_number", [DRIVER_CLAIM, FIRST_CLAIM, "JVM-CL-260014"])
def test_nothing_is_called_missing_or_recommended(preview, adjuster, claim_number):
    for client in (adjuster, preview):
        html = panel(client, claim_number)
        assert not re.search(r"missing|recommend|suggest|outstanding|still need", html, re.I)
        assert "checked" not in html.replace("checked the records", "")


def test_no_amount_is_shown_and_missing_migration_is_a_fact(adjuster):
    html = panel(adjuster, DECIDED_CLAIM)
    assert "No request needed." in html and "no amount on record" in html
    for example in EXAMPLES:
        assert not re.search(r"\$\s?\d", panel(adjuster, claim_number_for(adjuster, example)))


def test_an_evidence_title_is_escaped(app, adjuster):
    with transaction(app.state.settings.database_path) as connection:
        connection.execute("UPDATE evidence SET title = '<script>alert(1)</script>'")
    html = panel(adjuster, DRIVER_CLAIM)
    assert "<script>" not in html and "&lt;script&gt;" in html
    assert 'data-line="A"' not in html  # no longer titled "Driver statement"


def test_an_unknown_evidence_type_gives_manual_review(app, adjuster):
    with transaction(app.state.settings.database_path) as connection:
        connection.execute("UPDATE evidence SET category = 'photos'")
    html = panel(adjuster, DRIVER_CLAIM)
    assert "Manual review." in html and "JVM-EV-260043" in html
    assert "data-area" not in html


@pytest.mark.parametrize("snapshot", ['{"schemaVersion": 9}', '{"schemaVersion": 9, "OS": 1}'])
def test_unsupported_coverage_gives_manual_review_on_the_page(app, preview, snapshot):
    path = preview.app.state.settings.database_path
    with transaction(path) as connection:
        connection.execute("UPDATE claims SET coverage_snapshot_json = ?", (snapshot,))
    html = panel(preview, DRIVER_CLAIM, preview_line="A")
    assert "Manual review." in html and "coverage recorded on this claim cannot be read" in html
    assert "data-area" not in html and TEXTS["A"] not in html


@pytest.mark.parametrize("actor_id", [FIRST_ADJUSTER, *OTHER_ROLES])
def test_an_unknown_claim_status_opens_the_page_without_any_transition(app, client, actor_id):
    path = app.state.settings.database_path
    with transaction(path) as connection:
        connection.execute("UPDATE claims SET status = 'ARCHIVED'")
    choose_role(client, actor_id)
    page = client.get(f"/claims/{DRIVER_CLAIM}")
    assert page.status_code == 200 and "Archived" in page.text
    assert "/transition" not in page.text and "/decision" not in page.text
    html = panel(client, DRIVER_CLAIM)
    assert bool(html) is (actor_id == FIRST_ADJUSTER)
    if html:
        assert "Manual review." in html and "claim status is not recognised" in html
        assert "JVM-EV-260043" in html and "data-area" not in html


def test_known_statuses_offer_the_same_transitions_as_before(app, adjuster):
    for status, allowed in app.state.allowed_transitions.items():
        with transaction(app.state.settings.database_path) as connection:
            connection.execute("UPDATE claims SET status = ?", (status.value,))
        page = adjuster.get(f"/claims/{DRIVER_CLAIM}").text
        select = re.search(r'<select id="target".*?</select>', page, re.S)
        shown = re.findall(r'<option value="(\w+)"', select.group(0)) if select else []
        assert sorted(shown) == sorted(item.value for item in allowed), status


def test_the_internal_step_is_one_line_when_nothing_waits(adjuster):
    html = panel(adjuster, FIRST_CLAIM)
    internal, _ = html.split('data-area="customer"')
    assert "Nothing is waiting for the evidence reviewer." in internal
    assert "next-request__areas--single" in html
    assert "next-request__areas--single" not in panel(adjuster, DRIVER_CLAIM)


FOLLOW_UP_NOTE = (
    "No follow-up draft is offered: it needs exactly one waiting statement titled "
    '"Driver statement".'
)


@pytest.mark.parametrize(
    ("change", "noted", "offered"),
    [
        ("", False, True),
        ("title = ' DRIVER statement '", False, True),
        ("title = 'Statement of the driver'", True, False),
        ("title = 'Witness statement'", True, False),
        ("category = 'report'", False, False),  # no statement waits
        ("status = 'VERIFIED'", False, False),
    ],
)
def test_the_panel_says_why_a_waiting_statement_has_no_follow_up(
    app, adjuster, change, noted, offered
):
    with transaction(app.state.settings.database_path) as connection:
        if change:
            connection.execute(f"UPDATE evidence SET {change}")  # noqa: S608
    html = panel(adjuster, DRIVER_CLAIM)
    assert (FOLLOW_UP_NOTE in words(html)) is noted
    assert ('data-line="A"' in html) is offered


def test_two_waiting_driver_statements_are_listed_and_explained(app, adjuster):
    path = app.state.settings.database_path
    copied = "claim_id, title, category, body, source, status, added_by, created_at, sha256"
    with transaction(path) as connection:
        connection.execute(
            f"INSERT INTO evidence(evidence_number, {copied}) SELECT 'JVM-EV-990001', {copied} "  # noqa: S608
            "FROM evidence WHERE title = 'Driver statement'"
        )
    html = panel(adjuster, DRIVER_CLAIM)
    internal, _ = html.split('data-area="customer"')
    assert "JVM-EV-990001" in internal and internal.count("<li>") == 2
    assert words(internal).count(FOLLOW_UP_NOTE) == 1 and 'data-line="A"' not in html
    with transaction(path) as connection:
        connection.execute("UPDATE claims SET status = 'READY_DECISION'")
    assert "data-follow-up-note" not in panel(adjuster, DRIVER_CLAIM)  # nothing is offered


def test_a_shown_text_and_its_hint_are_never_visible_together(preview):
    """The page script swaps the two when another document is chosen (checked in a browser)."""
    hint = r'<p class="next-request__hint" role="status" data-preview-hint( hidden)?>'
    for claim_number, line_id, hidden in (
        (FIRST_CLAIM, None, False),
        (FIRST_CLAIM, "B1", True),
        (DRIVER_CLAIM, "B2", True),
    ):
        params = {"preview_line": line_id} if line_id else {}
        html = panel(preview, claim_number, **params)
        assert [bool(item) for item in re.findall(hint, html)] == [hidden]
        assert ("data-preview-text" in html) is (line_id is not None)


def test_the_two_verified_record_counts_are_explained(adjuster):
    text = words(panel(adjuster, DRIVER_CLAIM))
    assert "Verified records: 0 Resuming the review needs at least 1 verified record." in text
    assert "later move to Ready for decision needs at least 2 verified records" in text
    assert "It does not name a document." in text


def test_the_panel_is_accessible_and_uses_the_page_landmarks(preview):
    html = panel(preview, DRIVER_CLAIM, preview_line="A")
    assert 'aria-labelledby="next-request-title"' in html and 'role="status"' in html
    ids = re.findall(r'\bid="([^"]+)"', html)
    assert len(ids) == len(set(ids))
    for target in re.findall(r'(?:for|aria-describedby)="([^"]+)"', html):
        assert target in ids
    assert "<legend>Document</legend>" in html


# The demo preview ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("claim_number", "line_id", "badge"),
    [
        (DRIVER_CLAIM, "A", "Internal follow-up for the evidence reviewer Not sent Please"),
        (FIRST_CLAIM, "B1", "Customer request: Statement Not sent Recipient not confirmed"),
        (FIRST_CLAIM, "B2", "Customer request: Repair estimate Not sent Recipient not confirmed"),
        ("JVM-CL-260014", "B1", "Customer request: Statement Not sent Recipient not confirmed"),
    ],
)
def test_the_preview_shows_the_exact_base_text(preview, claim_number, line_id, badge):
    assert "data-preview-text" not in panel(preview, claim_number)  # nothing before a choice
    html = panel(preview, claim_number, preview_line=line_id)
    assert f"<blockquote>{TEXTS[line_id]}</blockquote>" in html
    assert badge in words(html) and "not by AI" in html and "not approving it" in html
    assert "Demo preview, synthetic data" in html and "Pending approval" not in html
    area = "internal" if line_id == "A" else "customer"
    card = re.search(rf'data-area="{area}".*?(?=data-area=|</section>)', html, re.S).group(0)
    assert TEXTS[line_id] in card  # the text appears in the area it belongs to
    assert html.count('id="next-request-result"') == 1
    assert set(re.findall(r'action="[^"#]*#([^"]+)"', html)) == {"next-request-result"}
    ticked = re.findall(r'value="(\w+)" required checked', html)
    assert ticked == ([] if line_id == "A" else [line_id])  # the choice stays visible


@pytest.mark.parametrize(
    ("claim_number", "value"),
    [
        (FIRST_CLAIM, "A"),
        (FIRST_CLAIM, ""),
        (FIRST_CLAIM, "<b>forged</b>"),
    ],
)
def test_the_preview_refuses_what_is_not_offered(preview, claim_number, value):
    html = panel(preview, claim_number, preview_line=value)
    assert "Choose one of the requests listed for this claim." in html
    assert "data-preview-text" not in html and "forged" not in html


@pytest.mark.parametrize("status", ["READY_DECISION", "APPROVED", "DENIED"])
@pytest.mark.parametrize("value", ["B1", "<b>forged</b>"])
def test_a_claim_without_requests_never_asks_for_a_choice(preview, status, value):
    with transaction(preview.app.state.settings.database_path) as connection:
        connection.execute("UPDATE claims SET status = ?", (status,))
    html = panel(preview, FIRST_CLAIM, preview_line=value)
    assert "No request needed." in html and "Choose one of the requests" not in html
    assert "data-preview-text" not in html and "forged" not in html


def test_every_preview_page_carries_the_demo_strip(app, client, preview):
    strip = 'class="demo-bar"'
    for actor_id in (FIRST_ADJUSTER, *OTHER_ROLES):
        choose_role(preview, actor_id)
        choose_role(client, actor_id)
        for page in ("/", "/claims", f"/claims/{DRIVER_CLAIM}", "/claims/JVM-CL-000000"):
            assert strip in preview.get(page).text, (actor_id, page)
            assert strip not in client.get(page).text, (actor_id, page)
    preview.cookies.clear()
    assert strip in preview.get("/welcome").text


def test_the_preview_keeps_the_access_rule(preview):
    assert not panel(preview, SECOND_CLAIM, preview_line="B1")
    choose_role(preview, SECOND_ADJUSTER)
    assert panel(preview, SECOND_CLAIM) and not panel(preview, FIRST_CLAIM, preview_line="B1")
    choose_role(preview, "maya.chen")
    assert not panel(preview, FIRST_CLAIM, preview_line="B1")


def test_the_preview_changes_no_data_and_calls_no_network(preview, monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("network used")

    path = preview.app.state.settings.database_path
    before = tables(path)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    for line_id, claim_number in (("A", DRIVER_CLAIM), ("B1", FIRST_CLAIM), ("B2", FIRST_CLAIM)):
        assert "data-preview-text" in panel(preview, claim_number, preview_line=line_id)
    assert tables(path) == before
    assert preview.app.state.brief_gateway is None


def test_one_browser_keeps_two_separate_roles(client, preview):
    """Browsers share cookies between ports of one host, so both clients use one jar."""
    preview.cookies.jar = client.cookies.jar
    client.cookies.clear()
    choose_role(client, "maya.chen")
    assert preview.get("/", follow_redirects=False).headers["location"] == "/welcome"
    choose_role(preview, FIRST_ADJUSTER)
    assert panel(preview, FIRST_CLAIM) and not panel(client, FIRST_CLAIM)
    assert "Maya Chen</strong>\n          <span>" in client.get("/").text
    choose_role(client, FIRST_ADJUSTER)
    choose_role(preview, "maya.chen")
    assert panel(client, FIRST_CLAIM) and not panel(preview, FIRST_CLAIM)
    assert sorted(cookie.name for cookie in client.cookies.jar) == [
        "loss_desk_actor",
        "loss_desk_preview_actor",
    ]
    token = csrf_from(client.get(f"/claims/{FIRST_CLAIM}"))
    choose_role(preview, FIRST_ADJUSTER)
    refused = preview.post("/session/clear", data={"csrf": token}, follow_redirects=False)
    assert refused.status_code == 403  # a form token of one application fails in the other
    left = client.post("/session/clear", data={"csrf": token}, follow_redirects=False)
    assert left.status_code == 303 and panel(preview, FIRST_CLAIM)


def test_the_preview_process_reads_no_application_variables(tmp_path):
    """The real start-up path in a fresh process, with every variable set to a trap."""
    code = """
import json, os, sys
from scripts import next_request_preview as preview
assert "app.main" not in sys.modules
preview.PREVIEW_DIR = __import__("pathlib").Path(sys.argv[1])
seen = {}
preview.uvicorn.run = lambda app, **options: seen.update(app=app, options=options)
import app.modernization.policy_privacy as privacy
preview.main()
from app import main
state = seen["app"].state
left = [n for n in os.environ if n.startswith(("LOSS_DESK_", "FDE_", "AWS_"))]
trap = privacy.ClaimPseudonymizer("trap-key")
print(json.dumps({
    "left": left,
    "access_log": seen["options"]["access_log"],
    "host": seen["options"]["host"],
    "module_app": [str(main.app.state.settings.database_path), main.app.state.next_request_preview],
    "gateways": [state.brief_gateway is None, main.app.state.brief_gateway is None],
    "log_key": state.policy_pseudonymizer("X") == trap("X"),
    "module_log_key": main.app.state.policy_pseudonymizer("X") == trap("X"),
}))
"""
    trap = tmp_path / "trap.db"
    env = {
        **os.environ,
        "LOSS_DESK_DB": str(trap),
        "LOSS_DESK_OUTBOX_LEDGER": str(tmp_path / "trap.log"),
        "LOSS_DESK_POLICY_LOG_KEY": "trap-key",
        "LOSS_DESK_MODEL_PROVIDER": "bedrock",
        "LOSS_DESK_BEDROCK_MODEL_ID": "trap-model",
        "FDE_GATEWAY_BASE_URL": "https://gateway.example",
        "AWS_REGION": "us-east-1",
    }
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code, str(tmp_path / "preview")],
        cwd=PROJECT_ROOT, env=env, capture_output=True, text=True, timeout=60,
    )  # fmt: skip
    assert done.returncode == 0, done.stderr
    result = json.loads(done.stdout.splitlines()[-1])
    assert result["left"] == [] and result["access_log"] is False
    assert result["host"] == "127.0.0.1" and result["gateways"] == [True, True]
    assert result["module_app"] == [str(Settings().database_path), False]
    assert result["log_key"] is False and result["module_log_key"] is False
    assert not trap.exists() and not (tmp_path / "trap.log").exists()


def test_the_preview_ignores_the_environment_and_the_working_files(tmp_path, monkeypatch):
    working = tmp_path / "working.db"
    ledger = tmp_path / "working.log"
    for file in (working, ledger):
        file.write_text("keep")
    monkeypatch.setenv("LOSS_DESK_DB", str(working))
    monkeypatch.setenv("LOSS_DESK_OUTBOX_LEDGER", str(ledger))
    monkeypatch.setenv("LOSS_DESK_MODEL_PROVIDER", "bedrock")
    monkeypatch.setenv("FDE_GATEWAY_BASE_URL", "https://gateway.example")
    monkeypatch.setenv("LOSS_DESK_POLICY_LOG_KEY", "trap-key")
    app = next_request_preview.build_preview_app(tmp_path / "preview")
    settings = app.state.settings
    assert {settings.database_path.parent, settings.outbox_ledger_path.parent} == {
        tmp_path / "preview"
    }
    assert app.state.brief_gateway is None and settings.fde_gateway_base_url == ""
    assert app.state.policy_pseudonymizer("X") != ClaimPseudonymizer("trap-key")("X")
    assert working.read_text() == ledger.read_text() == "keep"
    assert next_request_preview.PREVIEW_DIR != Settings().database_path.parent


def test_each_preview_start_rebuilds_its_database(tmp_path):
    first = next_request_preview.build_preview_app(tmp_path)
    with transaction(first.state.settings.database_path) as connection:
        connection.execute("DELETE FROM evidence")
    again = next_request_preview.build_preview_app(tmp_path)
    with connect(again.state.settings.database_path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM evidence").fetchone()[0] > 0


def test_the_normal_application_never_starts_in_preview(app, monkeypatch):
    assert app.state.next_request_preview is False
    monkeypatch.setenv("LOSS_DESK_ENV", "demo preview")
    monkeypatch.setenv("LOSS_DESK_NEXT_REQUEST_PREVIEW", "1")
    assert create_app(Settings.from_env()).state.next_request_preview is False
