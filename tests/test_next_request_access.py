"""NR-03: the trusted actor boundary, claim-level access and the denial audit.

The assistant's own routes arrive with NR-04, NR-08 and NR-09. Two probe routes stand in
for them here, added to the test application only.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from contextlib import closing, contextmanager

import pytest
from fastapi import Form, Request
from fastapi.testclient import TestClient

from app import db as app_db
from app.auth import COOKIE_NAME, csrf_token
from app.db import connect, transaction
from app.domain import ROLE_PERMISSIONS, Permission, Role, can
from app.modernization import next_request_access as boundary
from app.modernization.next_request_access import (
    REFUSED_MESSAGE,
    ClaimAccess,
    Denial,
    authorize_claim,
    refuse,
    require_claim_access,
    require_claim_action,
)
from tests.conftest import choose_role
from tests.next_request_access_support import (
    FIRST_ADJUSTER,
    FIRST_CLAIM,
    SECOND_ADJUSTER,
    SECOND_CLAIM,
    add_second_adjuster,
    assign,
)

OTHER_ROLES = ["maya.chen", "priya.nair", "theo.martin", "fnol.bridge"]
UNKNOWN_CLAIM = "JVM-CL-000000"


@pytest.fixture
def db(app):
    path = app.state.settings.database_path
    add_second_adjuster(path)
    return path


@pytest.fixture
def probe(app, db):
    """The app with one protected read and one protected write; ``reached`` counts entries."""
    reached = []

    @app.get("/claims/{claim_number}/probe")
    def read(request: Request, claim_number: str):
        reached.append(require_claim_access(request, claim_number))
        return {"actor": reached[-1].actor.id}

    @app.post("/claims/{claim_number}/probe")
    def write(request: Request, claim_number: str, csrf: str = Form("")):
        reached.append(require_claim_action(request, claim_number, csrf))
        return {"actor": reached[-1].actor.id}

    with TestClient(app) as client:
        client.reached = reached
        yield client


def check(db, actor_id, claim_number, *required) -> ClaimAccess:
    with closing(connect(db)) as connection:
        return authorize_claim(connection, actor_id, claim_number, *required)


def denials(db) -> list[dict]:
    with closing(connect(db)) as connection:
        rows = connection.execute(
            "SELECT * FROM audit_log WHERE action = 'next_request.denied' ORDER BY id"
        ).fetchall()
    return [{**dict(row), "details": json.loads(row["details_json"])} for row in rows]


def private_values(db) -> list[str]:
    """Every holder, address, policy, legacy reference and claim text in the database."""
    with closing(connect(db)) as connection:
        policies = connection.execute(
            "SELECT policy_number, holder_name, property_address FROM policies"
        ).fetchall()
        claims = connection.execute(
            "SELECT legacy_case_ref, summary, location FROM claims"
        ).fetchall()
    return [value for row in (*policies, *claims) for value in tuple(row) if value]


def token(app, actor_id: str) -> str:
    return csrf_token(app.state.settings.session_secret, actor_id)


# Criterion 1: the permission --------------------------------------------------------


def test_only_the_adjuster_gains_the_permission_and_nothing_else_changes():
    shared = {"view_policy", "view_claim"}
    assert {role.value: {item.value for item in ROLE_PERMISSIONS[role]} for role in Role} == {
        "service_rep": shared | {"create_claim", "add_evidence"},
        "adjuster": shared
        | {"add_evidence", "transition_claim", "decide_claim", "draft_next_request"},
        "evidence_reviewer": shared | {"add_evidence", "verify_evidence"},
        "technical_lead": shared | {"view_system"},
    }


# Criteria 2 and 7: the checks and their order ---------------------------------------


@pytest.mark.parametrize(
    ("actor_id", "claim_number", "denial"),
    [
        (FIRST_ADJUSTER, FIRST_CLAIM, None),
        (SECOND_ADJUSTER, SECOND_CLAIM, None),
        (SECOND_ADJUSTER, FIRST_CLAIM, Denial.NOT_ASSIGNED),
        (FIRST_ADJUSTER, SECOND_CLAIM, Denial.NOT_ASSIGNED),
        (FIRST_ADJUSTER, UNKNOWN_CLAIM, Denial.NOT_ASSIGNED),
        (FIRST_ADJUSTER, "' OR 1=1 --", Denial.NOT_ASSIGNED),
        *[(actor, FIRST_CLAIM, Denial.NO_PERMISSION) for actor in OTHER_ROLES],
        ("maya.chen", UNKNOWN_CLAIM, Denial.NO_PERMISSION),
        ("nobody.here", FIRST_CLAIM, Denial.NO_SESSION),
        ("nobody.here", UNKNOWN_CLAIM, Denial.NO_SESSION),
        ("", FIRST_CLAIM, Denial.NO_SESSION),
        (None, FIRST_CLAIM, Denial.NO_SESSION),
    ],
)
def test_the_boundary_allows_only_the_assigned_adjuster(db, actor_id, claim_number, denial):
    access = check(db, actor_id, claim_number)
    assert access.denial is denial
    assert bool(access) is access.allowed is (denial is None)
    assert (access.claim_id is not None) is (denial is None)


def test_permission_is_checked_before_assignment(db):
    assign(db, FIRST_CLAIM, "maya.chen")
    assert check(db, "maya.chen", FIRST_CLAIM).denial is Denial.NO_PERMISSION


def test_an_unassigned_claim_is_refused(db):
    assign(db, FIRST_CLAIM, None)
    assert check(db, FIRST_ADJUSTER, FIRST_CLAIM).denial is Denial.NOT_ASSIGNED


def test_reassignment_and_role_change_take_effect_on_the_next_call(db):
    assert check(db, FIRST_ADJUSTER, FIRST_CLAIM).allowed
    assign(db, FIRST_CLAIM, SECOND_ADJUSTER)
    assert check(db, FIRST_ADJUSTER, FIRST_CLAIM).denial is Denial.NOT_ASSIGNED
    assert check(db, SECOND_ADJUSTER, FIRST_CLAIM).allowed
    with transaction(db) as connection:
        connection.execute(
            "UPDATE actors SET role = 'service_rep' WHERE id = ?", (SECOND_ADJUSTER,)
        )
    assert check(db, SECOND_ADJUSTER, FIRST_CLAIM).denial is Denial.NO_PERMISSION


def test_a_tool_permission_is_required_as_well(db, monkeypatch):
    """NR-07 passes the tool's own permission; holding only one of the two is refused."""
    assert check(db, FIRST_ADJUSTER, FIRST_CLAIM, Permission.VIEW_CLAIM).allowed
    for removed in (Permission.VIEW_CLAIM, Permission.DRAFT_NEXT_REQUEST):
        with monkeypatch.context() as patch:
            patch.setitem(
                ROLE_PERMISSIONS, Role.ADJUSTER, ROLE_PERMISSIONS[Role.ADJUSTER] - {removed}
            )
            access = check(db, FIRST_ADJUSTER, FIRST_CLAIM, Permission.VIEW_CLAIM)
            assert access.denial is Denial.NO_PERMISSION


