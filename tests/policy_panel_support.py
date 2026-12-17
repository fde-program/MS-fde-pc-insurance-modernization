"""Shared set-up for the T3 policy-wording panel tests. No network, no credentials."""

from __future__ import annotations

import re
import shutil
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.modernization.bedrock import Route
from app.modernization.embeddings import TitanEmbedder
from app.modernization.policy_privacy import default_boundary
from app.modernization.policy_retrieval import CACHE_KEY, PolicySearcher, RetrievalConfig
from app.modernization.vector_cache import CORPUS, VectorCache, text_hash
from app.seed import seed_database
from scripts.policy_ingest import embed_missing
from tests.conftest import csrf_from
from tests.policy_fakes import GATEWAY_ENDPOINT, REGION, FakeEmbedder, RecordingFactory

DOCS = Settings().policy_documents_dir
SEEDED_CLAIMS = (
    "JVM-CL-250871",
    "JVM-CL-250902",
    "JVM-CL-260014",
    "JVM-CL-260015",
    "JVM-CL-260016",
)
CLAIM_DOCS = {
    "JVM-CL-250871": "JVM-DOC-HO-17254-2024",
    "JVM-CL-250902": "JVM-DOC-HO-19307-2025",
    "JVM-CL-260014": "JVM-DOC-HO-20481-2026",
    "JVM-CL-260015": "JVM-DOC-PA-18732-2026",
    "JVM-CL-260016": "JVM-DOC-HO-19307-2025",
}
CONFIG = RetrievalConfig(status="draft", k=3, bm25_threshold=1.0, dense_threshold=0.3)
PANEL_RE = re.compile(r'<section class="policy-wording".*?</section>', re.S)
ADJUSTER = "eli.brooks"


def make_settings(tmp_path: Path, documents_dir: Path = DOCS) -> Settings:
    tmp_path.mkdir(parents=True, exist_ok=True)
    settings = Settings(
        database_path=tmp_path / "loss-desk-test.db",
        session_secret="test-only-secret",  # noqa: S106
        environment_name="test",
        policy_documents_dir=documents_dir,
        # Never the real .local cache: tests build their own.
        policy_vector_cache_path=tmp_path / "no-cache.sqlite3",
    )
    seed_database(settings.database_path)
    return settings


def fake_cache(path: Path, app) -> VectorCache:
    """Fake vectors for the seeded claims' documents, through the shared boundary."""
    catalog = app.state.policy_catalog
    boundary = default_boundary(catalog)
    store = VectorCache(path, CACHE_KEY)
    texts = {}
    for doc_id in set(CLAIM_DOCS.values()):
        if doc_id not in catalog.documents:
            continue
        for passage in catalog.documents[doc_id].passages:
            outbound = boundary.passage_input(passage)
            if outbound.text:
                texts[text_hash(outbound.text)] = outbound.text
    embed_missing(texts, store, FakeEmbedder(), CORPUS)
    return store


def install_searcher(app, *, embedder=None, cache=None, config=CONFIG) -> PolicySearcher:
    searcher = PolicySearcher(
        default_boundary(app.state.policy_catalog), config, cache=cache, embedder=embedder
    )
    app.state.policy_searcher = searcher
    return searcher


def titan_embedder(app) -> tuple[TitanEmbedder, RecordingFactory]:
    """The real Titan adapter on a stubbed client, so payloads can be captured."""
    factory = RecordingFactory()
    boundary = default_boundary(app.state.policy_catalog)
    embedder = TitanEmbedder(
        REGION,
        route=Route(GATEWAY_ENDPOINT),
        outbound_check=boundary.is_clean,
        client_factory=factory,
    )
    return embedder, factory


def ask(client: TestClient, claim: str, question: str, *, csrf: str | None = None):
    token = csrf if csrf is not None else csrf_from(client.get(f"/claims/{claim}"))
    return client.post(
        f"/claims/{claim}/policy-wording",
        data={"csrf": token, "question": question},
        follow_redirects=False,
    )


def panel_html(response) -> str:
    found = PANEL_RE.search(response.text)
    assert found, "Expected the policy-wording panel on the claim page."
    return found.group(0)


def copy_documents(tmp_path: Path, names: tuple[str, ...], change=None) -> Path:
    """A document folder holding copies of the named documents, optionally edited."""
    folder = tmp_path / "docs"
    folder.mkdir(parents=True, exist_ok=True)
    for name in names:
        source = next(DOCS.rglob(name))
        target = folder / name
        shutil.copy(source, target)
        if change is not None:
            target.write_text(change(name, target.read_text(encoding="utf-8")), encoding="utf-8")
    return folder
