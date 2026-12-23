"""Policy-wording panel: result groups, their counts and the no-match message.

Presentation only. Fake embeddings; no network, no credentials.
"""

from __future__ import annotations

import html
import math
import os
import re

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.modernization import policy_results
from app.modernization.embeddings import DIMENSIONS
from app.modernization.policy_retrieval import NO_MATCH_MESSAGE, RetrievalConfig
from app.routes import web
from tests.conftest import choose_role
from tests.policy_fakes import FakeEmbedder, fake_vector
from tests.policy_panel_support import (
    ADJUSTER,
    ask,
    fake_cache,
    install_searcher,
    make_settings,
    panel_html,
)

CLAIM = "JVM-CL-260014"
DOC = "JVM-DOC-HO-20481-2026"
TITLES = {
    "ranked": "Top matches",
    "amount_check": "Additional amount checks",
    "related": "Related provisions",
}
ALL_GROUPS = "What is the hail deductible and who pays living expenses after a covered fire?"
RANKED_ONLY = "hail damage to the roof shingles"
NO_RANKED = "How much is the liability cap for theft of jewelry and watches?"
NO_MATCH = "zebra quantum saxophone"
# Fake passage vectors have no negative parts, so this query vector matches nothing.
AWAY = tuple([-1 / math.sqrt(DIMENSIONS)] * DIMENSIONS)

GROUP_RE = re.compile(
    r'<div class="policy-group policy-group--(?P<style>\w+)" role="group" '
    r'aria-labelledby="(?P<labelled>[^"]+)" data-policy-group="(?P<role>\w+)">(?P<body>.*?)'
    r"</(?P<tag>ol|ul)>\s*</div>",
    re.S,
)
PASSAGE_RE = re.compile(
    r'data-passage="([^"]+)" data-role="(\w+)">.*?data-document-text>(.*?)</blockquote>'
    r'.*?class="policy-result__cite" href="([^"]+)"',
    re.S,
)


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for key in [k for k in os.environ if k.startswith(("AWS_", "FDE_"))]:
        monkeypatch.delenv(key, raising=False)


@pytest.fixture
def app(tmp_path):
    application = create_app(make_settings(tmp_path))
    application.state.policy_cooldown_seconds = 0
    embedder = FakeEmbedder(vector_for=lambda t: AWAY if "saxophone" in t else fake_vector(t))
    install_searcher(
        application,
        embedder=embedder,
        cache=fake_cache(tmp_path / "v.sqlite3", application),
        config=RetrievalConfig.load(),  # the frozen K and thresholds
    )
    return application


@pytest.fixture
def adjuster(app):
    with TestClient(app) as client:
        choose_role(client, ADJUSTER)
        yield client


@pytest.fixture
def built(monkeypatch):
    """The panels the server built, to compare with what the page shows."""
    panels = []

    def record(**kwargs):
        panel, checks = policy_results.build_panel(**kwargs)
        panels.append(panel)
        return panel, checks

    monkeypatch.setattr(web, "build_panel", record)
    return panels


def groups(panel: str) -> dict[str, dict]:
    found = {}
    for match in GROUP_RE.finditer(panel):
        body = match.group("body")
        heading = re.search(r'<h3 id="([^"]+)"[^>]*>(.*?)</h3>', body, re.S)
        assert heading and heading.group(1) == match.group("labelled")
        found[match.group("role")] = {
            "heading": heading.group(2),
            "roles": re.findall(r'data-role="(\w+)"', body),
            "style": match.group("style"),
            "tag": match.group("tag"),
        }
    return found


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        (ALL_GROUPS, {"ranked": 5, "amount_check": 1, "related": 4}),
        (RANKED_ONLY, {"ranked": 1}),
        (NO_RANKED, {"amount_check": 1, "related": 1}),
        ("dwelling coverage A", {"ranked": 5, "related": 5}),
        ("What is the wind or hail deductible?", {"ranked": 3}),
    ],
)
def test_each_group_has_a_heading_with_its_own_count(adjuster, question, expected):
    panel = panel_html(ask(adjuster, CLAIM, question))
    shown = groups(panel)
    # Groups keep the server's order; an empty group has no heading and no "(0)".
    assert list(shown) == list(expected)
    assert len(re.findall(r"<h3", panel)) == len(expected)
    for role, count in expected.items():
        assert shown[role]["heading"] == f"{TITLES[role]} ({count})"
        assert shown[role]["roles"] == [role] * count


def test_ranked_and_additional_passages_are_told_apart(adjuster):
    panel = panel_html(ask(adjuster, CLAIM, ALL_GROUPS))
    shown = groups(panel)
    assert (shown["ranked"]["style"], shown["ranked"]["tag"]) == ("ranked", "ol")
    for role in ("amount_check", "related"):
        # Not only by colour: a separate heading, an unordered list and "Not ranked".
        assert (shown[role]["style"], shown[role]["tag"]) == ("additional", "ul")
    assert panel.count("Ranked by relevance to the question.") == 1
    assert panel.count("Not ranked.") == 2


@pytest.mark.parametrize("question", [ALL_GROUPS, RANKED_ONLY, NO_RANKED, NO_MATCH])
def test_grouping_changes_no_passage_order_text_or_citation(adjuster, built, question):
    panel = panel_html(ask(adjuster, CLAIM, question))
    page = [tuple(html.unescape(v) for v in found) for found in PASSAGE_RE.findall(panel)]
    assert page == [
        (i.passage.passage_id, i.role, i.passage.source_text, i.citation) for i in built[0].passages
    ]
    for item in built[0].passages:
        for label in (item.label, item.amount_label):
            assert html.escape(label, quote=False) in panel


def test_no_match_message_stands_out_with_its_approved_wording(adjuster):
    panel = panel_html(ask(adjuster, CLAIM, NO_MATCH))
    assert 'data-policy-state="no_match"' in panel
    message = re.search(r'<p class="([^"]+)" role="status"[^>]*>(.*?)</p>', panel, re.S)
    assert message.group(2) == NO_MATCH_MESSAGE.format(doc_id=DOC)
    assert "policy-wording__state--no-match" in message.group(1).split()
    # Nothing else is added: no groups, no counts, nothing about coverage.
    assert groups(panel) == {} and "<h3" not in panel
    assert "coverage" not in html.unescape(re.sub(r"<[^>]+>", " ", panel)).lower()


def test_only_no_match_uses_the_no_match_style(adjuster):
    pages = [adjuster.get(f"/claims/{CLAIM}")]
    pages += [ask(adjuster, CLAIM, question) for question in (ALL_GROUPS, NO_RANKED, "   ")]
    for page in pages:
        assert "policy-wording__state--no-match" not in panel_html(page)
