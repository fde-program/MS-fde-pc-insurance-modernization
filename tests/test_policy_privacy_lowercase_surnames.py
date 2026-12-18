"""Trainer review (PR #23): a known surname on its own, in any case, never leaves.

A capitalised surname is masked, as before. A surname left after masking, in any case,
keeps the question local (keyword search only). This is a refusal, not masking: the
masking rules, PRIVACY_RULES_VERSION and the index version are unchanged (T2 AC6, as
P01, R01 and C01). There are no exceptions for surnames that are also ordinary words
(north, bell, juniper): every context exception tried let a person reading through
("the north family", "the bike bell reported"), so they were all removed (Codex
re-reviews of F01). Held-out pc-026 ("the north side") now takes the keyword fallback,
whose result the held-out run already recorded.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import date

import pytest

from app.config import FIXTURES_DIR, Settings
from app.modernization.bedrock import Route
from app.modernization.embeddings import PRIVACY_BLOCKED, TitanEmbedder
from app.modernization.policy_documents import PolicyCatalog, Resolved
from app.modernization.policy_privacy import (
    MAX_QUESTION_CHARS,
    PRIVACY_RULES_VERSION,
    KnownIdentities,
    PrivacyBoundary,
    build_identities,
    fixture_mirror_identities,
)
from app.modernization.policy_retrieval import CACHE_KEY, PolicySearcher, RetrievalConfig
from app.modernization.vector_cache import CORPUS, VectorCache, text_hash
from scripts.policy_ingest import embed_missing
from tests.policy_fakes import GATEWAY_ENDPOINT, REGION, FakeEmbedder, RecordingFactory

DOCS = Settings().policy_documents_dir
CASES = FIXTURES_DIR.parent / "training" / "evaluation" / "policy_cases.json"
REFUSED = "residual_match"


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


def _surnames(boundary: PrivacyBoundary) -> list[str]:
    return sorted({n.split()[-1] for n in boundary.identities.names if len(n.split()) >= 2})


def _mixed(word: str) -> str:
    return "".join(c.upper() if i % 2 else c.lower() for i, c in enumerate(word))


POSITIONS = [
    "{s} says the fence blew down",
    "the fence {s} owns blew down",
    "hail hit the roof, ask {s}",
    "does the policy cover {s}'s fence?",
    "the {s}s reported hail",
    "hail hit the roof ({s})",
    "fence damage - {s}.",
]


def test_the_real_identity_set_includes_ordinary_word_surnames(boundary):
    # These get no exception; the tests below cover them like every other surname.
    assert {s.lower() for s in _surnames(boundary)} >= {"north", "bell", "juniper"}
    assert len(_surnames(boundary)) == 40


@pytest.mark.parametrize("case", [str.lower, str.upper, str.title, _mixed])
@pytest.mark.parametrize("form", POSITIONS)
def test_every_known_surname_in_any_case_keeps_the_question_local(boundary, case, form):
    leaked = []
    for surname in _surnames(boundary):
        question = form.format(s=case(surname))
        outbound = boundary.question_input(question)
        if outbound.text is not None and surname.lower() in outbound.text.lower():
            leaked.append(question)
        if outbound.text is None:
            assert outbound.reason == REFUSED, question
        assert not boundary.is_clean_question(question.lower()), question
    assert leaked == []


def test_lowercase_surnames_are_refused_not_masked(boundary):
    # Capitalised: masked and sent, as before. Lowercase: kept local, never rewritten.
    assert (
        boundary.question_input("Okafor says the fence fell").text == "[name] says the fence fell"
    )
    outbound = boundary.question_input("okafor says the fence fell")
    assert (outbound.text, outbound.reason) == (None, REFUSED)


@pytest.mark.parametrize(
    "question",
    [
        "ｏｋａｆｏｒ says the fence fell",  # full-width
        "ok​afor says the fence fell",  # zero-width space
        "oka­for says the fence fell",  # soft hyphen
    ],
)
def test_unicode_forms_of_a_lowercase_surname_are_refused(boundary, question):
    assert boundary.question_input(question).text is None


@pytest.mark.parametrize(
    "question",
    [
        # Uses that read as a person.
        "north's fence blew down",
        "bell called about the roof",
        "the norths reported hail",
        "ask juniper about the leak",
        "bELL says the roof leaks",  # "Bell" and "BELL" are masked, as before
        "is north facing the repair bill?",
        "is policyholder north facing a lawsuit covered by this policy?",
        "what about the fire bell reported last night?",
        "what about the bike bell reported stolen?",
        "does the policy cover the bicycle bell says was stolen?",
        "is the garage door bell said he damaged covered?",
        "juniper hedges on the claim",
        # Codex re-review of F01: "the north family" defeated the directional rules.
        "i received a call from the north family about hail damage",
        "does coverage extend to the north family's second home?",
        "is damage to the north family's garage covered?",
        # Ordinary-word uses, once allowed by context rules, now stay local too.
        "Hail hit the north side and the siding won't match",
        "the north-facing wall cracked",
        "water came in, north side of the house",
        "wind from the north tore the gutter",
        "the door bell broke in the storm",
        "the bell tower was hit",
        "does juniper vale cover hail",
        "a juniper tree fell on the shed",
    ],
)
def test_surnames_that_are_also_ordinary_words_have_no_exception(boundary, question):
    outbound = boundary.question_input(question)
    assert (outbound.text, outbound.reason) == (None, REFUSED)
    assert not boundary.is_clean_question(question)


def test_rowan_as_a_lowercase_surname_now_stays_local():
    # Moved from test_lowercase_rules_leave_ordinary_question_words_alone: a holder
    # "Ellery Rowan" makes "rowan" in any case a surname, and the question stays local
    # (privacy over recall).
    boundary = PrivacyBoundary(KnownIdentities(("Avery Ward", "Riley North", "Ellery Rowan"), ()))
    assert boundary.question_input("Hail hit a rowan tree near the shed").text is None


@pytest.mark.parametrize(
    "question",
    [
        "What does the policy say for north facing roofs?",
        "Water came in from the north side of the house",
    ],
)
def test_lowercase_north_now_stays_local(question):
    # Moved from test_lowercase_rules_leave_ordinary_question_words_alone: with a holder
    # "Riley North", a lowercase "north" is that surname and keeps the question local.
    boundary = PrivacyBoundary(KnownIdentities(("Avery Ward", "Riley North", "Ellery Rowan"), ()))
    assert boundary.question_input(question).text is None


@pytest.mark.parametrize(
    ("question", "sent"),
    [
        ("the northern wall cracked", True),  # "north" inside a word
        ("the doorbell rang all night", True),  # "bell" inside a word
        ("the bellows in the shed were hit", True),
        ("the adjuster gave an award", True),  # "ward" inside a word
        ("northcott says the fence fell", False),  # a distinct surname, not "north"
    ],
)
def test_surnames_match_whole_words_only(boundary, question, sent):
    assert (boundary.question_input(question).text is not None) is sent


def test_policy_wording_is_never_affected(catalog, boundary):
    changed = []
    for document in catalog.documents.values():
        for passage in document.passages:
            outbound = boundary.passage_input(passage)
            if outbound.text is not None and outbound.text != boundary.scrub(
                passage.retrieval_text
            ):
                changed.append((document.doc_id, passage.passage_id))
    assert changed == []
    assert boundary.is_clean("the north wall; a bell; juniper; okafor")


def test_the_privacy_rules_version_and_index_version_are_unchanged():
    # T2 AC6: the index version changes when masking rules change. This fix only
    # refuses, so the version and the frozen configuration's cache key still match.
    assert PRIVACY_RULES_VERSION == "privacy-3"
    assert CACHE_KEY.index_version.split("+")[1] == "privacy-3"
    frozen = RetrievalConfig.load()
    frozen.require_frozen()
    assert frozen.cache_key == CACHE_KEY.as_dict()


def test_only_pc026_among_the_evaluation_questions_is_now_kept_local(boundary):
    # pc-026 ("Hail hit the north side ...") takes the keyword fallback; its keyword
    # query is unchanged and the held-out run recorded that path's result (appendix:
    # all required passages shown). Every other question is sent exactly as before.
    cases = json.loads(CASES.read_text(encoding="utf-8"))["cases"]
    refused = []
    for case in cases:
        question = case["question"]
        outbound = boundary.question_input(question)
        if outbound.text is None:
            refused.append((case["id"], outbound.reason))
        elif len(question) <= MAX_QUESTION_CHARS:
            expected = boundary.scrub(" ".join(question.split()), questions=True)
            assert outbound.text == expected, case["id"]
    assert refused == [("pc-026", REFUSED)]
    pc026 = next(c for c in cases if c["id"] == "pc-026")
    assert "north side" in boundary.keyword_query(pc026["question"])


def _resolved(catalog) -> Resolved:
    resolution = catalog.resolve("JVM-HO-19307", date(2026, 3, 1))
    assert isinstance(resolution, Resolved)
    return resolution


@pytest.fixture
def complete_cache(tmp_path, catalog, boundary) -> VectorCache:
    """Every eligible passage of the resolved document cached, so only the privacy
    check can stop a question embedding."""
    cache = VectorCache(tmp_path / "vectors.sqlite3", CACHE_KEY)
    texts = {}
    for passage in _resolved(catalog).document.passages:
        outbound = boundary.passage_input(passage)
        if outbound.text is not None:
            texts[text_hash(outbound.text)] = outbound.text
    embed_missing(texts, cache, FakeEmbedder(), CORPUS)
    return cache


def test_a_refused_question_is_never_logged(catalog, boundary, complete_cache, caplog):
    question = "okafor says hail hit the roof"
    config = RetrievalConfig("draft", 3, 1.0, 0.3)
    embedder = FakeEmbedder()
    searcher = PolicySearcher(boundary, config, cache=complete_cache, embedder=embedder)
    with caplog.at_level(logging.DEBUG):
        result = searcher.search(_resolved(catalog), question)
    assert result.keyword_only and result.fallback_reason == PRIVACY_BLOCKED
    assert embedder.calls == []
    assert "okafor" not in caplog.text.lower()


PAYLOAD_REFUSED = [
    "okafor says hail hit the roof",
    "does the policy cover holloway's fence?",
    "north's fence blew down",
    "is north facing the repair bill?",
    "is policyholder north facing a lawsuit covered by this policy?",
    "what about the fire bell reported last night?",
    "ask juniper about the leak",
    "what about the bike bell reported stolen?",
    "does the policy cover the bicycle bell says was stolen?",
    "is the garage door bell said he damaged covered?",
    "juniper hedges on the claim",
    "i received a call from the north family about hail damage",
    "does coverage extend to the north family's second home?",
    "is damage to the north family's garage covered?",
    "the north side of the roof was hit by hail",
    "a juniper tree fell on the shed",
]
PAYLOAD_SENT = [
    "hail hit the roof shingles",
    "the fence blew down in the storm",
    "water came through the kitchen ceiling",
]


def test_captured_embedding_payloads_never_hold_a_lowercase_surname(
    catalog, boundary, complete_cache
):
    # Production wiring: the real Titan adapter with the app's outbound check
    # (boundary.is_clean), a recording Bedrock client and a complete passage cache.
    factory = RecordingFactory()
    embedder = TitanEmbedder(
        REGION,
        route=Route(GATEWAY_ENDPOINT),
        outbound_check=boundary.is_clean,
        client_factory=factory,
    )
    searcher = PolicySearcher(
        boundary, RetrievalConfig("draft", 3, 1.0, 0.3), cache=complete_cache, embedder=embedder
    )
    resolution = _resolved(catalog)
    for question in PAYLOAD_REFUSED:
        result = searcher.search(resolution, question)
        assert result.fallback_reason == PRIVACY_BLOCKED, question
    assert factory.invocations == []
    for question in PAYLOAD_SENT:
        assert not searcher.search(resolution, question).keyword_only, question
    payloads = [json.loads(c["body"])["inputText"] for c in factory.invocations]
    assert payloads == PAYLOAD_SENT  # the harness does capture what is sent
    surnames = {n.split()[-1].lower() for n in boundary.identities.names if len(n.split()) > 1}
    assert not any(s in p.lower().split() for p in payloads for s in surnames)
