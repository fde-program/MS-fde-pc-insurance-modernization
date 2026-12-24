"""NR-09: the panel's states, the draft with its "why", the trace, and who sees them."""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from app.db import transaction
from app.main import create_app
from app.modernization import next_request_audit as audit
from app.modernization import next_request_draft as draft
from app.modernization import next_request_rules as rules
from app.modernization import next_request_store as store
from app.modernization import next_request_tools as tools
from app.modernization import next_request_view as view
from app.modernization.policy_logging import redact_claim_path
from app.routes import web
from tests.conftest import choose_role
from tests.next_request_access_support import (
    FIRST_ADJUSTER,
    SECOND_ADJUSTER,
    add_second_adjuster,
    assign,
)
from tests.next_request_draft_support import (
    ANSWERS,
    DRIVER_CLAIM,
    EMPTY_CLAIM,
    REASSIGN,
    THROTTLED,
    VALID,
    audits,
    begin,
    complete,
    everything,
    execute,
    fail_audit,
    fresh,
    provider_error,
    repair,
    runs,
    set_partner,
    settings_for,
    suppress,
    switch_on,
)
from tests.next_request_fakes import reply, scripted_gateway, text_block, tool_block
from tests.next_request_review_support import (
    make_draft,
    make_failed_run,
    panel,
    post_review,
    set_run,
    words,
)
from tests.next_request_scenarios import TEXTS

CUSTOMER_BADGE = "AI-drafted request - not sent - recipient not confirmed"
INTERNAL_BADGE = "AI-drafted internal follow-up for the evidence reviewer - not sent"
OTHER_ROLES = ["maya.chen", "priya.nair", "theo.martin"]
REASON = "The customer already gave this statement by phone."


@pytest.fixture
def path(app):
    return app.state.settings.database_path


@pytest.fixture
def adjuster(app, path, client, monkeypatch):
    app.state.settings = settings_for(path)
    app.state.next_request_gateway, _ = scripted_gateway()
    switch_on(monkeypatch)  # in this test only
    choose_role(client, FIRST_ADJUSTER)
    return client


def states(html) -> list[str]:
    return re.findall(r'data-run-state="(\w+)"', html)


def messages(html) -> list[str]:
    found = re.findall(r'<p class="next-request__state[^>]*role="status">(.*?)</p>', html, re.S)
    return [words(item) for item in found]


def trace_rows(html) -> list[dict[str, str]]:
    table = re.search(r"<tbody>(.*?)</tbody>", html, re.S)
    if not table:
        return []
    cells = r'<td data-label="(\w+)">(.*?)</td>'
    return [
        {name: words(cell) for name, cell in re.findall(cells, row, re.S)}
        for row in re.findall(r"<tr .*?</tr>", table.group(1), re.S)
    ]


def totals(html) -> dict[str, str]:
    listed = re.search(r'<dl class="next-request__totals">(.*?)</dl>', html, re.S).group(1)
    return dict(re.findall(r"<dt>(.*?)</dt><dd>(.*?)</dd>", listed))


# The rule result: "Prepare draft" only for an approved line -------------------------------------


def test_nothing_is_switched_on_in_the_application(app, client):
    assert rules.APPROVED_LINES == frozenset()
    choose_role(client, FIRST_ADJUSTER)
    html = panel(client)
    assert "Pending approval" in html
    for control in ("<form", "<button", "<input", "Prepare draft", "AI drafting unavailable"):
        assert control not in html


def test_an_approved_line_gets_its_control_and_nothing_is_preselected(adjuster):
    html = panel(adjuster)
    internal, customer = html.split('data-area="customer"')
    assert "Pending approval" not in html
    assert '<input type="hidden" name="line" value="A">' in internal
    assert re.findall(r'type="radio"[^>]*name="line" value="(\w+)" required', customer) == [
        "B1", "B2",
    ]  # fmt: skip
    assert "checked" not in html.replace("checked the records", "")
    assert html.count(">Prepare draft</button>") == 2 and " disabled" not in html
    assert set(re.findall(r'<form method="post" action="([^"]+)"', html)) == {
        f"/claims/{DRIVER_CLAIM}/next-request"
    }
    assert html.index("Already on file") < html.index("Prepare draft")


