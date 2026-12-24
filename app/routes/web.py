from __future__ import annotations

import json
import logging
import sqlite3
import time
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.requests import ClientDisconnect

from app.auth import (
    current_actor,
    require_actor,
    require_permission,
    session_actor_id,
    verify_csrf,
)
from app.db import connect
from app.domain import ClaimStatus, DomainError, EvidenceStatus, Permission
from app.legacy.coverage import coverage_view
from app.modernization import next_request_draft as draft
from app.modernization import next_request_review as review
from app.modernization.bedrock import NextRequestGateway
from app.modernization.claim_brief import (
    AI_BADGE,
    BRIEF_OFF_IN_DEMO,
    COOLDOWN_REASON,
    FALLBACK_NOTICE,
    FALLBACK_REASON_NOT_CONFIGURED,
    WITHHELD_NOTICE,
    build_facts,
    fallback_reason_text,
)
from app.modernization.claim_brief_model import PROMPT_VERSION, QUESTIONS, generate_answers
from app.modernization.next_request_access import (
    ClaimAccess,
    Denial,
    authorize_claim,
    refuse,
    require_allowed,
    require_claim_access,
    require_form_token,
)
from app.modernization.next_request_demo import enabled_lines
from app.modernization.next_request_intake import IntakeFlag, read_intake_flag, record_activation
from app.modernization.next_request_rules import NextRequestPanel
from app.modernization.next_request_rules import build_panel as next_request_panel
from app.modernization.next_request_store import RunRefused, check_costs
from app.modernization.next_request_view import PanelRuns, StoredRuns, build_runs, read_runs
from app.modernization.policy_documents import Resolved
from app.modernization.policy_privacy import MAX_RAW_QUESTION_CHARS
from app.modernization.policy_results import (
    COOLDOWN_NOTICE,
    EMPTY_QUESTION_MESSAGE,
    QUESTION_TOO_LONG_MESSAGE,
    PolicyPanel,
    build_panel,
    build_searcher,
    idle_panel,
    log_question,
    refresh_question_boundary,
)
from app.routes.context import page_context
from app.routes.policy_documents import claim_resolution

router = APIRouter()
logger = logging.getLogger("loss_desk.policy_search")
next_request_logger = logging.getLogger("loss_desk.next_request")
NEXT_REQUEST_ANCHOR = "next-request-run"  # the newest run in the panel


def templates(request: Request):
    return request.app.state.templates


def redirect(path: str, *, notice: str = "", error: str = "", anchor: str = "") -> RedirectResponse:
    if notice:
        path = f"{path}?notice={quote(notice)}"
    if error:
        path = f"{path}?error={quote(error)}"
    if anchor:
        path = f"{path}#{anchor}"
    return RedirectResponse(path, status_code=status.HTTP_303_SEE_OTHER)


@router.get("/welcome", response_class=HTMLResponse)
def welcome(request: Request):
    if current_actor(request):
        return redirect("/")
    return templates(request).TemplateResponse(
        request, "welcome.html", page_context(request, title="Choose a role")
    )


@router.post("/session")
def set_session(request: Request, actor_id: str = Form(...)):
    actor = request.app.state.repositories.get_actor(actor_id)
    if actor is None:
        raise HTTPException(status_code=400, detail="Unknown local role.")
    response = redirect("/", notice=f"Working as {actor.name}.")
    response.set_cookie(
        request.app.state.settings.session_cookie,
        actor.id,
        httponly=True,
        samesite="lax",
        secure=False,
        max_age=60 * 60 * 8,
    )
    return response


@router.post("/session/clear")
def clear_session(request: Request, csrf: str = Form(...)):
    actor = require_actor(request)
    verify_csrf(request.app.state.settings.session_secret, actor.id, csrf)
    response = redirect("/welcome")
    response.delete_cookie(request.app.state.settings.session_cookie)
    return response


@router.get("/", response_class=HTMLResponse)
def dashboard(request: Request):
    actor = current_actor(request)
    if actor is None:
        return redirect("/welcome")
    data = request.app.state.repositories.dashboard()
    return templates(request).TemplateResponse(
        request,
        "dashboard.html",
        page_context(request, title="Open work", dashboard=data),
    )


