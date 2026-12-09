from __future__ import annotations

from app.modernization.contracts import ModelRequest
from app.modernization.local_baseline import DeterministicSummaryGateway, KeywordEvidenceRetriever


def test_deterministic_gateway_discloses_fallback_and_zero_cost():
    result = DeterministicSummaryGateway().complete(
        ModelRequest(
            feature="claim-summary",
            prompt_version="baseline-v1",
            input_text="one two three four five",
            max_output_units=3,
        )
    )
    assert result.provider == "local-rules"
    assert result.fallback_used is True
    assert result.estimated_cost_usd == 0.0
    assert result.output_text.endswith("one two three")


def test_keyword_retrieval_is_claim_scoped(client, app):
    retriever = KeywordEvidenceRetriever(app.state.repositories)
    hits = retriever.search("JVM-CL-260014", "roofing sheathing estimate")
    assert [hit.evidence_number for hit in hits] == ["JVM-EV-260041"]
    assert all(hit.evidence_number != "JVM-EV-260043" for hit in hits)


def test_documented_paraphrase_limitation_remains_visible(client, app):
    retriever = KeywordEvidenceRetriever(app.state.repositories)
    hits = retriever.search("JVM-CL-260014", "detached structure surface replacement")
    assert hits == []


def test_relationship_export_contains_only_known_record_kinds(client):
    from tests.conftest import choose_role

    choose_role(client, "theo.martin")
    payload = client.get("/api/relationships").json()
    assert payload["mode"] == "relational-export-not-neo4j"
    assert {node["kind"] for node in payload["nodes"]} == {"policy", "claim", "evidence"}
    assert {edge["type"] for edge in payload["edges"]} == {"CLAIMS_AGAINST", "SUPPORTS"}