def test_the_check_runs_inside_a_transaction_and_sees_its_changes(db):
    with transaction(db) as connection:
        assert authorize_claim(connection, FIRST_ADJUSTER, FIRST_CLAIM)
        connection.execute(
            "UPDATE claims SET assigned_actor_id = ? WHERE claim_number = ?",
            (SECOND_ADJUSTER, FIRST_CLAIM),
        )
        assert not authorize_claim(connection, FIRST_ADJUSTER, FIRST_CLAIM)


def test_an_incomplete_result_is_never_allowed():
    assert not ClaimAccess()


def test_a_database_error_is_raised_and_never_allowed():
    with closing(sqlite3.connect(":memory:")) as empty, pytest.raises(sqlite3.Error):
        authorize_claim(empty, FIRST_ADJUSTER, FIRST_CLAIM)


# Criterion 2: the order the checks are executed in -------------------------------------


def record_steps(monkeypatch) -> list[str]:
    """Record, in one list, every permission evaluated and every statement executed."""
    steps = []

    def traced_connect(path):
        connection = connect(path)
        connection.set_trace_callback(lambda sql: steps.append(" ".join(sql.split())))
        return connection

    def traced_can(role, permission):
        steps.append(f"PERMISSION {permission.value}")
        return can(role, permission)

    monkeypatch.setattr(boundary, "connect", traced_connect)  # the check
    monkeypatch.setattr(app_db, "connect", traced_connect)  # the denial record
    monkeypatch.setattr(boundary, "can", traced_can)
    return steps


