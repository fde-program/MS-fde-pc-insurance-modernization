"""NR-06: the partner-intake review flag, its banner and its audit records."""

from __future__ import annotations

import inspect
import json
import logging
import re
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest

from app.config import FIXTURES_DIR, Settings
from app.db import connect, transaction
from app.modernization import next_request_intake as intake
from app.modernization import next_request_rules as rules
from app.modernization import next_request_store as store
from app.modernization.next_request_access import authorize_claim
from app.modernization.next_request_intake import (
    IntakeFlag,
    IntakeReason,
    IntakeState,
    read_intake_flag,
    record_activation,
)
from app.repositories import Repositories
from app.routes import web
from tests.conftest import choose_role, csrf_from
from tests.next_request_access_support import (
    FIRST_ADJUSTER,
    FIRST_CLAIM,
    SECOND_ADJUSTER,
    add_second_adjuster,
    assign,
)

PANEL_RE = re.compile(r'<section class="next-request".*?</section>', re.S)
BANNER_RE = re.compile(r'<div class="[^"]*next-request__intake".*?</div>', re.S)
PARTNER_CLAIM = "JVM-CL-990600"
SUBMISSION = "RB-9906"
LEGACY_REF = "AS400-990600"
# Copied from security-privacy.md section 6, not from the application.
MESSAGES = {
    "count_above_zero": "The partner sent a different version of this claim later. "
    "Check the intake details with the partner before relying on them.",
    "missing": "The partner intake record for this claim was not found. "
    "Check the intake details before relying on them.",
    "invalid": "The partner intake record for this claim is unreadable. "
    "Check the intake details before relying on them.",
    "check_failed": "The partner intake record could not be checked. "
    "Check the intake details before relying on them.",
}


def add_partner_claim(path, *counts, created_by="fnol.bridge", status="SUBMITTED") -> int:
    """A claim like the bridge makes, with one submission row for each count."""
    with transaction(path) as connection:
        claim_id = connection.execute(
            """
            INSERT INTO claims(
                claim_number, policy_id, incident_date, loss_type, summary, location,
                coverage_snapshot_json, status, assigned_actor_id, created_by, created_at,
                legacy_case_ref
            )
            SELECT ?, policy_id, incident_date, loss_type, summary, location,
                   coverage_snapshot_json, ?, assigned_actor_id, ?, created_at, ?
            FROM claims WHERE claim_number = ?
            """,
            (PARTNER_CLAIM, status, created_by, LEGACY_REF, FIRST_CLAIM),
        ).lastrowid
        for number, count in enumerate(counts):
            add_submission(connection, claim_id, f"{SUBMISSION}-{number}", count)
    return claim_id


def add_submission(connection, claim_id, submission_id, count) -> None:
    connection.execute(
        """
        INSERT INTO fnol_submissions(
            submission_id, payload_sha256, claim_id, conflict_count,
            first_received_at, last_received_at
        ) VALUES (?, 'synthetic', ?, ?, '2026-12-01T08:00:00Z', '2026-12-01T08:00:00Z')
        """,
        (submission_id, claim_id, count),
    )


def rows(path, sql, *values) -> list[dict]:
    with closing(connect(path)) as connection:
        return [dict(row) for row in connection.execute(sql, values)]


def flags(path) -> list[dict]:
    """Every intake-flag audit row, with its details parsed."""
    found = rows(path, "SELECT * FROM audit_log WHERE action = 'next_request.intake_flag'")
    return [row | {"details": json.loads(row["details_json"])} for row in found]


def reasons(path) -> list[str]:
    return [row["details"]["reason"] for row in flags(path)]


def panel(client, claim_number=PARTNER_CLAIM) -> str:
    response = client.get(f"/claims/{claim_number}")
    assert response.status_code == 200
    found = PANEL_RE.search(response.text)
    return found.group(0) if found else ""


def banner(html: str) -> str:
    found = BANNER_RE.search(html)
    return " ".join(re.sub(r"<[^>]+>", " ", found.group(0)).split()) if found else ""


def warnings(caplog, event: str) -> list[str]:
    return [item.getMessage() for item in caplog.records if f"event={event}" in item.getMessage()]


def raised(reason: str) -> IntakeFlag:
    return IntakeFlag(IntakeState.RAISED, IntakeReason(reason))


@pytest.fixture
def path(app):
    return app.state.settings.database_path