@pytest.mark.parametrize("line_id", ["A", "B1", "B2"])
def test_each_line_is_approved_alone(adjuster, monkeypatch, line_id):
    switch_on(monkeypatch, line_id)
    html = panel(adjuster)
    assert re.findall(r'name="line" value="(\w+)"', html) == [line_id]
    assert html.count("Prepare draft</button>") == 1
    assert html.count(">Pending approval<") == (1 if line_id == "A" else 2)


def test_a_claim_without_requests_has_no_control(path, adjuster):
    execute(path, "UPDATE claims SET status = 'READY_DECISION'")
    html = panel(adjuster)
    assert "No request needed." in html and "<form" not in html


@pytest.mark.parametrize("problem", ["no gateway", "no prices"])
def test_without_a_model_the_panel_says_why_and_offers_no_control(app, adjuster, problem):
    if problem == "no gateway":
        app.state.next_request_gateway = None
        expected = "AI drafting unavailable: No AI model is configured for this environment."
    else:
        app.state.settings = create_app().state.settings
        expected = "AI drafting unavailable: the model's prices are not set."
    html = panel(adjuster)
    assert expected in html.replace("&#39;", "'")
    assert "Already on file" in html and "<form" not in html and "Pending approval" not in html


# In progress ------------------------------------------------------------------------------------


def test_a_running_draft(path, adjuster):
    begin(path)
    html = panel(adjuster)
    assert states(html) == ["in_progress"]
    assert "Checking records and drafting. This can take up to 45 seconds." in messages(html)[0]
    assert html.count("Prepare draft</button>") == html.count(" disabled>Prepare draft") == 2
    set_run(path, runs(path)[0]["run_id"], started_at="2026-12-01T08:00:00.000Z")
    html = panel(adjuster)
    assert states(html) == ["no_draft"]
    assert messages(html) == ["No AI draft: the run did not finish. Try again."]
    assert " disabled" not in html


def test_the_progress_text_waits_in_the_form(adjuster):
    """The page script shows it on submit (checked in a browser)."""
    html = panel(adjuster)
    hidden = re.findall(r"hidden data-next-request-progress><p>(.*?)</p>", html)
    assert [words(item) for item in hidden] == [
        "Checking records and drafting... This can take up to 45 seconds."
    ] * 2


# No draft: one message per reason ---------------------------------------------------------------

TOOL_REPLY = reply(text_block(ANSWERS["B1"]), tool_block("update_claim_status", value="marker"))
SECURITY = "Run stopped for security reasons. Nothing was drafted. The attempt was recorded."


@pytest.mark.parametrize(
    ("script", "message", "status"),
    [
        ([TOOL_REPLY], SECURITY, "Blocked the reply asked for a tool"),
        (
            [reply(text_block("free text"))],
            "No AI draft: the AI answer did not have the required form.", "Answered",
        ),
        (
            [reply(text_block(ANSWERS["B2"]))],
            "No AI draft: the AI answer was for a different request.", "Answered",
        ),
        (
            [provider_error("AccessDeniedException", 403)],
            "No AI draft: The model service refused access.", "Failed access denied",
        ),
    ],
)  # fmt: skip
def test_a_run_without_a_draft_names_its_reason(path, adjuster, script, message, status):
    make_failed_run(path, *script)
    html = panel(adjuster)
    assert states(html) == ["no_draft"] and messages(html) == [message]
    assert ("next-request__state--stop" in html) is (message == SECURITY)
    assert trace_rows(html)[-1]["Status"] == status
    # The rule result stays, and there is nothing to review.
    assert "Already on file" in html and html.count("Prepare draft</button>") == 2
    for absent in ("Approve draft", "Reject draft", "<blockquote", "AI-drafted", "marker"):
        assert absent not in html


@pytest.mark.parametrize("code", sorted({str(code) for code in draft._MESSAGES}))
def test_every_failure_code_has_one_plain_message(path, adjuster, code):
    run_id, _ = make_failed_run(path, THROTTLED, THROTTLED)
    set_run(path, run_id, failure_code=code)
    [message] = messages(panel(adjuster))
    assert message and code not in message.split()
    if code == "not_authorized":  # the reader has access now
        assert message == "No AI draft: access to the claim changed while drafting."


def test_a_failed_run_leaves_an_open_draft_reviewable(path, adjuster):
    kept = make_draft(path)
    make_failed_run(path, THROTTLED, THROTTLED)
    html = panel(adjuster)
    assert states(html) == ["no_draft", "draft"]
    assert f"/next-request/{kept}/approve" in html and "Earlier drafts" not in html
    assert "A new draft replaces the open one." in html


