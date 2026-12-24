"""NR-08: the draft route, its form, cooldown and denials, and what the logs may hold."""

from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import replace
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest

from app.auth import COOKIE_NAME, csrf_token
from app.db import transaction
from app.main import create_app
from app.modernization import next_request_access as boundary
from app.modernization import next_request_draft as draft
from app.modernization import next_request_rules as rules
from app.modernization import next_request_store as store
from app.modernization.next_request_access import REFUSED_MESSAGE
from app.modernization.policy_logging import (
    NEXT_REQUEST_LOGGER,
    PolicyPathFilter,
    configure_policy_logging,
    redact_claim_path,
)
from app.repositories import Repositories
from tests.conftest import choose_role, csrf_from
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
    THROTTLED,
    VALID,
    audits,
    business_tables,
    execute,
    fail_audit,
    fresh,
    ledger,
    locked_out,
    rows,
    runs,
    settings_for,
    switch_on,
)
from tests.next_request_fakes import (
    isolate_network,
    reply,
    scripted_gateway,
    text_block,
    tool_block,
)
from tests.next_request_scenarios import EXAMPLES, PARTNER, TEXTS, claim_number_for

SECRET = "test-only-secret"  # noqa: S105
OTHER_ROLES = ["maya.chen", "priya.nair", "theo.martin", "fnol.bridge"]


@pytest.fixture
def path(app):
    return app.state.settings.database_path


@pytest.fixture
def adjuster(app, path, client, monkeypatch, tmp_path):
    """The assigned adjuster, with a configured but scripted model. No line is switched on."""
    isolate_network(monkeypatch, tmp_path)
    monkeypatch.setattr(draft.time, "sleep", lambda seconds: None)
    app.state.settings = settings_for(path)
    choose_role(client, FIRST_ADJUSTER)
    return client


def script(app, *items):
    app.state.next_request_gateway, model = scripted_gateway(*fresh(items))
    return model


def post(client, claim_number=DRIVER_CLAIM, /, line="B1", *, token_of=FIRST_ADJUSTER, **extra):
    data = {"csrf": csrf_token(SECRET, token_of), "line": line} | extra
    url = f"/claims/{claim_number}/next-request"
    return client.post(url, data=data, follow_redirects=False)


def message(response, claim_number=DRIVER_CLAIM) -> tuple[str, str]:
    """The kind and the text of the redirect back to the claim page."""
    assert response.status_code == 303
    target = urlsplit(response.headers["location"])
    assert target.path == f"/claims/{claim_number}"
    [(kind, [text])] = parse_qs(target.query).items()
    return kind, text


def refused(code) -> tuple[str, str]:
    return "error", draft.message_for(code)


# The normal application: nothing can be drafted ---------------------------------------------


def test_the_application_starts_without_a_model_and_with_every_line_off(app, path, client):
    assert rules.APPROVED_LINES == frozenset()
    assert app.state.next_request_gateway is None
    choose_role(client, FIRST_ADJUSTER)
    assert message(post(client)) == refused("not_configured")
    assert runs(path) == [] and ledger(path) == [] and audits(path) == []


@pytest.mark.parametrize("example", EXAMPLES, ids=lambda item: item.claim_number)
@pytest.mark.parametrize("line", LINE_IDS)
def test_with_a_model_every_line_is_still_refused(app, path, adjuster, example, line):
    """Criterion 9: unapproved everywhere, decided claims among them."""
    number = claim_number_for(adjuster, example)
    model = script(app, VALID)
    found = message(post(adjuster, number, line), number)
    assert found == refused("selection_not_available")
    assert model.calls == [] and runs(path) == [] and ledger(path) == []


def test_the_gateway_is_built_from_the_settings_and_calls_nothing(path, monkeypatch, tmp_path):
    isolate_network(monkeypatch, tmp_path)
    app = create_app(settings_for(path))
    assert app.state.next_request_gateway.endpoint_verified is False  # no client yet
    assert app.state.next_request_cooldown_seconds == 15