@pytest.fixture
def adjuster(client):
    choose_role(client, FIRST_ADJUSTER)
    return client


# Criteria 1 and 2: the six states -----------------------------------------------------------


@pytest.mark.parametrize(
    ("created_by", "counts", "state", "reason"),
    [
        ("maya.chen", [], "not_applicable", None),
        ("fnol.bridge", [0], "clear", None),
        ("fnol.bridge", [0, 0], "clear", None),
        ("maya.chen", [0], "clear", None),
        ("fnol.bridge", [1], "raised", "count_above_zero"),
        ("fnol.bridge", [0, 7], "raised", "count_above_zero"),
        ("maya.chen", [1], "raised", "count_above_zero"),
        ("fnol.bridge", [], "raised", "missing"),
        ("fnol.bridge", [-1], "raised", "invalid"),
        ("fnol.bridge", ["none"], "raised", "invalid"),
        ("fnol.bridge", [""], "raised", "invalid"),
        ("fnol.bridge", [0.5], "raised", "invalid"),
        ("fnol.bridge", [1.5], "raised", "invalid"),
        ("fnol.bridge", [b"\x00"], "raised", "invalid"),
        ("fnol.bridge", [0, "none"], "raised", "invalid"),
        # A known conflict comes before doubt, whatever the order of the rows.
        ("fnol.bridge", ["none", 1], "raised", "count_above_zero"),
        ("fnol.bridge", [1, -1], "raised", "count_above_zero"),
    ],
)
def test_the_states_and_reasons(path, created_by, counts, state, reason):
    claim_id = add_partner_claim(path, *counts, created_by=created_by)
    with closing(connect(path)) as connection:
        flag = read_intake_flag(connection, claim_id)
    assert (flag.state, flag.reason) == (state, reason)
    assert flag.raised is flag.withhold_details is (state == "raised")
    assert flag.message == (MESSAGES[reason] if reason else "")


@pytest.mark.parametrize(
    ("counts", "reason"),
    [([None], "invalid"), ([0, None], "invalid"), ([None, 2], "count_above_zero")],
)
def test_a_null_count_is_invalid(counts, reason):
    """Simulated: the real column is NOT NULL, so the tables here have no such rule."""
    with closing(sqlite3.connect(":memory:")) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("CREATE TABLE claims (id, created_by)")
        connection.execute("CREATE TABLE fnol_submissions (id, claim_id, conflict_count)")
        connection.execute("INSERT INTO claims VALUES (1, 'fnol.bridge')")
        for number, count in enumerate(counts, 1):
            connection.execute("INSERT INTO fnol_submissions VALUES (?, 1, ?)", (number, count))
        assert read_intake_flag(connection, 1) == raised(reason)


def test_a_query_error_or_an_unknown_claim_raises_the_flag(path, caplog):
    with closing(sqlite3.connect(":memory:")) as empty:
        assert read_intake_flag(empty, 1) == raised("check_failed")
    assert warnings(caplog, "intake_check_failed")
    with closing(connect(path)) as connection:
        assert read_intake_flag(connection, 999_999) == raised("check_failed")


def test_another_claims_submission_does_not_count(path):
    claim_id = add_partner_claim(path, 0)
    with transaction(path) as connection:
        other = connection.execute(
            "SELECT id FROM claims WHERE claim_number = ?", (FIRST_CLAIM,)
        ).fetchone()["id"]
        add_submission(connection, other, "RB-9999", 3)
        assert read_intake_flag(connection, claim_id).state is IntakeState.CLEAR


def test_the_recorded_partner_traffic(adjuster, path):
    """What ``scripts.pressure surge`` replays: the overnight wind event."""
    lines = (FIXTURES_DIR / "fnol_v1" / "surge_wind_event.jsonl").read_text().splitlines()
    key = {"X-Bridge-Key": adjuster.app.state.settings.bridge_key}
    claims = {}
    for payload in map(json.loads, lines):
        body = adjuster.post("/api/v1/fnol", json=payload, headers=key).json()
        if body["status"] == "ACCEPTED":
            claims[payload["submissionId"]] = body["claimNo"]
    assert MESSAGES["count_above_zero"] in banner(panel(adjuster, claims["RB-7731"]))
    for submission in ("RB-7733", "RB-7735"):
        assert "data-intake-flag" not in panel(adjuster, claims[submission])
    assert [(row["entity_id"], row["details"]["reason"]) for row in flags(path)] == [
        (claims["RB-7731"], "count_above_zero")
    ]


