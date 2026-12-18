"""T2 AC5: the shared privacy boundary in front of every external call (W2-CR8).

Payloads are captured from the real Titan adapter with a stubbed client, so the test
sees exactly what would leave our servers.
"""

from __future__ import annotations

import json
import logging
import os
import re

import pytest

from app.config import FIXTURES_DIR, Settings
from app.modernization.bedrock import Route
from app.modernization.embeddings import TitanEmbedder
from app.modernization.policy_documents import (
    CONDITION,
    COVERAGE_LINE,
    DECLARATIONS_ITEM,
    DEDUCTIBLE_LINE,
    DEFINITION,
    ENDORSEMENT,
    EXCLUSION,
    FORM,
    FORM_DETAIL,
    WORDING,
    PolicyCatalog,
)
from app.modernization.policy_privacy import (
    EMBEDDED_FIELDS,
    EMBEDDED_KINDS,
    MAX_QUESTION_CHARS,
    NEVER_SENT_FIELDS,
    ClaimPseudonymizer,
    KnownIdentities,
    PrivacyBoundary,
    build_identities,
    fixture_mirror_identities,
)
from app.modernization.policy_retrieval import CACHE_KEY
from app.modernization.vector_cache import CORPUS, VectorCache
from scripts.policy_ingest import embed_missing, plan_corpus
from tests.policy_fakes import GATEWAY_ENDPOINT, REGION, RecordingFactory

DOCS = Settings().policy_documents_dir


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for key in [k for k in os.environ if k.startswith(("AWS_", "FDE_"))]:
        monkeypatch.delenv(key, raising=False)


@pytest.fixture(scope="module")
def catalog() -> PolicyCatalog:
    return PolicyCatalog.load(DOCS)


@pytest.fixture(scope="module")
def boundary(catalog) -> PrivacyBoundary:
    return PrivacyBoundary(
        build_identities(catalog, fixture_mirror_identities(FIXTURES_DIR / "polaris"))
    )


def test_exact_allow_list():
    assert EMBEDDED_KINDS == {
        COVERAGE_LINE,
        DEDUCTIBLE_LINE,
        FORM,
        WORDING,
        DEFINITION,
        EXCLUSION,
        CONDITION,
        ENDORSEMENT,
    }
    assert EMBEDDED_FIELDS == {
        DECLARATIONS_ITEM: {"Policy form"},
        FORM_DETAIL: {"Water backup limit"},
    }
    assert NEVER_SENT_FIELDS == {
        "Policy number",
        "Named insured",
        "Residence premises",
        "Garaging address",
        "Covered auto",
        "Vehicle reference",
    }
    assert not NEVER_SENT_FIELDS & set().union(*EMBEDDED_FIELDS.values())


def _never_sent_values(document) -> set[str]:
    values = {document.doc_id, document.policy_number, document.title}
    for passage in document.passages:
        if passage.kind == DECLARATIONS_ITEM and ": " in passage.body:
            label, value = passage.body.split(": ", 1)
            if label in NEVER_SENT_FIELDS:
                values.add(value.strip())
                values.add(value.split(",", 1)[0].strip())  # the street part alone
    return {v for v in values if v}


def test_corpus_payloads_for_every_document_hold_no_never_sent_value(catalog, boundary, tmp_path):
    assert len(catalog.documents) == len(list(DOCS.rglob("JVM-DOC-*.md"))) > 200
    factory = RecordingFactory()
    embedder = TitanEmbedder(
        REGION,
        route=Route(GATEWAY_ENDPOINT),
        outbound_check=boundary.is_clean,
        client_factory=factory,
    )
    plan = plan_corpus(catalog, boundary)
    cache = VectorCache(tmp_path / "vectors.sqlite3", CACHE_KEY)
    stats = embed_missing(plan.texts, cache, embedder, CORPUS)
    assert stats.complete and stats.embedded == plan.unique_inputs > 0
    payloads = [json.loads(call["body"])["inputText"] for call in factory.invocations]
    assert len(payloads) == plan.unique_inputs
    joined = "\n".join(payloads).lower()
    for document in catalog.documents.values():
        for value in _never_sent_values(document):
            assert value.lower() not in joined, (document.doc_id, "never-sent value in payload")
    assert not re.search(r"JVM|AS\W{0,3}400|-VEH-", joined, re.I)
    for name in boundary.identities.names:
        assert name.lower() not in joined