# The whole path -----------------------------------------------------------------------------


@pytest.mark.parametrize("example", EXAMPLES, ids=lambda item: item.claim_number)
@pytest.mark.parametrize("line", LINE_IDS)
def test_every_example_gives_its_expected_draft_or_none(
    app, path, adjuster, monkeypatch, example, line
):
    number = claim_number_for(adjuster, example)
    switch_on(monkeypatch)
    model = script(app, reply(text_block(ANSWERS[line])))
    before = business_tables(path)
    found = message(post(adjuster, number, line), number)
    if line not in example.offered:
        assert found == refused("selection_not_available")
        assert model.calls == [] and runs(path) == [] and ledger(path) == []
    else:
        assert found == ("notice", draft.DRAFT_SAVED_MESSAGE)
        [run] = runs(path)
        assert (run["status"], run["note_text"]) == ("DRAFT", TEXTS[line])
        assert len(model.calls) == 1
    assert business_tables(path) == before  # no claim, evidence, decision or payment changed


def test_a_flagged_partner_claim_through_the_route(app, path, adjuster, monkeypatch):
    [example] = [item for item in EXAMPLES if item.claim_number == PARTNER]
    number = claim_number_for(adjuster, example)
    switch_on(monkeypatch)
    model = script(app, VALID)
    assert message(post(adjuster, number), number)[0] == "notice"
    [run] = runs(path)
    explanation = json.loads(run["explanation_json"])
    assert explanation["intake"] == {"state": "raised", "reason": "count_above_zero"}
    [flag] = audits(path, "intake_flag")
    assert flag["details"]["run_id"] == run["run_id"]
    assert flag["details"]["actions"] == [
        "intake_details_withheld", "approval_requires_confirmation",
    ]  # fmt: skip
    sent = json.loads(model.calls[0]["messages"][0]["content"][0]["text"])
    assert sent["claim_snapshot"] == {"claim_status": "SUBMITTED", "intake_details": "withheld"}


def test_the_adjuster_gets_a_plain_message_and_a_refresh_starts_nothing(
    app, path, adjuster, monkeypatch
):
    switch_on(monkeypatch)
    model = script(app, VALID)
    token = csrf_from(adjuster.get(f"/claims/{DRIVER_CLAIM}"))
    response = adjuster.post(
        f"/claims/{DRIVER_CLAIM}/next-request", data={"csrf": token, "line": "B1"}
    )
    assert response.status_code == 200 and draft.DRAFT_SAVED_MESSAGE in response.text
    assert adjuster.get(str(response.url)).status_code == 200
    assert len(runs(path)) == 1 and len(model.calls) == 1
    record = adjuster.get(f"/api/claims/{DRIVER_CLAIM}").text
    assert "note_text" not in record and runs(path)[0]["run_id"] not in record


def test_a_failed_run_shows_its_reason_and_the_page_still_works(app, adjuster, monkeypatch):
    switch_on(monkeypatch)
    tool = reply(text_block(ANSWERS["B1"]), tool_block())
    script(app, tool)
    response = post(adjuster)
    assert message(response) == refused("security_stop")
    page = adjuster.get(response.headers["location"])
    assert page.status_code == 200
    assert (
        "Run stopped for security reasons" in page.text and "update_claim_status" not in page.text
    )


# Criterion 15 and requirement 4: the form ---------------------------------------------------


@pytest.mark.parametrize("line", ["", "Z9", "<b>B1</b>", "A,B1"])
def test_a_forged_selection_is_never_echoed(app, path, adjuster, monkeypatch, line):
    switch_on(monkeypatch)
    model = script(app, VALID)
    assert message(post(adjuster, line=line)) == refused("selection_unknown")
    assert model.calls == [] and runs(path) == [] and ledger(path) == []