# Criterion 3: the banner --------------------------------------------------------------------


def set_reason(path, monkeypatch, reason) -> None:
    """Make the partner claim's records give this reason."""
    counts = {"count_above_zero": [1], "missing": [], "invalid": ["none"], "check_failed": [0]}
    add_partner_claim(path, *counts[reason])
    if reason == "check_failed":
        monkeypatch.setattr(web, "read_intake_flag", lambda *args: failing_read())


def failing_read() -> IntakeFlag:
    with closing(sqlite3.connect(":memory:")) as empty:
        return read_intake_flag(empty, 1)


@pytest.mark.parametrize("reason", MESSAGES)
def test_each_reason_has_its_own_banner_and_record(adjuster, path, monkeypatch, reason):
    set_reason(path, monkeypatch, reason)
    html = panel(adjuster)
    assert f'data-intake-flag="{reason}"' in html
    assert banner(html) == f"Partner intake needs your review {MESSAGES[reason]}"
    assert html.index("data-intake-flag") < html.index("Already on file")
    assert reasons(path) == [reason]


@pytest.mark.parametrize(("created_by", "counts"), [("maya.chen", []), ("fnol.bridge", [0])])
def test_no_banner_and_no_record_without_a_raised_flag(adjuster, path, created_by, counts):
    add_partner_claim(path, *counts, created_by=created_by)
    before = rows(path, "SELECT * FROM audit_log")
    html = panel(adjuster)
    assert html and "Partner intake" not in html and "data-intake-flag" not in html
    assert rows(path, "SELECT * FROM audit_log") == before


@pytest.mark.parametrize("actor_id", ["maya.chen", "priya.nair", "theo.martin", SECOND_ADJUSTER])
def test_only_the_assigned_adjuster_sees_or_records_the_flag(client, path, actor_id):
    add_second_adjuster(path)
    add_partner_claim(path, 1)
    client.cookies.set("loss_desk_actor", actor_id)
    page = client.get(f"/claims/{PARTNER_CLAIM}")
    assert page.status_code == 200
    assert "Partner intake needs" not in page.text and "data-intake-flag" not in page.text
    assert "intake_flag" not in client.get(f"/api/claims/{PARTNER_CLAIM}").text
    assert flags(path) == []


# Criterion 5: recorded with no run, whatever the outcome --------------------------------------


def add_evidence(path, category, title="Synthetic record") -> None:
    with transaction(path) as connection:
        connection.execute(
            """
            INSERT INTO evidence(
                claim_id, evidence_number, title, category, body, source, status, added_by,
                created_at, sha256
            )
            SELECT id, 'JVM-EV-990600', ?, ?, 'Synthetic body.', 'Synthetic source', 'RECEIVED',
                   'maya.chen', '2026-12-01T08:00:00Z', 'recorded'
            FROM claims WHERE claim_number = ?
            """,
            (title, category, PARTNER_CLAIM),
        )


@pytest.mark.parametrize(
    ("case", "status", "shown"),
    [
        ("decided", "APPROVED", "No request needed."),
        ("denied", "DENIED", "No request needed."),
        ("ready", "READY_DECISION", "No request needed."),
        ("internal step", "UNDER_REVIEW", "Waiting for evidence review:"),
        ("manual review", "UNDER_REVIEW", "Manual review."),
        ("pending approval", "UNDER_REVIEW", "Pending approval"),
        ("AI unavailable", "UNDER_REVIEW", "Pending approval"),
        ("approved, no draft requested", "UNDER_REVIEW", "Customer request"),
        ("records unreadable", "UNDER_REVIEW", "Records could not be read."),
    ],
)
def test_the_activation_needs_no_run(adjuster, path, monkeypatch, case, status, shown):
    add_partner_claim(path, 1, status=status)
    state = adjuster.app.state
    if case == "internal step":
        add_evidence(path, "statement", "Driver statement")
    elif case == "manual review":
        add_evidence(path, "hologram")
    elif case == "AI unavailable":
        assert state.brief_gateway is None and state.next_request_costs.problem
    elif case == "approved, no draft requested":  # in this test only
        monkeypatch.setattr(rules, "APPROVED_LINES", frozenset({"A", "B1", "B2"}))
    elif case == "records unreadable":
        monkeypatch.setattr(web, "next_request_panel", lambda *args, **kwargs: 1 / 0)
    html = panel(adjuster)
    assert shown in html and MESSAGES["count_above_zero"] in banner(html)
    assert reasons(path) == ["count_above_zero"]
    assert rows(path, "SELECT * FROM next_request_runs") == []


