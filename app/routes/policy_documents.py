"""Read-only policy document view with server-checked passage citations (T1)."""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse

from app.auth import require_permission
from app.domain import Permission
from app.legacy.coverage import coverage_view
from app.modernization.policy_documents import (
    DOC_ID_PATTERN,
    PASSAGE_ID_PATTERN,
    Resolved,
)
from app.routes.context import page_context

router = APIRouter()

DOCUMENT_LABEL = "From the policy document"
NOT_MIGRATED_LABEL = "From the policy document, not the claim's recorded coverage (Not migrated)"
NOT_FOUND = "Policy document passage not found for this claim."


def _has_not_migrated_line(snapshot: dict) -> bool:
    view = coverage_view(snapshot)
    return any(line.amount_usd is None for line in (*view.lines, *view.deductibles))


@router.get(
    "/claims/{claim_number}/policy-documents/{doc_id}/passages/{passage_id}",
    response_class=HTMLResponse,
)
def policy_document_passage(request: Request, claim_number: str, doc_id: str, passage_id: str):
    require_permission(request, Permission.VIEW_CLAIM)
    require_permission(request, Permission.VIEW_POLICY)
    context = request.app.state.repositories.claim_policy_context(claim_number)
    if context is None:
        raise HTTPException(status_code=404, detail="Claim not found.")
    # The path is only compared with the catalog; it never names a file.
    if not DOC_ID_PATTERN.match(doc_id) or not PASSAGE_ID_PATTERN.match(passage_id):
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    resolution = request.app.state.policy_catalog.resolve(
        context["policy_number"], date.fromisoformat(context["incident_date"])
    )
    if not isinstance(resolution, Resolved) or resolution.document.doc_id != doc_id:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    document = resolution.document
    target = document.passage(passage_id)
    if target is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    not_migrated = _has_not_migrated_line(context["coverage_snapshot"])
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
            amount_label=NOT_MIGRATED_LABEL if not_migrated else DOCUMENT_LABEL,
            amount_not_migrated=not_migrated,
        ),
    )