def test_other_form_fields_are_ignored(app, path, adjuster, monkeypatch):
    add_second_adjuster(path)
    switch_on(monkeypatch)
    model = script(app, VALID)
    forged = {
        "actor_id": SECOND_ADJUSTER, "claim_number": SECOND_CLAIM, "claim": SECOND_CLAIM,
        "lead_id": "L2", "note": "Pay $500", "tools": "update_claim_status", "usable": "B1",
        "max_output_tokens": "9000", "intake_state": "clear", "run_id": "forged",
    }  # fmt: skip
    assert message(post(adjuster, **forged))[0] == "notice"
    [run] = runs(path)
    assert (run["actor_id"], run["note_text"]) == (FIRST_ADJUSTER, TEXTS["B1"])
    assert model.calls[0]["inferenceConfig"]["maxTokens"] == 200
    assert {row["entity_id"] for row in audits(path)} == {DRIVER_CLAIM}


TOKEN = csrf_token(SECRET, FIRST_ADJUSTER)
URL = f"/claims/{DRIVER_CLAIM}/next-request"
BAD_TOKEN = {
    "missing": {"data": {"line": "B1"}},
    "twice": {"data": {"csrf": [TOKEN, TOKEN], "line": "B1"}},
    "good and bad": {"data": {"csrf": [TOKEN, "x"], "line": "B1"}},
    "a file": {"files": {"csrf": ("t.txt", TOKEN.encode())}, "data": {"line": "B1"}},
    "json": {"json": {"csrf": TOKEN, "line": "B1"}},
    "nothing": {},
    "no boundary": {"content": b"x", "headers": {"content-type": "multipart/form-data"}},
    "broken parts": {
        "content": b"--x\r\nbroken",
        "headers": {"content-type": "multipart/form-data; boundary=x"},
    },
    "unknown charset": {
        "content": b"--x\r\nContent-Disposition: form-data; name=csrf\r\n\r\na\r\n--x--\r\n",
        "headers": {"content-type": "multipart/form-data; boundary=x; charset=none-such"},
    },
    "not text": {"data": {"csrf": "\u20ac\udcff".encode("utf-8", "replace"), "line": "B1"}},
}
BAD_LINE = {
    "missing": {"data": {"csrf": TOKEN}},
    "twice": {"data": {"csrf": TOKEN, "line": ["B1", "B1"]}},
    "two lines": {"data": {"csrf": TOKEN, "line": ["B1", "B2"]}},
    "a file": {"data": {"csrf": TOKEN}, "files": {"line": ("B1", b"B1")}},
}


@pytest.mark.parametrize("body", BAD_TOKEN)
def test_a_form_without_one_good_token_is_refused_and_recorded(
    app, path, adjuster, monkeypatch, body
):
    switch_on(monkeypatch)
    model = script(app, VALID)
    response = adjuster.post(URL, follow_redirects=False, **BAD_TOKEN[body])
    assert response.status_code == 403 and REFUSED_MESSAGE in response.text
    assert [row["details"]["reason"] for row in audits(path)] == ["invalid_form_token"]
    assert model.calls == [] and runs(path) == [] and ledger(path) == []


@pytest.mark.parametrize("body", BAD_LINE)
def test_a_form_without_exactly_one_line_starts_nothing(app, path, adjuster, monkeypatch, body):
    switch_on(monkeypatch)
    model = script(app, VALID)
    response = adjuster.post(URL, follow_redirects=False, **BAD_LINE[body])
    assert message(response) == refused("selection_unknown")
    assert model.calls == [] and runs(path) == [] and audits(path) == []


@pytest.mark.parametrize("body", BAD_TOKEN)
def test_access_is_refused_before_the_form_is_looked_at(app, path, adjuster, body):
    adjuster.cookies.clear()
    assert adjuster.post(URL, follow_redirects=False, **BAD_TOKEN[body]).status_code == 401
    adjuster.cookies.set(COOKIE_NAME, "maya.chen")
    assert adjuster.post(URL, follow_redirects=False, **BAD_TOKEN[body]).status_code == 403
    assert [row["details"]["reason"] for row in audits(path)] == ["no_permission"]