def test_local_only_passages_are_still_in_the_catalog(catalog, boundary):
    document = catalog.documents["JVM-DOC-HO-19307-2025"]
    local = [p for p in document.passages if not boundary.passage_input(p).allowed]
    labels = {p.body.split(": ", 1)[0] for p in local}
    assert {"Policy number", "Named insured", "Residence premises", "Roof year"} <= labels
    assert any(p.kind == "premium" for p in local)


def test_heading_path_never_carries_the_document_title(catalog):
    for document in catalog.documents.values():
        for passage in document.passages:
            assert document.title not in passage.retrieval_text


OTHER = "June Okafor"  # another policyholder in the policy mirror (JVM-PA-21040)
OTHER_ADDRESS = "31 Fieldfare Row"


@pytest.mark.parametrize(
    ("question", "forbidden"),
    [
        ("Riley North says the ceiling leaked", ["riley", "north"]),
        ("riley north says the ceiling leaked", ["riley north"]),
        ("RILEY NORTH says the ceiling leaked", ["riley north"]),
        ("North, Riley called about the roof", ["north", "riley"]),
        ("R. North called about the roof", ["north"]),
        ("R North called about the roof", ["north"]),
        ("Mr North called about the roof", ["north"]),
        ("Ms. North says hail hit", ["north"]),
        ("Ask North about the leak", ["north"]),
        ("water at 707 Moss Harbor Avenue", ["707", "moss harbor"]),
        ("water at 707 moss harbor ave.", ["707", "moss harbor"]),
        ("water at 707 MOSS HARBOR AVE", ["707", "moss harbor"]),
        ("the house on Moss Harbor flooded", ["moss harbor"]),
        (f"{OTHER} at {OTHER_ADDRESS} says the bumper is dented", ["okafor", "fieldfare"]),
        ("Okafor, June reported hail", ["okafor"]),
        ("31 FIELDFARE ROW was hit", ["fieldfare"]),
        ("15 Grey Saddle Ct. was hit", ["grey saddle"]),
        ("water at 12 Elm St in the basement", ["12 elm"]),
        ("water at 4410 Old County Road", ["4410", "old county"]),
        ("claim JVM-CL-250902 hail", ["250902", "jvm"]),
        ("claim jvm cl 250902 hail", ["250902", "jvm"]),
        ("ref AS400-778812 roof", ["778812", "as400"]),
        ("ref AS 400 778812 roof", ["778812"]),
        ("policy JVM-HO-19307 hail", ["19307"]),
        ("email riley.n@example.test about hail", ["example.test", "riley"]),
        ("call 555-123-4567 about hail", ["555-123-4567"]),
        ("call (555) 123-4567 about hail", ["123-4567"]),
        ("phone 555-0142 about hail", ["0142"]),
        ("VIN 1HGCM82633A004352 was hit", ["1hgcm82633a004352"]),
        ("vehicle SYN-VEH-18732-1 was hit", ["18732"]),
    ],
)
def test_question_payloads_hold_no_personal_details(boundary, question, forbidden):
    outbound = boundary.question_input(question)
    if outbound.text is None:
        return  # kept local: nothing leaves our servers
    lowered = outbound.text.lower()
    for value in forbidden:
        assert value not in lowered, (question, outbound.text)


def test_name_at_the_length_limit_is_not_cut_into_a_fragment(boundary):
    filler = "hail on the roof " * 20
    question = filler[: MAX_QUESTION_CHARS - 6] + " Riley North"
    outbound = boundary.question_input(question)
    assert outbound.text is not None and len(outbound.text) <= MAX_QUESTION_CHARS
    assert "ril" not in outbound.text.lower() and "nort" not in outbound.text.lower()


