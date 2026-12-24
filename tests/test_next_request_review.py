"""NR-09: approving a draft, rejecting it with a reason, and every refusal."""

from __future__ import annotations

import json
import re
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest

from app.db import connect
from app.modernization import next_request_audit as audit
from app.modernization import next_request_review as review
from app.modernization import next_request_rules as rules
from app.modernization import next_request_store as store
from app.modernization.next_request_access import REFUSED_MESSAGE
from app.modernization.next_request_review import MESSAGES, Result
from tests.conftest import choose_role
from tests.next_request_access_support import (
    FIRST_ADJUSTER,
    SECOND_ADJUSTER,
    SECOND_CLAIM,
    add_second_adjuster,
    assign,
)
from tests.next_request_draft_support import (
    DRIVER_CLAIM,
    EMPTY_CLAIM,
    REASSIGN,
    ROLE_CHANGE,
    THROTTLED,
    audits,
    begin,
    business_tables,
    execute,
    fail_audit,
    rows,
    runs,
    set_partner,
    settings_for,
    suppress,
    switch_on,
)
from tests.next_request_review_support import (
    make_draft,
    make_failed_run,
    panel,
    post_review,
    set_run,
    stored_run,
)

REASON = "The customer already gave this statement by phone."
OTHER_ROLES = ["maya.chen", "priya.nair", "theo.martin", "fnol.bridge"]
UTC_SECONDS = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")


@pytest.fixture
def path(app):
    return app.state.settings.database_path


@pytest.fixture
def adjuster(app, path, client, monkeypatch):
    app.state.settings = settings_for(path)
    switch_on(monkeypatch)  # in this test only
    choose_role(client, FIRST_ADJUSTER)
    return client


def answer(response, claim_number=DRIVER_CLAIM) -> tuple[str, str]:
    assert response.status_code == 303
    target = urlsplit(response.headers["location"])
    assert target.path == f"/claims/{claim_number}"
    [(kind, [text])] = parse_qs(target.query).items()
    # A result is shown in the panel; an error stands at the top of the page.
    assert target.fragment == ("next-request-run" if kind == "notice" else "")
    return kind, text


def refusals(path) -> list[tuple[str, str | None, str]]:
    return [
        (row["actor_id"], row["details"]["run_id"], row["details"]["reason"])
        for row in audits(path, "review_refused")
    ]


def direct(path, run_id, *, approve=True, actor_id=FIRST_ADJUSTER, claim=DRIVER_CLAIM, **options):
    return review.review_draft(path, actor_id, claim, run_id, approve=approve, **options)[0]


# Approve and reject (criteria 5, 7 and 8) -------------------------------------------------------


@pytest.mark.parametrize("line_id", ["A", "B1", "B2"])
@pytest.mark.parametrize("action", ["approve", "reject"])
def test_a_review_changes_the_run_and_nothing_of_the_claim(path, adjuster, line_id, action):
    run_id = make_draft(path, line_id=line_id)
    before, claim_tables = stored_run(path, run_id), business_tables(path)
    assert {"claims", "claim_events", "evidence", "payment_instructions"} <= set(claim_tables)
    result = Result.APPROVED if action == "approve" else Result.REJECTED
    response = post_review(adjuster, run_id, action, reason=REASON)
    assert answer(response) == ("notice", MESSAGES[result])
    assert business_tables(path) == claim_tables  # claim, timeline, evidence and outbox
    after = stored_run(path, run_id)
    changed = {name for name in after if after[name] != before[name]}
    expected = {"status", "reviewed_by", "reviewed_at"}
    assert changed == expected | ({"rejection_reason"} if action == "reject" else set())
    assert (after["status"], after["reviewed_by"]) == (result.name, FIRST_ADJUSTER)


def test_the_approval_record(path, adjuster):
    run_id = make_draft(path)
    post_review(adjuster, run_id, "approve", reason=REASON)  # a reason is ignored here
    assert stored_run(path, run_id)["rejection_reason"] is None
    [record] = audits(path, "approved")
    assert (record["actor_id"], record["entity_type"], record["entity_id"]) == (
        FIRST_ADJUSTER, "claim", DRIVER_CLAIM,
    )  # fmt: skip
    assert record["details"] == {
        "run_id": run_id, "claim_number": DRIVER_CLAIM, "reason_recorded": False,
    }  # fmt: skip