def broken_table(path, monkeypatch):
    execute(path, "ALTER TABLE actors RENAME TO actors_away")


def unknown_role(path, monkeypatch):
    execute(path, "UPDATE actors SET role = 'zebra-role' WHERE id = 'eli.brooks'")


def locked_database(path, monkeypatch):
    def locked(*args):
        raise sqlite3.OperationalError(f"database is locked {DRIVER_CLAIM}")

    monkeypatch.setattr(boundary, "authorize_claim", locked)


@pytest.mark.parametrize("fault", [broken_table, unknown_role, locked_database])
def test_access_that_cannot_be_read_is_refused_with_a_plain_answer(
    app, path, adjuster, monkeypatch, caplog, fault
):
    switch_on(monkeypatch)
    model = script(app, VALID)
    fault(path, monkeypatch)
    with caplog.at_level(logging.DEBUG):
        response = post(adjuster)
    assert response.status_code == 503 and "could not be read" in response.text
    shown = [item.getMessage() for item in caplog.records if item.name.startswith("loss_desk")]
    assert any("event=access_check_failed claim=claim-" in line for line in shown)
    for private in (DRIVER_CLAIM, "zebra-role", "actors", "is locked"):
        assert private not in response.text + "".join(shown)
    assert model.calls == [] and runs(path) == [] and ledger(path) == []


def test_the_route_answers_posts_only(adjuster):
    assert adjuster.get(f"/claims/{DRIVER_CLAIM}/next-request").status_code == 405


# Requirement 1: access ----------------------------------------------------------------------


@pytest.mark.parametrize("actor_id", [*OTHER_ROLES, SECOND_ADJUSTER])
def test_everyone_else_is_refused_and_recorded(app, path, adjuster, monkeypatch, actor_id):
    add_second_adjuster(path)
    switch_on(monkeypatch)
    model = script(app, VALID)
    adjuster.cookies.clear()
    adjuster.cookies.set(COOKIE_NAME, actor_id)
    response = post(adjuster, token_of=actor_id)
    assert response.status_code == 403 and REFUSED_MESSAGE in response.text
    assert DRIVER_CLAIM not in response.text
    [denied] = audits(path)
    assert (denied["action"], denied["actor_id"]) == ("next_request.denied", actor_id)
    assert model.calls == [] and runs(path) == [] and ledger(path) == []


def test_another_adjusters_claim_and_a_bad_token_are_refused(app, path, adjuster, monkeypatch):
    add_second_adjuster(path)
    switch_on(monkeypatch)
    model = script(app, VALID)
    assert post(adjuster, SECOND_CLAIM).status_code == 403
    assert post(adjuster, csrf="wrong").status_code == 403
    assert post(adjuster, csrf=csrf_token(SECRET, SECOND_ADJUSTER)).status_code == 403
    reasons = [row["details"]["reason"] for row in audits(path)]
    assert reasons == ["not_assigned", "invalid_form_token", "invalid_form_token"]
    adjuster.cookies.clear()
    assert post(adjuster).status_code == 401
    assert model.calls == [] and runs(path) == []