@pytest.mark.parametrize(
    ("question", "reason"),
    [
        ("Riley North", "empty_after_scrub"),
        ("JVM-CL-250902 555-0142", "empty_after_scrub"),
        ("account 123456789 hail", "residual_match"),
        ("hail " * 500, "too_long"),
    ],
)
def test_questions_fail_closed(boundary, question, reason):
    assert boundary.question_input(question).reason == reason


def test_unavailable_identity_source_keeps_questions_local(catalog):
    incomplete = PrivacyBoundary(build_identities(catalog, None))
    assert not incomplete.identities.complete
    assert incomplete.question_input("hail on the roof").reason == "identities_unavailable"


def test_lowercase_words_that_match_a_surname_stay_local(boundary):
    # Inverted after the trainer review of PR #23: a known surname in any case keeps
    # the question local, with no exception for ordinary words such as "north".
    outbound = boundary.question_input("hail hit the north side")
    assert (outbound.text, outbound.reason) == (None, "residual_match")


def test_plain_questions_pass_unchanged(boundary):
    question = "The other guy's car pushed my bumper in. What does my policy say?"
    assert boundary.question_input(question).text == question


def test_shape_rules_do_not_mask_policy_wording():
    boundary = PrivacyBoundary(KnownIdentities((), ()))
    wording = "Loss that happens 60 days in a row is not insured."
    assert boundary.scrub(wording) == wording


def test_pseudonymizer_uses_a_random_key_when_no_log_key_is_set():
    first, second = ClaimPseudonymizer(""), ClaimPseudonymizer()
    assert first("JVM-CL-250902") == first("JVM-CL-250902")
    assert first("JVM-CL-250902") != second("JVM-CL-250902")


def test_pseudonymizer_is_stable_for_a_real_secret_and_hides_the_number():
    one = ClaimPseudonymizer("test-only-secret")  # noqa: S106
    two = ClaimPseudonymizer("test-only-secret")  # noqa: S106
    assert one("JVM-CL-250902") == two("JVM-CL-250902")
    assert "250902" not in one("JVM-CL-250902")
    assert one("JVM-CL-250902") != one("JVM-CL-260014")


def test_boundary_never_logs(boundary, caplog):
    with caplog.at_level(logging.DEBUG):
        boundary.question_input("Riley North at 707 Moss Harbor Avenue")
    assert "Riley" not in caplog.text


# F01 regression: Unicode separators, compatibility forms, initials, vehicle separators


@pytest.mark.parametrize(
    ("question", "forbidden"),
    [
        ("claim JVM‐CL‐250902 hail", ["250902", "jvm"]),
        ("claim JVM–CL–250902 hail", ["250902", "jvm"]),
        ("claim JVM−CL−250902 hail", ["250902", "jvm"]),
        ("policy ＪＶＭ-HO-19307 hail", ["19307", "jvm"]),
        ("policy JVM HO 19307 hail", ["19307"]),
        ("ref AS‑400‑778812 roof", ["778812"]),
        ("claim JV​M-CL-250902 hail", ["250902"]),
        ("phone 555–0142 about hail", ["0142"]),
        ("call 555–123–4567 about hail", ["4567"]),
        ("Riley North says hail", ["riley", "north"]),
        ("707 Moss Harbor Avenue had hail", ["moss harbor"]),
        ("Riley J. North called about hail", ["riley", "north"]),
        ("Riley J North called about hail", ["riley", "north"]),
        ("Riley J.K. North called about hail", ["riley", "north"]),
        ("R.North called about hail", ["north"]),
        ("R.J. North called about hail", ["north"]),
        ("RNorth called about hail", ["north"]),
        ("North, R. called about hail", ["north"]),
        ("North, Riley J. called about hail", ["riley", "north"]),
        ("Mr.North called about hail", ["north"]),
        ("vehicle SYN VEH 18732 1 was hit", ["18732"]),
        ("vehicle SYN_VEH_18732_1 was hit", ["18732"]),
        ("vehicle SYN/VEH/18732/1 was hit", ["18732"]),
        ("vehicle syn.veh.18732 was hit", ["18732"]),
        ("vehicle SYN–VEH–18732–1 was hit", ["18732"]),
    ],
)
def test_unicode_and_initial_variants_hold_no_personal_details(boundary, question, forbidden):
    outbound = boundary.question_input(question)
    if outbound.text is None:
        return
    lowered = outbound.text.lower()
    for value in forbidden:
        assert value not in lowered, (ascii(question), ascii(outbound.text))