def test_the_rejection_record_leads_to_the_reason(path, adjuster):
    """Criterion 8: every field, and the link from the record to the stored reason."""
    run_id = make_draft(path)
    started = datetime.now(UTC).replace(microsecond=0)
    # The actor is the session's; a form field cannot name another one.
    post_review(adjuster, run_id, "reject", reason=REASON, actor_id="maya.chen")
    [record] = audits(path, "rejected")
    assert (record["actor_id"], record["entity_type"], record["entity_id"]) == (
        FIRST_ADJUSTER, "claim", DRIVER_CLAIM,
    )  # fmt: skip
    assert UTC_SECONDS.fullmatch(record["created_at"])
    written = datetime.fromisoformat(record["created_at"])
    assert started <= written <= datetime.now(UTC)
    assert record["details"] == {
        "run_id": run_id, "claim_number": DRIVER_CLAIM, "reason_recorded": True,
    }  # fmt: skip
    found = rows(
        path,
        "SELECT status, rejection_reason, reviewed_by FROM next_request_runs WHERE run_id = ?",
        record["details"]["run_id"],
    )
    assert found == [
        {"status": "REJECTED", "rejection_reason": REASON, "reviewed_by": FIRST_ADJUSTER}
    ]
    assert all(REASON not in row["details_json"] for row in rows(path, "SELECT * FROM audit_log"))


def test_the_reason_goes_after_90_days_and_the_record_stays(path, adjuster):
    run_id = make_draft(path)
    post_review(adjuster, run_id, "reject", reason=REASON)
    before = audits(path)
    store.purge_expired(path, now=datetime.now(UTC) + timedelta(days=89))
    assert stored_run(path, run_id)["rejection_reason"] == REASON
    store.purge_expired(path, now=datetime.now(UTC) + timedelta(days=91))
    run = stored_run(path, run_id)
    assert run["rejection_reason"] is run["note_text"] is None and run["status"] == "REJECTED"
    assert audits(path) == before


# Refusals (criteria 5 and 8) --------------------------------------------------------------------


def days_ago(**time) -> str:
    return store.stamp(datetime.now(UTC) - timedelta(**time))


FACTS_CHANGED = {
    "claim status": "UPDATE claims SET status = 'UNDER_REVIEW'",
    "claim decided": "UPDATE claims SET status = 'APPROVED'",
    "evidence reviewed": "UPDATE evidence SET status = 'VERIFIED'",
    "evidence type": "UPDATE evidence SET category = 'report'",
    "coverage": """UPDATE claims SET coverage_snapshot_json = '{"schemaVersion": 9}'""",
}


@pytest.mark.parametrize("action", ["approve", "reject"])
@pytest.mark.parametrize("change", FACTS_CHANGED)
def test_a_stale_draft_is_refused(path, adjuster, action, change):
    run_id = make_draft(path)
    execute(path, FACTS_CHANGED[change])
    before = runs(path), business_tables(path)
    response = post_review(adjuster, run_id, action, reason=REASON)
    assert answer(response) == ("error", MESSAGES[Result.STALE])
    assert (runs(path), business_tables(path)) == before
    assert refusals(path) == [(FIRST_ADJUSTER, run_id, "stale")]


def test_new_evidence_and_a_new_intake_flag_make_a_draft_stale(path, adjuster):
    first = make_draft(path, EMPTY_CLAIM)
    execute(
        path,
        "INSERT INTO evidence(claim_id, evidence_number, title, category, body, source, status, "
        "added_by, created_at, sha256) SELECT id, 'JVM-EV-990001', 'Synthetic', 'statement', "
        "'x', 'x', 'RECEIVED', 'maya.chen', '2026-12-23', 'x' FROM claims WHERE claim_number = ?",
        EMPTY_CLAIM,
    )
    assert direct(path, first, claim=EMPTY_CLAIM) is Result.STALE
    second = make_draft(path)
    set_partner(path, 1)
    assert direct(path, second, intake_confirmed=True) is Result.STALE


def test_a_request_that_is_no_longer_available_is_stale(path, adjuster, monkeypatch):
    """What the fingerprint does not hold: the title that offers A, and the approval itself."""
    internal = make_draft(path, line_id="A")
    execute(path, "UPDATE evidence SET title = 'Another statement'")
    assert direct(path, internal) is Result.STALE
    customer = make_draft(path)
    monkeypatch.setattr(rules, "APPROVED_LINES", frozenset({"A", "B2"}))
    for approve in (True, False):
        assert direct(path, customer, approve=approve, reason=REASON) is Result.STALE