@pytest.mark.parametrize(
    ("change", "status", "reason"),
    [
        ("UPDATE claims SET assigned_actor_id = 'maya.chen'", 403, "not_assigned"),
        ("UPDATE actors SET role = 'service_rep' WHERE id = 'eli.brooks'", 403, "no_permission"),
        ("UPDATE actors SET id = 'gone' WHERE id = 'eli.brooks'", 401, None),
    ],
)
def test_access_lost_between_the_guard_and_the_start(
    app, path, adjuster, monkeypatch, change, status, reason
):
    switch_on(monkeypatch)
    model = script(app, VALID)
    real = draft.begin_run

    def withdraw_first(*args, **options):
        with transaction(path) as connection:
            connection.execute("PRAGMA defer_foreign_keys = ON")
            if reason is None:  # nothing may refer to the removed actor
                for table, column in (
                    ("claims", "assigned_actor_id"), ("claims", "created_by"),
                    ("claim_events", "actor_id"), ("audit_log", "actor_id"),
                    ("evidence", "added_by"), ("evidence", "verified_by"),
                ):  # fmt: skip
                    connection.execute(
                        f"UPDATE {table} SET {column} = 'maya.chen' "  # noqa: S608
                        f"WHERE {column} = 'eli.brooks'"
                    )
            connection.execute(change)
        return real(*args, **options)

    monkeypatch.setattr(draft, "begin_run", withdraw_first)
    response = post(adjuster)
    assert response.status_code == status and DRIVER_CLAIM not in response.text
    assert [row["details"]["reason"] for row in audits(path)] == ([reason] if reason else [])
    assert model.calls == [] and runs(path) == []


def test_the_guard_reads_role_and_assignment_in_one_snapshot(path, adjuster, monkeypatch):
    """Nobody can commit a change between the two reads (integration note from NR-06)."""
    open_transactions = []
    real = boundary.authorize_claim

    def watched(connection, *args):
        open_transactions.append(connection.in_transaction)
        return real(connection, *args)

    monkeypatch.setattr(boundary, "authorize_claim", watched)
    post(adjuster)
    assert open_transactions == [True]
    assert not locked_out(path)  # and nothing stays open


# Cooldown and repeated clicks ---------------------------------------------------------------


def move_starts(path, seconds) -> None:
    """Make every stored run older."""
    for run in runs(path):
        started = datetime.fromisoformat(run["started_at"]) - timedelta(seconds=seconds)
        execute(
            path, "UPDATE next_request_runs SET started_at = ? WHERE id = ?",
            store.stamp(started), run["id"],
        )  # fmt: skip


def test_the_cooldown_is_each_adjusters_own(app, path, adjuster, monkeypatch):
    """After a reassignment the next adjuster does not wait for the last one."""
    add_second_adjuster(path)
    switch_on(monkeypatch)
    script(app, VALID, VALID)
    post(adjuster)
    execute(path, "UPDATE claims SET assigned_actor_id = ?", SECOND_ADJUSTER)
    adjuster.cookies.clear()
    adjuster.cookies.set(COOKIE_NAME, SECOND_ADJUSTER)
    assert message(post(adjuster, token_of=SECOND_ADJUSTER))[0] == "notice"


def test_a_second_click_waits_and_other_claims_do_not(app, path, adjuster, monkeypatch):
    switch_on(monkeypatch)
    model = script(app, VALID, VALID, VALID)
    assert message(post(adjuster))[0] == "notice"
    assert message(post(adjuster)) == refused("cooldown")
    assert message(post(adjuster, EMPTY_CLAIM), EMPTY_CLAIM)[0] == "notice"
    move_starts(path, 14)
    assert message(post(adjuster)) == refused("cooldown")
    move_starts(path, 1.1)
    assert message(post(adjuster))[0] == "notice"
    assert len(model.calls) == 3 and len(runs(path)) == 3


def test_a_refused_start_does_not_use_the_cooldown(app, path, adjuster, monkeypatch):
    switch_on(monkeypatch)
    script(app, VALID)
    assert message(post(adjuster, line="Z9")) == refused("selection_unknown")
    assert message(post(adjuster))[0] == "notice"


def test_a_failed_run_uses_the_cooldown(app, adjuster, monkeypatch):
    switch_on(monkeypatch)
    script(app, reply(), VALID)
    assert message(post(adjuster)) == refused("malformed_response")
    assert message(post(adjuster)) == refused("cooldown")


