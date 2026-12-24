"""One draft run of the next-request assistant, from the selection to the saved note (NR-08).

- ``begin_run``: access, claim facts, intake flag, selection check and run start, in one
  transaction. A refusal leaves nothing behind and charges nothing.
- ``prepare_draft``: both tools, one model call with at most one retry, the answer's checks
  and the save. It ends the run as ``DRAFT``, only with a complete audit trail, or as
  ``NO_DRAFT`` with a fixed code (``next_request_audit``).

A fixed workflow, not an agent: the model is offered no tools and its answer only selects
approved phrases. A draft is a proposal. Nothing is sent, no claim status changes, and the
adjuster reviews every draft (NR-09). No transaction is held during the model call.
"""

from __future__ import annotations

import logging
import random
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any

from app.config import Settings
from app.db import connect, transaction
from app.domain import Permission
from app.modernization.bedrock import (
    NOT_CONFIGURED,
    RETRYABLE_REASONS,
    TIMEOUT,
    UNEXPECTED_ERROR,
    UNEXPECTED_TOOL_REQUEST,
    NextRequestGateway,
)
from app.modernization.claim_brief import FALLBACK_REASON_NOT_CONFIGURED, fallback_reason_text
from app.modernization.contracts import ModelRequest, ModelResult
from app.modernization.next_request_access import REFUSED_MESSAGE, ClaimAccess, authorize_claim
from app.modernization.next_request_audit import (
    DID_NOT_FINISH,
    LOCK_WAIT_MS,
    MODEL_CALL,
    MODEL_STEP,
    NOT_SENT,
    OUTCOME_UNKNOWN,
    SECURITY_STOP,
    amend_closed_run,
    blocked_call_details,
    is_complete,
    log_recovery,
    record_missing,
    recover_audit,
)
from app.modernization.next_request_demo import enabled_lines
from app.modernization.next_request_intake import read_intake_flag
from app.modernization.next_request_prompt import (
    PROMPT_VERSION,
    AnswerCheck,
    AnswerRejected,
    PhraseChoice,
    build_request,
    check_answer,
    prompt_length,
)
from app.modernization.next_request_rules import (
    LINES,
    assess,
    check_selection,
    fingerprint,
    render_note,
)
from app.modernization.next_request_store import (
    CLAIM_BUDGET_USED,
    COOLDOWN,
    DEADLINE,
    DRAFT,
    MAX_ATTEMPTS,
    MOST_WAIT_MS,
    NO_DRAFT,
    PRICE_OVER_RUN_LIMIT,
    PRICES_NOT_SET,
    RUN_DEADLINE_SECONDS,
    RUN_IN_PROGRESS,
    RUN_NOT_ACTIVE,
    STALE,
    RunContext,
    RunRefused,
    audit_run,
    begin_within,
    charge_attempt,
    claim_run,
    finish_run,
    is_locked,
    require_cooldown,
    run_transaction,
    save_attempt,
    save_draft,
    save_unrecorded_tool,
    start_run,
)
from app.modernization.next_request_tools import NOT_AUTHORIZED, ToolFailure, run_tools
from app.repositories import Repositories
from app.services.common import AuditNotStored

logger = logging.getLogger("loss_desk.next_request")

COOLDOWN_SECONDS = 15
# The gateway's own timeouts: 5 s to connect and 20 s to read.
MIN_ATTEMPT_SECONDS = 25
RETRY_WAIT_SECONDS = (1.0, 2.0)
# The save decides this long before the deadline, so that its commit ends before it. A model
# call is not waited for any longer either: its answer could not be saved.
SAVE_MARGIN_SECONDS = 1.0
# Waits for the database stop this long before the deadline, so that the request is answered
# before it, also when an end must be kept.
END_MARGIN_SECONDS = 0.25
CALL_THREAD = "next-request-call"

# Refusals and failures that no other module names.
SELECTION_UNKNOWN = "selection_unknown"
SELECTION_NOT_AVAILABLE = "selection_not_available"
PROMPT_TOO_LARGE = "prompt_too_large"
DATABASE_ERROR = "database_error"
AT_CAPACITY = "at_capacity"  # this server process already prepares as many drafts as it may