# The draft (criterion 2) ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("line_id", "badge"), [("A", INTERNAL_BADGE), ("B1", CUSTOMER_BADGE), ("B2", CUSTOMER_BADGE)]
)
def test_the_draft_shows_its_badge_text_and_review(path, adjuster, line_id, badge):
    run_id = make_draft(path, line_id=line_id)
    html = panel(adjuster)
    assert states(html) == ["draft"]
    assert f"<blockquote>{TEXTS[line_id]}</blockquote>" in html
    other = CUSTOMER_BADGE if badge == INTERNAL_BADGE else INTERNAL_BADGE
    assert html.count(badge) == 1 and other not in html
    for action in ("approve", "reject"):
        assert f'action="/claims/{DRIVER_CLAIM}/next-request/{run_id}/{action}"' in html
    assert re.search(r'<textarea[^>]*name="reason"[^>]*maxlength="500" required', html)
    assert "Do not include personal details." in html
    assert "I reviewed the partner intake" not in html


def test_the_note_is_escaped(path, adjuster):
    run_id = make_draft(path)
    set_run(path, run_id, note_text="<img src=x onerror=alert(1)>")
    html = panel(adjuster)
    assert "<img" not in html and "&lt;img src=x onerror=alert(1)&gt;" in html


def test_the_why_is_the_stored_one(path, adjuster):
    make_draft(path, line_id="A")
    html = panel(adjuster)
    why = words(re.search(r'<div class="next-request__why">.*?</small>', html, re.S).group(0))
    assert "The adjuster chose this follow-up." in why and "Decision table 0.4, line A." in why
    assert "JVM-EV-260043 Statement, received" in why
    assert "Waiting for the evidence reviewer: JVM-EV-260043" in why
    assert "Not a partner claim." in why and "Model example.synthetic-model-v1" in why
    # The facts change. The "why" stays as it was, and the facts on file are the new ones.
    execute(path, "UPDATE evidence SET status = 'VERIFIED'")
    html = panel(adjuster)
    assert states(html) == ["stale"]
    again = words(re.search(r'<div class="next-request__why">.*?</small>', html, re.S).group(0))
    assert again == why
    assert re.search(r'data-on-file="JVM-EV-260043".*?status--verified">Verified<', html)


def test_the_why_never_recommends_the_document(path, adjuster):
    make_draft(path, EMPTY_CLAIM)
    html = panel(adjuster, EMPTY_CLAIM)
    why = words(re.search(r'<div class="next-request__why">.*?</small>', html, re.S).group(0))
    assert "The adjuster selected this document: Statement." in why
    assert "did not recommend it and does not call it mandatory" in why
    assert "Evidence on file then None on file" in why
    assert "missing" not in why


def test_a_flagged_claim_shows_the_confirmation_and_the_stored_flag(path, adjuster):
    set_partner(path, 1)
    make_draft(path)
    html = panel(adjuster)
    assert re.search(r'type="checkbox"[^>]*name="intake_confirmed" value="yes" required>', html)
    approve, reject = html.split("/reject")
    assert "I reviewed the partner intake" in approve
    assert "I reviewed the partner intake" not in reject
    assert html.count("The partner sent a different version of this claim later.") == 2
    assert "Intake details were withheld from the AI." in html


# Reviewed (criterion 1) -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("line_id", "next_step"),
    [
        ("A", "Next, pass the follow-up to the evidence reviewer yourself."),
        ("B1", "Next, you decide who receives the request."),
    ],
)
def test_an_approved_draft(path, adjuster, line_id, next_step):
    run_id = make_draft(path, line_id=line_id)
    post_review(adjuster, run_id, "approve")
    html = panel(adjuster)
    assert states(html) == ["approved"]
    assert messages(html) == [f"Approved. Nothing was sent. Claim status unchanged. {next_step}"]
    assert "Reviewed by" in html and "Eli Brooks" in html and "Approve draft" not in html


def test_a_rejected_draft_shows_its_reason(path, adjuster):
    run_id = make_draft(path)
    post_review(adjuster, run_id, "reject", reason=REASON)
    html = panel(adjuster)
    assert states(html) == ["rejected"]
    assert messages(html) == ["Rejected. Reason recorded. Nothing was sent."]
    assert REASON in html and "Reject draft" not in html


