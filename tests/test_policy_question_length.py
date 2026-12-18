"""Boundary tests for the server-side question length limit (CodeQL follow-up).

A question longer than MAX_RAW_QUESTION_CHARS (2,000) after trimming is rejected with a
validation message before any search or amount check. A question of exactly 2,000
characters is processed as before.
"""

from __future__ import annotations

import html
import os

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.modernization.policy_privacy import MAX_RAW_QUESTION_CHARS
from app.modernization.policy_results import QUESTION_TOO_LONG_MESSAGE
from app.routes import web
from tests.conftest import choose_role
from tests.policy_fakes import FakeEmbedder
from tests.policy_panel_support import ADJUSTER, ask, install_searcher, make_settings, panel_html

CLAIM = "JVM-CL-260016"


def _question(length: int) -> str:
    text = ("hail damage to the roof deductible " * (length // 30 + 2))[: length - 1] + "?"
    assert len(text) == length and text == text.strip()
    return text


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for key in [k for k in os.environ if k.startswith(("AWS_", "FDE_", "LOSS_DESK_POLICY"))]:
        monkeypatch.delenv(key, raising=False)


@pytest.fixture
def panel_client(tmp_path, monkeypatch):
    app = create_app(make_settings(tmp_path))
    app.state.policy_cooldown_seconds = 0
    built: list[str] = []
    original = web.build_panel

    def spy(*args, **kwargs):
        built.append(kwargs.get("question", ""))
        return original(*args, **kwargs)

    monkeypatch.setattr(web, "build_panel", spy)
    with TestClient(app) as client:
        choose_role(client, ADJUSTER)
        embedder = FakeEmbedder()
        install_searcher(app, embedder=embedder)
        yield client, built, embedder


def test_the_limit_is_the_existing_privacy_limit():
    assert MAX_RAW_QUESTION_CHARS == 2_000
    assert "2,000" in QUESTION_TOO_LONG_MESSAGE


@pytest.mark.parametrize(
    "question",
    [
        _question(MAX_RAW_QUESTION_CHARS),
        "   " + _question(MAX_RAW_QUESTION_CHARS) + "\n  ",  # trimmed to the limit
        "What is my hail deductible?",
    ],
    ids=["exactly-2000", "2000-after-trimming", "normal"],
)
def test_questions_up_to_the_limit_are_processed(panel_client, question):
    client, built, _ = panel_client
    response = ask(client, CLAIM, question)
    assert response.status_code == 200
    assert built == [question.strip()]
    assert html.escape(QUESTION_TOO_LONG_MESSAGE) not in panel_html(response)


@pytest.mark.parametrize(
    "question",
    [
        _question(MAX_RAW_QUESTION_CHARS + 1),
        "deductible " + "a" * 50_000,
        "deductible" + " " * 10_000 + "x" * 2_000,
        "hail " * 500,  # formerly a fail-closed case in test_policy_security.py
    ],
    ids=["2001", "long-run-of-letters", "whitespace-then-text", "hail-x-500"],
)
def test_longer_questions_are_rejected_before_any_processing(panel_client, question):
    client, built, embedder = panel_client
    response = ask(client, CLAIM, question)
    assert response.status_code == 200
    panel = panel_html(response)
    assert html.escape(QUESTION_TOO_LONG_MESSAGE) in panel
    assert built == []  # no search, no amount check
    assert embedder.calls == []  # nothing sent anywhere
    assert question.strip()[:200] not in panel  # the question is not echoed back