DRAFT_SAVED_MESSAGE = (
    "Draft prepared and saved for your review. Nothing was sent and the claim status did not "
    "change."
)
_TOO_LONG = "No AI draft: it took too long. Try again."
_MESSAGES = {
    NOT_CONFIGURED: f"AI drafting unavailable: {FALLBACK_REASON_NOT_CONFIGURED}",
    PRICES_NOT_SET: "AI drafting unavailable: the model's prices are not set.",
    PRICE_OVER_RUN_LIMIT: "AI drafting unavailable: the model's prices are above the limit.",
    COOLDOWN: "Please wait a few seconds before trying again.",
    AT_CAPACITY: "AI drafting is busy. Please try again shortly.",
    RUN_IN_PROGRESS: "A draft is already being prepared for this claim.",
    SELECTION_UNKNOWN: "Choose one of the requests listed for this claim.",
    SELECTION_NOT_AVAILABLE: "This request is not available for this claim now.",
    CLAIM_BUDGET_USED: "No AI draft: the AI budget for this claim is used.",
    ToolFailure.SECURITY_STOP: "Run stopped for security reasons. Nothing was drafted. "
    "The attempt was recorded.",
    ToolFailure.TOOL_FAILED: "No AI draft: the claim records could not be read. Try again.",
    ToolFailure.AUDIT_FAILED: "No AI draft: the attempt could not be recorded.",
    DATABASE_ERROR: "No AI draft: the records could not be read or saved. Try again.",
    DEADLINE: _TOO_LONG,
    TIMEOUT: _TOO_LONG,
    STALE: "No AI draft: the claim changed while drafting. Try again.",
    RUN_NOT_ACTIVE: "No AI draft: this run is already over. Try again.",
    DID_NOT_FINISH: "No AI draft: the run did not finish. Try again.",
    UNEXPECTED_ERROR: "No AI draft: an unexpected error stopped the run. Try again.",
    NOT_AUTHORIZED: REFUSED_MESSAGE,
    PROMPT_TOO_LARGE: "No AI draft: the claim's records do not fit into one AI request.",
    AnswerCheck.SHAPE: "No AI draft: the AI answer did not have the required form.",
    AnswerCheck.ITEM: "No AI draft: the AI answer was for a different request.",
    AnswerCheck.WORDING: "No AI draft: the AI answer did not match the approved wording.",
}


def message_for(code: str) -> str:
    """The adjuster's message for a refusal or failure code: fixed text only.

    Only ``security_stop`` says that the attempt was recorded, because only that code is
    given after its record is stored.
    """
    return _MESSAGES.get(code) or f"No AI draft: {fallback_reason_text(code)}"


class AccessRefused(Exception):
    """Access was lost before the run could start. The route records and answers it."""

    def __init__(self, access: ClaimAccess) -> None:
        super().__init__("access refused")
        self.access = access


class _Stop(Exception):
    """Ends the run without a draft."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def begin_run(
    settings: Settings,
    actor_id: str | None,
    claim_number: str,
    line_id: object,
    *,
    cooldown_seconds: float = COOLDOWN_SECONDS,
) -> RunContext:
    """Check everything again and start the run, all in one transaction.

    ``actor_id`` comes from the session and ``line_id`` from the form; the claim's facts and
    the intake flag are read here. Raises ``AccessRefused`` or ``RunRefused`` with nothing
    written and nothing charged. Audit records that an earlier run on the claim could not
    write are written first, on their own.
    """
    _store_kept_ends(settings.database_path)
    _recover(settings.database_path, claim_number=claim_number)
    with transaction(settings.database_path) as connection:
        access = authorize_claim(connection, actor_id, claim_number, Permission.VIEW_CLAIM)
        if not access:
            raise AccessRefused(access)
        assessment = assess(
            Repositories.read_claim(connection, claim_number),
            demo_lines=enabled_lines(connection, settings.demo_lines),
        )
        selected = check_selection(assessment, line_id)
        if selected is None:
            known = isinstance(line_id, str) and line_id in LINES
            raise RunRefused(SELECTION_NOT_AVAILABLE if known else SELECTION_UNKNOWN)
        now = datetime.now(UTC)  # after any wait for the lock
        require_cooldown(connection, access, cooldown_seconds, now)
        flag = read_intake_flag(connection, access.claim_id)
        return start_run(
            connection,
            settings,
            access,
            assessment,
            selected,
            prompt_version=PROMPT_VERSION,
            intake_state=flag.state,
            intake_reason=flag.reason or "",
            now=now,
        )


Attempt = tuple[int, ModelResult, int | None]


@dataclass(slots=True)
class _Progress:
    """What the run's end has to store, also when an error cut a step short."""

    executions: int = 0
    # An attempt whose use is not stored yet: its number, result and latency. The result is
    # ``_without_answer``, because an end that must wait outlives the request.
    unsaved: Attempt | None = None
    unrecorded_tool: dict[str, Any] | None = None  # the audit content of the failed tool step
    # Only for an end that must wait: when the request gave up, and the run's latency in ms.
    ended: tuple[datetime, int] | None = None
    # Held while a thread works on the run's end: by the request until it is over, then by
    # whoever stores a late result or a kept end.
    lock: threading.Lock = field(default_factory=threading.Lock)


