"""JV-03 follow-up (Final Codex Review P1): the evidence category is free text and is scrubbed.

The evidence form and EvidenceService.add accept any category text, so it must pass
through the same scrubber as the title, source and body before reaching a model.
"""

from __future__ import annotations

from app.modernization.claim_brief_model import build_model_input
from tests.test_claim_brief_privacy import INJECTED, payload, sent


def _add_evidence(app, category: str) -> str:
    repositories = app.state.repositories
    return app.state.evidence_service.add(
        actor=repositories.get_actor("eli.brooks"),
        claim_number="JVM-CL-260014",
        title="Category check",
        category=category,
        source="Adjuster note",
        body="A note added for the category privacy test.",
    )


def _category_sent(app, evidence_number: str) -> tuple[str, str]:
    brief_input = build_model_input(app.state.repositories.get_claim("JVM-CL-260014"))
    alias = next(a for a, number in brief_input.aliases.items() if number == evidence_number)
    item = next(entry for entry in payload(brief_input)["evidence"] if entry["alias"] == alias)
    return item["category"], sent(brief_input)


def test_private_text_in_a_category_never_reaches_the_model(app):
    number = _add_evidence(app, " ".join(INJECTED))
    category, request_text = _category_sent(app, number)
    for value in INJECTED:
        assert value.lower() not in request_text.lower(), value
    for placeholder in ("[policyholder]", "[address]", "[case reference]", "[record number]"):
        assert placeholder in category, placeholder


def test_an_ordinary_category_is_sent_unchanged(app):
    number = _add_evidence(app, "statement")
    category, _ = _category_sent(app, number)
    assert category == "statement"
