"""NR-04: decision table 0.4 as code. No network, no database except the seeded examples."""

from __future__ import annotations

import inspect
import itertools
import re

import pytest

from app.modernization import next_request_rules as rules
from app.modernization.claim_brief_model import (
    DECISION_PHRASE_RE,
    DECISION_RE,
    EMAIL_RE,
    PHONE_RE,
)
from app.modernization.next_request_rules import (
    APPROVED_LINES,
    LINES,
    PHRASES,
    assess,
    base_text,
    build_panel,
    check_selection,
    fingerprint,
    render_note,
)
from app.modernization.policy_privacy import REFERENCE_RE, STREET_RE
from tests.next_request_scenarios import (
    CLOSED,
    COVERAGE,
    EXAMPLES,
    NOT_MIGRATED,
    OPEN,
    TEXTS,
    claim,
    claim_number_for,
    driver_statement,
    record,
)

BOTH = ("B1", "B2")
ALL = ("A", "B1", "B2")


# Criteria 1 and 2: the lines and their exact wording -----------------------------------


def test_the_table_has_three_lines_and_none_is_switched_on():
    assert rules.TABLE_VERSION == "0.4"
    assert {line.id: line.audience.value for line in LINES.values()} == {
        "A": "evidence reviewer",
        "B1": "customer",
        "B2": "customer",
    }
    assert APPROVED_LINES == frozenset()


def test_the_base_texts_are_exact():
    assert {line_id: base_text(line_id) for line_id in LINES} == TEXTS


def test_only_the_three_texts_can_be_rendered():
    rendered = set()
    closings = [
        combination for size in range(3) for combination in itertools.product(PHRASES, repeat=size)
    ]
    for line_id, lead, closing in itertools.product(LINES, [*PHRASES, "L2", ""], closings):
        try:
            rendered.add(render_note(line_id, lead, closing))
        except ValueError:
            continue
    assert rendered == set(TEXTS.values())


@pytest.mark.parametrize("text", TEXTS.values())
def test_no_text_holds_an_excluded_word_or_private_detail(text):
    """The exclusions in docs/week-03/architecture.md section 6."""
    assert not re.search(r"\d|\$|\bJVM\b|\bAS400\b", text)  # amounts and references
    assert not re.search(r"\b(by|within|before|until|days?|weeks?|deadline)\b", text, re.I)
    assert not re.search(r"\b(cover\w*|deductible|limit|policy)\b", text, re.I)
    assert not re.search(r"\b(photo\w*|report|invoice|receipt|inspection|police)\b", text, re.I)
    for pattern in (DECISION_RE, DECISION_PHRASE_RE, EMAIL_RE, PHONE_RE, STREET_RE, REFERENCE_RE):
        assert not pattern.search(text), pattern.pattern
    assert len(text) <= 600


def test_the_closings_may_be_any_iterable():
    assert render_note("B1", "L1", iter(("C1",))) == TEXTS["B1"]


# Criteria 3 and 4: what is offered ------------------------------------------------------


@pytest.mark.parametrize("status", OPEN)
@pytest.mark.parametrize(
    ("evidence", "offered"),
    [
        ([], BOTH),
        ([driver_statement()], ALL),
        ([driver_statement(title="  DRIVER Statement ", category=" Statement ")], ALL),
        ([driver_statement(status="VERIFIED")], BOTH),
        ([driver_statement(status="REJECTED")], BOTH),
        ([driver_statement(1), driver_statement(2, "REJECTED")], ALL),
        ([driver_statement(1), driver_statement(2)], BOTH),  # which one would be unclear
        ([driver_statement(1), record(2, "statement", "RECEIVED", "Loss statement")], ALL),
        ([record(1, "statement", "RECEIVED", "Loss statement")], BOTH),
        ([record(1, "report", "RECEIVED", "Driver statement")], BOTH),
        ([record(1, "statement", "VERIFIED"), record(2, "estimate", "VERIFIED")], BOTH),
        ([record(1, "estimate", "REJECTED")], BOTH),
        ([record(1, "photo_note", "VERIFIED"), record(2, "report", "VERIFIED")], BOTH),
    ],
)
def test_offers_on_an_open_claim(status, evidence, offered):
    result = assess(claim(status, *evidence))
    assert (result.outcome, result.offered) == ("open", offered)


def test_every_record_waiting_for_review_is_an_internal_step():
    result = assess(
        claim(
            "SUBMITTED", driver_statement(1), driver_statement(2), record(3, "report", "VERIFIED")
        )
    )
    assert [item.id for item in result.awaiting_review] == [1, 2]


# Criteria 5 and 6: no request, manual review, counts --------------------------------------


@pytest.mark.parametrize("status", CLOSED)
def test_decided_and_ready_claims_offer_nothing(status):
    result = assess(claim(status, driver_statement()))
    assert (result.outcome, result.offered) == ("no_request", ())
    assert result.reason == ("R-READY" if status == "READY_DECISION" else "R-DECIDED")