def kinds(steps: list[str]) -> list[str]:
    """Shorten the recorded steps to the ones that matter for the order."""
    names = {
        "SELECT * FROM actors": "actor",
        "SELECT id, assigned_actor_id FROM claims": "claim and assignment",
        "SELECT claim_number FROM claims": "stored number",
        "INSERT INTO audit_log": "audit",
    }
    result = []
    for step in steps:
        if step.startswith("PERMISSION "):
            result.append(step.removeprefix("PERMISSION "))
            continue
        name = next((name for start, name in names.items() if step.startswith(start)), None)
        if name is None:  # no other statement may touch claims
            assert "claims" not in step, step
        else:
            result.append(name)
    return result


def unreadable_claims(path) -> sqlite3.Connection:
    """A connection on which any read of the claims table fails."""

    def authorizer(action, table, *_):
        blocked = action == sqlite3.SQLITE_READ and table == "claims"
        return sqlite3.SQLITE_DENY if blocked else sqlite3.SQLITE_OK

    connection = connect(path)
    connection.set_authorizer(authorizer)
    return connection


@pytest.mark.parametrize(
    ("actor_id", "claim_number", "expected"),
    [
        ("nobody.here", FIRST_CLAIM, ["actor"]),
        ("maya.chen", FIRST_CLAIM, ["actor", "draft_next_request"]),
        ("maya.chen", UNKNOWN_CLAIM, ["actor", "draft_next_request"]),
        *[
            (actor, claim, ["actor", "draft_next_request", "view_claim", "claim and assignment"])
            for actor, claim in (
                (FIRST_ADJUSTER, FIRST_CLAIM),
                (SECOND_ADJUSTER, FIRST_CLAIM),
                (FIRST_ADJUSTER, UNKNOWN_CLAIM),
            )
        ],
    ],
)
def test_the_checks_are_executed_in_order(db, monkeypatch, actor_id, claim_number, expected):
    steps = record_steps(monkeypatch)
    with closing(boundary.connect(db)) as connection:
        authorize_claim(connection, actor_id, claim_number, Permission.VIEW_CLAIM)
    assert kinds(steps) == expected


def test_a_missing_tool_permission_also_stops_before_the_claim(db, monkeypatch):
    monkeypatch.setitem(
        ROLE_PERMISSIONS, Role.ADJUSTER, ROLE_PERMISSIONS[Role.ADJUSTER] - {Permission.VIEW_CLAIM}
    )
    steps = record_steps(monkeypatch)
    with closing(boundary.connect(db)) as connection:
        access = authorize_claim(connection, FIRST_ADJUSTER, FIRST_CLAIM, Permission.VIEW_CLAIM)
    assert access.denial is Denial.NO_PERMISSION
    assert kinds(steps) == ["actor", "draft_next_request", "view_claim"]


@pytest.mark.parametrize("actor_id", OTHER_ROLES)
def test_a_permission_refusal_does_not_need_the_claims_table(db, actor_id):
    with closing(unreadable_claims(db)) as connection:
        access = authorize_claim(connection, actor_id, FIRST_CLAIM)
        assert access.denial is Denial.NO_PERMISSION
        with pytest.raises(sqlite3.DatabaseError):  # an adjuster does need it: never allowed
            authorize_claim(connection, FIRST_ADJUSTER, FIRST_CLAIM)


@pytest.mark.parametrize("method", ["get", "post"])
@pytest.mark.parametrize("claim_number", [FIRST_CLAIM, UNKNOWN_CLAIM])
def test_a_refused_role_causes_only_the_audit_lookup(db, probe, monkeypatch, method, claim_number):
    choose_role(probe, "maya.chen")
    steps = record_steps(monkeypatch)
    assert getattr(probe, method)(f"/claims/{claim_number}/probe").status_code == 403
    assert kinds(steps) == ["actor", "draft_next_request", "stored number", "audit"]
    assert not [step for step in steps if "assigned_actor_id" in step]