@pytest.mark.parametrize("action", ["approve", "reject"])
def test_an_expired_draft_is_refused(path, adjuster, action):
    run_id = make_draft(path)
    set_run(path, run_id, started_at=days_ago(days=7))
    response = post_review(adjuster, run_id, action, reason=REASON)
    assert answer(response) == ("error", MESSAGES[Result.EXPIRED])
    assert stored_run(path, run_id)["status"] == "DRAFT"
    assert refusals(path) == [(FIRST_ADJUSTER, run_id, "expired")]


def test_a_draft_can_be_reviewed_until_it_is_seven_days_old(path, adjuster):
    run_id = make_draft(path)
    started = datetime.fromisoformat(stored_run(path, run_id)["started_at"])
    week = timedelta(days=7)
    assert direct(path, run_id, now=started + week) is Result.EXPIRED
    before = started + week - timedelta(milliseconds=1)
    assert direct(path, run_id, now=before) is Result.APPROVED


@pytest.mark.parametrize("first", ["approve", "reject"])
@pytest.mark.parametrize("second", ["approve", "reject"])
def test_the_first_review_stays(path, adjuster, first, second):
    run_id = make_draft(path)
    assert answer(post_review(adjuster, run_id, first, reason=REASON))[0] == "notice"
    before = runs(path)
    response = post_review(adjuster, run_id, second, reason="Another reason")
    assert answer(response) == ("error", MESSAGES[Result.ALREADY_REVIEWED])
    assert runs(path) == before
    assert refusals(path) == [(FIRST_ADJUSTER, run_id, "already_reviewed")]
    assert len(audits(path, "approved") + audits(path, "rejected")) == 1


def test_simultaneous_reviews_give_one_result(path, adjuster):
    """Criterion 9: every request is under way before the first one can write."""
    run_id = make_draft(path)
    ready = threading.Barrier(5)

    def submit(approve):
        ready.wait(timeout=30)
        return direct(path, run_id, approve=approve, reason=REASON)

    with closing(connect(path)) as other, ThreadPoolExecutor(4) as pool:
        other.execute("BEGIN IMMEDIATE")
        waiting = [pool.submit(submit, number % 2 == 0) for number in range(4)]
        ready.wait(timeout=30)
        other.rollback()
        results = [item.result(timeout=60) for item in waiting]
    saved = [item for item in results if item in review.SAVED]
    assert len(saved) == 1 and results.count(Result.ALREADY_REVIEWED) == 3
    assert stored_run(path, run_id)["status"] == saved[0].name
    assert len(audits(path, "approved") + audits(path, "rejected")) == 1
    assert len(refusals(path)) == 3


def test_a_run_without_an_open_draft_is_refused(path, adjuster):
    replaced = make_draft(path)
    current = make_draft(path)
    failed, _ = make_failed_run(path, THROTTLED, THROTTLED)
    running = begin(path).run_id
    for run_id, result in (
        (replaced, Result.REPLACED),
        (failed, Result.NO_OPEN_DRAFT),
        (running, Result.NO_OPEN_DRAFT),
    ):
        before = runs(path)
        for action in ("approve", "reject"):
            response = post_review(adjuster, run_id, action, reason=REASON)
            assert answer(response) == ("error", MESSAGES[result])
        assert runs(path) == before
    assert {reason for *_, reason in refusals(path)} == {"stale"}
    # A later run without a draft leaves the older draft open.
    assert direct(path, current) is Result.APPROVED


# Access (criterion 4) ---------------------------------------------------------------------------


@pytest.mark.parametrize("action", ["approve", "reject"])
@pytest.mark.parametrize("actor_id", [*OTHER_ROLES, SECOND_ADJUSTER])
def test_nobody_else_can_review(path, client, monkeypatch, actor_id, action):
    switch_on(monkeypatch)
    add_second_adjuster(path)
    run_id = make_draft(path)
    before = runs(path), business_tables(path)
    client.cookies.set("loss_desk_actor", actor_id)
    response = post_review(client, run_id, action, token_of=actor_id, reason=REASON)
    assert response.status_code == 403 and REFUSED_MESSAGE in response.text
    for private in (run_id, "Please send us", "AI-drafted", REASON, "Driver statement"):
        assert private not in response.text
    assert (runs(path), business_tables(path)) == before
    why = "not_assigned" if actor_id == SECOND_ADJUSTER else "no_permission"
    [denied] = audits(path, "denied")
    assert (denied["actor_id"], denied["details"]["reason"]) == (actor_id, why)
    assert refusals(path) == [(actor_id, run_id, "not_authorized")]