def test_the_activation_record(adjuster, path):
    add_partner_claim(path, 1)
    panel(adjuster)
    (record,) = flags(path)
    assert (record["actor_id"], record["entity_type"], record["entity_id"]) == (
        FIRST_ADJUSTER, "claim", PARTNER_CLAIM,
    )  # fmt: skip
    assert record["details"] == {
        "claim_number": PARTNER_CLAIM,
        "flag": "raised",
        "reason": "count_above_zero",
        "actions": ["human_review_shown"],
    }


# Criterion 6: once per claim and reason -------------------------------------------------------


def test_opening_again_adds_no_record_and_another_reason_adds_one(adjuster, path):
    claim_id = add_partner_claim(path)
    for _ in range(3):
        page = adjuster.get(f"/claims/{PARTNER_CLAIM}")
    # The other actions that answer with the claim page are openings too.
    adjuster.post(f"/claims/{PARTNER_CLAIM}/brief", data={"csrf": csrf_from(page)})
    assert reasons(path) == ["missing"]
    with transaction(path) as connection:
        add_submission(connection, claim_id, SUBMISSION, 1)
    for _ in range(2):
        panel(adjuster)
    assert reasons(path) == ["missing", "count_above_zero"]


def test_a_new_assigned_adjuster_adds_no_second_record(client, path):
    add_second_adjuster(path)
    add_partner_claim(path, 1)
    for actor_id in (FIRST_ADJUSTER, SECOND_ADJUSTER):
        assign(path, PARTNER_CLAIM, actor_id)
        client.cookies.clear()
        client.cookies.set("loss_desk_actor", actor_id)
        assert banner(panel(client))
    assert [row["actor_id"] for row in flags(path)] == [FIRST_ADJUSTER]


def test_simultaneous_openings_give_one_record(path, monkeypatch):
    """Every caller first finds no record, so only the check inside the lock can stop a second."""
    add_partner_claim(path, 1)
    callers = 6
    barrier = threading.Barrier(callers)
    seen = threading.local()
    real = intake._is_recorded

    def meet_after_the_first_check(*args):
        found = real(*args)
        if not getattr(seen, "waited", False):
            seen.waited = True
            assert found is False
            barrier.wait(timeout=30)
        return found

    monkeypatch.setattr(intake, "_is_recorded", meet_after_the_first_check)
    monkeypatch.setattr(intake, "LOCK_WAIT_MS", 10_000)  # nobody may give up in this test
    flag = raised("count_above_zero")
    with ThreadPoolExecutor(callers) as pool:
        calls = [
            pool.submit(record_activation, path, FIRST_ADJUSTER, PARTNER_CLAIM, flag)
            for _ in range(callers)
        ]
        for call in calls:
            call.result()
    assert reasons(path) == ["count_above_zero"]


# Criterion 9 and page speed: a record that cannot be written ------------------------------------


def test_a_locked_database_keeps_the_banner_and_is_tried_again(adjuster, path, caplog):
    add_partner_claim(path, 1)
    with closing(connect(path)) as other:
        other.execute("BEGIN IMMEDIATE")
        started = time.monotonic()
        html = panel(adjuster)
        waited = time.monotonic() - started
        other.rollback()
    assert MESSAGES["count_above_zero"] in banner(html)
    assert waited < 5  # far below the usual 10 second wait for a lock
    assert flags(path) == []
    (message,) = warnings(caplog, "intake_activation_not_recorded")
    pseudonym = adjuster.app.state.policy_pseudonymizer(PARTNER_CLAIM)
    assert pseudonym in message and "reason=count_above_zero" in message
    for private in (PARTNER_CLAIM, FIRST_ADJUSTER, LEGACY_REF, SUBMISSION):
        assert private not in message
    panel(adjuster)
    assert reasons(path) == ["count_above_zero"]


def test_a_failed_insert_leaves_nothing_behind(adjuster, path, caplog):
    add_partner_claim(path, 1)
    with transaction(path) as connection:
        connection.execute(
            "CREATE TRIGGER refuse AFTER INSERT ON audit_log "
            "BEGIN SELECT RAISE(FAIL, 'JVM-CL-990600 refused'); END"
        )
    before = rows(path, "SELECT * FROM audit_log")
    assert banner(panel(adjuster))
    assert rows(path, "SELECT * FROM audit_log") == before  # FAIL keeps the row unless rolled back
    (message,) = warnings(caplog, "intake_activation_not_recorded")
    assert PARTNER_CLAIM not in message