def test_a_run_in_progress_blocks_a_second_one(app, path, adjuster, monkeypatch):
    switch_on(monkeypatch)
    app.state.next_request_cooldown_seconds = 0
    draft.begin_run(settings_for(path), FIRST_ADJUSTER, DRIVER_CLAIM, "B1")
    model = script(app, VALID)
    assert message(post(adjuster)) == refused("run_in_progress")
    assert model.calls == [] and len(runs(path)) == 1


def test_the_cooldowns_of_the_three_ai_features_are_separate(app, adjuster, monkeypatch):
    switch_on(monkeypatch)
    script(app, VALID)
    post(adjuster)
    assert app.state.brief_last_calls == app.state.policy_last_calls == {}


# A start that fails -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("prices", "code"), [((None, 0.1), "prices_not_set"), ((1.0, 1.0), "price_over_run_limit")]
)
def test_unusable_prices_start_nothing(app, path, adjuster, monkeypatch, prices, code):
    switch_on(monkeypatch)
    app.state.settings = replace(
        app.state.settings, bedrock_input_usd_per_1k=prices[0], bedrock_output_usd_per_1k=prices[1]
    )
    model = script(app, VALID)
    kind, text = message(post(adjuster))
    assert (kind, text) == refused(code) and text.startswith("AI drafting unavailable: ")
    assert model.calls == [] and runs(path) == []


def test_a_start_that_cannot_be_recorded_leaves_nothing(app, path, adjuster, monkeypatch, caplog):
    switch_on(monkeypatch)
    model = script(app, VALID)
    fail_audit(path, "NEW.action = 'next_request.run_started'")
    assert message(post(adjuster)) == refused("database_error")
    assert model.calls == [] and runs(path) == [] and ledger(path) == []
    assert "event=run_not_started claim=claim-" in caplog.text
    execute(path, "DROP TRIGGER stop")
    assert message(post(adjuster))[0] == "notice"


# Criterion 11: technical logs ---------------------------------------------------------------


def test_no_technical_log_of_the_route_holds_an_identifier(
    app, path, adjuster, monkeypatch, caplog
):
    switch_on(monkeypatch)
    app.state.next_request_cooldown_seconds = 0
    tool = reply(text_block(ANSWERS["B1"]), tool_block("get_JVM-CL-260015"))
    script(app, VALID, THROTTLED, tool, reply(text_block("Dear customer")))
    claim = Repositories(path).get_claim(DRIVER_CLAIM)
    app_loggers = ("loss_desk", "uvicorn", "botocore", "boto3")
    with caplog.at_level(logging.DEBUG):
        for _ in range(3):
            post(adjuster)
        fail_audit(path, "NEW.action = 'next_request.tool_call'")
        post(adjuster)
    lines = [item.getMessage() for item in caplog.records if item.name.startswith(app_loggers)]
    ended = [line for line in lines if "event=run_ended" in line]
    pseudonym = app.state.policy_pseudonymizer(DRIVER_CLAIM)
    assert [line.split("reason=")[1] for line in ended] == [
        " error=", "security_stop error=", "answer_shape error=", "audit_failed error=",
    ]  # fmt: skip
    for line, run in zip(ended, runs(path), strict=True):
        assert f"run={run['run_id']} claim={pseudonym} " in line
    private = ["JVM-", "AS400", FIRST_ADJUSTER, "Eli Brooks", "Dear customer", "Please send"]
    private += [claim["holder_name"], claim["location"], claim["summary"]]
    assert not [value for value in private if value in "\n".join(lines)]


def test_the_assistants_records_are_written_at_info_once_by_default(monkeypatch, capsys):
    monkeypatch.setattr(logging.getLogger(), "handlers", [])
    configure_policy_logging()
    configure_policy_logging()  # idempotent
    logging.getLogger(NEXT_REQUEST_LOGGER).info("next_request event=synthetic")
    assert capsys.readouterr().err.count("next_request event=synthetic") == 1