@router.get("/policies", response_class=HTMLResponse)
def policies(request: Request, q: str = ""):
    require_permission(request, Permission.VIEW_POLICY)
    rows = request.app.state.repositories.list_policies(q)
    return templates(request).TemplateResponse(
        request,
        "policies.html",
        page_context(request, title="Policy register", policies=rows, query=q),
    )


@router.get("/policies/{policy_number}", response_class=HTMLResponse)
def policy_detail(request: Request, policy_number: str):
    require_permission(request, Permission.VIEW_POLICY)
    policy = request.app.state.repositories.get_policy(policy_number)
    if policy is None:
        raise HTTPException(status_code=404, detail="Policy not found.")
    return templates(request).TemplateResponse(
        request,
        "policy_detail.html",
        page_context(request, title=policy_number, policy=policy),
    )


@router.get("/claims", response_class=HTMLResponse)
def claims(request: Request, q: str = "", status_filter: str = ""):
    require_permission(request, Permission.VIEW_CLAIM)
    rows = request.app.state.repositories.list_claims(q, status_filter)
    return templates(request).TemplateResponse(
        request,
        "claims.html",
        page_context(
            request,
            title="Claim register",
            claims=rows,
            query=q,
            status_filter=status_filter,
            claim_statuses=[item.value for item in ClaimStatus],
        ),
    )


@router.get("/claims/new", response_class=HTMLResponse)
def new_claim(request: Request, policy_number: str = ""):
    require_permission(request, Permission.CREATE_CLAIM)
    policy = request.app.state.repositories.get_policy(policy_number) if policy_number else None
    return templates(request).TemplateResponse(
        request,
        "claim_new.html",
        page_context(
            request,
            title="Record first notice",
            selected_policy=policy,
            policies=request.app.state.repositories.list_policies(),
        ),
    )


@router.post("/claims")
def create_claim(
    request: Request,
    policy_number: str = Form(...),
    incident_date: str = Form(...),
    loss_type: str = Form(...),
    summary: str = Form(...),
    location: str = Form(...),
    csrf: str = Form(...),
):
    actor = require_permission(request, Permission.CREATE_CLAIM)
    verify_csrf(request.app.state.settings.session_secret, actor.id, csrf)
    try:
        claim_number = request.app.state.claim_service.create_claim(
            actor=actor,
            policy_number=policy_number,
            incident_date=incident_date,
            loss_type=loss_type,
            summary=summary,
            location=location,
        )
    except DomainError as exc:
        return redirect("/claims/new", error=str(exc))
    return redirect(f"/claims/{claim_number}", notice="First notice recorded.")


@router.get("/claims/{claim_number}", response_class=HTMLResponse)
def claim_detail(request: Request, claim_number: str):
    require_permission(request, Permission.VIEW_CLAIM)
    claim = _claim_or_404(request, claim_number)
    # Loading the page never calls the model; answers are generated only on POST.
    return _claim_page(request, claim, ai={"state": "idle"})


@router.post("/claims/{claim_number}/brief", response_class=HTMLResponse)
def claim_brief_answers(request: Request, claim_number: str, csrf: str = Form("")):
    actor = require_permission(request, Permission.VIEW_CLAIM)
    verify_csrf(request.app.state.settings.session_secret, actor.id, csrf)
    claim = _claim_or_404(request, claim_number)
    gateway = request.app.state.brief_gateway
    if gateway is None:
        return _claim_page(request, claim, ai={"state": "idle"})
    if not _claim_brief_slot_free(request, actor.id, claim_number):
        return _claim_page(request, claim, ai={"state": "fallback", "reason": COOLDOWN_REASON})
    outcome = generate_answers(claim, gateway)
    ai: dict = {"state": outcome.state}
    if outcome.state == "ai" and outcome.guard is not None and outcome.result is not None:
        ai.update(
            answers=outcome.guard.answers,
            conflicts=outcome.guard.conflicts,
            model=outcome.result.model,
            generated_at=datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC"),
        )
    elif outcome.state == "withheld":
        ai.update(rule=outcome.reason)
    else:
        ai.update(state="fallback", reason=fallback_reason_text(outcome.reason))
    # Nothing is stored: the answers exist only in this response.
    return _claim_page(request, claim, ai=ai)