def test_a_repeat_opening_and_an_unflagged_claim_need_no_write_lock(adjuster, path, caplog):
    add_partner_claim(path, 1)
    panel(adjuster)
    with closing(connect(path)) as other:
        other.execute("BEGIN IMMEDIATE")
        assert banner(panel(adjuster))
        assert panel(adjuster, FIRST_CLAIM)
        other.rollback()
    assert not warnings(caplog, "intake_activation_not_recorded")


def test_access_is_checked_again_before_the_record(path):
    add_second_adjuster(path)
    add_partner_claim(path, 1)
    for actor_id in (SECOND_ADJUSTER, "maya.chen", None):
        assert not record_activation(path, actor_id, PARTNER_CLAIM, raised("count_above_zero"))
    assert flags(path) == []
    for _ in range(2):  # the first call writes the record, the second finds it
        assert record_activation(path, FIRST_ADJUSTER, PARTNER_CLAIM, raised("count_above_zero"))
    assert not record_activation(path, SECOND_ADJUSTER, PARTNER_CLAIM, raised("count_above_zero"))
    assert reasons(path) == ["count_above_zero"]


# Access withdrawn while the page is being prepared (review of NR-06, P1) ------------------------

WITHDRAWALS = {
    "reassigned": (
        "UPDATE claims SET assigned_actor_id = ? WHERE claim_number = ?",
        (SECOND_ADJUSTER, PARTNER_CLAIM),
    ),
    "role changed": (
        "UPDATE actors SET role = 'service_rep' WHERE id = ?",
        (FIRST_ADJUSTER,),
    ),
}


def assert_no_panel(response) -> None:
    """The claim page itself still opens; nothing of the assistant is in it."""
    assert response.status_code == 200 and PARTNER_CLAIM in response.text
    for marker in ("next-request", "Next request", "data-intake-flag", "Partner intake needs"):
        assert marker not in response.text, marker


def withdraw(path, how="reassigned") -> None:
    with transaction(path) as connection:
        connection.execute(*WITHDRAWALS[how])


@pytest.mark.parametrize("how", WITHDRAWALS)
def test_access_withdrawn_while_the_record_waits_for_the_lock(
    adjuster, path, monkeypatch, caplog, how
):
    """Two connections: the page is authorized, then waits while another one withdraws access."""
    add_second_adjuster(path)
    add_partner_claim(path, 1)
    authorized = threading.Event()
    real = intake._is_recorded

    def signal_after_the_first_check(*args):
        found = real(*args)
        authorized.set()
        return found

    monkeypatch.setattr(intake, "_is_recorded", signal_after_the_first_check)
    monkeypatch.setattr(intake, "LOCK_WAIT_MS", 10_000)  # it must wait, not give up
    with closing(connect(path)) as other, ThreadPoolExecutor(1) as pool:
        other.execute("BEGIN IMMEDIATE")
        other.execute(*WITHDRAWALS[how])
        opening = pool.submit(adjuster.get, f"/claims/{PARTNER_CLAIM}")
        assert authorized.wait(timeout=30)
        assert not opening.done()  # it cannot write while the other connection holds the lock
        other.commit()
        response = opening.result(timeout=30)
    assert_no_panel(response)
    assert flags(path) == []
    assert not warnings(caplog, "intake_activation_not_recorded")  # a refusal, not a failure
    assert_no_panel(adjuster.get(f"/claims/{PARTNER_CLAIM}"))

    assign(path, PARTNER_CLAIM, SECOND_ADJUSTER)
    adjuster.cookies.clear()
    adjuster.cookies.set("loss_desk_actor", SECOND_ADJUSTER)
    for _ in range(2):
        assert MESSAGES["count_above_zero"] in banner(panel(adjuster))
    assert [(row["actor_id"], row["details"]["reason"]) for row in flags(path)] == [
        (SECOND_ADJUSTER, "count_above_zero")
    ]