def prepare_draft(
    database_path: Path, run: RunContext, gateway: NextRequestGateway, *, claim_ref: str = ""
) -> str:
    """Complete a started run. Returns the failure code, or "" when the draft is saved.

    ``claim_ref`` is the claim's keyed pseudonym, for the technical log only. Never call it
    while holding a transaction. A run is worked on once: a second call changes nothing. It
    does not raise: every error ends the run without a draft, so that it does not block the
    claim.
    """
    progress = _Progress()
    with progress.lock:
        return _complete_run(database_path, run, gateway, claim_ref, progress)


def _complete_run(
    database_path: Path,
    run: RunContext,
    gateway: NextRequestGateway,
    claim_ref: str,
    progress: _Progress,
) -> str:
    error = ""
    try:
        claim_run(database_path, run)
    except RunRefused as refused:
        _log(logging.WARNING, "run_not_continued", run, claim_ref, reason=refused.reason)
        return refused.reason
    except Exception as exc:  # noqa: BLE001 - nothing was done yet
        code = DATABASE_ERROR if isinstance(exc, sqlite3.Error) else UNEXPECTED_ERROR
        _end_without_draft(database_path, run, claim_ref, code, type(exc).__name__, progress)
        return code
    try:
        tools = run_tools(database_path, run)
        progress.executions = tools.executions
        progress.unrecorded_tool = tools.unrecorded
        if tools.failure:
            raise _Stop(tools.failure)
        request = build_request(run.line_id, tools.results, max_output_units=run.max_output_tokens)
        if prompt_length(request) > run.max_input_tokens:
            raise _Stop(PROMPT_TOO_LARGE)
        result = _ask_model(database_path, run, gateway, request, progress, claim_ref)
        choice = check_answer(result.output_text, run.line_id)
        _save(database_path, run, choice, progress.executions)
        code = ""
    except _Stop as stop:
        code = stop.code
    except AnswerRejected as rejected:
        code = rejected.check
    except RunRefused as refused:
        code = refused.reason
    except AuditNotStored as exc:
        code, error = ToolFailure.AUDIT_FAILED, type(exc).__name__
    except sqlite3.Error as exc:
        code, error = DATABASE_ERROR, type(exc).__name__
    except Exception as exc:  # noqa: BLE001 - an error must not leave the run open
        code, error = UNEXPECTED_ERROR, type(exc).__name__
    if code:
        _end_without_draft(database_path, run, claim_ref, str(code), error, progress)
    else:
        _log_end(logging.INFO, run, claim_ref, DRAFT, "complete", "", "", _latency_ms(run))
    return str(code)


# The model call -----------------------------------------------------------------------------


