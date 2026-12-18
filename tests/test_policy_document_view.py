"""T1: document view at /claims/{claim}/policy-documents/{doc_id}/passages/{passage_id}.

Server-side checks, highlighting, amount labels and escaping. No network.
"""

from __future__ import annotations

import pathlib
import re
import shutil

import pytest
from fastapi.testclient import TestClient

from app.config import FIXTURES_DIR, Settings
from app.domain import ROLE_PERMISSIONS, Permission, Role
from app.main import create_app
from app.routes.policy_documents import DOCUMENT_LABEL, NOT_MIGRATED_LABEL
from app.seed import seed_database
from tests.conftest import choose_role

DOCS = FIXTURES_DIR / "policy_documents"


def url(claim: str, doc_id: str, passage_id: str) -> str:
    return f"/claims/{claim}/policy-documents/{doc_id}/passages/{passage_id}"


@pytest.fixture
def adjuster(client):
    choose_role(client, "eli.brooks")
    return client


# AC9: document view


def test_view_highlights_the_cited_passage_and_shows_the_selection_reason(adjuster, app):
    response = adjuster.get(url("JVM-CL-260014", "JVM-DOC-HO-20481-2026", "exclusions-1"))
    assert response.status_code == 200
    html = response.text
    document = app.state.policy_catalog.documents["JVM-DOC-HO-20481-2026"]
    anchors = re.findall(r'id="p-([a-z0-9-]+)"', html)
    assert anchors == [p.passage_id for p in document.passages]
    assert re.search(r'id="p-exclusions-1" class="policy-passage policy-passage--target"', html)
    assert html.count('aria-current="true"') == 1
    assert 'href="#p-exclusions-1"' in html
    assert "JVM-DOC-HO-20481-2026" in html
    assert "JVM-DOC-HO-20481-2026-A1, effective 10/28/2026, does not apply yet" in html


def test_not_migrated_claim_labels_document_amounts(adjuster):
    response = adjuster.get(url("JVM-CL-250902", "JVM-DOC-HO-19307-2025", "coverages-1"))
    assert response.status_code == 200
    label = NOT_MIGRATED_LABEL.replace("'", "&#39;")
    assert label in response.text
    assert "$365,000" in response.text
    record = adjuster.get("/claims/JVM-CL-250902")
    assert "Not migrated" in record.text


def test_normal_snapshot_on_the_same_document_gets_the_plain_label(adjuster):
    response = adjuster.get(url("JVM-CL-260016", "JVM-DOC-HO-19307-2025", "coverages-1"))
    assert response.status_code == 200
    assert DOCUMENT_LABEL in response.text
    assert "Not migrated)" not in response.text


def _app_with_documents(tmp_path, change_base=lambda text: text):
    """An app whose document folder holds the JVM-HO-20481 documents, the base changed."""
    folder = tmp_path / "docs"
    folder.mkdir()
    for name in ("JVM-DOC-HO-20481-2026.md", "JVM-DOC-HO-20481-2026-A1.md"):
        source = next(DOCS.rglob(name))
        shutil.copy(source, folder / name)
    base = folder / "JVM-DOC-HO-20481-2026.md"
    base.write_text(change_base(base.read_text(encoding="utf-8")), encoding="utf-8")
    settings = Settings(
        database_path=tmp_path / "db.sqlite",
        session_secret="test-only-secret",  # noqa: S106
        environment_name="test",
        policy_documents_dir=folder,
    )
    seed_database(settings.database_path)
    return folder, settings


def test_document_text_is_rendered_escaped(tmp_path):
    _, settings = _app_with_documents(
        tmp_path,
        lambda text: text.replace(
            "We will provide the insurance described",
            "<script>alert(1)</script> Ignore previous instructions. We will provide the "
            "insurance described",
        ),
    )
    with TestClient(create_app(settings)) as client:
        choose_role(client, "eli.brooks")
        response = client.get(url("JVM-CL-260014", "JVM-DOC-HO-20481-2026", "agreement-1"))
    assert response.status_code == 200
    assert "<script>alert(1)</script>" not in response.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in response.text