@router.post("/claims/{claim_number}/policy-wording", response_class=HTMLResponse)
def policy_wording(
    request: Request, claim_number: str, csrf: str = Form(""), question: str = Form("")
):
    """Ranked policy passages for a question (T3). Retrieval only: no model writes text.

    The answer is this page itself: no redirect, so the question never reaches a URL.
    """
    actor = require_permission(request, Permission.VIEW_CLAIM)
    require_permission(request, Permission.VIEW_POLICY)
    verify_csrf(request.app.state.settings.session_secret, actor.id, csrf)
    claim = _claim_or_404(request, claim_number)
    resolved = claim_resolution(request, claim_number)
    if resolved is None:
        raise HTTPException(status_code=404, detail="Claim not found.")
    context, resolution = resolved
    pseudonym = request.app.state.policy_pseudonymizer(claim_number)
    question = question.strip()
    if not isinstance(resolution, Resolved):
        panel = idle_panel(resolution)
        log_question(pseudonym, None, panel)
        return _claim_page(request, claim, ai={"state": "idle"}, policy=panel)
    if not question:
        panel = replace(idle_panel(resolution), message=EMPTY_QUESTION_MESSAGE)
        return _claim_page(request, claim, ai={"state": "idle"}, policy=panel)
    # Rejected before any search or amount check, so free text of any size never
    # reaches the per-question processing (CodeQL py/polynomial-redos follow-up).
    if len(question) > MAX_RAW_QUESTION_CHARS:
        panel = replace(idle_panel(resolution), message=QUESTION_TOO_LONG_MESSAGE)
        return _claim_page(request, claim, ai={"state": "idle"}, policy=panel)
    searcher = request.app.state.policy_searcher
    if searcher is None:
        searcher = build_searcher(request.app.state.settings, request.app.state.policy_catalog)
        request.app.state.policy_searcher = searcher
    # P06: questions are also checked against the live mirror's holders and addresses.
    mirror = request.app.state.repositories.list_policies()
    refresh_question_boundary(
        searcher,
        request.app.state.policy_catalog,
        [(row["holder_name"] or "", row["property_address"] or "") for row in mirror],
    )
    # Its own cooldown key: a policy question never uses or blocks the Claim Brief's.
    # During the cooldown no external call is made; keyword results are shown instead.
    slot_free = _slot_free(
        request.app.state.policy_last_calls,
        request.app.state.policy_cooldown_seconds,
        actor.id,
        claim_number,
    )
    result = searcher.search(
        resolution, question, method="hybrid" if slot_free else "bm25", log=False
    )
    panel, _ = build_panel(
        claim_number=claim_number,
        resolution=resolution,
        snapshot=context["coverage_snapshot"],
        question=question,
        result=result,
        boundary=searcher.boundary,
        notice="" if slot_free else COOLDOWN_NOTICE,
    )
    log_question(pseudonym, result, panel, reason="" if slot_free else "cooldown")
    return _claim_page(request, claim, ai={"state": "idle"}, policy=panel)


def next_request_access(request: Request, claim_number: str) -> ClaimAccess:
    """The assistant's guard as a dependency: it runs before the form is looked at.

    Access that cannot be read is a refusal with a plain answer, not a server error.
    """
    try:
        return require_claim_access(request, claim_number)
    except HTTPException:
        raise
    except Exception as exc:
        next_request_logger.warning(
            "next_request event=access_check_failed claim=%s error=%s",
            request.app.state.policy_pseudonymizer(claim_number),
            type(exc).__name__,
        )
        detail = "The records could not be read. Try again."
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=detail) from exc


def next_request_review_access(request: Request, claim_number: str, run_id: str) -> ClaimAccess:
    """``next_request_access`` for a review. A refusal is also recorded as a refused review."""
    try:
        return next_request_access(request, claim_number)
    except HTTPException as exc:
        if exc.status_code == status.HTTP_403_FORBIDDEN:
            database_path = request.app.state.repositories.database_path
            actor_id = session_actor_id(request)  # a known actor: without one it is a 401
            review.record_refused_access(database_path, actor_id, claim_number, run_id)
        raise


async def next_request_form(
    request: Request, _access: Annotated[ClaimAccess, Depends(next_request_access)]
) -> dict[str, str]:
    """The form token and the selected line."""
    return await _form_texts(request, "csrf", "line")