# Criterion 11: access logs ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/claims/JVM-CL-260015", "/claims/{claim}"),
        ("/claims/JVM-CL-260015/", "/claims/{claim}"),
        ("/claims/JVM-CL-260015?notice=Draft%20JVM-CL-260015", "/claims/{claim}"),
        *[
            (f"/claims/JVM-CL-260015/{name}?error=x", f"/claims/{{claim}}/{name}")
            for name in ("next-request", "brief", "evidence", "transition", "decision")
        ],
        ("/claims/JVM-CL-260015/JVM-CL-260016", "/claims/{claim}/{other}"),
        ("/claims/JVM-CL-260015/brief/JVM-CL-260016", "/claims/{claim}/{other}"),
        ("//claims//JVM-CL-260015", "/claims/{claim}"),
        ("/CLAIMS/JVM-CL-260015", "/claims/{claim}"),
        ("/claims/Wren%20Halloway", "/claims/{claim}"),
        ("/claims?q=JVM-CL-260015&status_filter=SUBMITTED", "/claims"),
        ("/claims/?q=Halloway", "/claims"),
        ("/claims", "/claims"),
        ("/claims/new?policy_number=JVM-HO-19307", "/claims/new"),
        ("/claims/new/JVM-CL-260015", "/claims/{claim}/{other}"),
        ("/api/claims/JVM-CL-260015", "/api/claims/{claim}"),
        ("/api/claims/JVM-CL-260015/retrieval?q=Halloway", "/api/claims/{claim}/retrieval"),
        # Every other route as before.
        *[
            (other, other)
            for other in (
                "/", "/system", "/policies?q=roof", "/evidence/JVM-EV-260043/review",
                "/api/v1/fnol", "/api/policies", "/static/css/app.css", "/claimsx/1", "",
            )
        ],
        (None, None),
    ],
)  # fmt: skip
def test_claim_paths_are_logged_as_templates(path, expected):
    assert redact_claim_path(path) == expected


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/claims/JVM-CL-260015/next-request", "/claims/{claim}/next-request"),
        ("/claims/JVM-CL-260015/policy-wording?q=1", "/claims/{claim}/policy-wording"),
        ("/system", "/system"),
    ],
)
def test_the_uvicorn_access_record_holds_the_template(app, path, expected):
    access = logging.getLogger("uvicorn.access")
    assert [type(item) for item in access.filters].count(PolicyPathFilter) == 1
    record = logging.LogRecord(
        "uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:5000", "POST", path, "1.1", 303), None,
    )  # fmt: skip
    assert access.filter(record)
    assert record.getMessage() == f'127.0.0.1:5000 - "POST {expected} HTTP/1.1" 303'


def test_every_claim_route_of_the_application_has_a_template(app):
    """A claim route added later must not bring the claim number back into the log."""
    paths = [path for path in app.openapi()["paths"] if "{claim_number}" in path]
    assert len(paths) >= 9 and "/claims/{claim_number}/next-request" in paths
    access = logging.getLogger("uvicorn.access")
    for path in paths:
        args = ("h", "GET", path.replace("{claim_number}", DRIVER_CLAIM), "1.1", 200)
        record = logging.LogRecord("uvicorn.access", 20, __file__, 1, "%s %s %s %s %d", args, None)
        access.filter(record)
        assert DRIVER_CLAIM not in record.getMessage() and "{other}" not in record.getMessage()


# Criterion 14 -------------------------------------------------------------------------------


def test_opening_the_claim_page_calls_no_model_and_stores_nothing(app, path, adjuster, monkeypatch):
    switch_on(monkeypatch)
    model = script(app, VALID)
    before = rows(path, "SELECT * FROM audit_log")
    assert adjuster.get(f"/claims/{DRIVER_CLAIM}").status_code == 200
    assert model.calls == [] and runs(path) == []
    assert rows(path, "SELECT * FROM audit_log") == before
