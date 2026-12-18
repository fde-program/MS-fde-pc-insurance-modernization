"""Regression tests for the residual review findings R01-R03 (T2/T3).

R01: separator variants of references and known names stay local.
R02: amount detection ties intent to its qualifier.
R03: a query-cache read error never leads to an embedding call.
"""

from __future__ import annotations

import os
import sqlite3

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.modernization.policy_documents import PolicyCatalog
from app.modernization.policy_privacy import default_boundary
from app.modernization.policy_results import amount_types_for
from app.modernization.policy_retrieval import KEYWORD_ONLY_NOTICE
from app.modernization.vector_cache import VectorCache
from tests.conftest import choose_role
from tests.policy_fakes import FakeEmbedder
from tests.policy_panel_support import (
    ADJUSTER,
    DOCS,
    ask,
    fake_cache,
    install_searcher,
    make_settings,
    panel_html,
)


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for key in [k for k in os.environ if k.startswith(("AWS_", "FDE_", "LOSS_DESK_POLICY"))]:
        monkeypatch.delenv(key, raising=False)


@pytest.fixture(scope="module")
def boundary():
    return default_boundary(PolicyCatalog.load(DOCS))


# R01 ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("question", "forbidden"),
    [
        ("AS400.884219_a hail", ["884219"]),
        ("AS400/884219 hail", ["884219"]),
        ("AS400:884219 roof", ["884219"]),
        ("june/okafor roof", ["june", "okafor"]),
        ("okafor\\june roof", ["june", "okafor"]),
        ("june + okafor roof", ["june", "okafor"]),
        ("JUNE|OKAFOR roof", ["june", "okafor"]),
    ],
)
def test_separator_variants_never_go_out(boundary, question, forbidden):
    text = (boundary.question_input(question).text or "").lower()
    assert not any(value in text for value in forbidden), text


def test_space_joined_names_are_still_masked_not_refused(boundary):
    assert boundary.question_input("Does June Okafor have hail cover?").text == (
        "Does [name] have hail cover?"
    )


@pytest.mark.parametrize(
    "question",
    [
        "Is there a $1,250.00 deductible for hail?",
        "Is the limit 1.50000 times the dwelling?",
        "Does june weather / roof damage count?",
    ],
)
def test_ordinary_questions_still_go_out(boundary, question):
    assert boundary.question_input(question).text is not None


# R02 ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        # The review's false detections.
        ("How much is the water backup deductible?", ["water_backup_deductible"]),
        ("Does mold affect my dwelling limit?", ["dwelling"]),
        ("How much is the deductible on the house?", ["all_perils_deductible"]),
        ("What is the deductible for a snow storm?", []),
        ("What is the flood deductible?", []),
        # Still detected.
        ("What is the water backup limit?", ["water_backup_limit"]),
        ("What are the dwelling and other structures limits?", ["dwelling", "other_structures"]),
        ("Is there a limit on mold?", ["mold_limit"]),
        ("How much will the policy pay for my belongings?", ["personal_property"]),
        ("What is the hail storm deductible?", ["wind_hail_deductible"]),
        ("What is my deductible?", ["all_perils_deductible"]),
        ("What is the regular deductible?", ["all_perils_deductible"]),
        (
            "What are the dwelling limit and the all perils deductible?",
            ["dwelling", "all_perils_deductible"],
        ),
    ],
)
def test_amount_intent_is_tied_to_its_qualifier(question, expected):
    assert [t.key for t in amount_types_for(question, "HO")] == expected


# R03 ---------------------------------------------------------------------------------


def test_a_query_cache_read_error_never_embeds(tmp_path, monkeypatch):
    app = create_app(make_settings(tmp_path))
    app.state.policy_cooldown_seconds = 0
    with TestClient(app) as client:
        choose_role(client, ADJUSTER)
        embedder = FakeEmbedder()
        install_searcher(app, embedder=embedder, cache=fake_cache(tmp_path / "v.sqlite3", app))

        def broken(*args, **kwargs):
            raise sqlite3.OperationalError("disk I/O error")

        # Passage vectors load; only the single question lookup fails.
        monkeypatch.setattr(VectorCache, "get", broken)
        response = ask(client, "JVM-CL-260016", "hail damage to the roof shingles")
    assert response.status_code == 200
    assert embedder.calls == []
    assert KEYWORD_ONLY_NOTICE in panel_html(response)