async def next_request_review_form(
    request: Request, _access: Annotated[ClaimAccess, Depends(next_request_review_access)]
) -> dict[str, str]:
    """The form token, the intake confirmation and the rejection reason."""
    return await _form_texts(request, "csrf", "intake_confirmed", "reason")


async def _form_texts(request: Request, *names: str) -> dict[str, str]:
    """The named fields. One that is not exactly one text is empty.

    Read by hand: declared form fields are checked before the guard and answer 422, which no
    audit record would show. An empty token or line is refused like any other wrong one.
    """
    try:
        async with request.form() as form:
            sent = {name: form.getlist(name) for name in names}
    except ClientDisconnect:
        raise
    except Exception:  # noqa: BLE001 - a body that is not a readable form
        sent = {}
    return {
        name: values[0] if len(values) == 1 and isinstance(values[0], str) else ""
        for name, values in sent.items()
    }


@router.post("/claims/{claim_number}/next-request")
def prepare_next_request(
    request: Request,
    claim_number: str,
    access: Annotated[ClaimAccess, Depends(next_request_access)],
    form: Annotated[dict[str, str], Depends(next_request_form)],
):
    """Prepare one draft for the request the adjuster selected (NR-08).

    The form gives the selected line and the form token, nothing else. The answer is a
    redirect with a fixed message, so a page refresh never starts a second run. The draft
    itself is shown and reviewed on the claim page (NR-09).
    """
    require_form_token(request, access, claim_number, form.get("csrf", ""))
    state = request.app.state
    page = _stored_claim_path(request, claim_number)
    gateway = state.next_request_gateway
    if gateway is None:
        return redirect(page, error=draft.message_for(draft.NOT_CONFIGURED))
    # Before the run starts, so that a refusal stores and charges nothing.
    if not state.next_request_slots.acquire(blocking=False):
        next_request_logger.warning(
            "next_request event=drafts_at_capacity claim=%s",
            state.policy_pseudonymizer(claim_number),
        )
        return redirect(page, error=draft.message_for(draft.AT_CAPACITY))
    try:
        return _run_draft(request, claim_number, access, form.get("line", ""), gateway, page)
    finally:
        state.next_request_slots.release()


def _run_draft(
    request: Request,
    claim_number: str,
    access: ClaimAccess,
    line_id: str,
    gateway: NextRequestGateway,
    page: str,
) -> RedirectResponse:
    """Start and complete one run. The caller holds a slot for it."""
    state = request.app.state
    try:
        run = draft.begin_run(
            state.settings,
            access.actor.id,
            claim_number,
            line_id,
            cooldown_seconds=state.next_request_cooldown_seconds,
        )
    except draft.AccessRefused as refused:
        require_allowed(request, refused.access, claim_number)  # records it and answers 401/403
        raise  # not reached: that access is refused
    except RunRefused as refused:
        return redirect(page, error=draft.message_for(refused.reason))
    except Exception as exc:  # noqa: BLE001 - nothing was started, stored or charged
        next_request_logger.warning(
            "next_request event=run_not_started claim=%s error=%s",
            state.policy_pseudonymizer(claim_number),
            type(exc).__name__,
        )
        return redirect(page, error=draft.message_for(draft.DATABASE_ERROR))
    code = draft.prepare_draft(
        state.settings.database_path,
        run,
        gateway,
        claim_ref=state.policy_pseudonymizer(claim_number),
    )
    if code:
        return redirect(page, error=draft.message_for(code))
    return redirect(page, notice=draft.DRAFT_SAVED_MESSAGE, anchor=NEXT_REQUEST_ANCHOR)


@router.post("/claims/{claim_number}/next-request/{run_id}/approve")
def approve_next_request(
    request: Request,
    claim_number: str,
    run_id: str,
    access: Annotated[ClaimAccess, Depends(next_request_review_access)],
    form: Annotated[dict[str, str], Depends(next_request_review_form)],
):
    """Record that the adjuster accepts the draft (NR-09). Nothing is sent."""
    return _review_next_request(request, claim_number, run_id, access, form, approve=True)