def test_an_expired_draft(path, adjuster):
    run_id = make_draft(path)
    started = store.stamp(datetime.now(UTC) - timedelta(days=7))
    set_run(path, run_id, started_at=started)
    html = panel(adjuster)
    assert states(html) == ["expired"] and messages(html)[0].startswith("Expired.")
    assert "Approve draft" not in html and TEXTS["B1"] in html


def test_a_replaced_draft_and_earlier_rejections_stay_visible(path, adjuster):
    rejected = make_draft(path)
    post_review(adjuster, rejected, "reject", reason=REASON)
    replaced = make_draft(path)
    current = make_draft(path, line_id="B2")
    html = panel(adjuster)
    assert states(html) == ["draft", "replaced", "rejected"]
    newest, earlier = html.split('<details class="next-request__earlier">')
    assert current in newest and "Earlier drafts on this claim (2)" in earlier
    assert replaced in earlier and rejected in earlier and REASON in earlier
    assert "Replaced by a newer draft." in earlier
    assert "/approve" not in earlier and "/reject" not in earlier


def test_only_the_newest_earlier_drafts_are_listed(path, adjuster, monkeypatch):
    monkeypatch.setattr(view, "MAX_EARLIER", 2)
    made = [make_draft(path) for _ in range(4)]
    html = panel(adjuster)
    assert "Earlier drafts on this claim (2 newest)" in html
    assert made[0] not in html and all(run_id in html for run_id in made[1:])


def test_deleted_texts_are_named_as_deleted(path, adjuster):
    run_id = make_draft(path)
    post_review(adjuster, run_id, "reject", reason=REASON)
    set_run(path, run_id, started_at=store.stamp(datetime.now(UTC) - timedelta(days=90)))
    html = panel(adjuster)
    assert html.count("eleted at the end of its retention period of 90 days.") == 2
    assert TEXTS["B1"] not in html and REASON not in html


# The trace (criterion 3) ------------------------------------------------------------------------


def test_the_trace_of_a_draft(path, adjuster):
    run_id = make_draft(path)
    set_run(path, run_id, latency_ms=4321)
    html = panel(adjuster)
    assert f'<details class="next-request__trace" data-trace="{run_id}">' in html  # collapsed
    assert f"Run ID <code>{run_id}</code>" in html
    rows = trace_rows(html)
    assert [(row["Step"], row["Action"], row["Authorization"], row["Status"]) for row in rows] == [
        ("1", "Read the claim snapshot Code, read-only", "Allowed", "Done"),
        ("2", "List the evidence on file Code, read-only", "Allowed", "Done"),
        ("3", "Ask the AI for phrase IDs, attempt 1 AI model", "Allowed", "Answered"),
    ]
    assert all(re.fullmatch(r"\d+ ms \d\d:\d\d:\d\d UTC", row["Time"]) for row in rows)
    # 300 and 20 tokens at the test prices: 0.3 * 0.00006 + 0.02 * 0.00024
    assert totals(html) == {
        "Tool executions": "2", "AI attempts": "1", "Tokens": "300 in, 20 out",
        "Estimated cost": "USD 0.000023", "Total time": "4.3 s",
    }  # fmt: skip


def test_the_trace_of_a_retry_says_what_is_not_known(path, adjuster, monkeypatch):
    monkeypatch.setattr(draft.time, "sleep", lambda seconds: None)
    run = begin(path)
    assert complete(path, run, THROTTLED, VALID)[0] == ""
    html = panel(adjuster)
    assert [row["Status"] for row in trace_rows(html)] == [
        "Done", "Done", "Failed throttled", "Answered",
    ]  # fmt: skip
    found = totals(html)
    assert found["AI attempts"] == "2"
    assert found["Tokens"] == "300 in, 20 out, plus 1 attempt without a report"
    assert found["Estimated cost"] == "USD 0.000023, plus 1 attempt without a report"


def test_a_blocked_tool_is_in_the_trace_with_its_reason(path, adjuster):
    run = begin(path)
    execute(path, REASSIGN)
    assert complete(path, run)[0] == "security_stop"
    assign(path, DRIVER_CLAIM, FIRST_ADJUSTER)
    html = panel(adjuster)
    [row] = trace_rows(html)
    assert row["Authorization"] == "Denied claim not assigned to this adjuster"
    assert row["Status"] == "Blocked, not run"
    assert messages(html) == [SECURITY] and totals(html)["Tool executions"] == "0"
    assert totals(html)["Tokens"] == "None used"


