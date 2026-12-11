"""JV-02: the recorded-facts Claim Brief on the claim page (no AI)."""

from __future__ import annotations

import re

import pytest

from app.config import FIXTURES_DIR
from app.db import connect
from app.legacy.polaris import import_extract
from app.modernization.claim_brief import FALLBACK_NOTICE, build_facts
from tests.conftest import choose_role

ROLES = ["maya.chen", "eli.brooks", "priya.nair", "theo.martin"]
CLAIMS = ["JVM-CL-250871", "JVM-CL-250902", "JVM-CL-260014", "JVM-CL-260015", "JVM-CL-260016"]
WRITE_TABLES = ["claims", "evidence", "claim_events", "audit_log", "payment_instructions"]

# Spec section 5: frozen coverage, (verified, total) evidence, and flag codes in order.
EXPECTED = {
    "JVM-CL-250871": (
        {("Dwelling", 338000), ("Other structures", 33800), ("All perils deductible", 1500)},
        (2, 2),
        ("checksum_pending", "policy_changed"),
    ),
    "JVM-CL-250902": (
        {("Dwelling", None), ("All perils deductible", None)},
        (1, 1),
        ("few_verified", "not_migrated", "checksum_pending", "policy_changed"),
    ),
    "JVM-CL-260014": (
        {("Dwelling", 420000), ("Other structures", 42000), ("All perils deductible", 2500)},
        (2, 2),
        (),
    ),
    "JVM-CL-260015": (
        {("Personal auto liability", 300000), ("Collision deductible", 1000)},
        (0, 1),
        ("few_verified", "evidence_received"),
    ),
    "JVM-CL-260016": (
        {("Dwelling", 365000), ("Other structures", 36500), ("All perils deductible", 1500)},
        (0, 0),
        ("no_evidence", "few_verified"),
    ),
}


def brief_html(page: str) -> str:
    match = re.search(r'<section class="claim-brief".*?</section>', page, re.S)
    assert match, "Expected the Claim Brief section on the claim page."
    return match.group(0)


def facts_for(app, claim_number: str):
    return build_facts(app.state.repositories.get_claim(claim_number))


def flag(facts, code: str):
    return next(item for item in facts.flags if item.code == code)


def row_counts(app) -> dict[str, int]:
    with connect(app.state.settings.database_path) as connection:
        return {
            table: connection.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"]  # noqa: S608
            for table in WRITE_TABLES
        }


@pytest.mark.parametrize("claim_number", CLAIMS)
def test_seeded_claims_match_the_spec_matrix(app, claim_number):
    coverage, (verified, total), codes = EXPECTED[claim_number]
    facts = facts_for(app, claim_number)
    shown = {
        (line.label, line.amount_usd)
        for line in (*facts.coverage.lines, *facts.coverage.deductibles)
    }
    assert shown == coverage
    assert (facts.verified_count, facts.evidence_count) == (verified, total)
    assert tuple(item.code for item in facts.flags) == codes


def test_flags_name_the_records_and_policy_state(app):
    assert flag(facts_for(app, "JVM-CL-250871"), "checksum_pending").evidence_numbers == (
        "JVM-EV-250119",
    )
    expired = flag(facts_for(app, "JVM-CL-250871"), "policy_changed").message
    assert "expired" in expired
    assert "differs" not in expired
    assert flag(facts_for(app, "JVM-CL-250902"), "checksum_pending").evidence_numbers == (
        "JVM-EV-250163",
    )
    assert "differs" in flag(facts_for(app, "JVM-CL-250902"), "policy_changed").message
    assert flag(facts_for(app, "JVM-CL-260015"), "evidence_received").evidence_numbers == (
        "JVM-EV-260043",
    )


def test_rejected_evidence_is_flagged(app):
    with connect(app.state.settings.database_path) as connection:
        connection.execute(
            "UPDATE evidence SET status = 'REJECTED' WHERE evidence_number = 'JVM-EV-260043'"
        )
    facts = facts_for(app, "JVM-CL-260015")
    assert flag(facts, "evidence_rejected").evidence_numbers == ("JVM-EV-260043",)