@pytest.mark.parametrize(
    "snapshot",
    [
        {"schema_version": 9},
        {"schemaVersion": 9},
        {"schemaVersion": 2, "dwelling": 412000},
        {"schemaVersion": 0, "dwelling": 412000},
        {"schemaVersion": True, "covLines": [], "dedAmt": 0},
        {"SCHEMA_VERSION": 9, "dwelling": 412000},
        {"schemaVersion": 9, "schema_version": 2, "dwelling": 412000},
        {"schemaVersion": 1, "schema_version": 2, "covLines": []},
        {"schema_version": 2, "dwelling": "412000"},
        {"schemaVersion": 1, "covLines": [{"cd": "DWEL", "lim": -1}]},
        {"schemaVersion": 1, "covLines": ["DWEL"]},
        {"schemaVersion": 1, "covLines": None},
        [],
        None,
        "unreadable",
    ],
)
def test_unreadable_or_unsupported_coverage_gives_manual_review_and_never_raises(snapshot):
    result = assess(claim("UNDER_REVIEW", driver_statement(), coverage_snapshot=snapshot))
    assert (result.outcome, result.reason) == ("manual_review", "R-COVERAGE-UNREADABLE")
    assert result.offered == () and result.coverage == "unreadable"
    assert len(result.evidence) == 1  # the records stay visible


@pytest.mark.parametrize("snapshot", [COVERAGE, NOT_MIGRATED, {"dwelling": 412000}])
def test_known_coverage_generations_keep_the_offers(snapshot):
    result = assess(claim("UNDER_REVIEW", driver_statement(), coverage_snapshot=snapshot))
    assert (result.outcome, result.offered) == ("open", ALL)


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"status": "ARCHIVED"}, "R-STATUS"),
        ({"evidence": [driver_statement(), record(2, "photos", "RECEIVED")]}, "R-UNCLASSIFIED"),
        ({"evidence": [driver_statement(), record(2, "", "RECEIVED")]}, "R-UNCLASSIFIED"),
        ({"evidence": [record(1, "statement", "PENDING")]}, "R-UNCLASSIFIED"),
    ],
)
def test_unclear_records_give_manual_review(changes, reason):
    result = assess({**claim(), **changes})
    assert (result.outcome, result.reason, result.offered) == ("manual_review", reason, ())


@pytest.mark.parametrize(
    ("status", "rule"),
    [
        ("UNDER_REVIEW", "Ready for decision needs at least 2 verified records."),
        (
            "EVIDENCE_REQUIRED",
            "Resuming the review needs at least 1 verified record. "
            "The later move to Ready for decision needs at least 2 verified records.",
        ),
    ],
)
def test_the_readiness_rule_is_stated_as_a_count(status, rule):
    evidence = [record(1, "statement", "VERIFIED"), record(2, "statement", "VERIFIED")]
    result = assess(claim(status, *evidence, driver_statement(3)))
    assert (result.readiness, result.verified_count) == (rule, 2)
    assert result.offered == ALL  # meeting the count changes no offer


@pytest.mark.parametrize("status", ["SUBMITTED", *CLOSED])
def test_no_readiness_rule_is_claimed_where_the_application_has_none(status):
    assert assess(claim(status)).readiness == ""


def test_coverage_and_checksum_facts_never_change_an_offer():
    plain = assess(claim("UNDER_REVIEW", driver_statement()))
    gaps = assess(
        claim("UNDER_REVIEW", driver_statement(sha256=""), coverage_snapshot=NOT_MIGRATED)
    )
    assert gaps.offered == plain.offered
    assert (gaps.coverage, gaps.checksum_pending) == ("not_migrated", ("JVM-EV-990001",))
    assert (plain.coverage, plain.checksum_pending) == ("available", ())


# Criterion 7: the selection check -------------------------------------------------------


def test_a_selection_needs_a_switched_on_line_that_is_offered_now():
    waiting = assess(claim("UNDER_REVIEW", driver_statement()))
    verified = assess(claim("UNDER_REVIEW", driver_statement(status="VERIFIED")))
    decided = assess(claim("DENIED", driver_statement()))
    assert [check_selection(waiting, item, usable=LINES) for item in ALL] == list(ALL)
    assert check_selection(verified, "A", usable=LINES) is None  # no longer offered
    assert check_selection(waiting, "B2", usable={"B1"}) is None  # switched off
    assert [check_selection(decided, item, usable=LINES) for item in ALL] == [None] * 3
    assert [check_selection(waiting, item) for item in ALL] == [None] * 3


@pytest.mark.parametrize("value", [None, "", "b1", " B1", "C1", "R-MISSING-STATEMENT", ["B1"], 1])
def test_an_unknown_selection_is_refused(value):
    assert check_selection(assess(claim()), value, usable=LINES) is None