def test_access_withdrawn_when_the_flag_is_already_recorded(adjuster, path, monkeypatch):
    add_second_adjuster(path)
    add_partner_claim(path, 1)
    panel(adjuster)
    real = intake._is_recorded

    def withdraw_after_the_check(*args):
        found = real(*args)
        withdraw(path)
        return found

    monkeypatch.setattr(intake, "_is_recorded", withdraw_after_the_check)
    assert_no_panel(adjuster.get(f"/claims/{PARTNER_CLAIM}"))
    assert [row["actor_id"] for row in flags(path)] == [FIRST_ADJUSTER]


def test_access_withdrawn_when_the_record_fails(adjuster, path, monkeypatch, caplog):
    """A real lock failure, and the change is committed before the page is answered."""
    add_second_adjuster(path)
    add_partner_claim(path, 1)
    real = web.record_activation
    with closing(connect(path)) as other:
        other.execute("BEGIN IMMEDIATE")
        other.execute(*WITHDRAWALS["reassigned"])

        def commit_after_the_failure(*args):
            try:
                return real(*args)
            finally:
                other.commit()

        monkeypatch.setattr(web, "record_activation", commit_after_the_failure)
        response = adjuster.get(f"/claims/{PARTNER_CLAIM}")
    assert_no_panel(response)
    assert flags(path) == []
    assert len(warnings(caplog, "intake_activation_not_recorded")) == 1


def test_a_failed_record_and_an_unreadable_access_check_show_no_panel(
    adjuster, path, monkeypatch, caplog
):
    """Access that cannot be confirmed is refused, as in the first check of the page."""
    add_partner_claim(path, 1)

    def fail(*args):
        monkeypatch.setattr(web, "authorize_claim", fail)
        raise sqlite3.OperationalError(f"disk I/O error {PARTNER_CLAIM}")

    monkeypatch.setattr(web, "record_activation", fail)
    assert_no_panel(adjuster.get(f"/claims/{PARTNER_CLAIM}"))
    (message,) = warnings(caplog, "panel_access_unavailable")
    assert PARTNER_CLAIM not in message


@pytest.mark.parametrize("count", [0, 1])
def test_access_withdrawn_while_the_rest_of_the_page_is_read(adjuster, path, monkeypatch, count):
    """The panel's check comes after the page's other reads, which can wait for a lock too."""
    add_second_adjuster(path)
    add_partner_claim(path, count)
    real = web.page_context

    def withdraw_first(*args, **kwargs):
        withdraw(path)
        return real(*args, **kwargs)

    monkeypatch.setattr(web, "page_context", withdraw_first)
    assert_no_panel(adjuster.get(f"/claims/{PARTNER_CLAIM}"))
    assert flags(path) == []


ASSIGNED_BACK = (
    "UPDATE claims SET assigned_actor_id = ? WHERE claim_number = ?",
    (FIRST_ADJUSTER, PARTNER_CLAIM),
)
# Case: committed before the final check, committed between its two queries, panel shown.
# In the first case access holds neither before nor after the second commit: only the old
# role together with the new assignment would allow it. In the others it holds until then.
BETWEEN_THE_QUERIES = {
    "role and assignment": (
        [WITHDRAWALS["reassigned"]],
        [WITHDRAWALS["role changed"], ASSIGNED_BACK],
        False,
    ),
    "role": ([], [WITHDRAWALS["role changed"]], True),
    "assignment": ([], [WITHDRAWALS["reassigned"]], True),
}