def test_capitalised_initial_rules_leave_ordinary_wording_alone():
    boundary = PrivacyBoundary(KnownIdentities(("Alex Wood",), ()))
    assert boundary.scrub("a wood fence and a wood stove") == "a wood fence and a wood stove"
    assert boundary.scrub("A. Wood called") == "[name] called"


def test_final_check_sees_through_unicode_forms(boundary):
    assert not boundary.is_clean("policy ＪＶＭ-HO-19307")
    assert not boundary.is_clean("Riley North")
    assert not boundary.is_clean("SYN VEH 18732")


def test_document_payloads_are_unchanged_by_normalization(catalog, boundary):
    changed = [
        (p.doc_id, p.passage_id)
        for d in catalog.documents.values()
        for p in d.passages
        if (o := boundary.passage_input(p)).text is not None and o.text != p.retrieval_text
    ]
    assert changed == []


# F01 regression: initial-plus-surname variants in any case (questions)

LOWERCASE_INITIAL_FORMS = ["{i}.{l}", "{i}. {l}", "{i} {l}", "{i}.j. {l}", "{l}, {i}.", "{l}, {i}"]


@pytest.mark.parametrize("form", LOWERCASE_INITIAL_FORMS)
@pytest.mark.parametrize("case", [str.lower, str.upper, str.title])
def test_every_known_name_in_initial_forms_is_scrubbed_in_any_case(boundary, form, case):
    leaked = []
    for name in boundary.identities.names:
        words = name.split()
        if len(words) < 2:
            continue
        variant = case(form.format(i=words[0][0], l=words[-1]))
        outbound = boundary.question_input(f"{variant} called about the hail damage")
        if outbound.text is not None and words[-1].lower() in outbound.text.lower():
            leaked.append(variant)
    assert leaked == []


@pytest.mark.parametrize(
    "question",
    ["r.north called", "r. north called", "r north called", "a.holloway called", "R. NORTH called"],
)
def test_review_examples_are_scrubbed(boundary, question):
    outbound = boundary.question_input(question)
    assert outbound.text is not None and outbound.text.startswith("[name]")


@pytest.mark.parametrize(
    "question",
    [
        "The adjuster gave an award for the fence",  # compact "award" (a + ward) is a word
        # "Hail hit a rowan tree near the shed", "What does the policy say for north
        # facing roofs?" and "Water came in from the north side of the house" moved to
        # test_policy_privacy_lowercase_surnames.py: a known surname in any case now
        # keeps the question local, with no exceptions (trainer review, PR #23).
    ],
)
def test_lowercase_rules_leave_ordinary_question_words_alone(question):
    boundary = PrivacyBoundary(KnownIdentities(("Avery Ward", "Riley North", "Ellery Rowan"), ()))
    assert boundary.question_input(question).text == question


def test_an_ambiguous_lowercase_form_in_a_question_is_masked_not_sent():
    # Privacy over recall: with a holder "Alex Wood", "a wood" in a question may be that
    # person, so it is masked in the text sent out (keyword search still sees the
    # question). No holder in the sample with an A or I initial has a common-word surname.
    boundary = PrivacyBoundary(KnownIdentities(("Alex Wood",), ()))
    assert boundary.question_input("a wood fence fell").text == "[name] fence fell"


def test_lowercase_initial_rules_never_touch_policy_wording():
    boundary = PrivacyBoundary(KnownIdentities(("Alex Wood", "Riley North"), ()))
    wording = "a wood fence; for north walls; r north is not a defined term"
    assert boundary.scrub(wording) == wording
    assert boundary.is_clean(wording)