def test_unreadable_live_coverage_is_flagged_not_fatal(app, client):
    with connect(app.state.settings.database_path) as connection:
        connection.execute(
            "UPDATE policies SET coverage_json = ? WHERE policy_number = 'JVM-HO-20481'",
            ('{"schema_version": 9}',),
        )
    message = flag(facts_for(app, "JVM-CL-260014"), "policy_changed").message
    assert "could not be read" in message
    choose_role(client, "eli.brooks")
    assert "$420,000" in brief_html(client.get("/claims/JVM-CL-260014").text)


@pytest.mark.parametrize("actor_id", ROLES)
def test_every_role_with_view_claim_sees_the_brief(client, actor_id):
    choose_role(client, actor_id)
    response = client.get("/claims/JVM-CL-260014")
    assert response.status_code == 200
    section = brief_html(response.text)
    assert "Claim brief: recorded facts" in section
    assert "2 of 2 verified" in section
    assert 'href="#JVM-EV-260041"' in section
    assert "Policyholder portal simulation" in section


def test_the_brief_requires_a_signed_in_role(client):
    assert client.get("/claims/JVM-CL-260014").status_code == 401


def test_unmigrated_coverage_is_stated_plainly_with_no_amount(client):
    choose_role(client, "eli.brooks")
    section = brief_html(client.get("/claims/JVM-CL-250902").text)
    assert section.count("Not migrated") == 2
    assert "not migrated from the legacy system" in section
    assert "No amount is on record." in section
    assert "$" not in section


def test_claim_without_evidence_says_so(client):
    choose_role(client, "eli.brooks")
    section = brief_html(client.get("/claims/JVM-CL-260016").text)
    assert "No evidence has been recorded." in section
    assert "0 of 0 verified" in section


@pytest.mark.parametrize("claim_number", CLAIMS)
def test_brief_leaves_out_holder_details_and_case_references(app, client, claim_number):
    claim = app.state.repositories.get_claim(claim_number)
    choose_role(client, "eli.brooks")
    section = brief_html(client.get(f"/claims/{claim_number}").text)
    for private in (
        claim["holder_name"],
        claim["property_address"],
        claim["location"],
        claim["legacy_case_ref"],
        claim["policy_number"],
    ):
        assert private not in section
    assert "AS400" not in section


def test_brief_keeps_frozen_coverage_after_the_mirror_moves(app, client):
    result = import_extract(
        app.state.settings.database_path, FIXTURES_DIR / "polaris" / "extract_0043.psv"
    )
    assert result.status == "applied"
    choose_role(client, "eli.brooks")

    garage = brief_html(client.get("/claims/JVM-CL-260014").text)
    assert "$420,000" in garage
    assert "$435,000" not in garage
    assert "differs from the frozen coverage" in garage

    kitchen = facts_for(app, "JVM-CL-260016")
    assert "cancelled" in flag(kitchen, "policy_changed").message


def test_rendering_the_brief_writes_nothing_and_calls_no_model(app, client):
    class FailingGateway:
        def complete(self, request):
            raise AssertionError("The recorded-facts brief must not call a model.")

    app.state.model_gateway = FailingGateway()
    choose_role(client, "eli.brooks")
    before = row_counts(app)
    for claim_number in CLAIMS:
        assert client.get(f"/claims/{claim_number}").status_code == 200
    assert row_counts(app) == before


@pytest.mark.parametrize("claim_number", CLAIMS)
def test_ai_area_shows_the_exact_fallback_notice(client, claim_number):
    choose_role(client, "eli.brooks")
    section = brief_html(client.get(f"/claims/{claim_number}").text)
    assert f"<p>{FALLBACK_NOTICE}</p>" in section
    assert 'data-brief-state="fallback"' in section
    assert "AI-generated" not in section
