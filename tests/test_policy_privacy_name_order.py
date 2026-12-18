"""Regression tests for C01 (post-evaluation privacy fix).

A known policyholder name written in another order or with other punctuation
("okafor june", "june, okafor") reached the query-embedding payload. Such questions now
stay local (keyword search only). The forms the masking rules rewrite whole ("June
Okafor", "Okafor, June") are still masked and sent, so the masking rules, the index
version and the evaluated questions are unchanged.

Every known name from the catalog and the policy mirror is checked, in every form and
case, against the payloads a recording Bedrock client actually receives.
"""

from __future__ import annotations

import json
import os
import re

import pytest

from app.modernization.bedrock import Route
from app.modernization.embeddings import TitanEmbedder
from app.modernization.policy_documents import PolicyCatalog
from app.modernization.policy_privacy import default_boundary
from app.modernization.policy_retrieval import INDEX_VERSION
from tests.policy_fakes import GATEWAY_ENDPOINT, REGION, RecordingFactory
from tests.policy_panel_support import DOCS

# Every pairing of a first and last name a person might type. "{f}" is the first name,
# "{l}" the last name.
REFUSED_FORMS = [
    "{l} {f}",
    "{l}  {f}",
    "{f}, {l}",
    "{f},{l}",
    "{f} ,{l}",
    "{f}; {l}",
    "{l};{f}",
    "{f}. {l}",
    "{l} - {f}",
    "{f} m., {l}",
]
MASKED_FORMS = ["{f} {l}", "{l}, {f}", "{l},{f}"]
CASES = [str.lower, str.title, str.upper]


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for key in [k for k in os.environ if k.startswith(("AWS_", "FDE_", "LOSS_DESK_POLICY"))]:
        monkeypatch.delenv(key, raising=False)


@pytest.fixture(scope="module")
def boundary():
    return default_boundary(PolicyCatalog.load(DOCS))


@pytest.fixture(scope="module")
def names(boundary):
    pairs = []
    for name in boundary.identities.names:
        words = name.split()
        if len(words) >= 2:
            pairs.append((words[0], words[-1]))
    assert len(pairs) > 100  # catalog and mirror holders, not a hand-picked list
    return pairs


def _embedder(boundary, factory):
    return TitanEmbedder(
        REGION,
        route=Route(GATEWAY_ENDPOINT),
        outbound_check=boundary.is_clean_question,
        client_factory=factory,
    )


def _payloads(factory) -> str:
    return "\n".join(json.loads(c["body"])["inputText"] for c in factory.invocations)


def _holds(text: str, word: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(word)}(?!\w)", text, re.I) is not None


@pytest.mark.parametrize("case", CASES, ids=["lower", "title", "upper"])
@pytest.mark.parametrize("form", REFUSED_FORMS)
def test_other_name_orders_never_reach_the_embedding_adapter(boundary, names, form, case):
    factory = RecordingFactory()
    embedder = _embedder(boundary, factory)
    for first, last in names:
        question = f"Hail hit the roof, says {case(form.format(f=first, l=last))}. What applies?"
        outbound = boundary.question_input(question)
        assert outbound.text is None and outbound.reason == "residual_match", question
        # The adapter's own last check refuses the raw question too.
        assert embedder.embed(question).fallback_used
    assert factory.invocations == []


@pytest.mark.parametrize("case", CASES, ids=["lower", "title", "upper"])
@pytest.mark.parametrize("form", MASKED_FORMS)
def test_masked_name_forms_are_still_masked_and_sent(boundary, names, form, case):
    factory = RecordingFactory()
    embedder = _embedder(boundary, factory)
    for first, last in names:
        question = f"Hail hit the roof, says {case(form.format(f=first, l=last))}. What applies?"
        outbound = boundary.question_input(question)
        assert outbound.text is not None, question
        assert "[name]" in outbound.text
        assert not embedder.embed(outbound.text).fallback_used
    sent = _payloads(factory)
    assert len(factory.invocations) == len(names)
    for first, last in names:
        assert not (_holds(sent, first) and _holds(sent, last)), (first, last)


def test_a_refused_question_still_gets_a_local_keyword_query(boundary):
    # The keyword query never leaves the server, and identity-only declarations rows are
    # never ranked, so the refused question still gets local keyword results.
    question = "okafor june says hail hit the roof"
    assert boundary.question_input(question).text is None
    query = boundary.keyword_query(question)
    assert "hail" in query and "roof" in query


@pytest.mark.parametrize(
    "question",
    [
        "Does june weather / roof damage count?",
        # "north" became "east" after the trainer review of PR #23: a lowercase known
        # surname ("north", holder Riley North) now keeps a question local by itself.
        # These cases test the first name "june" next to other words, as before.
        "Water came through the ceiling in june, east side of the house.",
        "Is the east wall covered, or only the roof?",
        "The other guy's car pushed my bumper in while I was stopped.",
    ],
)
def test_ordinary_questions_still_go_out(boundary, question):
    assert boundary.question_input(question).text is not None


def test_the_index_version_is_unchanged():
    # The fix adds refusals only; masking (and so every cached vector) is unchanged.
    assert INDEX_VERSION == "chunks-1+privacy-3+input-1"
