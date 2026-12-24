from __future__ import annotations

import logging
import sqlite3
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from threading import BoundedSemaphore

from fastapi import FastAPI, HTTPException, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.config import STATIC_DIR, TEMPLATES_DIR, Settings
from app.domain import ALLOWED_TRANSITIONS
from app.legacy.coverage import coverage_view
from app.legacy.fnol_v1 import FnolBridgeService
from app.modernization.bedrock import build_brief_gateway, build_next_request_gateway
from app.modernization.claim_brief import BRIEF_COOLDOWN_SECONDS
from app.modernization.local_baseline import (
    TOOL_SPECS,
    DeterministicSummaryGateway,
    KeywordEvidenceRetriever,
)
from app.modernization.next_request_audit import log_recovery, purge_limits, recover_audit
from app.modernization.next_request_draft import COOLDOWN_SECONDS as NEXT_REQUEST_COOLDOWN_SECONDS
from app.modernization.next_request_store import check_costs, purge_expired
from app.modernization.policy_documents import PolicyCatalog
from app.modernization.policy_logging import configure_policy_logging
from app.modernization.policy_privacy import ClaimPseudonymizer
from app.modernization.policy_results import POLICY_COOLDOWN_SECONDS
from app.repositories import Repositories
from app.routes import api, api_v1, policy_documents, web
from app.routes.context import page_context
from app.seed import seed_database
from app.services.claims import ClaimService
from app.services.evidence import EvidenceService

logger = logging.getLogger("loss_desk.next_request")

DEMO_LABEL = "Synthetic demo. Nothing is sent."
DEMO_INCOMPLETE_FORM = (
    "The form is incomplete or not valid. Nothing was saved. Go back and check it."
)
DEMO_UNEXPECTED_ERROR = "An unexpected error stopped this request."

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'; "
        "connect-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'"
    ),
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
}


def _prepare_next_request(app: FastAPI) -> None:
    """Start-up work of the next-request assistant (NR-05). It never stops the start."""
    settings = app.state.settings
    problem = app.state.next_request_costs.problem
    if problem and settings.model_provider.strip().lower() not in ("", "none"):
        logger.warning("next_request event=ai_drafting_unavailable reason=%s", problem)
    try:  # before the cleanup, which deletes the rows that missing records are written from
        log_recovery(recover_audit(settings.database_path))
    except Exception as exc:  # noqa: BLE001 - tried again at the next run and the next start
        logger.warning("next_request event=audit_recovery_failed error=%s", type(exc).__name__)
    try:
        purge_expired(settings.database_path, **purge_limits(settings.database_path))
    except Exception as exc:  # noqa: BLE001 - expired data is tried again at the next run
        logger.warning("next_request event=cleanup_failed error=%s", type(exc).__name__)


def _label_every_error(app: FastAPI, error_page: Callable[..., Awaitable[Response]]) -> None:
    """Synthetic demo only (NR-11): every error a browser can show is a labelled page.

    The normal application answers these with bare JSON or text. Addresses under /api keep
    those answers here too. The messages are fixed: no input and no error text is shown.
    """

    async def incomplete_form(request: Request, exc: RequestValidationError) -> Response:
        if request.url.path.startswith("/api/"):
            return await request_validation_exception_handler(request, exc)
        return await error_page(request, HTTPException(422, DEMO_INCOMPLETE_FORM))

    async def unexpected_error(request: Request, _exc: Exception) -> Response:
        if request.url.path.startswith("/api/"):
            return PlainTextResponse("Internal Server Error", status_code=500)
        try:
            response = await error_page(request, HTTPException(500, DEMO_UNEXPECTED_ERROR))
        except Exception as error:  # noqa: BLE001 - the page itself can be what fails
            logger.warning("event=error_page_failed error=%s", type(error).__name__)
            response = PlainTextResponse(f"{DEMO_LABEL} {DEMO_UNEXPECTED_ERROR}", status_code=500)
        response.headers.update(SECURITY_HEADERS)  # this handler runs outside the middleware
        return response

    app.add_exception_handler(StarletteHTTPException, error_page)
    app.add_exception_handler(RequestValidationError, incomplete_form)
    app.add_exception_handler(Exception, unexpected_error)


