"""Logging for the policy-wording and claim routes (T3 AC10; review P02, P03; NR-08).

- ``uvicorn.access`` records for the policy routes show the route template, never the
  claim number, document id or passage id from the path (``redact_policy_path``).
- Records for every other claim page and claim API path show a template without the claim
  number or the query, which can hold a search text or a message (``redact_claim_path``).
  Only the log line changes. All other routes keep the access log exactly as before.
- ``loss_desk.policy_search`` and ``loss_desk.next_request`` write at INFO, so their
  metadata-only records appear in a normal run. Their own handler writes only when the
  root logger has no handler (the default under uvicorn); otherwise the root handlers
  write it. Either way each record is written once.
"""

from __future__ import annotations

import logging
import re
import sys

POLICY_LOGGER = "loss_desk.policy_search"
NEXT_REQUEST_LOGGER = "loss_desk.next_request"
_POLICY_PATH = re.compile(
    r"^/claims/[^/?#]+/(?:policy-wording|policy-documents/[^/?#]+/passages/[^/?#]+)"
)


def redact_policy_path(path: str) -> str:
    """The route template for a policy path; any other path unchanged."""
    if not isinstance(path, str) or not _POLICY_PATH.match(path):
        return path
    if "/policy-wording" in path.split("?", 1)[0]:
        return "/claims/{claim}/policy-wording"
    return "/claims/{claim}/policy-documents/{doc_id}/passages/{passage_id}"


# The claim routes' last path segment, shown as it is. Anything else could be any text.
_CLAIM_ACTIONS = frozenset(
    {"brief", "evidence", "transition", "decision", "next-request", "retrieval"}
)
_REVIEW_ACTIONS = frozenset({"approve", "reject"})  # of one next-request run (NR-09)


def redact_claim_path(path: str) -> str:
    """The route template for a claim page, claim list or claim API path, without its query.

    Any other path is returned unchanged. The case and repeated slashes do not matter: such
    a request finds no page, but its log line would still hold the claim number.
    """
    if not isinstance(path, str):
        return path
    parts = [part for part in re.split(r"[?#]", path, maxsplit=1)[0].split("/") if part]
    if [part.lower() for part in parts[:1]] == ["claims"]:
        shown, rest = "/claims", parts[1:]
    elif [part.lower() for part in parts[:2]] == ["api", "claims"]:
        shown, rest = "/api/claims", parts[2:]
    else:
        return path
    if not rest or (shown == "/claims" and rest == ["new"]):
        return "/".join((shown, *rest))
    if len(rest) == 1:
        return f"{shown}/{{claim}}"
    if len(rest) == 4 and rest[1] == "next-request" and rest[3] in _REVIEW_ACTIONS:
        return f"{shown}/{{claim}}/next-request/{{run}}/{rest[3]}"
    known = len(rest) == 2 and rest[1] in _CLAIM_ACTIONS
    return f"{shown}/{{claim}}/{rest[1] if known else '{other}'}"


class PolicyPathFilter(logging.Filter):
    """Rewrites the path argument of uvicorn access records for policy and claim routes."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3:
            redacted = redact_policy_path(args[2])  # type: ignore[arg-type]
            if redacted is args[2]:
                redacted = redact_claim_path(args[2])  # type: ignore[arg-type]
            if redacted is not args[2]:
                record.args = (*args[:2], redacted, *args[3:])
        return True


class _PolicyHandler(logging.StreamHandler):
    """Writes records only when no root handler will (no second copy)."""

    def emit(self, record: logging.LogRecord) -> None:
        if logging.getLogger().handlers:
            return  # the record propagates to the root handlers, which write it
        self.stream = sys.stderr  # the current stream, not the one at start-up
        super().emit(record)


def configure_policy_logging() -> None:
    """Idempotent: safe to call for every app created in a process."""
    access = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, PolicyPathFilter) for f in access.filters):
        access.addFilter(PolicyPathFilter())
    for name in (POLICY_LOGGER, NEXT_REQUEST_LOGGER):
        logger = logging.getLogger(name)
        if logger.level == logging.NOTSET or logger.level > logging.INFO:
            logger.setLevel(logging.INFO)
        if not any(isinstance(h, _PolicyHandler) for h in logger.handlers):
            handler = _PolicyHandler()
            handler.setFormatter(logging.Formatter("%(levelname)s:     %(name)s %(message)s"))
            logger.addHandler(handler)
