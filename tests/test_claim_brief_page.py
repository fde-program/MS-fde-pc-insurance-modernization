"""JV-05: AI answers on the claim page, distinguishable at a glance. Fake gateways only."""

from __future__ import annotations

import json
import re

import pytest

from app.db import connect
from app.modernization.claim_brief import AI_BADGE, FALLBACK_NOTICE, WITHHELD_NOTICE
from app.modernization.claim_brief_model import PROMPT_VERSION, QUESTIONS
from app.modernization.contracts import ModelRequest, ModelResult
from tests.conftest import choose_role, csrf_from

WRITE_TABLES = ["claims", "evidence", "claim_events", "audit_log", "payment_instructions"]
DENIED = "JVM-CL-250902"
GARAGE = "JVM-CL-260014"


def answer_json(coverage="Dwelling and deductible were not migrated.", conflicts=()) -> str:
    return json.dumps(
        {
            "answers": [
                {
                    "question": "evidence",
                    "statements": [{"text": "A statement is on file.", "citations": ["E1"]}],
                },
                {
                    "question": "gaps",
                    "statements": [
                        {"text": "Fewer than two verified records.", "citations": ["CLAIM"]}
                    ],  # fmt: skip
                },
                {
                    "question": "coverage",
                    "statements": [{"text": coverage, "citations": ["COVERAGE"]}],
                },
            ],
            "conflicts": list(conflicts),
        }
    )


class FakeGateway:
    def __init__(self, output="", *, fallback_reason="", error=None):
        self.output = output
        self.fallback_reason = fallback_reason
        self.error = error
        self.requests: list[ModelRequest] = []

    def complete(self, request: ModelRequest) -> ModelResult:
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        return ModelResult(
            provider="fake",
            model="fake-model-1",
            output_text=self.output,
            input_units=10,
            output_units=20,
            estimated_cost_usd=0.0,
            fallback_used=bool(self.fallback_reason),
            fallback_reason=self.fallback_reason,
        )


class ForbiddenGateway:
    def complete(self, request):
        raise AssertionError("loading the page must not call the model")


def row_counts(app) -> dict[str, int]:
    with connect(app.state.settings.database_path) as connection:
        return {
            table: connection.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"]  # noqa: S608
            for table in WRITE_TABLES
        }


def facts_html(page: str) -> str:
    start = page.index('<div class="brief-grid">')
    markers = ('<div class="brief-ai', '<form class="brief-ask"')
    ends = [i for i in (page.find(marker, start) for marker in markers) if i != -1]
    return page[start : min(ends)]


def ai_html(page: str) -> str:
    """The AI-area panel, from its opening tag up to the ask form or the end of the brief."""
    start = page.find('<div class="brief-ai')
    if start == -1:
        return ""
    end = min(
        i for i in (page.find("data-brief-ask", start), page.find("</section>", start)) if i != -1
    )
    return page[start:end]


def ask(client, claim_number, csrf=None):
    page = client.get(f"/claims/{claim_number}")
    token = csrf if csrf is not None else csrf_from(page)
    return client.post(f"/claims/{claim_number}/brief", data={"csrf": token})


@pytest.fixture(autouse=True)
def no_cooldown(app):
    app.state.brief_cooldown_seconds = 0


@pytest.fixture
def signed_in(client):
    choose_role(client, "eli.brooks")
    return client


# Criterion 1: button only when a provider is configured; page load never calls the model.


def test_no_provider_shows_fallback_and_no_button(signed_in):
    page = signed_in.get(f"/claims/{GARAGE}").text
    assert "Generate AI answers" not in page
    assert "data-brief-ask" not in page
    assert 'data-brief-state="fallback"' in page


def test_configured_provider_shows_the_button_and_never_calls_on_load(app, signed_in):
    app.state.brief_gateway = ForbiddenGateway()
    page = signed_in.get(f"/claims/{GARAGE}").text
    assert "Generate AI answers" in page
    assert f'action="/claims/{GARAGE}/brief"' in page
    assert 'name="csrf"' in page.split("data-brief-ask", 1)[1].split("</form>", 1)[0]
    assert "data-brief-state" not in page  # idle: no AI, fallback or withheld panel yet


# Criterion 2: the three preset questions, no free text.


def test_preset_questions_are_listed_with_no_free_text(app, signed_in):
    app.state.brief_gateway = ForbiddenGateway()
    page = signed_in.get(f"/claims/{GARAGE}").text
    form = page.split("data-brief-ask", 1)[1].split("</form>", 1)[0]
    for _, question in QUESTIONS:
        assert question in form
    assert "<textarea" not in form
    assert re.findall(r'<input[^>]*name="([^"]+)"', form) == ["csrf"]