def create_app(settings: Settings | None = None) -> FastAPI:
    active_settings = settings or Settings.from_env()
    synthetic_demo = active_settings.demo_lines is not None  # only scripts/synthetic_demo.py

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if active_settings.seed_on_start:
            seed_database(active_settings.database_path)
        _prepare_next_request(app)
        yield

    app = FastAPI(
        title="Juniper Vale Mutual Loss Desk",
        description="Policy, claim, and evidence operations for Juniper Vale Mutual.",
        version="0.1.0",
        lifespan=lifespan,
        docs_url="/api/docs",
        redoc_url=None,
        # Without it there is no docs page either: neither can carry the demo label.
        openapi_url=None if synthetic_demo else "/openapi.json",
    )
    repositories = Repositories(active_settings.database_path)
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
    templates.env.filters["money"] = lambda value: f"${value:,.0f}"
    templates.env.filters["coverage"] = coverage_view
    app.state.settings = active_settings
    app.state.repositories = repositories
    app.state.templates = templates
    app.state.claim_service = ClaimService(repositories)
    app.state.evidence_service = EvidenceService(repositories)
    app.state.fnol_bridge = FnolBridgeService(repositories, app.state.claim_service)
    app.state.model_gateway = DeterministicSummaryGateway()
    # Claim Brief gateway: None unless LOSS_DESK_MODEL_PROVIDER selects a provider.
    # Always None in the synthetic demo (NR-11): its log line holds the claim number, and its
    # cost is not in the next-request ledger. The recorded facts are shown as usual.
    app.state.brief_gateway = None if synthetic_demo else build_brief_gateway(active_settings)
    # One model call per actor and claim per window; a page refresh resends the form.
    app.state.brief_cooldown_seconds = BRIEF_COOLDOWN_SECONDS
    app.state.brief_last_calls = {}
    app.state.retriever = KeywordEvidenceRetriever(repositories)
    # Policy documents (T1): loaded once, read-only; an absent folder gives an empty catalog.
    app.state.policy_catalog = PolicyCatalog.load(active_settings.policy_documents_dir)
    # Policy-wording panel (T3): the searcher is built on the first question and opens
    # the vector cache read-only. Its cooldown is separate from the Claim Brief's.
    app.state.policy_searcher = None
    app.state.policy_cooldown_seconds = POLICY_COOLDOWN_SECONDS
    app.state.policy_last_calls = {}
    # Next-request panel (NR-04): only scripts/next_request_preview.py turns the preview on.
    app.state.next_request_preview = False
    # Worst-case cost of one AI attempt, or why AI drafting is unavailable (NR-05).
    app.state.next_request_costs = check_costs(active_settings)
    # Draft run (NR-08): None without a valid FDE gateway. Its cooldown is its own, too, and
    # is counted from the stored runs, so it holds for every process on the database.
    app.state.next_request_gateway = build_next_request_gateway(active_settings)
    app.state.next_request_cooldown_seconds = NEXT_REQUEST_COOLDOWN_SECONDS
    # A draft holds its request thread until it ends, so only some may run at the same time.
    app.state.next_request_slots = BoundedSemaphore(active_settings.max_concurrent_drafts)
    app.state.policy_pseudonymizer = ClaimPseudonymizer.from_env()
    configure_policy_logging()
    app.state.tool_specs = TOOL_SPECS
    app.state.allowed_transitions = ALLOWED_TRANSITIONS

    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
    app.include_router(web.router)
    app.include_router(policy_documents.router)
    app.include_router(api.router)
    app.include_router(api_v1.router)

    @app.middleware("http")
    async def secure_local_response(request: Request, call_next):
        response = await call_next(request)
        for header, value in SECURITY_HEADERS.items():
            response.headers[header] = value
        return response

    @app.exception_handler(HTTPException)
    async def http_exception_handler(request: Request, exc: HTTPException):
        if request.url.path.startswith("/api/"):
            return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
        try:
            return templates.TemplateResponse(
                request,
                "error.html",
                page_context(
                    request,
                    title=f"{exc.status_code} request stopped",
                    status_code=exc.status_code,
                    detail=str(exc.detail),
                ),
                status_code=exc.status_code,
            )
        except (sqlite3.Error, ValueError) as error:  # the page shows the actor, read again
            logger.warning("event=error_page_failed error=%s", type(error).__name__)
            label = f"{DEMO_LABEL} " if synthetic_demo else ""
            return PlainTextResponse(f"{label}{exc.detail}", status_code=exc.status_code)

    if synthetic_demo:
        _label_every_error(app, http_exception_handler)

    return app


app = create_app()