def _ask_model(
    database_path: Path,
    run: RunContext,
    gateway: NextRequestGateway,
    request: ModelRequest,
    progress: _Progress,
    claim_ref: str,
) -> ModelResult:
    """One call, repeated at most once and only after a transient provider failure."""
    # Before the checks and the charge, because creating the client can take time or fail.
    start_by = run.deadline - MIN_ATTEMPT_SECONDS
    if problem := _Step(gateway.prepare, start_by).result(start_by):
        raise _Stop(problem)
    while True:
        _require_ready(database_path, run)  # first, so a run that cannot go on is not charged
        number = charge_attempt(database_path, run, deadline=run.deadline)
        progress.unsaved = (number, _no_result(NOT_SENT, (0, 0)), 0)
        step = _Step(
            partial(_call, gateway, request),
            start_by,
            partial(_late_result, database_path, run, claim_ref, progress, number),
            # Again: the charge can wait for a lock, and the thread for the system.
            ready=partial(_require_ready, database_path, run),
        )
        try:
            result, latency_ms = step.result(run.deadline - SAVE_MARGIN_SECONDS)
        except _Stop:
            if step.started:  # sent, and still without an answer
                progress.unsaved = (number, _no_result(OUTCOME_UNKNOWN, (None, None)), None)
            raise
        progress.unsaved = (number, _without_answer(result), latency_ms)
        late = _record_call(database_path, run, number, result, latency_ms)
        progress.unsaved = None
        # Before anything else in the result: a tool request is never retried or validated.
        if result.fallback_reason == UNEXPECTED_TOOL_REQUEST:
            raise _Stop(ToolFailure.SECURITY_STOP)
        if late:
            raise _Stop(RUN_NOT_ACTIVE)
        if not result.fallback_used:
            return result
        if result.fallback_reason not in RETRYABLE_REASONS or number >= MAX_ATTEMPTS:
            raise _Stop(result.fallback_reason or UNEXPECTED_ERROR)
        wait = random.uniform(*RETRY_WAIT_SECONDS)  # noqa: S311 - spreads load only
        if run.deadline - time.monotonic() - wait < MIN_ATTEMPT_SECONDS:
            raise _Stop(DEADLINE)
        time.sleep(wait)


def _require_ready(database_path: Path, run: RunContext) -> None:
    """The run could still be saved now, and there is time for a whole attempt.

    The save cannot take back what a request to the model already held. The clock is last,
    because the reads can wait for a lock, though only while an attempt could still start.
    """
    latest = run.deadline - MIN_ATTEMPT_SECONDS
    with closing(connect(database_path)) as connection:
        try:
            begin_within(connection, latest, MOST_WAIT_MS, write=False)  # one snapshot
        except sqlite3.OperationalError as exc:
            if is_locked(exc) and time.monotonic() >= latest:
                raise _Stop(DEADLINE) from exc
            raise
        _require_eligible(connection, run)
    if run.deadline - time.monotonic() < MIN_ATTEMPT_SECONDS:
        raise _Stop(DEADLINE)


def _require_eligible(connection: sqlite3.Connection, run: RunContext) -> None:
    """Access, the claim's facts, the intake flag and the selection, as at the run's start.

    The same check stands before every attempt and in the save, in one snapshot each. The
    selection is checked too: the fingerprint does not hold the evidence titles, which decide
    whether the internal follow-up is offered, or whether the line is still switched on.
    """
    if not authorize_claim(connection, run.actor_id, run.claim_number, Permission.VIEW_CLAIM):
        raise _Stop(NOT_AUTHORIZED)
    assessment = assess(
        Repositories.read_claim(connection, run.claim_number),
        demo_lines=enabled_lines(connection, run.demo_lines),
    )
    flag = read_intake_flag(connection, run.claim_id)
    current = fingerprint(
        assessment, run.line_id, intake_state=flag.state, intake_reason=flag.reason or ""
    )
    if current != run.fingerprint or check_selection(assessment, run.line_id) is None:
        raise _Stop(STALE)


