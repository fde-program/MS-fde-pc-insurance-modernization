"""Read-only policy document view with server-checked passage citations (T1)."""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse

from app.auth import require_permission
from app.domain import Permission
from app.modernization.policy_documents import (
    DOC_ID_PATTERN,
    PASSAGE_ID_PATTERN,
    Resolution,
    Resolved,
)
from app.modernization.policy_results import (
    DOCUMENT_LABEL,
    NOT_MIGRATED_LABEL,
    amount_label,
    unmigrated_lines,
)
from app.routes.context import page_context

router = APIRouter()

__all__ = ["DOCUMENT_LABEL", "NOT_MIGRATED_LABEL", "claim_resolution", "router"]

NOT_FOUND = "Policy document passage not found for this claim."


def claim_resolution(request: Request, claim_number: str) -> tuple[dict, Resolution] | None:
    """The claim's policy context (no holder details) and its resolved document.

    The document always comes from the resolver for the claim's policy and date of
    loss, never from the request. None when the claim does not exist.
    """
    context = request.app.state.repositories.claim_policy_context(claim_number)
    if context is None:
        return None
    resolution = request.app.state.policy_catalog.resolve(
        context["policy_number"], date.fromisoformat(context["incident_date"])
    )
    return context, resolution


@router.get(
    "/claims/{claim_number}/policy-documents/{doc_id}/passages/{passage_id}",
    response_class=HTMLResponse,
)
def policy_document_passage(request: Request, claim_number: str, doc_id: str, passage_id: str):
    require_permission(request, Permission.VIEW_CLAIM)
    require_permission(request, Permission.VIEW_POLICY)
    resolved = claim_resolution(request, claim_number)
    if resolved is None:
        raise HTTPException(status_code=404, detail="Claim not found.")
    context, resolution = resolved
    # The path is only compared with the catalog; it never names a file.
    if not DOC_ID_PATTERN.match(doc_id) or not PASSAGE_ID_PATTERN.match(passage_id):
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    if not isinstance(resolution, Resolved) or resolution.document.doc_id != doc_id:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    document = resolution.document
    target = document.passage(passage_id)
    if target is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    # P07: the same per-line labels as the policy-wording panel (T3 AC4).
    unmigrated = unmigrated_lines(context["coverage_snapshot"])
    amount_labels = {p.passage_id: amount_label(p, unmigrated) for p in document.passages}
    return request.app.state.templates.TemplateResponse(
        request,
        "policy_document.html",
        page_context(
            request,
            title=document.doc_id,
            claim_number=context["claim_number"],
            document=document,
            resolution=resolution,
            target=target,
            amount_labels=amount_labels,
        ),
    )