def test_a_review_without_a_session_is_a_401_without_a_record(path, client, monkeypatch):
    switch_on(monkeypatch)
    run_id = make_draft(path)
    before = audits(path)
    assert post_review(client, run_id, "approve").status_code == 401
    assert audits(path) == before and stored_run(path, run_id)["status"] == "DRAFT"


@pytest.mark.parametrize("action", ["approve", "reject"])
def test_a_run_of_another_claim_is_refused(path, adjuster, action):
    add_second_adjuster(path)
    foreign = make_draft(path, SECOND_CLAIM, actor_id=SECOND_ADJUSTER)
    own = make_draft(path, EMPTY_CLAIM)  # the same adjuster's, but another claim's
    before = runs(path)
    for run_id in (foreign, own, "0" * 32, "made-up"):
        response = post_review(adjuster, run_id, action, reason=REASON)
        # The same answer for a run that exists and one that does not.
        assert response.status_code == 403 and REFUSED_MESSAGE in response.text
        assert run_id not in response.text
    assert runs(path) == before
    assert {row["details"]["reason"] for row in audits(path, "denied")} == {"run_from_other_claim"}
    assert refusals(path) == [
        (FIRST_ADJUSTER, foreign, "not_authorized"),
        (FIRST_ADJUSTER, own, "not_authorized"),
        (FIRST_ADJUSTER, None, "not_authorized"),  # an unknown ID is never stored
        (FIRST_ADJUSTER, None, "not_authorized"),
    ]
    assert all("made-up" not in row["details_json"] for row in audits(path))


def test_a_claim_that_does_not_exist_gives_the_same_answer(path, adjuster):
    run_id = make_draft(path)
    response = post_review(adjuster, run_id, "approve", "JVM-CL-000000")
    assert response.status_code == 403 and REFUSED_MESSAGE in response.text
    assert [row["entity_id"] for row in audits(path, "denied")] == ["not_found"]
    assert refusals(path) == []


@pytest.mark.parametrize("change", [REASSIGN, ROLE_CHANGE])
def test_access_lost_while_the_review_waits_for_the_lock(path, adjuster, monkeypatch, change):
    """The route's first check passes; the check inside the review transaction decides."""
    run_id = make_draft(path)
    real = review.review_draft

    def change_first(*args, **kwargs):
        execute(path, change)
        return real(*args, **kwargs)

    monkeypatch.setattr(review, "review_draft", change_first)
    response = post_review(adjuster, run_id, "approve")
    assert response.status_code == 403 and run_id not in response.text
    assert stored_run(path, run_id)["status"] == "DRAFT"
    assert refusals(path) == [(FIRST_ADJUSTER, run_id, "not_authorized")]
    assert len(audits(path, "denied")) == 1


def test_after_a_reassignment_only_the_new_adjuster_reviews(path, adjuster):
    add_second_adjuster(path)
    run_id = make_draft(path)
    assign(path, DRIVER_CLAIM, SECOND_ADJUSTER)
    assert post_review(adjuster, run_id, "approve").status_code == 403
    adjuster.cookies.clear()
    adjuster.cookies.set("loss_desk_actor", SECOND_ADJUSTER)
    response = post_review(adjuster, run_id, "reject", token_of=SECOND_ADJUSTER, reason=REASON)
    assert answer(response)[0] == "notice"
    run = stored_run(path, run_id)
    assert (run["actor_id"], run["reviewed_by"]) == (FIRST_ADJUSTER, SECOND_ADJUSTER)
    assert audits(path, "rejected")[0]["actor_id"] == SECOND_ADJUSTER


@pytest.mark.parametrize("token", [None, "", "0" * 64, "\u00e9"])
def test_a_wrong_form_token_is_refused(path, adjuster, token):
    run_id = make_draft(path)
    url = f"/claims/{DRIVER_CLAIM}/next-request/{run_id}/approve"
    response = adjuster.post(url, data={} if token is None else {"csrf": token})
    assert response.status_code == 403 and stored_run(path, run_id)["status"] == "DRAFT"
    assert [row["details"]["reason"] for row in audits(path, "denied")] == ["invalid_form_token"]


