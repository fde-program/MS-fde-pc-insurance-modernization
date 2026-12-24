"""Helpers for the draft panel and review tests (NR-09): a saved draft, the panel, a review."""

from __future__ import annotations

import re

from app.auth import csrf_token
from tests.next_request_access_support import FIRST_ADJUSTER
from tests.next_request_draft_support import ANSWERS, DRIVER_CLAIM, begin, complete, execute, runs
from tests.next_request_fakes import reply, text_block

SECRET = "test-only-secret"  # noqa: S105
PANEL_RE = re.compile(r'<section class="next-request".*?</section>', re.S)


def make_draft(path, claim_number=DRIVER_CLAIM, line_id="B1", actor_id=FIRST_ADJUSTER) -> str:
    """A draft saved by the real run with a scripted model. The line must be switched on."""
    run = begin(path, claim_number, line_id, actor_id)
    code, _ = complete(path, run, reply(text_block(ANSWERS[line_id])))
    assert code == ""
    return run.run_id


def make_failed_run(path, *script, line_id="B1") -> tuple[str, str]:
    """A run that ended without a draft: its ID and its failure code."""
    run = begin(path, DRIVER_CLAIM, line_id)
    code, _ = complete(path, run, *script)
    assert code
    return run.run_id, code


def set_run(path, run_id, **values) -> None:
    names = ", ".join(f"{name} = ?" for name in values)
    execute(
        path,
        f"UPDATE next_request_runs SET {names} WHERE run_id = ?",  # noqa: S608
        *values.values(),
        run_id,
    )


def stored_run(path, run_id) -> dict:
    [run] = [item for item in runs(path) if item["run_id"] == run_id]
    return run


def panel(client, claim_number=DRIVER_CLAIM) -> str:
    response = client.get(f"/claims/{claim_number}")
    assert response.status_code == 200
    found = PANEL_RE.search(response.text)
    return found.group(0) if found else ""


def words(html: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


def post_review(
    client, run_id, action, claim_number=DRIVER_CLAIM, *, token_of=FIRST_ADJUSTER, **fields
):
    data = {"csrf": csrf_token(SECRET, token_of), **fields}
    url = f"/claims/{claim_number}/next-request/{run_id}/{action}"
    return client.post(url, data=data, follow_redirects=False)