@pytest.mark.parametrize("case", BETWEEN_THE_QUERIES)
@pytest.mark.parametrize("final_check", ["already recorded", "after a failed record"])
def test_the_final_check_reads_role_and_assignment_together(
    adjuster, path, monkeypatch, caplog, final_check, case
):
    """A second connection commits after the actor query and before the assignment query."""
    before, between, shown = BETWEEN_THE_QUERIES[case]
    add_second_adjuster(path)
    add_partner_claim(path, 1)
    recorded = final_check == "already recorded"
    if recorded:
        panel(adjuster)
    armed = False
    attempts = []

    def prepare() -> None:
        """Called just before the final check: one change committed, the next one ready."""
        nonlocal armed
        for change in before:
            other.execute(*change)
        other.commit()
        other.execute("BEGIN IMMEDIATE")
        for change in between:
            other.execute(*change)
        armed = True

    def commit_between(sql: str) -> None:
        nonlocal armed
        if armed and sql.startswith("SELECT id, assigned_actor_id FROM claims"):
            armed = False
            try:
                other.commit()
                attempts.append("committed")
            except sqlite3.OperationalError as exc:
                attempts.append(str(exc))

    def traced_connect(database_path):
        connection = connect(database_path)
        connection.set_trace_callback(commit_between)
        return connection

    with closing(connect(path)) as other:
        other.execute("PRAGMA busy_timeout = 50")
        if recorded:
            real_check = intake._is_recorded

            def check_then_prepare(*args):
                found = real_check(*args)
                prepare()
                return found

            monkeypatch.setattr(intake, "_is_recorded", check_then_prepare)
        else:
            other.execute("BEGIN IMMEDIATE")  # the page's record really fails on this lock
            real_record = web.record_activation

            def fail_then_prepare(*args):
                try:
                    return real_record(*args)
                finally:
                    prepare()

            monkeypatch.setattr(web, "record_activation", fail_then_prepare)
        monkeypatch.setattr(intake, "connect", traced_connect)
        monkeypatch.setattr(web, "connect", traced_connect)
        response = adjuster.get(f"/claims/{PARTNER_CLAIM}")
        assert attempts == ["database is locked"]  # the change had to wait for the whole check
        other.commit()  # nothing holds it back once the page is answered
    monkeypatch.undo()

    if shown:
        assert MESSAGES["count_above_zero"] in banner(response.text)
    else:
        assert_no_panel(response)
    assert_no_panel(adjuster.get(f"/claims/{PARTNER_CLAIM}"))
    assert [row["actor_id"] for row in flags(path)] == ([FIRST_ADJUSTER] if recorded else [])
    failures = warnings(caplog, "intake_activation_not_recorded")
    assert len(failures) == (0 if recorded else 1)


def test_access_and_flag_are_read_from_one_snapshot(adjuster, path, monkeypatch):
    """Nobody can withdraw access between the check and the flag, also on a clear claim."""
    add_second_adjuster(path)
    add_partner_claim(path, 0)
    real = web.read_intake_flag
    refused = []

    def try_to_withdraw(*args):
        with closing(connect(path)) as other:
            other.execute("PRAGMA busy_timeout = 50")
            other.execute("BEGIN IMMEDIATE")
            other.execute(*WITHDRAWALS["reassigned"])
            try:
                other.commit()
            except sqlite3.OperationalError as exc:
                refused.append(str(exc))
                other.rollback()
        return real(*args)

    monkeypatch.setattr(web, "read_intake_flag", try_to_withdraw)
    assert panel(adjuster)
    assert refused == ["database is locked"]


# Criteria 4 and 7: a run on a flagged claim (store level; the route comes with NR-08) ------------


@pytest.fixture
def run_settings(path):
    return Settings(
        database_path=path,
        session_secret="test-only-secret",  # noqa: S106
        bedrock_model_id="example.synthetic-model-v1",
        bedrock_input_usd_per_1k=0.00006,
        bedrock_output_usd_per_1k=0.00024,
    )


def begin(settings, **changes):
    claim = Repositories(settings.database_path).get_claim(PARTNER_CLAIM)
    with transaction(settings.database_path) as connection:
        access = authorize_claim(connection, FIRST_ADJUSTER, PARTNER_CLAIM)
        flag = read_intake_flag(connection, access.claim_id)
        values = {"intake_state": flag.state, "intake_reason": flag.reason or ""} | changes
        return store.start_run(
            connection, settings, access, rules.assess(claim), "B1", prompt_version="v1", **values
        )


def test_a_run_on_a_flagged_claim_adds_a_record_with_its_id(adjuster, path, run_settings):
    add_partner_claim(path, 1)
    run = begin(run_settings)
    panel(adjuster)  # the run's record is not an activation, so this one is still written
    panel(adjuster)
    with_run, activation = flags(path)
    assert with_run["details"] == {
        "claim_number": PARTNER_CLAIM,
        "run_id": run.run_id,
        "flag": "raised",
        "reason": "count_above_zero",
        "actions": ["intake_details_withheld", "approval_requires_confirmation"],
    }
    assert "run_id" not in activation["details"]


def test_a_run_on_a_clear_claim_adds_no_flag_record(path, run_settings):
    add_partner_claim(path, 0)
    begin(run_settings)
    assert flags(path) == []
    (stored,) = rows(path, "SELECT * FROM next_request_runs")
    assert json.loads(stored["explanation_json"])["intake"] == {"state": "clear", "reason": ""}