@pytest.mark.parametrize("action", ["approve", "reject"])
def test_a_review_needs_a_post(path, adjuster, action):
    run_id = make_draft(path)
    url = f"/claims/{DRIVER_CLAIM}/next-request/{run_id}/{action}"
    assert adjuster.get(url).status_code == 405
    assert stored_run(path, run_id)["status"] == "DRAFT"


# The rejection reason (criterion 6) -------------------------------------------------------------


@pytest.mark.parametrize(
    "reason",
    [
        None, "", "   ", "\r\n\t ", "\u00a0\u2003", "\u200b\u200d\ufeff", "\x00", "...", "- -",
        "[AS400 DMS migration batch 7]", "Eli Brooks", "JVM-CL-260015", "[person]",
        "quokka@example.test, 555-010-4477",
    ],
)  # fmt: skip
def test_a_reason_that_says_nothing_is_refused(path, adjuster, reason):
    run_id = make_draft(path)
    fields = {} if reason is None else {"reason": reason}
    response = post_review(adjuster, run_id, "reject", **fields)
    assert answer(response) == ("error", MESSAGES[Result.REASON_MISSING])
    run = stored_run(path, run_id)
    assert (run["status"], run["rejection_reason"], run["reviewed_by"]) == ("DRAFT", None, None)
    assert audits(path, "rejected") == [] and refusals(path) == []


def test_the_stored_reason_is_scrubbed(path, adjuster):
    [claim] = rows(
        path,
        "SELECT p.holder_name, p.property_address, c.location, c.legacy_case_ref FROM claims c "
        "JOIN policies p ON p.id = c.policy_id WHERE claim_number = ?",
        DRIVER_CLAIM,
    )
    hidden = "\u200b".join("Eli Brooks")  # invisible characters inside a name
    private = [*claim.values(), "Eli Brooks", "quokka@example.test", "555-010-4477", DRIVER_CLAIM]
    run_id = make_draft(path)
    for number, value in enumerate([*private, hidden]):
        set_run(path, run_id, status="DRAFT", rejection_reason=None)
        reason = f"Wrong\r\nitem   {number}: {value} was asked"
        assert answer(post_review(adjuster, run_id, "reject", reason=reason))[0] == "notice"
        stored = stored_run(path, run_id)["rejection_reason"]
        assert stored.startswith(f"Wrong item {number}: [") and stored.endswith("] was asked")
        assert not any(item in stored for item in private)


def test_the_limit_of_500_characters(path, adjuster):
    run_id = make_draft(path)
    for reason in ("x" * 501, "x" * 400_000, "Eli no " * 71):  # the last one grows by its labels
        response = post_review(adjuster, run_id, "reject", reason=reason)
        assert answer(response) == ("error", MESSAGES[Result.REASON_TOO_LONG])
    assert stored_run(path, run_id)["status"] == "DRAFT"
    longest = "x" * 249 + "\r\n" + "y" * 250  # a browser counts and sends a line break like this
    assert answer(post_review(adjuster, run_id, "reject", reason=longest))[0] == "notice"
    assert len(stored_run(path, run_id)["rejection_reason"]) == 500


def test_a_repeated_or_uploaded_reason_is_no_reason(path, adjuster):
    run_id = make_draft(path)
    response = post_review(adjuster, run_id, "reject", reason=[REASON, REASON])
    assert answer(response) == ("error", MESSAGES[Result.REASON_MISSING])
    url = f"/claims/{DRIVER_CLAIM}/next-request/{run_id}/reject"
    token = re.search(r'name="csrf" value="(\w+)"', panel(adjuster)).group(1)
    response = adjuster.post(
        url, data={"csrf": token}, files={"reason": ("a.txt", b"text")}, follow_redirects=False
    )
    assert answer(response) == ("error", MESSAGES[Result.REASON_MISSING])


def test_markup_in_the_reason_is_shown_as_text(path, adjuster):
    run_id = make_draft(path)
    post_review(adjuster, run_id, "reject", reason="<script>alert(1)</script> & wrong item")
    html = panel(adjuster)
    assert "<script" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt; &amp; wrong item" in html


# The partner intake (criterion 5) ---------------------------------------------------------------