class _Step[T]:
    """One blocking step of the gateway, in a thread that does nothing else and ends with it.

    Neither the creation of a client nor a network call can be interrupted, and the gateway's
    own timeouts limit single steps only. So the request stops waiting for it instead.

    Under one lock, the step either starts or is called off, and its outcome goes either to
    the request or, once that has given up, to ``late``. The thread can be scheduled late, so
    it calls ``ready`` and then looks at the clock itself, just before it starts. If ``ready``
    raises, the step is called off and the request gets that error. ``work`` holds the prompt:
    it is let go when the step ends or is called off. ``late`` returns what is left to do
    without the outcome, which holds the model's words.
    """

    def __init__(
        self,
        work: Callable[[], T],
        start_by: float,
        late: Callable[[T], Callable[[], object]] | None = None,
        ready: Callable[[], None] | None = None,
    ) -> None:
        self.started = False
        self._given_up = False
        self._work: Callable[[], T] | None = work
        self._start_by = start_by
        self._late = late
        self._ready = ready
        self._outcome: list[T] = []
        self._error: BaseException | None = None
        self._changed = threading.Condition()
        threading.Thread(target=self._run, name=CALL_THREAD, daemon=True).start()

    def result(self, latest: float) -> T:
        """The outcome, or the step's own error, or ``_Stop`` with ``deadline``."""
        with self._changed:
            self._changed.wait_for(
                lambda: self.started or self._given_up, self._start_by - time.monotonic()
            )
            if self.started:
                self._changed.wait_for(
                    lambda: self._outcome or self._error, latest - time.monotonic()
                )
            if self._error:
                raise self._error
            if self._outcome:
                return self._outcome.pop()
            self._given_up = True
            self._work = None
            raise _Stop(DEADLINE)

    def _run(self) -> None:
        try:
            # Outside the lock: it can wait for the database, and the request can still give up.
            if self._ready and not self._given_up:
                self._ready()
        except BaseException as exc:  # noqa: BLE001 - raised again in the request
            with self._changed:
                if not self._given_up:
                    self._error, self._given_up, self._work = exc, True, None
                    self._changed.notify()
            return
        with self._changed:
            work, self._work = self._work, None
            if time.monotonic() > self._start_by:
                self._given_up = True
            self.started = not self._given_up
            self._changed.notify()
            if self._given_up or work is None:
                return
        error = outcome = None
        try:
            outcome = work()
        except BaseException as exc:  # noqa: BLE001 - raised again in the request
            error = exc
        del work
        with self._changed:
            if not self._given_up:
                self._error = error
                self._outcome = [] if error else [outcome]
                self._changed.notify()
                return
        if self._late and not error:
            rest = self._late(outcome)
            del outcome  # the rest can wait for a lock
            rest()


def _call(gateway: NextRequestGateway, request: ModelRequest) -> tuple[ModelResult, int]:
    """The result and its latency. The gateway returns failures as results; if it raises, the
    attempt still counts."""
    started = time.monotonic()
    try:
        result = gateway.complete(request)
    except Exception:  # noqa: BLE001 - its text could hold the prompt or the reply
        result = _no_result(UNEXPECTED_ERROR, (None, None))
    return result, round((time.monotonic() - started) * 1000)


def _without_answer(result: ModelResult) -> ModelResult:
    """Codes and numbers only."""
    return replace(result, output_text="", citations=())


def _late_result(
    database_path: Path,
    run: RunContext,
    claim_ref: str,
    progress: _Progress,
    number: int,
    outcome: tuple[ModelResult, int],
) -> Callable[[], None]:
    result, latency_ms = outcome
    attempt = (number, _without_answer(result), latency_ms)
    return partial(_store_late_result, database_path, run, claim_ref, progress, attempt)


def _store_late_result(
    database_path: Path, run: RunContext, claim_ref: str, progress: _Progress, attempt: Attempt
) -> None:
    """Add what a call used after its request gave it up. The run never has a draft.

    It waits until the request is over. That has ended the run, or kept an end with its own
    time, which this then stores together with the result.
    """
    with progress.lock:
        _UNSTORED.pop((str(database_path), run.run_id), None)
        progress.unsaved = attempt
        code = ToolFailure.SECURITY_STOP if _tool_requested(attempt) else DEADLINE
        deadline = time.monotonic() + MOST_WAIT_MS / 1000
        _end_without_draft(
            database_path, run, claim_ref, str(code), "", progress, deadline=deadline
        )


def _tool_requested(attempt: Attempt | None) -> bool:
    return attempt is not None and attempt[1].fallback_reason == UNEXPECTED_TOOL_REQUEST


def _no_result(reason: str, units: tuple[int | None, int | None]) -> ModelResult:
    return ModelResult(
        provider="",
        model="",
        output_text="",
        input_units=0,
        output_units=0,
        estimated_cost_usd=0.0,
        fallback_used=True,
        fallback_reason=reason,
        reported_units=units,
    )


def _record_call(
    database_path: Path, run: RunContext, number: int, result: ModelResult, latency_ms: int
) -> bool:
    """Store the attempt's use and its audit records together, or stop the run.

    Codes and numbers only: never the reply, a tool name or its arguments. True if the answer
    came so late that the recovery had already closed the run: then the closed run gets the
    real result, and records that replace the unknown ones.
    """
    attempt = (number, _without_answer(result), latency_ms)
    try:
        with run_transaction(database_path, run.deadline - END_MARGIN_SECONDS) as connection:
            try:
                _store_attempt(connection, run, attempt)
            except RunRefused:
                stopped = _tool_requested(attempt)
                failure_code = ToolFailure.SECURITY_STOP.value if stopped else ""
                amend_closed_run(connection, run, attempt=attempt, failure_code=failure_code)
                record_missing(connection, run)
                return True
    except Exception as exc:
        raise _Stop(ToolFailure.AUDIT_FAILED) from exc
    return False


