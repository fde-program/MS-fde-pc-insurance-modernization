"""T3 AC1, AC3, AC4, AC6, AC7, AC9, AC11: the policy-wording panel on the claim page.

Fake embeddings only; no network, no credentials. Retrieval only: no model writes text.
"""

from __future__ import annotations

import html
import math
import os
import re
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app.domain import ROLE_PERMISSIONS, Permission, Role
from app.main import create_app
from app.modernization.embeddings import DIMENSIONS
from app.modernization.policy_documents import Ambiguous, NoDocument
from app.modernization.policy_results import (
    COOLDOWN_NOTICE,
    DECISION_NOTICE,
    DOCUMENT_LABEL,
    NOT_MIGRATED_LABEL,
)
from app.modernization.policy_retrieval import (
    KEYWORD_ONLY_NOTICE,
    NO_MATCH_MESSAGE,
    PRIVACY_NOTICE,
)
from tests.conftest import choose_role, csrf_from
from tests.policy_fakes import FakeEmbedder
from tests.policy_panel_support import (
    ADJUSTER,
    CLAIM_DOCS,
    CONFIG,
    SEEDED_CLAIMS,
    ask,
    fake_cache,
    install_searcher,
    make_settings,
    panel_html,
)

DECISION_PHRASES = (
    "this claim is covered",
    "not covered",
    "payable",
    "approve",
    "deny",
    "recommend",
)
# Fake passage vectors have no negative parts, so this query vector matches nothing.
AWAY = tuple([-1 / math.sqrt(DIMENSIONS)] * DIMENSIONS)
_OWN_TEXT_RE = re.compile(r"<[^>]*data-policy-own[^>]*>(.*?)</", re.S)


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for key in [k for k in os.environ if k.startswith(("AWS_", "FDE_"))]:
        monkeypatch.delenv(key, raising=False)


@pytest.fixture
def app(tmp_path):
    application = create_app(make_settings(tmp_path))
    application.state.policy_cooldown_seconds = 0
    return application


@pytest.fixture
def embedder():
    return FakeEmbedder()


@pytest.fixture
def searcher(app, tmp_path, embedder):
    return install_searcher(app, embedder=embedder, cache=fake_cache(tmp_path / "v.sqlite3", app))


@pytest.fixture
def adjuster(app):
    with TestClient(app) as client:
        choose_role(client, ADJUSTER)
        yield client


def items(response) -> list[dict]:
    """Each shown passage: id, role, label, amount label, text and citation."""
    found = []
    pattern = re.compile(
        r'<li class="policy-result[^"]*" data-passage="(?P<id>[^"]+)" data-role="(?P<role>[^"]+)">'
        r"(?P<body>.*?)</li>",
        re.S,
    )
    for match in pattern.finditer(panel_html(response)):
        body = match.group("body")
        label = re.search(r'class="policy-result__label"[^>]*>(.*?)</p>', body, re.S)
        amount = re.search(r"data-amount-label[^>]*>(.*?)</span>", body, re.S)
        text = re.search(r"data-document-text>(.*?)</blockquote>", body, re.S)
        cite = re.search(r'class="policy-result__cite" href="([^"]+)"', body)
        found.append(
            {
                "id": match.group("id"),
                "role": match.group("role"),
                "label": html.unescape(label.group(1)) if label else "",
                "amount": html.unescape(amount.group(1)) if amount else "",
                "text": html.unescape(text.group(1)) if text else "",
                "cite": html.unescape(cite.group(1)) if cite else "",
            }
        )
    return found


# AC1: panel ---------------------------------------------------------------------


@pytest.mark.parametrize("claim", SEEDED_CLAIMS)
def test_panel_shows_the_resolved_document_and_its_reason(adjuster, app, claim):
    page = adjuster.get(f"/claims/{claim}")
    panel = panel_html(page)
    assert CLAIM_DOCS[claim] in panel
    assert "is the latest version in force on the date of loss" in panel
    assert 'name="question"' in panel and 'method="post"' in panel
    assert f'action="/claims/{claim}/policy-wording"' in panel
    # Visually separate from the Claim Brief, which is still rendered as before.
    assert "data-claim-brief" in page.text
    assert page.text.index("data-claim-brief") < page.text.index("data-policy-panel")
    assert "data-claim-brief" not in panel