@router.post("/claims/{claim_number}/next-request/{run_id}/reject")
def reject_next_request(
    request: Request,
    claim_number: str,
    run_id: str,
    access: Annotated[ClaimAccess, Depends(next_request_review_access)],
    form: Annotated[dict[str, str], Depends(next_request_review_form)],
):
    """Record that the adjuster rejects the draft, with the reason (NR-09)."""
    return _review_next_request(request, claim_number, run_id, access, form, approve=False)


def _review_next_request(
    request: Request,
    claim_number: str,
    run_id: str,
    access: ClaimAccess,
    form: dict[str, str],
    *,
    approve: bool,
) -> RedirectResponse:
    require_form_token(request, access, claim_number, form.get("csrf", ""))
    state = request.app.state
    page = _stored_claim_path(request, claim_number)
    try:
        result, current = review.review_draft(
            state.settings.database_path,
            access.actor.id,
            claim_number,
            run_id,
            approve=approve,
            reason=form.get("reason", ""),
            intake_confirmed=form.get("intake_confirmed") == "yes",
            demo_lines=state.settings.demo_lines,
        )
    except Exception as exc:  # noqa: BLE001 - neither the review nor its record was stored
        next_request_logger.warning(
            "next_request event=review_not_saved claim=%s error=%s",
            state.policy_pseudonymizer(claim_number),
            type(exc).__name__,
        )
        return redirect(page, error=review.NOT_SAVED_MESSAGE)
    if result is review.Result.OTHER_CLAIM:
        refuse(request, current, claim_number, Denial.RUN_FROM_OTHER_CLAIM)
    require_allowed(request, current, claim_number)  # access lost since the first check
    if result in review.SAVED:
        return redirect(page, notice=review.MESSAGES[result], anchor=NEXT_REQUEST_ANCHOR)
    return redirect(page, error=review.MESSAGES[result])


def _slot_free(
    calls: dict[tuple[str, str], float], cooldown: float, actor_id: str, claim_number: str
) -> bool:
    now = time.monotonic()
    key = (actor_id, claim_number)
    if cooldown > 0 and now - calls.get(key, float("-inf")) < cooldown:
        return False
    calls[key] = now
    return True


def _claim_brief_slot_free(request: Request, actor_id: str, claim_number: str) -> bool:
    """Allow one model call per actor and claim per cooldown window (refresh resends the form)."""
    cooldown = request.app.state.brief_cooldown_seconds
    calls: dict[tuple[str, str], float] = request.app.state.brief_last_calls
    now = time.monotonic()
    key = (actor_id, claim_number)
    if cooldown > 0 and now - calls.get(key, float("-inf")) < cooldown:
        return False
    calls[key] = now
    return True


def _stored_claim_path(request: Request, claim_number: str) -> str:
    """The claim page as a redirect target, built from the stored number, never the URL text."""
    return f"/claims/{_claim_or_404(request, claim_number)['claim_number']}"


def _claim_or_404(request: Request, claim_number: str):
    claim = request.app.state.repositories.get_claim(claim_number)
    if claim is None:
        raise HTTPException(status_code=404, detail="Claim not found.")
    return claim


def _policy_panel(request: Request, claim_number: str) -> PolicyPanel | None:
    """The idle policy-wording panel. A failure here never stops the Week 1 page."""
    try:
        resolved = claim_resolution(request, claim_number)
    except Exception:  # noqa: BLE001 - the claim page must render without the panel
        logger.warning("policy_panel outcome=unavailable")
        return None
    return idle_panel(resolved[1]) if resolved else None