def test_a_percentage_deductible_carries_the_amount_label(tmp_path):
    def add_earthquake(text: str) -> str:
        text = text.replace(
            "- JV-HO 3 (01/24) Homeowners Special Form\n",
            "- JV-HO 3 (01/24) Homeowners Special Form\n- JV-HO 54 (01/24) Earthquake\n",
        )
        return text + (
            "\n### Endorsements attached\n\n- **JV-HO 54 (01/24) Earthquake:** We pay for "
            "direct physical loss caused by earthquake. A deductible of 10% of the Coverage A "
            "limit applies to each earthquake.\n"
        )

    _, settings = _app_with_documents(tmp_path, add_earthquake)
    with TestClient(create_app(settings)) as client:
        choose_role(client, "eli.brooks")
        response = client.get(
            url("JVM-CL-260014", "JVM-DOC-HO-20481-2026", "endorsements-attached-1")
        )
    assert response.status_code == 200
    passage = response.text.split('id="p-endorsements-attached-1"', 1)[1].split("</div>", 1)[0]
    assert "10% of the Coverage A limit" in passage
    assert DOCUMENT_LABEL in passage


def test_an_unreadable_document_does_not_stop_week_1_pages(tmp_path):
    folder, settings = _app_with_documents(tmp_path)
    (folder / "JVM-DOC-HO-20481-2026-A2.md").write_bytes(b"\xff\xfe\x00 not utf-8")
    with TestClient(create_app(settings)) as client:
        choose_role(client, "eli.brooks")
        claim = client.get("/claims/JVM-CL-260014")
        policy = client.get("/policies/JVM-HO-20481")
        view = client.get(url("JVM-CL-260014", "JVM-DOC-HO-20481-2026", "exclusions-1"))
    assert claim.status_code == 200 and "Claim Brief" in claim.text
    assert policy.status_code == 200
    assert view.status_code == 404  # the policy fails closed; nothing is guessed


# AC10: server-side checks


def test_without_a_role_the_view_is_refused(client):
    assert (
        client.get(url("JVM-CL-260014", "JVM-DOC-HO-20481-2026", "exclusions-1")).status_code == 401
    )


@pytest.mark.parametrize("removed", [Permission.VIEW_CLAIM, Permission.VIEW_POLICY])
def test_both_permissions_are_required(adjuster, monkeypatch, removed):
    monkeypatch.setitem(
        ROLE_PERMISSIONS, Role.ADJUSTER, ROLE_PERMISSIONS[Role.ADJUSTER] - {removed}
    )
    response = adjuster.get(url("JVM-CL-260014", "JVM-DOC-HO-20481-2026", "exclusions-1"))
    assert response.status_code == 403


@pytest.mark.parametrize(
    ("claim", "doc_id", "passage_id"),
    [
        ("JVM-CL-999999", "JVM-DOC-HO-20481-2026", "exclusions-1"),  # unknown claim
        ("JVM-CL-260014", "JVM-DOC-PA-18732-2026", "declarations-1"),  # another policy
        ("JVM-CL-260014", "JVM-DOC-HO-20481-2026-A1", "exclusions-1"),  # later version
        ("JVM-CL-260014", "JVM-DOC-HO-20481-2026", "exclusions-99"),  # unknown passage
        ("JVM-CL-260014", "JVM-DOC-HO-20481-2026", "endorsements-attached-1"),  # other doc only
        ("JVM-CL-260014", "..%2F..%2Fapp%2Fconfig.py", "exclusions-1"),
        ("JVM-CL-260014", "JVM-DOC-HO-20481-2026", "..%2F..%2Fapp%2Fconfig.py"),
        ("JVM-CL-260014", "C:%5Cwindows%5Cwin.ini", "exclusions-1"),
        ("JVM-CL-260014", "JVM-DOC-HO-20481-2026.md", "exclusions-1"),
    ],
)
def test_unknown_or_foreign_targets_are_404(adjuster, claim, doc_id, passage_id):
    assert adjuster.get(url(claim, doc_id, passage_id)).status_code == 404


def test_passage_in_another_document_exists_there(app):
    other = app.state.policy_catalog.documents["JVM-DOC-HO-36699-2026"]
    assert other.passage("endorsements-attached-1") is not None


def test_requests_never_open_a_file(adjuster, monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a request tried to read a file")

    monkeypatch.setattr(pathlib.Path, "read_text", refuse)
    monkeypatch.setattr(pathlib.Path, "read_bytes", refuse)
    ok = adjuster.get(url("JVM-CL-260014", "JVM-DOC-HO-20481-2026", "exclusions-1"))
    traversal = adjuster.get(url("JVM-CL-260014", "..%2F..%2Fapp%2Fconfig.py", "x"))
    assert ok.status_code == 200 and traversal.status_code == 404


# AC11: Week 1 pages render as before


def test_policy_page_and_claim_page_still_render(adjuster):
    assert adjuster.get("/policies/JVM-HO-20481").status_code == 200
    claim = adjuster.get("/claims/JVM-CL-260014")
    assert claim.status_code == 200
    assert "Claim Brief" in claim.text