def _store_attempt(
    connection: sqlite3.Connection, run: RunContext, attempt: Attempt, *, audited: bool = True
) -> None:
    """The attempt's use and, for one that was sent, its audit records."""
    number, result, latency_ms = attempt
    used = save_attempt(connection, run, number, result, latency_ms)
    if not audited or result.fallback_reason == NOT_SENT:
        return
    audit_run(connection, run, MODEL_CALL, {"step": MODEL_STEP, "attempt": number, **used})
    if _tool_requested(attempt):
        audit_run(connection, run, SECURITY_STOP, blocked_call_details(latency_ms))


# Save and end -------------------------------------------------------------------------------


def _save(database_path: Path, run: RunContext, choice: PhraseChoice, executions: int) -> None:
    """Check the claim and the run's audit trail again and store the draft, in one transaction.

    ``save_draft`` adds the run's own checks: still running, the newest, before its deadline.
    """
    note = render_note(run.line_id, choice.lead_id, choice.closing_ids)
    with _save_transaction(database_path, run.deadline) as connection:
        _require_eligible(connection, run)
        if not is_complete(connection, run):
            raise _Stop(ToolFailure.AUDIT_FAILED)
        save_draft(connection, run, phrase_ids=choice.ids, note=note, tool_executions=executions)


@contextmanager
def _save_transaction(database_path: Path, deadline: float) -> Iterator[sqlite3.Connection]:
    """A write transaction that commits before the deadline or not at all.

    An ordinary one waits for readers when it commits, after every check. An exclusive one
    waits for them at its start, so nothing is left to wait for after the last look at the
    clock. The margin is for writing the commit itself.
    """
    latest = deadline - SAVE_MARGIN_SECONDS
    with closing(connect(database_path)) as connection:
        if time.monotonic() >= latest:
            raise _Stop(DEADLINE)
        try:
            begin_within(connection, latest, RUN_DEADLINE_SECONDS * 1000)
        except sqlite3.OperationalError as exc:
            if is_locked(exc):
                raise _Stop(DEADLINE) from exc
            raise
        with connection:  # commits, or rolls back on any error
            yield connection
            if time.monotonic() >= latest:
                raise _Stop(DEADLINE)


def _end_without_draft(
    database_path: Path,
    run: RunContext,
    claim_ref: str,
    code: str,
    error: str,
    progress: _Progress,
    *,
    deadline: float | None = None,
) -> bool:
    """End the run as ``NO_DRAFT``, with its audit record if that can be written.

    It waits for the database until shortly before the run's deadline and no longer. The end
    is stored in any case where the database takes it, and ``recover_audit`` writes what is
    missing now or later. An end that could not be stored is kept in memory for the next start
    of a run (``_store_kept_ends``); if the process ends first, the recovery closes the run
    after 90 s. The run can never go on in any of these cases (``claim_run``). False if it was
    kept.
    """
    deadline = run.deadline - END_MARGIN_SECONDS if deadline is None else deadline
    kept = progress.ended is not None
    failure = ""
    # After a failed record the end is not recorded first: the records keep their order.
    for audited in (False,) if code == ToolFailure.AUDIT_FAILED else (True, False):
        if failure and _tool_requested(progress.unsaved):
            code = ToolFailure.AUDIT_FAILED.value  # its security record is not stored
        try:
            open_run = _store_end(database_path, run, code, progress, deadline, audited, kept)
            break
        except Exception as exc:  # noqa: BLE001 - the run has no draft either way
            failure = type(exc).__name__
    else:
        progress.ended = progress.ended or (datetime.now(UTC), _latency_ms(run))
        _UNSTORED[(str(database_path), run.run_id)] = (run, claim_ref, code, error, progress)
        fields = _known_use(progress)
        _log(
            logging.ERROR, "run_end_not_stored", run, claim_ref,
            **fields, reason=code, error=failure,
        )  # fmt: skip
        return False
    done = (audited and open_run) or _recover(database_path, deadline, run_id=run.run_id)
    trail = "complete" if done else "pending"
    if open_run:
        latency_ms = progress.ended[1] if progress.ended else _latency_ms(run)
        _log_end(logging.WARNING, run, claim_ref, NO_DRAFT, trail, code, error, latency_ms)
    else:
        _log(logging.WARNING, "run_was_closed", run, claim_ref, audit=trail, reason=code)
    return True