def test_a_step_that_could_not_be_recorded_is_still_shown(path, adjuster):
    fail_audit(path, "NEW.action = 'next_request.tool_call'")
    make_failed_run(path)
    html = panel(adjuster)
    [row] = trace_rows(html)
    assert (row["Action"], row["Status"]) == ("Read the claim snapshot Code, read-only", "Done")
    assert messages(html) == ["No AI draft: the attempt could not be recorded."]


@pytest.mark.parametrize(
    ("status", "authorization", "shown"),
    [
        ("not_sent", "Not recorded", "Not sent stopped by the last check"),
        ("outcome_unknown", "Not recorded", "No result"),
        ("started", "Not recorded", "No result"),
        ("unexpected_tool_request", "Denied the AI is offered no tools",
         "Blocked the reply asked for a tool"),
    ],
)  # fmt: skip
def test_an_attempt_without_an_answer_claims_no_authorization(
    path, adjuster, status, authorization, shown
):
    run_id, _ = make_failed_run(path, THROTTLED, THROTTLED)
    [attempt, *_] = json.loads(runs(path)[0]["attempts_json"])
    set_run(path, run_id, attempts_json=json.dumps([attempt | {"status": status}]))
    row = trace_rows(panel(adjuster))[-1]
    assert (row["Authorization"], row["Status"]) == (authorization, shown)


# A run whose end was never stored: the same trace before and after the recovery -----------------

UNFINISHED = "No AI draft: the run did not finish. Try again."


def reassign_after_first_tool(path, monkeypatch):
    real = tools._run_tool

    def then_withdraw(*args):
        step = real(*args)
        if args[2] == 1:
            execute(path, REASSIGN)
        return step

    monkeypatch.setattr(tools, "_run_tool", then_withdraw)


def fail_second_tool(path, monkeypatch):
    def broken(*args):
        raise ValueError("synthetic")

    [first, (name, _)] = tools._TOOLS
    monkeypatch.setattr(tools, "_TOOLS", (first, (name, broken)))


# Name: change before the run, model reply, message, tool executions, status of each step, tokens.
ABANDONED = {
    "answered": (None, VALID, UNFINISHED, "2", ["Done", "Done", "Answered"], "300 in, 20 out"),
    "tool failed": (fail_second_tool, VALID, UNFINISHED, "2", ["Done", "Failed"], "None used"),
    "first tool blocked": (
        lambda path, _: execute(path, REASSIGN), VALID, SECURITY, "0",
        ["Blocked, not run"], "None used",
    ),
    "second tool blocked": (
        reassign_after_first_tool, VALID, SECURITY, "1", ["Done", "Blocked, not run"], "None used",
    ),
    "tool request in the reply": (
        None, TOOL_REPLY, SECURITY, "2",
        ["Done", "Done", "Blocked the reply asked for a tool"], "300 in, 20 out",
    ),
}  # fmt: skip


def before_and_after_recovery(path, client) -> str:
    """The panel of the run 91 s after its start. It must not differ once the recovery ran."""
    assign(path, DRIVER_CLAIM, FIRST_ADJUSTER)
    started = store.stamp(datetime.now(UTC) - timedelta(seconds=91))
    set_run(path, runs(path)[0]["run_id"], started_at=started)
    assert runs(path)[0]["status"] == "RUNNING"
    stored = everything(path)
    before = panel(client)
    assert everything(path) == stored  # the panel only reads
    assert audit.recover_audit(path).closed == 1
    [run] = runs(path)
    after = panel(client)
    for read in (states, messages, totals):
        assert read(before) == read(after)
    # A record that the recovery wrote says so; everything else in the rows is the same.
    late = [
        row | {"Time": row["Time"].removesuffix(" recorded later")} for row in trace_rows(after)
    ]
    assert trace_rows(before) == late
    assert totals(before)["Tool executions"] == str(run["tool_executions"])
    assert run["latency_ms"] is None and totals(before)["Total time"] == "Not recorded"
    return before