# Criteria 8 and 9: evidence on file -----------------------------------------------------


def test_every_record_is_listed_and_shown_beside_its_document():
    many = [record(number, "report", "VERIFIED") for number in range(1, 26)]
    result = assess(
        claim(
            "UNDER_REVIEW",
            *many,
            record(30, "statement", "REJECTED"),
            record(31, "Statement", "VERIFIED"),
            record(32, "estimate", "RECEIVED"),
        )
    )
    assert len(result.evidence) == 28
    assert [(item.id, item.status) for item in result.on_file("B1")] == [
        (30, "REJECTED"),
        (31, "VERIFIED"),
    ]
    assert [item.id for item in result.on_file("B2")] == [32]
    assert result.offered == BOTH  # informs, never blocks
    first = result.evidence[0]
    assert (first.number, first.type_label, first.added_on) == (
        "JVM-EV-990001",
        "Report",
        "2026-12-01",
    )


# Criterion 14: the fingerprint ----------------------------------------------------------


def test_the_fingerprint_changes_only_with_the_facts_behind_the_request(monkeypatch):
    base = claim("UNDER_REVIEW", driver_statement(1), record(2, "estimate", "VERIFIED"))
    start = fingerprint(assess(base), "B1")
    assert start.startswith("fp1:")

    same = [
        {**base, "evidence": base["evidence"][::-1]},
        {**base, "policy_status": "CANCELLED"},
        {**base, "coverage_snapshot": {**COVERAGE, "dwelling": 1}},
        {**base, "evidence": [{**item, "source": "Other"} for item in base["evidence"]]},
    ]
    assert {fingerprint(assess(item), "B1") for item in same} == {start}

    changed = [
        {**base, "status": "EVIDENCE_REQUIRED"},
        {**base, "evidence": [*base["evidence"], record(3, "report", "RECEIVED")]},
        {**base, "evidence": [driver_statement(1, "VERIFIED"), base["evidence"][1]]},
        {**base, "evidence": [driver_statement(1), record(2, "report", "VERIFIED")]},
        {**base, "evidence": [driver_statement(9), base["evidence"][1]]},
        {**base, "coverage_snapshot": NOT_MIGRATED},
        {**base, "coverage_snapshot": None},
    ]
    values = [fingerprint(assess(item), "B1") for item in changed]
    values.append(fingerprint(assess(base), "B2"))
    values.append(fingerprint(assess(base), "B1", intake_state="raised"))
    values.append(fingerprint(assess(base), "B1", intake_state="raised", intake_reason="missing"))
    monkeypatch.setattr(rules, "TABLE_VERSION", "0.5")
    values.append(fingerprint(assess(base), "B1"))
    assert len({start, *values}) == len(values) + 1


# Criterion 15: the decision table's examples ----------------------------------------------


@pytest.mark.parametrize("example", EXAMPLES, ids=lambda item: item.claim_number)
def test_the_examples_give_the_stated_result(client, example, monkeypatch):
    number = claim_number_for(client, example)
    result = assess(client.app.state.repositories.get_claim(number))
    assert (result.outcome, result.offered) == (example.outcome, example.offered)
    assert [check_selection(result, line_id) for line_id in ALL] == [None] * 3
    monkeypatch.setattr(rules, "APPROVED_LINES", frozenset(ALL))  # approved in this test only
    usable = tuple(line_id for line_id in ALL if check_selection(result, line_id))
    assert usable == example.offered
    for line_id, statuses in example.on_file.items():
        assert tuple(item.status for item in result.on_file(line_id)) == statuses


# Preview and scope ------------------------------------------------------------------------


def test_a_choice_is_ignored_unless_the_preview_is_on():
    row = claim("UNDER_REVIEW", driver_statement())
    normal = build_panel(row, choice="A")
    assert (normal.selected, normal.text, normal.error, normal.preview) == (None, "", "", False)
    shown = build_panel(row, preview=True, choice="A")
    assert (shown.selected.id, shown.text) == ("A", TEXTS["A"])
    refused = build_panel(claim("UNDER_REVIEW"), preview=True, choice="A")
    assert refused.selected is None and refused.text == "" and refused.error


@pytest.mark.parametrize("status", [*CLOSED, "ARCHIVED"])
def test_a_choice_on_a_claim_without_requests_shows_only_the_state(status):
    shown = build_panel(claim(status), preview=True, choice="B1")
    assert (shown.selected, shown.text, shown.error) == (None, "", "")


def test_the_rules_use_no_model_search_or_database():
    source = inspect.getsource(rules)
    for name in ("bedrock", "gateway", "boto3", "sqlite3", "policy_", "next_request_access"):
        assert not re.search(rf"^(?:from|import) .*{name}", source, re.M), name