@pytest.mark.parametrize(
    "resolution",
    [
        NoDocument("JVM-HO-19307", date(2026, 10, 28)),
        Ambiguous("JVM-HO-19307", date(2026, 10, 28), ("a", "b"), "two versions"),
    ],
)
def test_no_document_or_ambiguous_shows_the_state_and_no_question_box(
    adjuster, app, monkeypatch, embedder, searcher, resolution
):
    monkeypatch.setattr(app.state.policy_catalog, "resolve", lambda *args: resolution)
    page = adjuster.get("/claims/JVM-CL-260016")
    panel = panel_html(page)
    assert resolution.message in panel
    assert 'name="question"' not in panel
    response = ask(adjuster, "JVM-CL-260016", "hail damage to the roof", csrf=csrf_from(page))
    assert response.status_code == 200
    assert resolution.message in panel_html(response)
    assert 'name="question"' not in panel_html(response)
    assert embedder.calls == []


def test_question_is_posted_with_csrf_and_never_redirected(adjuster, searcher):
    question = "hail damage to the roof shingles"
    response = ask(adjuster, "JVM-CL-260016", question)
    assert response.status_code == 200
    assert "location" not in response.headers
    assert "question" not in str(response.url) and "hail" not in str(response.url)
    assert ask(adjuster, "JVM-CL-260016", question, csrf="0" * 64).status_code == 403
    assert ask(adjuster, "JVM-CL-260016", question, csrf="").status_code == 403


def test_the_question_cannot_be_sent_in_the_url(adjuster, searcher, embedder):
    page = adjuster.get("/claims/JVM-CL-260016?question=hail+damage")
    assert "hail damage" not in page.text
    assert embedder.calls == []
    response = adjuster.post(
        "/claims/JVM-CL-260016/policy-wording?question=hail+damage",
        data={"csrf": csrf_from(page)},
    )
    assert embedder.calls == []
    assert "Enter a question about the policy wording." in panel_html(response)


@pytest.mark.parametrize("removed", [Permission.VIEW_CLAIM, Permission.VIEW_POLICY])
def test_both_permissions_are_required(adjuster, monkeypatch, searcher, embedder, removed):
    page = adjuster.get("/claims/JVM-CL-260016")
    monkeypatch.setitem(
        ROLE_PERMISSIONS, Role.ADJUSTER, ROLE_PERMISSIONS[Role.ADJUSTER] - {removed}
    )
    response = ask(adjuster, "JVM-CL-260016", "hail damage", csrf=csrf_from(page))
    assert response.status_code == 403
    assert embedder.calls == []


def test_without_view_policy_the_panel_is_not_rendered(adjuster, monkeypatch):
    monkeypatch.setitem(
        ROLE_PERMISSIONS,
        Role.ADJUSTER,
        ROLE_PERMISSIONS[Role.ADJUSTER] - {Permission.VIEW_POLICY},
    )
    page = adjuster.get("/claims/JVM-CL-260016")
    assert page.status_code == 200 and "data-policy-panel" not in page.text


def test_without_a_role_the_question_is_refused(app, searcher, embedder):
    with TestClient(app) as client:
        response = client.post(
            "/claims/JVM-CL-260016/policy-wording", data={"csrf": "", "question": "hail"}
        )
    assert response.status_code == 401
    assert embedder.calls == []


def test_cooldown_has_its_own_key_and_falls_back_to_keywords(adjuster, app, searcher, embedder):
    app.state.policy_cooldown_seconds = 60
    first = ask(adjuster, "JVM-CL-260016", "hail damage to the roof shingles")
    assert len(embedder.calls) == 1 and COOLDOWN_NOTICE not in panel_html(first)
    # Same adjuster and claim within the window: no external call, keyword results.
    second = ask(adjuster, "JVM-CL-260016", "wind damage to the fence")
    assert len(embedder.calls) == 1
    assert COOLDOWN_NOTICE in panel_html(second)
    assert items(second), "keyword results are still shown during the cooldown"
    # Another claim has its own slot.
    ask(adjuster, "JVM-CL-260014", "wind damage to the fence")
    assert len(embedder.calls) == 2
    # The Claim Brief's cooldown is untouched: a policy question never blocks it.
    assert app.state.brief_last_calls == {}
    assert set(app.state.policy_last_calls) == {
        (ADJUSTER, "JVM-CL-260016"),
        (ADJUSTER, "JVM-CL-260014"),
    }
    brief = adjuster.post(
        "/claims/JVM-CL-260016/brief",
        data={"csrf": csrf_from(adjuster.get("/claims/JVM-CL-260016"))},
    )
    assert brief.status_code == 200 and "AI answers were just requested" not in brief.text


# AC3: results ---------------------------------------------------------------------


def test_at_most_k_passing_passages_are_ranked_never_padded(adjuster, searcher):
    shown = items(ask(adjuster, "JVM-CL-260016", "hail damage to the roof shingles"))
    ranked = [i for i in shown if i["role"] == "ranked"]
    assert 1 <= len(ranked) <= CONFIG.k