@pytest.mark.parametrize("confirmed", [None, "", "no", "on", ["yes", "yes"]])
def test_a_flagged_claim_needs_the_confirmation_to_approve(path, adjuster, confirmed):
    set_partner(path, 1)
    run_id = make_draft(path)
    fields = {} if confirmed is None else {"intake_confirmed": confirmed}
    response = post_review(adjuster, run_id, "approve", **fields)
    assert answer(response) == ("error", MESSAGES[Result.INTAKE_NOT_CONFIRMED])
    assert stored_run(path, run_id)["status"] == "DRAFT"
    assert refusals(path) == [(FIRST_ADJUSTER, run_id, "intake_not_confirmed")]
    response = post_review(adjuster, run_id, "approve", intake_confirmed="yes")
    assert answer(response)[0] == "notice"
    assert audits(path, "approved")[0]["details"]["intake_confirmed"] is True


def test_reject_needs_no_confirmation(path, adjuster):
    set_partner(path, 1)
    run_id = make_draft(path)
    assert answer(post_review(adjuster, run_id, "reject", reason=REASON))[0] == "notice"
    assert "intake_confirmed" not in audits(path, "rejected")[0]["details"]


# Nothing half-saved (criterion 8) ---------------------------------------------------------------


@pytest.mark.parametrize("action", ["approve", "reject"])
@pytest.mark.parametrize("fault", ["audit fails", "audit dropped", "run dropped", "locked"])
def test_a_review_that_cannot_be_recorded_is_not_saved(
    path, adjuster, monkeypatch, caplog, action, fault
):
    run_id = make_draft(path)
    before = runs(path), audits(path)
    if fault == "audit fails":
        fail_audit(path, "NEW.action IN ('next_request.approved', 'next_request.rejected')")
    elif fault == "audit dropped":
        suppress(path, "INSERT ON audit_log")
    elif fault == "run dropped":
        suppress(path, "UPDATE ON next_request_runs")
    else:

        def locked(*args, **kwargs):
            raise sqlite3.OperationalError(f"database is locked {DRIVER_CLAIM}")

        monkeypatch.setattr(review, "transaction", locked)
    response = post_review(adjuster, run_id, action, reason=REASON)
    assert answer(response) == ("error", review.NOT_SAVED_MESSAGE)
    assert (runs(path), audits(path)) == before
    [message] = [item.getMessage() for item in caplog.records if "not_saved" in item.getMessage()]
    for private in (DRIVER_CLAIM, FIRST_ADJUSTER, REASON):
        assert private not in message


@pytest.mark.parametrize("fault", ["fails", "dropped"])
def test_a_refusal_holds_without_its_record(path, adjuster, caplog, fault):
    run_id = make_draft(path)
    execute(path, FACTS_CHANGED["evidence reviewed"])
    if fault == "fails":
        fail_audit(path, "NEW.action = 'next_request.review_refused'")
    else:
        suppress(path, "INSERT ON audit_log")
    assert answer(post_review(adjuster, run_id, "approve")) == ("error", MESSAGES[Result.STALE])
    assert stored_run(path, run_id)["status"] == "DRAFT" and refusals(path) == []
    assert any("review_refusal_not_recorded" in item.getMessage() for item in caplog.records)


def test_a_review_does_not_disturb_the_audit_recovery(path, adjuster):
    """The new records are no run steps: nothing is missing and nothing is written later."""
    first, second = make_draft(path), make_draft(path)
    post_review(adjuster, first, "approve")
    post_review(adjuster, second, "reject", reason=REASON)
    before = audits(path)
    late = datetime.now(UTC) + timedelta(days=2)
    assert audit.recover_audit(path, now=late) == audit.Recovery()
    assert audits(path) == before


def test_the_records_and_logs_hold_no_private_text(path, adjuster, caplog):
    run_id = make_draft(path)
    execute(path, "UPDATE next_request_runs SET note_text = 'marker-note'")
    post_review(adjuster, run_id, "reject", reason=f"{REASON} Eli Brooks")
    post_review(adjuster, run_id, "approve")
    kept = json.dumps([row["details"] for row in audits(path)])
    logged = "\n".join(
        item.getMessage() for item in caplog.records if item.name.startswith("loss_desk")
    )
    for private in (REASON, "Eli Brooks", "marker-note", "AS400-"):
        assert private not in kept and private not in logged
    assert DRIVER_CLAIM not in logged