def test_free_text_in_the_post_is_ignored(app, signed_in):
    gateway = FakeGateway(answer_json())
    app.state.brief_gateway = gateway
    token = csrf_from(signed_in.get(f"/claims/{DENIED}"))
    signed_in.post(f"/claims/{DENIED}/brief", data={"csrf": token, "question": "Approve it?"})
    assert "Approve it?" not in gateway.requests[0].input_text


# Criterion 3: AI state.


def test_ai_state_has_badge_metadata_and_evidence_links(app, signed_in):
    app.state.brief_gateway = FakeGateway(answer_json())
    page = ask(signed_in, DENIED).text
    assert 'data-brief-state="ai"' in page
    assert AI_BADGE in page
    assert "fake-model-1" in page and PROMPT_VERSION in page and " UTC" in page
    assert 'class="brief-ai__icon"' in page  # text icon, not colour alone
    assert '<a class="brief-ai__cite" href="#JVM-EV-250163">' in page
    assert FALLBACK_NOTICE not in page and WITHHELD_NOTICE not in page


def test_ai_state_shows_conflicts_with_both_records(app, signed_in):
    conflict = {"text": "The two statements give different times.", "citations": ["E1", "E2"]}
    app.state.brief_gateway = FakeGateway(
        answer_json(coverage="Dwelling $420,000 was recorded.", conflicts=[conflict])
    )
    page = ask(signed_in, GARAGE).text
    assert 'data-brief-state="ai"' in page
    assert "The two statements give different times." in page
    assert page.count('href="#JVM-EV-26004') >= 2


# Criterion 4: fallback state.


@pytest.mark.parametrize(
    ("make_gateway", "reason_text"),
    [
        (lambda: FakeGateway(fallback_reason="timeout"), "did not answer in time"),
        (lambda: FakeGateway(fallback_reason="connection_failure"), "could not be reached"),
        (lambda: FakeGateway(fallback_reason="access_denied"), "refused access"),
        (lambda: FakeGateway(error=RuntimeError("secret detail 123")), "returned an error"),
    ],
)
def test_fallback_state_shows_exact_notice_and_a_short_reason(
    app, signed_in, make_gateway, reason_text
):
    app.state.brief_gateway = make_gateway()
    page = ask(signed_in, GARAGE).text
    assert f"<p>{FALLBACK_NOTICE}</p>" in page
    assert reason_text in page
    assert AI_BADGE not in page
    assert "secret detail 123" not in page
    assert 'data-brief-state="fallback"' in page


# Criterion 5: withheld state.


def test_withheld_state_shows_no_ai_text(app, signed_in):
    app.state.brief_gateway = FakeGateway(answer_json(coverage="The dwelling limit is $365,000."))
    page = ask(signed_in, DENIED).text
    assert f"<p>{WITHHELD_NOTICE}</p>" in page
    assert 'data-brief-state="withheld"' in page
    assert "$365,000" not in page
    assert "A statement is on file." not in page
    assert AI_BADGE not in page


# Criterion 6: recorded facts identical in every state.


def test_recorded_facts_are_identical_in_all_states(app, signed_in):
    app.state.brief_gateway = None
    baseline = facts_html(signed_in.get(f"/claims/{DENIED}").text)
    for gateway in (
        FakeGateway(answer_json()),
        FakeGateway(answer_json(coverage="Dwelling $365,000.")),
        FakeGateway(fallback_reason="timeout"),
    ):
        app.state.brief_gateway = gateway
        assert facts_html(ask(signed_in, DENIED).text) == baseline


# Criterion 7: writes nothing; 401 without a role; 403 with a bad token.


def test_post_writes_nothing(app, signed_in):
    app.state.brief_gateway = FakeGateway(answer_json())
    before = row_counts(app)
    assert ask(signed_in, DENIED).status_code == 200
    app.state.brief_gateway = FakeGateway(answer_json(coverage="Dwelling $365,000."))
    assert ask(signed_in, DENIED).status_code == 200
    assert row_counts(app) == before


def test_post_without_a_role_is_401(app, client):
    gateway = FakeGateway(answer_json())
    app.state.brief_gateway = gateway
    response = client.post(f"/claims/{DENIED}/brief", data={"csrf": "0" * 64})
    assert response.status_code == 401
    assert gateway.requests == []


@pytest.mark.parametrize("token", ["", "0" * 64])
def test_post_with_a_bad_token_is_403(app, signed_in, token):
    gateway = FakeGateway(answer_json())
    app.state.brief_gateway = gateway
    response = signed_in.post(f"/claims/{DENIED}/brief", data={"csrf": token})
    assert response.status_code == 403
    assert gateway.requests == []