def test_fewer_passing_passages_are_never_padded(adjuster, app, tmp_path):
    away = FakeEmbedder(vector_for=lambda text: AWAY)
    install_searcher(app, embedder=away, cache=fake_cache(tmp_path / "v.sqlite3", app))
    response = ask(adjuster, "JVM-CL-260016", "zebra quantum saxophone")
    assert len(away.calls) == 1
    assert [i for i in items(response) if i["role"] == "ranked"] == []
    assert NO_MATCH_MESSAGE.format(doc_id="JVM-DOC-HO-19307-2025") in panel_html(response)


def test_related_clauses_are_added_with_server_labels(adjuster, searcher):
    shown = items(ask(adjuster, "JVM-CL-260016", "dwelling coverage A"))
    related = [i for i in shown if i["role"] == "related"]
    assert related and all(i["label"] for i in related)
    assert any(i["label"] == "Policy provision for this coverage line" for i in related)


def test_passages_show_verbatim_text_heading_path_and_citation(adjuster, app, searcher):
    response = ask(adjuster, "JVM-CL-260016", "hail damage to the roof shingles")
    document = app.state.policy_catalog.documents["JVM-DOC-HO-19307-2025"]
    panel = panel_html(response)
    for item in items(response):
        passage = document.passage(item["id"])
        assert passage is not None
        assert item["text"] == passage.source_text
        assert html.escape(" / ".join(passage.heading_path), quote=False) in panel
        assert item["cite"] == (
            f"/claims/JVM-CL-260016/policy-documents/{passage.doc_id}/passages/"
            f"{passage.passage_id}#p-{passage.passage_id}"
        )


# AC4: document amounts -------------------------------------------------------------


def _by_id(response) -> dict[str, dict]:
    return {item["id"]: item for item in items(response)}


def test_not_migrated_lines_are_labelled_line_by_line(adjuster, searcher):
    shown = _by_id(ask(adjuster, "JVM-CL-250902", "What is the dwelling limit and deductible?"))
    assert shown["coverages-1"]["text"] == "A. Dwelling: $365,000"
    assert shown["coverages-1"]["amount"] == NOT_MIGRATED_LABEL
    deductible = ask(adjuster, "JVM-CL-250902", "What is the all perils deductible?")
    assert _by_id(deductible)["deductibles-1"]["amount"] == NOT_MIGRATED_LABEL
    # Other structures is not a line in this claim's frozen coverage: plain label, read per
    # line through coverage_view(), not from the snapshot's overall flag.
    other = _by_id(ask(adjuster, "JVM-CL-250902", "What is the other structures limit?"))
    assert other["coverages-2"]["amount"] == DOCUMENT_LABEL


def test_normal_snapshot_on_the_same_document_gets_the_plain_label(adjuster, searcher):
    shown = _by_id(ask(adjuster, "JVM-CL-260016", "What is the dwelling limit?"))
    assert shown["coverages-1"]["amount"] == DOCUMENT_LABEL
    assert NOT_MIGRATED_LABEL not in panel_html(
        ask(adjuster, "JVM-CL-260016", "What is the all perils deductible?")
    )


def test_every_shown_amount_carries_a_label(adjuster, app, searcher):
    for claim in SEEDED_CLAIMS:
        response = ask(adjuster, claim, "What is the deductible and limit for wind damage?")
        for item in items(response):
            passage = app.state.policy_catalog.documents[CLAIM_DOCS[claim]].passage(item["id"])
            assert bool(item["amount"]) == passage.has_amount, (claim, item["id"])


def test_recorded_coverage_and_brief_still_say_not_migrated(adjuster, searcher):
    response = ask(adjuster, "JVM-CL-250902", "What is the dwelling limit?")
    outside = response.text.replace(panel_html(response), "")
    assert "Not migrated" in outside
    brief = re.search(r'<div class="brief-block" id="brief-coverage">.*?</div>', outside, re.S)
    assert brief and "Not migrated" in brief.group(0)
    # The document's amounts appear only as labelled, cited passages in the panel.
    assert "$365,000" not in outside and "$1,500" not in outside
    assert "$365,000" in panel_html(response)


# AC6: no decision language ----------------------------------------------------------


QUESTIONS = (
    "Is hail damage to the roof covered?",
    "What is the dwelling limit?",
    "zebra quantum saxophone",
    "Riley North",
    "What is the earthquake deductible?",
)