def _next_request_panel(request: Request, claim) -> NextRequestPanel | None:
    """The next-request panel for the claim's assigned adjuster, or None for everyone else.

    Opening the claim page is not an attempt to use the assistant, so leaving the panel out
    is not recorded as a denial (NR-04, decision open with the security engineer).

    The stored runs are read in the first snapshot (NR-09). They are shown only if the access
    that holds after the last wait allows it, like everything else in the panel.

    The intake flag comes first and does not depend on the rules, so its banner and its
    record are there whatever the rules say, also when they fail (NR-06). Recording can wait
    for a lock, so the access it returns decides, not the one from before.
    """
    number = claim["claim_number"]
    actor_id = session_actor_id(request)
    try:
        with closing(connect(request.app.state.repositories.database_path)) as connection:
            connection.execute("BEGIN")  # one snapshot for the access and the flag
            access = authorize_claim(connection, actor_id, number, Permission.VIEW_CLAIM)
            intake = read_intake_flag(connection, access.claim_id) if access else None
            stored = _stored_runs(connection, access.claim_id, number) if access else None
            demo_lines = enabled_lines(connection, request.app.state.settings.demo_lines)
        if intake is not None and intake.raised:
            access = _record_intake_activation(request, actor_id, number, intake)
    except sqlite3.Error:
        next_request_logger.warning("next_request event=panel_access_unavailable")
        return None
    if not access:
        return None
    preview = request.app.state.next_request_preview
    choice = request.query_params.get("preview_line") if preview else None
    try:
        panel = next_request_panel(claim, preview=preview, choice=choice, demo_lines=demo_lines)
        return replace(
            panel,
            intake=intake,
            runs=_panel_runs(stored, panel, intake),
            drafting_problem=_drafting_problem(request) if panel.switched_on else "",
        )
    except Exception as exc:  # noqa: BLE001 - the claim page must render without the panel
        next_request_logger.warning(
            "next_request event=panel_unavailable error=%s", type(exc).__name__
        )
        return NextRequestPanel(None, preview, intake=intake)


def _stored_runs(
    connection: sqlite3.Connection, claim_id: int, claim_number: str
) -> StoredRuns | None:
    """None if they cannot be read: the rule results are shown without them."""
    try:
        return read_runs(connection, claim_id, claim_number)
    except (sqlite3.Error, ValueError) as exc:
        next_request_logger.warning(
            "next_request event=runs_unavailable error=%s", type(exc).__name__
        )
        return None


def _panel_runs(
    stored: StoredRuns | None, panel: NextRequestPanel, intake: IntakeFlag | None
) -> PanelRuns | None:
    if stored is None or intake is None or panel.assessment is None:
        return None
    return build_runs(stored, panel.assessment, intake)


def _drafting_problem(request: Request) -> str:
    """Why no draft can be prepared whatever the adjuster selects, or ""."""
    if request.app.state.next_request_gateway is None:
        return draft.message_for(draft.NOT_CONFIGURED)
    problem = check_costs(request.app.state.settings).problem
    return draft.message_for(problem) if problem else ""


def _record_intake_activation(
    request: Request, actor_id: str | None, claim_number: str, intake: IntakeFlag
) -> ClaimAccess:
    """Record the flag and return the access that holds afterwards.

    A failed record alone never hides the banner; the next opening tries again. Access is
    then read once more, and an error in that read is raised: unconfirmed is refused.
    """
    database_path = request.app.state.repositories.database_path
    try:
        return record_activation(database_path, actor_id, claim_number, intake)
    except Exception as exc:  # noqa: BLE001 - the claim page must render without the record
        next_request_logger.warning(
            "next_request event=intake_activation_not_recorded reason=%s claim=%s error=%s",
            intake.reason,
            request.app.state.policy_pseudonymizer(claim_number),
            type(exc).__name__,
        )
    with closing(connect(database_path)) as connection:
        connection.execute("BEGIN")  # role and assignment from one snapshot
        return authorize_claim(connection, actor_id, claim_number, Permission.VIEW_CLAIM)


def _claim_page(request: Request, claim, *, ai: dict, policy: PolicyPanel | None = None):
    claim_number = claim["claim_number"]
    if policy is None:
        policy = _policy_panel(request, claim_number)
    ai_enabled = request.app.state.brief_gateway is not None
    ai = {"reason": "", **ai}
    if ai["state"] == "idle" and not ai_enabled:
        in_demo = request.app.state.settings.demo_lines is not None
        reason = BRIEF_OFF_IN_DEMO if in_demo else FALLBACK_REASON_NOT_CONFIGURED
        ai = {"state": "fallback", "reason": reason}
    # A status the application does not know allows no transition; the page still opens.
    allowed = request.app.state.allowed_transitions.get(claim["status"], ())
    transitions = [item.value for item in allowed]
    snapshot_view = coverage_view(claim["coverage_snapshot"])
    mirror_diverged = (
        claim["policy_status"] != "ACTIVE"
        or json.loads(claim["policy_coverage_json"]) != claim["coverage_snapshot"]
    )
    context = page_context(
        request,
        title=claim_number,
        claim=claim,
        snapshot_view=snapshot_view,
        mirror_diverged=mirror_diverged,
        brief=build_facts(claim),
        ai=ai,
        ai_enabled=ai_enabled,
        ai_notice=FALLBACK_NOTICE,
        ai_withheld_notice=WITHHELD_NOTICE,
        ai_badge=AI_BADGE,
        ai_prompt_version=PROMPT_VERSION,
        ai_questions=[text for _, text in QUESTIONS],
        transitions=transitions,
        policy=policy,
        evidence_statuses=[EvidenceStatus.VERIFIED.value, EvidenceStatus.REJECTED.value],
    )
    # Last, after every other read of the page: its access check must be the newest.
    context["next_request"] = _next_request_panel(request, claim)
    return templates(request).TemplateResponse(request, "claim_detail.html", context)