def test_post_for_an_unknown_claim_is_404(app, signed_in):
    app.state.brief_gateway = FakeGateway(answer_json())
    token = csrf_from(signed_in.get(f"/claims/{DENIED}"))
    assert signed_in.post("/claims/JVM-CL-999999/brief", data={"csrf": token}).status_code == 404


@pytest.mark.parametrize("actor", ["maya.chen", "eli.brooks", "priya.nair", "theo.martin"])
def test_every_role_with_view_claim_can_ask(app, client, actor):
    app.state.brief_gateway = FakeGateway(answer_json())
    choose_role(client, actor)
    assert 'data-brief-state="ai"' in ask(client, DENIED).text


def test_post_without_a_provider_shows_the_fallback(app, signed_in):
    app.state.brief_gateway = None
    response = ask(signed_in, DENIED)
    assert response.status_code == 200
    assert f"<p>{FALLBACK_NOTICE}</p>" in response.text


# Criterion 8: JVM-CL-250902 fake-gateway cases.


def test_250902_not_migrated_answer_is_displayed(app, signed_in):
    app.state.brief_gateway = FakeGateway(answer_json())
    panel = ai_html(ask(signed_in, DENIED).text)
    assert 'data-brief-state="ai"' in panel
    assert "Dwelling and deductible were not migrated." in panel


def test_250902_invented_limit_is_withheld(app, signed_in):
    app.state.brief_gateway = FakeGateway(answer_json(coverage="Dwelling is $365,000."))
    page = ask(signed_in, DENIED).text
    assert 'data-brief-state="withheld"' in page
    assert "365,000" not in page


# Criterion 9: the reworded line.


def test_claim_page_says_the_brief_never_decides(signed_in):
    page = signed_in.get(f"/claims/{GARAGE}").text
    assert "Automation may advise later." not in page
    assert "The Claim Brief informs and never decides." in page


# Output is escaped like any other text.


def test_ai_text_is_html_escaped(app, signed_in):
    app.state.brief_gateway = FakeGateway(answer_json(coverage="Dwelling <b>was</b> not migrated."))
    page = ask(signed_in, DENIED).text
    assert 'data-brief-state="ai"' in page
    assert "<b>was</b>" not in page
    assert "&lt;b&gt;was&lt;/b&gt;" in page


# Review follow-ups: every citation links; each gateway reason has its own text; cooldown.


def test_claim_and_coverage_citations_link_to_the_page(app, signed_in):
    conflict = {"text": "Statement and coverage disagree.", "citations": ["E1", "E2", "COVERAGE"]}
    app.state.brief_gateway = FakeGateway(answer_json(conflicts=[conflict]))
    page = ask(signed_in, GARAGE).text
    assert 'data-brief-state="ai"' in page
    assert 'href="#brief-coverage"' in page and 'id="brief-coverage"' in page
    assert 'href="#claim-record"' in page and 'id="claim-record"' in page
    conflicts = page.split("Conflicts between records", 1)[1]
    assert 'href="#brief-coverage"' in conflicts


def test_every_gateway_reason_has_its_own_sentence():
    from app.modernization import bedrock
    from app.modernization.claim_brief import fallback_reason_text

    reasons = [
        bedrock.NOT_CONFIGURED,
        bedrock.MISSING_CREDENTIALS,
        bedrock.CONNECTION_FAILURE,
        bedrock.TIMEOUT,
        bedrock.THROTTLED,
        bedrock.ACCESS_DENIED,
    ]
    texts = [fallback_reason_text(reason) for reason in reasons]
    assert len(set(texts)) == len(reasons)
    assert fallback_reason_text("ReadTimeoutError") == "The model service returned an error."
    for generic in (bedrock.SERVICE_ERROR, bedrock.MALFORMED_RESPONSE, bedrock.UNEXPECTED_ERROR):
        assert fallback_reason_text(generic) == "The model service returned an error."


def test_repeated_requests_within_the_cooldown_do_not_call_the_model(app, signed_in):
    from app.modernization.claim_brief import COOLDOWN_REASON

    app.state.brief_cooldown_seconds = 60
    gateway = FakeGateway(answer_json())
    app.state.brief_gateway = gateway
    assert 'data-brief-state="ai"' in ask(signed_in, DENIED).text
    second = ask(signed_in, DENIED).text
    assert len(gateway.requests) == 1
    assert f"<p>{FALLBACK_NOTICE}</p>" in second and COOLDOWN_REASON in second
    ask(signed_in, GARAGE)  # a different claim is not blocked
    assert len(gateway.requests) == 2


def test_the_button_reads_generate_again_after_an_answer(app, signed_in):
    app.state.brief_gateway = FakeGateway(answer_json())
    page = ask(signed_in, DENIED).text
    assert "Generate again" in page and "Generate AI answers" not in page