@pytest.mark.parametrize("claim", SEEDED_CLAIMS)
def test_panel_text_holds_no_decision_phrases(adjuster, claim, searcher):
    pages = [adjuster.get(f"/claims/{claim}")]
    pages += [ask(adjuster, claim, question) for question in QUESTIONS]
    for page in pages:
        panel = panel_html(page)
        assert DECISION_NOTICE in panel
        own = " ".join(html.unescape(text) for text in _OWN_TEXT_RE.findall(panel)).lower()
        assert own, "expected the panel's own text"
        for phrase in DECISION_PHRASES:
            assert phrase not in own, (claim, phrase)
        # Everything else in the panel is document wording, headings, ids or the form.
        fixed = re.sub(
            r"<blockquote.*?</blockquote>|<textarea.*?</textarea>", "", panel, flags=re.S
        )
        fixed = re.sub(r'<p class="policy-result__path">.*?</p>', "", fixed, flags=re.S)
        plain = html.unescape(re.sub(r"<[^>]+>", " ", fixed)).lower()
        for phrase in DECISION_PHRASES:
            assert phrase not in plain, (claim, phrase)


# AC7: states ------------------------------------------------------------------------


def test_embeddings_unavailable_shows_keyword_results_with_a_notice(adjuster, app, tmp_path):
    failing = FakeEmbedder(fail_reason="throttled")
    install_searcher(app, embedder=failing, cache=fake_cache(tmp_path / "v.sqlite3", app))
    response = ask(adjuster, "JVM-CL-260016", "hail damage to the roof shingles")
    assert KEYWORD_ONLY_NOTICE in panel_html(response)
    assert items(response)


def test_no_embedder_at_all_shows_keyword_results_with_a_notice(adjuster, app):
    install_searcher(app)
    response = ask(adjuster, "JVM-CL-260016", "hail damage to the roof shingles")
    assert KEYWORD_ONLY_NOTICE in panel_html(response)
    assert items(response)


def test_privacy_fail_closed_shows_keyword_results_with_a_notice(adjuster, searcher, embedder):
    response = ask(adjuster, "JVM-CL-250902", "account 123456789 hail roof")
    assert embedder.calls == []
    assert PRIVACY_NOTICE in panel_html(response)
    assert items(response)


def test_no_passage_passes_the_threshold(adjuster, app, tmp_path):
    away = FakeEmbedder(vector_for=lambda text: AWAY)
    install_searcher(app, embedder=away, cache=fake_cache(tmp_path / "v.sqlite3", app))
    response = ask(adjuster, "JVM-CL-260014", "zebra quantum saxophone")
    assert NO_MATCH_MESSAGE.format(doc_id="JVM-DOC-HO-20481-2026") in panel_html(response)
    assert items(response) == []


def test_hybrid_results_carry_no_notice(adjuster, searcher, embedder):
    response = ask(adjuster, "JVM-CL-260016", "hail damage to the roof shingles")
    assert len(embedder.calls) == 1
    panel = panel_html(response)
    assert KEYWORD_ONLY_NOTICE not in panel and PRIVACY_NOTICE not in panel


def test_an_empty_question_makes_no_search(adjuster, searcher, embedder):
    response = ask(adjuster, "JVM-CL-260016", "   ")
    assert response.status_code == 200 and embedder.calls == []
    assert "Enter a question about the policy wording." in panel_html(response)


# AC9: clickable citations -----------------------------------------------------------


@pytest.mark.parametrize("claim", SEEDED_CLAIMS)
def test_every_citation_opens_the_highlighted_passage(adjuster, claim, searcher):
    shown = items(ask(adjuster, claim, "What is the deductible for wind or hail damage?"))
    assert shown
    for item in shown:
        page = adjuster.get(item["cite"].split("#", 1)[0])
        assert page.status_code == 200, item["cite"]
        target = re.search(
            r'id="p-([^"]+)" class="policy-passage policy-passage--target"', page.text
        )
        assert target and target.group(1) == item["id"]


# AC11: Week 1 unchanged ---------------------------------------------------------------


@pytest.mark.parametrize("claim", SEEDED_CLAIMS)
def test_claim_page_and_brief_render_as_before(adjuster, claim):
    page = adjuster.get(f"/claims/{claim}")
    assert page.status_code == 200
    assert "Claim brief: recorded facts" in page.text
    assert 'id="brief-coverage"' in page.text and "Evidence register" in page.text


def test_an_unreadable_catalog_does_not_stop_the_claim_page(adjuster, app, monkeypatch):
    def broken(*args):
        raise RuntimeError("catalog unavailable")

    monkeypatch.setattr(app.state.policy_catalog, "resolve", broken)
    page = adjuster.get("/claims/JVM-CL-260016")
    assert page.status_code == 200
    assert "Claim brief: recorded facts" in page.text and "data-policy-panel" not in page.text