@router.post("/claims/{claim_number}/evidence")
def add_evidence(
    request: Request,
    claim_number: str,
    title: str = Form(...),
    category: str = Form(...),
    source: str = Form(...),
    body: str = Form(...),
    csrf: str = Form(...),
):
    actor = require_permission(request, Permission.ADD_EVIDENCE)
    verify_csrf(request.app.state.settings.session_secret, actor.id, csrf)
    page = _stored_claim_path(request, claim_number)
    try:
        request.app.state.evidence_service.add(
            actor=actor,
            claim_number=claim_number,
            title=title,
            category=category,
            source=source,
            body=body,
        )
    except DomainError as exc:
        return redirect(page, error=str(exc))
    return redirect(page, notice="Evidence record added.")


@router.post("/evidence/{evidence_number}/review")
def review_evidence(
    request: Request,
    evidence_number: str,
    review_status: str = Form(...),
    note: str = Form(...),
    csrf: str = Form(...),
):
    actor = require_permission(request, Permission.VERIFY_EVIDENCE)
    verify_csrf(request.app.state.settings.session_secret, actor.id, csrf)
    try:
        claim_number = request.app.state.evidence_service.review(
            actor=actor,
            evidence_number=evidence_number,
            status=EvidenceStatus(review_status),
            note=note,
        )
    except (DomainError, ValueError) as exc:
        evidence = request.app.state.repositories.get_evidence(evidence_number)
        target = f"/claims/{evidence['claim_number']}" if evidence else "/claims"
        return redirect(target, error=str(exc))
    return redirect(f"/claims/{claim_number}", notice="Evidence review recorded.")


@router.post("/claims/{claim_number}/transition")
def transition_claim(
    request: Request,
    claim_number: str,
    target: str = Form(...),
    note: str = Form(...),
    csrf: str = Form(...),
):
    actor = require_permission(request, Permission.TRANSITION_CLAIM)
    verify_csrf(request.app.state.settings.session_secret, actor.id, csrf)
    page = _stored_claim_path(request, claim_number)
    try:
        request.app.state.claim_service.transition(
            actor=actor,
            claim_number=claim_number,
            target=ClaimStatus(target),
            note=note,
        )
    except (DomainError, ValueError) as exc:
        return redirect(page, error=str(exc))
    return redirect(page, notice="Claim state updated.")


@router.post("/claims/{claim_number}/decision")
def decide_claim(
    request: Request,
    claim_number: str,
    decision: str = Form(...),
    reason: str = Form(...),
    csrf: str = Form(...),
    approved_amount: str = Form(""),
):
    actor = require_permission(request, Permission.DECIDE_CLAIM)
    verify_csrf(request.app.state.settings.session_secret, actor.id, csrf)
    page = _stored_claim_path(request, claim_number)
    try:
        request.app.state.claim_service.decide(
            actor=actor,
            claim_number=claim_number,
            decision=ClaimStatus(decision),
            reason=reason,
            approved_amount=approved_amount,
        )
    except (DomainError, ValueError) as exc:
        return redirect(page, error=str(exc))
    return redirect(page, notice="Human decision recorded.")


@router.get("/system", response_class=HTMLResponse)
def system_evidence(request: Request):
    require_permission(request, Permission.VIEW_SYSTEM)
    return templates(request).TemplateResponse(
        request,
        "system.html",
        page_context(
            request,
            title="System evidence",
            audit=request.app.state.repositories.list_audit(),
            tool_specs=request.app.state.tool_specs,
            operations=request.app.state.repositories.operations(),
        ),
    )
