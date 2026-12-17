"""Logging for the policy-wording routes (T3 AC10; review P02, P03).

- ``uvicorn.access`` records for the policy routes show the route template, never the
  claim number, document id or passage id from the path. Other routes keep the access
  log exactly as before (Week 1 unchanged).
- ``loss_desk.policy_search`` writes at INFO, so the one metadata-only record per
  question appears in a normal run. Its own handler writes only when the root logger
  has no handler (the default under uvicorn); otherwise the root handlers write it.
  Either way each record is written once.
"""

from __future__ import annotations

import logging
import re
import sys

POLICY_LOGGER = "loss_desk.policy_search"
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


class PolicyPathFilter(logging.Filter):
    """Rewrites the path argument of uvicorn access records for the policy routes."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3:
            redacted = redact_policy_path(args[2])  # type: ignore[arg-type]
            if redacted is not args[2]:
                record.args = (*args[:2], redacted, *args[3:])
        return True


class _PolicyHandler(logging.StreamHandler):
    """Writes policy records only when no root handler will (no second copy)."""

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
    logger = logging.getLogger(POLICY_LOGGER)
    if logger.level == logging.NOTSET or logger.level > logging.INFO:
        logger.setLevel(logging.INFO)
    if not any(isinstance(h, _PolicyHandler) for h in logger.handlers):
        handler = _PolicyHandler()
        handler.setFormatter(logging.Formatter("%(levelname)s:     %(name)s %(message)s"))
        logger.addHandler(handler)