def test_the_flag_feeds_the_fingerprint_and_the_snapshot(path, run_settings):
    claim_id = add_partner_claim(path)
    first = begin(run_settings)
    (stored,) = rows(path, "SELECT * FROM next_request_runs")
    assert json.loads(stored["explanation_json"])["intake"] == {
        "state": "raised",
        "reason": "missing",
    }
    claim = Repositories(path).get_claim(PARTNER_CLAIM)
    found = {first.fingerprint}
    for count in (0, -1, 1):
        with transaction(path) as connection:
            connection.execute("DELETE FROM fnol_submissions WHERE claim_id = ?", (claim_id,))
            add_submission(connection, claim_id, SUBMISSION, count)
            flag = read_intake_flag(connection, claim_id)
        found.add(
            rules.fingerprint(
                rules.assess(claim),
                "B1",
                intake_state=flag.state,
                intake_reason=flag.reason or "",
            )
        )
    assert len(found) == 4  # missing, clear, invalid and above zero all differ


def test_a_run_starts_only_with_its_flag_record(path, run_settings, monkeypatch):
    add_partner_claim(path, 1)
    before = rows(path, "SELECT * FROM audit_log")
    real = store.record_audit

    def broken(connection, *, action, **values):
        if action == "next_request.intake_flag":
            raise sqlite3.OperationalError("disk I/O error")
        real(connection, action=action, **values)

    with pytest.raises(ValueError, match="free text"):
        begin(run_settings, intake_reason="free text")
    monkeypatch.setattr(store, "record_audit", broken)
    with pytest.raises(sqlite3.OperationalError):
        begin(run_settings)
    assert rows(path, "SELECT * FROM next_request_runs") == []
    assert rows(path, "SELECT * FROM audit_log") == before


# Criterion 8: what the records hold and who reads them -------------------------------------------


def test_the_records_hold_no_private_values(adjuster, path, run_settings, caplog):
    caplog.set_level(logging.DEBUG, logger="loss_desk")
    add_partner_claim(path, 1)
    panel(adjuster)
    begin(run_settings)
    claim = Repositories(path).get_claim(PARTNER_CLAIM)
    names = ("holder_name", "property_address", "policy_number", "legacy_case_ref", "location")
    private = [claim[name] for name in (*names, "summary", "loss_type")]
    private += [SUBMISSION, "AS400", "synthetic"]
    records = json.dumps(flags(path))
    assert len(flags(path)) == 2 and all(private)
    assert not [value for value in private if value in records]
    logged = " ".join(
        item.getMessage() for item in caplog.records if item.name.startswith("loss_desk")
    )
    assert PARTNER_CLAIM not in logged


def test_only_the_technical_lead_reads_the_records(client, path):
    add_partner_claim(path, 1)
    choose_role(client, FIRST_ADJUSTER)
    panel(client)
    for actor_id, status in (
        ("theo.martin", 200),
        (FIRST_ADJUSTER, 403),
        ("maya.chen", 403),
        ("priya.nair", 403),
    ):
        choose_role(client, actor_id)
        page = client.get("/system")
        assert page.status_code == status
        assert ("next_request.intake_flag" in page.text) is (status == 200)


# Criteria 10 and 11: the flag changes nothing else ---------------------------------------------


@pytest.mark.parametrize("status", ["SUBMITTED", "UNDER_REVIEW", "READY_DECISION", "APPROVED"])
def test_the_flag_changes_no_claim_data_and_no_request(adjuster, path, status):
    claim_id = add_partner_claim(path, 0, status=status)

    def data() -> list:
        tables = ("claims", "claim_events", "evidence", "fnol_submissions", "payment_instructions")
        return [rows(path, f"SELECT * FROM {table}") for table in tables]  # noqa: S608

    clear = panel(adjuster)
    offered = rules.assess(Repositories(path).get_claim(PARTNER_CLAIM)).offered
    with transaction(path) as connection:
        connection.execute(
            "UPDATE fnol_submissions SET conflict_count = 2 WHERE claim_id = ?", (claim_id,)
        )
    before = data()
    flagged = panel(adjuster)
    assert data() == before
    assert rules.assess(Repositories(path).get_claim(PARTNER_CLAIM)).offered == offered
    assert banner(flagged)
    assert BANNER_RE.sub("", flagged).split() == clear.split()  # only the banner differs


def test_the_flag_module_writes_only_the_audit_log():
    source = inspect.getsource(intake)
    assert not re.search(r"\b(INSERT|UPDATE|DELETE|REPLACE|ALTER|CREATE)\b", source)
    assert rules.APPROVED_LINES == frozenset()