def test_a_failed_audit_lookup_still_refuses_and_warns(app, db, probe, caplog, monkeypatch):
    @contextmanager
    def write():
        with closing(unreadable_claims(db)) as connection:
            yield connection

    choose_role(probe, "maya.chen")
    monkeypatch.setattr(app.state.repositories, "write", write)
    response = probe.get(f"/claims/{FIRST_CLAIM}/probe")
    assert response.status_code == 403 and REFUSED_MESSAGE in response.text
    assert probe.reached == [] and denials(db) == []
    assert "event=denial_audit_failed reason=no_permission claim=claim-" in caplog.text
    assert FIRST_CLAIM not in caplog.text


# Criteria 3, 4 and 7: the routes' entry points ---------------------------------------


def test_the_assigned_adjuster_reaches_the_read_and_the_write(app, db, probe):
    choose_role(probe, FIRST_ADJUSTER)
    path = f"/claims/{FIRST_CLAIM}/probe"
    assert probe.get(path).json() == {"actor": FIRST_ADJUSTER}
    response = probe.post(path, data={"csrf": token(app, FIRST_ADJUSTER)})
    assert response.json() == {"actor": FIRST_ADJUSTER}
    assert denials(db) == []


@pytest.mark.parametrize("method", ["get", "post"])
@pytest.mark.parametrize(
    ("actor_id", "claim_number", "reason", "entity"),
    [
        *[(actor, FIRST_CLAIM, "no_permission", FIRST_CLAIM) for actor in OTHER_ROLES],
        (SECOND_ADJUSTER, FIRST_CLAIM, "not_assigned", FIRST_CLAIM),
        (FIRST_ADJUSTER, SECOND_CLAIM, "not_assigned", SECOND_CLAIM),
        (FIRST_ADJUSTER, UNKNOWN_CLAIM, "not_assigned", None),
        ("maya.chen", UNKNOWN_CLAIM, "no_permission", None),
    ],
)
def test_a_refusal_is_generic_recorded_and_holds_no_claim_data(
    app, db, probe, method, actor_id, claim_number, reason, entity
):
    choose_role(probe, actor_id)
    path = f"/claims/{claim_number}/probe"
    data = {"data": {"csrf": token(app, actor_id)}} if method == "post" else {}
    response = getattr(probe, method)(path, **data)

    assert response.status_code == 403
    assert REFUSED_MESSAGE in response.text
    assert probe.reached == []  # nothing after the boundary ran
    for private in (claim_number, *private_values(db)):
        assert private not in response.text

    (row,) = denials(db)
    assert (row["actor_id"], row["entity_type"]) == (actor_id, "claim")
    assert row["entity_id"] == (entity or "not_found")
    assert row["created_at"].endswith("Z")
    expected = {"reason": reason} | ({"claim_number": entity} if entity else {})
    assert row["details"] == expected
    recorded = json.dumps(row)
    assert not [value for value in private_values(db) if value in recorded]


def test_an_existing_and_an_unknown_claim_look_the_same(probe):
    choose_role(probe, FIRST_ADJUSTER)
    pages = [probe.get(f"/claims/{claim}/probe") for claim in (SECOND_CLAIM, UNKNOWN_CLAIM)]
    assert pages[0].status_code == pages[1].status_code == 403
    assert pages[0].text == pages[1].text


def test_requested_text_that_is_no_claim_is_never_recorded(db, probe):
    choose_role(probe, FIRST_ADJUSTER)
    assert probe.get("/claims/Wren Halloway 555-0100/probe").status_code == 403
    (row,) = denials(db)
    assert "Wren" not in json.dumps(row)


@pytest.mark.parametrize("cookie", [None, "nobody.here"])
def test_no_session_is_401_and_in_the_technical_log_only(db, probe, caplog, cookie):
    if cookie:
        probe.cookies.set(COOKIE_NAME, cookie)
    response = probe.get(f"/claims/{FIRST_CLAIM}/probe")
    assert response.status_code == 401
    assert probe.reached == [] and denials(db) == []
    assert "event=access_refused reason=no_session claim=claim-" in caplog.text
    assert FIRST_CLAIM not in caplog.text and "nobody.here" not in caplog.text