@pytest.mark.parametrize("case", ABANDONED)
def test_the_trace_of_an_abandoned_run_is_right_before_the_recovery(
    path, adjuster, monkeypatch, case
):
    change, answer, message, executions, statuses, tokens = ABANDONED[case]
    monkeypatch.setattr(draft.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(draft, "_UNSTORED", {})  # the process ends with the run
    run = begin(path)
    if change:
        change(path, monkeypatch)
    suppress(path, "UPDATE OF status ON next_request_runs")
    complete(path, run, answer)
    repair(path)
    assert runs(path)[0]["latency_ms"] == 0  # the mark of a run in work, not a duration
    html = before_and_after_recovery(path, adjuster)
    assert messages(html) == [message]
    assert ("next-request__state--stop" in html) is (message == SECURITY)
    assert [row["Status"] for row in trace_rows(html)] == statuses
    assert totals(html)["Tool executions"] == executions
    assert totals(html)["Tokens"] == tokens


def test_an_abandoned_run_with_an_unanswered_attempt(path, adjuster):
    run = begin(path)
    store.claim_run(path, run)
    assert tools.run_tools(path, run).failure is None
    store.charge_attempt(path, run)
    html = before_and_after_recovery(path, adjuster)
    assert messages(html) == [UNFINISHED]
    assert [row["Status"] for row in trace_rows(html)] == ["Done", "Done", "No result"]
    assert totals(html) == {
        "Tool executions": "2", "AI attempts": "1",
        "Tokens": "0 in, 0 out, plus 1 attempt without a report",
        "Estimated cost": "USD 0.000000, plus 1 attempt without a report",
        "Total time": "Not recorded",
    }  # fmt: skip


def test_an_abandoned_run_that_never_began_its_work(path, adjuster):
    begin(path)
    html = before_and_after_recovery(path, adjuster)
    assert messages(html) == [UNFINISHED] and "No step was recorded." in html
    assert totals(html)["Tool executions"] == "0"


# Who sees it (criterion 4) and robustness -------------------------------------------------------


def test_only_the_assigned_adjuster_sees_drafts_reasons_and_traces(path, adjuster):
    add_second_adjuster(path)
    run_id = make_draft(path)
    post_review(adjuster, run_id, "reject", reason=REASON)
    private = (run_id, TEXTS["B1"], REASON, "AI-drafted", "next-request", "Every step")
    assert all(item in panel(adjuster) for item in private)
    for actor_id in (*OTHER_ROLES, SECOND_ADJUSTER):
        adjuster.cookies.clear()
        adjuster.cookies.set("loss_desk_actor", actor_id)
        for url in (f"/claims/{DRIVER_CLAIM}", f"/api/claims/{DRIVER_CLAIM}", "/claims", "/"):
            page = adjuster.get(url)
            assert page.status_code == 200
            assert not any(item in page.text for item in private), (actor_id, url)
    # The technical lead reads the audit records, which hold neither the text nor the reason.
    choose_role(adjuster, "theo.martin")
    system = adjuster.get("/system").text
    assert run_id in system and REASON not in system and TEXTS["B1"] not in system


def test_a_new_adjuster_sees_the_run_and_the_old_one_does_not(path, adjuster):
    add_second_adjuster(path)
    run_id = make_draft(path)
    assign(path, DRIVER_CLAIM, SECOND_ADJUSTER)
    assert panel(adjuster) == ""
    adjuster.cookies.clear()
    adjuster.cookies.set("loss_desk_actor", SECOND_ADJUSTER)
    html = panel(adjuster)
    assert run_id in html and "Prepared for Eli Brooks" in html


def test_a_run_is_shown_on_its_own_claim_only(path, adjuster):
    run_id = make_draft(path)
    assert run_id not in panel(adjuster, EMPTY_CLAIM)


@pytest.mark.parametrize("count", [0, 1])
def test_access_withdrawn_after_the_runs_were_read_shows_nothing(
    path, adjuster, monkeypatch, count
):
    """The runs are read first; the access after the last wait decides (rule from NR-06)."""
    add_second_adjuster(path)
    set_partner(path, 1)
    run_id = make_draft(path)
    if count:  # the flag is already recorded
        panel(adjuster)
    real = web.record_activation

    def withdraw_first(*args):
        assign(path, DRIVER_CLAIM, SECOND_ADJUSTER)
        return real(*args)

    monkeypatch.setattr(web, "record_activation", withdraw_first)
    page = adjuster.get(f"/claims/{DRIVER_CLAIM}").text
    assert "next-request" not in page and run_id not in page and TEXTS["B1"] not in page


def test_opening_the_page_changes_nothing(path, adjuster):
    run_id = make_draft(path)
    post_review(adjuster, run_id, "approve")
    make_draft(path)
    before = everything(path)
    panel(adjuster)
    assert everything(path) == before


def test_unreadable_runs_leave_the_rule_result(path, adjuster, monkeypatch, caplog):
    def broken(*args, **kwargs):
        raise sqlite3.OperationalError(f"no such table {DRIVER_CLAIM}")

    monkeypatch.setattr(web, "read_runs", broken)
    html = panel(adjuster)
    assert "Earlier drafts could not be read. Try again." in html and "Already on file" in html
    [message] = [item.getMessage() for item in caplog.records if "runs_unav" in item.getMessage()]
    assert DRIVER_CLAIM not in message


def test_an_older_database_without_the_tables_still_opens(path, client):
    with transaction(path) as connection:
        connection.execute("DROP TABLE next_request_runs")
    choose_role(client, FIRST_ADJUSTER)
    assert "Already on file" in panel(client)


@pytest.mark.parametrize(
    "values",
    [
        {"explanation_json": "{}"},
        {"explanation_json": "not json"},
        {"explanation_json": '{"line": "Z9"}'},
        {"attempts_json": "[1]"},
    ],
)
def test_one_unreadable_run_cannot_be_reviewed_and_hides_nothing_else(path, adjuster, values):
    readable = make_draft(path)
    run_id = make_draft(path)
    set_run(path, run_id, **values)
    html = panel(adjuster)
    assert "The stored details of this run cannot be read." in html
    assert "Approve draft" not in html and readable in html and "Already on file" in html


def test_the_panel_is_accessible(path, adjuster):
    set_partner(path, 1)
    rejected = make_draft(path)
    post_review(adjuster, rejected, "reject", reason=REASON)
    make_draft(path, line_id="A")
    make_failed_run(path, THROTTLED, THROTTLED)
    page = adjuster.get(f"/claims/{DRIVER_CLAIM}").text
    ids = re.findall(r'\bid="([^"]+)"', page)
    assert len(ids) == len(set(ids))
    html = panel(adjuster)
    for target in re.findall(r'(?:for|aria-describedby|aria-labelledby)="([^"]+)"', html):
        assert target in ids, target
    # Every message is announced; every table cell has the label that a narrow screen shows.
    assert len(messages(html)) == 3
    assert html.count("<td ") == len(re.findall(r'<td data-label="\w+"', html)) > 0
    # Only real controls, so that the keyboard reaches all of them.
    assert not re.search(r"onclick|role=\"button\"|tabindex=\"[1-9]", html)


def test_the_route_leads_from_the_selection_to_the_draft_and_its_review(
    app, path, adjuster, monkeypatch
):
    """The whole way, with the form values that the page itself holds."""
    app.state.next_request_gateway, model = scripted_gateway(*fresh([VALID]))
    app.state.next_request_cooldown_seconds = 0
    html = panel(adjuster)
    form = {name: re.search(rf'name="{name}" value="(\w+)"', html).group(1) for name in ("csrf",)}
    url = f"/claims/{DRIVER_CLAIM}/next-request"
    response = adjuster.post(url, data=form | {"line": "B1"}, follow_redirects=False)
    assert response.headers["location"].endswith("#next-request-run")
    html = panel(adjuster)
    assert 'id="next-request-run"' in html and TEXTS["B1"] in html and len(model.calls) == 1
    target = re.search(r'action="([^"]+/approve)"', html).group(1)
    page = adjuster.post(target, data=form)  # follows the redirect to the claim page
    assert "Approved. Nothing was sent. Claim status unchanged." in page.text
    assert [row["action"] for row in audits(path)][-1] == "next_request.approved"


@pytest.mark.parametrize("action", ["approve", "reject"])
def test_the_access_log_shows_a_template_for_a_review(action):
    path = f"/claims/{DRIVER_CLAIM}/next-request/{'a1' * 16}/{action}"
    assert redact_claim_path(path) == f"/claims/{{claim}}/next-request/{{run}}/{action}"
    assert redact_claim_path(f"{path}/x") == "/claims/{claim}/{other}"
    assert redact_claim_path(path.replace(action, DRIVER_CLAIM)) == "/claims/{claim}/{other}"