def _store_end(
    database_path: Path,
    run: RunContext,
    code: str,
    progress: _Progress,
    deadline: float,
    audited: bool,
    kept: bool,
) -> bool:
    """End the running row. False if the recovery had closed it: then only new facts are added."""
    ended_at, latency_ms = progress.ended or (None, None)
    with run_transaction(database_path, deadline) as connection:
        try:
            if progress.unsaved:
                _store_attempt(connection, run, progress.unsaved, audited=audited)
            if progress.unrecorded_tool:
                save_unrecorded_tool(connection, run, progress.unrecorded_tool)
            finish_run(
                connection,
                run,
                failure_code=code,
                tool_executions=progress.executions,
                now=ended_at,
                latency_ms=latency_ms,
                audit=audited,
                written_later=kept,
            )
            return True
        except RunRefused:
            pass
        lasting = (ToolFailure.AUDIT_FAILED, ToolFailure.SECURITY_STOP)
        with suppress(RunRefused):  # nothing new, or not a run that was given up
            amend_closed_run(
                connection,
                run,
                attempt=progress.unsaved,
                unrecorded_tool=progress.unrecorded_tool,
                # A kept end is the request's own, so its reason is known.
                failure_code=code if code in lasting or progress.ended else "",
                tool_executions=progress.executions,
                ended=progress.ended,
            )
            if audited:
                record_missing(connection, run)
        return False


# Ends that the database did not take in time, by database and run ID. This process only.
_UNSTORED: dict[tuple[str, str], tuple[RunContext, str, str, str, _Progress]] = {}


def _store_kept_ends(database_path: Path) -> None:
    """Store the ends that had to wait, before a new run starts. It stops at the first failure.

    One that another thread is working on is left to it.
    """
    for key, (*_, progress) in list(_UNSTORED.items()):
        if key[0] != str(database_path) or not progress.lock.acquire(blocking=False):
            continue
        try:
            kept = _UNSTORED.pop(key, None)
            deadline = time.monotonic() + LOCK_WAIT_MS / 1000
            if kept and not _end_without_draft(database_path, *kept, deadline=deadline):
                return
        finally:
            progress.lock.release()


def _known_use(progress: _Progress) -> dict[str, object]:
    """What a call returned, for the technical log, while nothing else holds it."""
    if progress.unsaved is None:
        return {}
    number, result, _ = progress.unsaved
    tokens_in, tokens_out = result.reported_units
    return {
        "attempt": number,
        "status": result.fallback_reason or "ok",
        "input_tokens": tokens_in,
        "output_tokens": tokens_out,
    }


def _recover(database_path: Path, deadline: float | None = None, **which: str) -> bool:
    """Write missing audit records now. False if some are still missing; it never raises."""
    try:
        result = recover_audit(database_path, deadline=deadline, **which)
    except Exception as exc:  # noqa: BLE001 - tried again at the next run and the next start
        logger.warning("next_request event=audit_recovery_failed error=%s", type(exc).__name__)
        return False
    log_recovery(result)
    return not result.pending


def _latency_ms(run: RunContext) -> int:
    return round((time.monotonic() - run.deadline + RUN_DEADLINE_SECONDS) * 1000)


def _log_end(
    level: int,
    run: RunContext,
    claim_ref: str,
    outcome: str,
    trail: str,
    code: str,
    error: str,
    latency_ms: int,
) -> None:
    """Only for an end that is stored. ``trail`` says whether its audit records are, too."""
    fields = {"outcome": outcome, "audit": trail, "latency_ms": latency_ms}
    _log(level, "run_ended", run, claim_ref, **fields, reason=code, error=error)


def _log(level: int, event: str, run: RunContext, claim_ref: str, **fields: object) -> None:
    """Run ID, claim pseudonym, fixed codes and numbers; of an error its type only."""
    text = " ".join(f"{name}={value}" for name, value in fields.items())
    logger.log(
        level, "next_request event=%s run=%s claim=%s %s", event, run.run_id, claim_ref, text
    )