def test_an_actor_named_in_the_request_is_ignored(app, db, probe):
    choose_role(probe, SECOND_ADJUSTER)
    forged = {"actor": FIRST_ADJUSTER, "actor_id": FIRST_ADJUSTER, "role": "adjuster"}
    path = f"/claims/{FIRST_CLAIM}/probe"
    assert probe.get(path, params=forged, headers={"X-Actor-Id": FIRST_ADJUSTER}).status_code == 403
    form = {**forged, "csrf": token(app, SECOND_ADJUSTER)}
    assert probe.post(path, params=forged, data=form).status_code == 403
    assert probe.reached == []
    assert [row["actor_id"] for row in denials(db)] == [SECOND_ADJUSTER] * 2


# Criterion 5: the other recorded reasons ----------------------------------------------


@pytest.mark.parametrize("supplied", ["", "wrong", "t\u00f6ken", "another actor's"])
def test_an_invalid_form_token_is_refused_and_recorded(app, db, probe, supplied):
    if supplied == "another actor's":
        supplied = token(app, SECOND_ADJUSTER)
    choose_role(probe, FIRST_ADJUSTER)
    response = probe.post(f"/claims/{FIRST_CLAIM}/probe", data={"csrf": supplied})
    assert response.status_code == 403 and REFUSED_MESSAGE in response.text
    assert probe.reached == []
    (row,) = denials(db)
    assert row["details"] == {"claim_number": FIRST_CLAIM, "reason": "invalid_form_token"}


def test_a_run_from_another_claim_can_be_refused_and_recorded(app, db, client):
    """NR-09 finds the mismatch; this is the refusal it will use."""

    @app.get("/claims/{claim_number}/probe-run")
    def review(request: Request, claim_number: str):
        access = require_claim_access(request, claim_number)
        refuse(request, access, claim_number, Denial.RUN_FROM_OTHER_CLAIM)

    choose_role(client, FIRST_ADJUSTER)
    assert client.get(f"/claims/{FIRST_CLAIM}/probe-run").status_code == 403
    (row,) = denials(db)
    assert row["details"] == {"claim_number": FIRST_CLAIM, "reason": "run_from_other_claim"}


def test_only_the_technical_lead_reads_the_denials(client, db, probe):
    choose_role(probe, "maya.chen")
    probe.get(f"/claims/{FIRST_CLAIM}/probe")
    for actor_id, status_code in (("theo.martin", 200), ("maya.chen", 403), (FIRST_ADJUSTER, 403)):
        choose_role(client, actor_id)
        page = client.get("/system")
        assert page.status_code == status_code
        assert ("next_request.denied" in page.text) is (status_code == 200)


# Criterion 6: the audit write fails ----------------------------------------------------


@pytest.mark.parametrize("actor_id", ["maya.chen", SECOND_ADJUSTER])
def test_a_failed_audit_write_still_refuses_and_warns(
    app, db, probe, caplog, monkeypatch, actor_id
):
    def broken():
        raise sqlite3.OperationalError(f"database is locked {FIRST_CLAIM}")

    choose_role(probe, actor_id)
    monkeypatch.setattr(app.state.repositories, "write", broken)
    response = probe.get(f"/claims/{FIRST_CLAIM}/probe")
    assert response.status_code == 403 and REFUSED_MESSAGE in response.text
    assert probe.reached == [] and denials(db) == []
    (record,) = [item for item in caplog.records if item.name == "loss_desk.next_request"]
    assert record.levelno == logging.WARNING
    message = record.getMessage()
    assert "event=denial_audit_failed" in message and "error=OperationalError" in message
    assert FIRST_CLAIM not in message and actor_id not in message


# Scope: nothing visible changes yet ----------------------------------------------------


def test_the_second_adjuster_is_in_test_fixtures_only(app, client):
    assert SECOND_ADJUSTER not in {item.id for item in app.state.repositories.list_actors()}
    assert client.post("/session", data={"actor_id": SECOND_ADJUSTER}).status_code == 400


@pytest.mark.parametrize("actor_id", ["maya.chen", "priya.nair", "theo.martin", SECOND_ADJUSTER])
def test_existing_claim_pages_stay_open_to_every_role(client, db, actor_id):
    """NR-03 protects the assistant, not the existing claim page (ticket scope)."""
    choose_role(client, actor_id)
    assert client.get(f"/claims/{FIRST_CLAIM}").status_code == 200
    assert denials(db) == []
