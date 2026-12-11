# JV-05 AI answers on the claim page, distinguishable at a glance

| Field | Value |
|---|---|
| Priority | P1 |
| Estimate | 3-4h |
| Depends on | JV-02, JV-03, JV-04 |
| Status | Done (merged to `dev`; browser check passed) |
| Client approval | Approved 2026-12-10 (email) |

## User story

As a supervisor, I want to ask three preset questions about a claim and get cited AI answers. I also want to tell instantly whether I am reading AI text or recorded facts only.

## Acceptance criteria

1. When a model provider is configured, the brief shows a "Generate AI answers" button.
   - It submits a POST to `/claims/{claim_number}/brief`, with a CSRF token and a server-side `view_claim` check.
   - Loading the page never calls the model.
2. The three preset questions are:
   - What evidence is on file, and what does it say?
   - What is missing, unverified or conflicting?
   - What coverage was recorded when the claim was opened?

   There is no free-text input.
3. **AI state**: a separate bordered panel with the text badge "AI-generated draft: check cited evidence", the model, the prompt version and the time. Every statement links to its evidence. The panel is distinguishable without relying on colour.
4. **Fallback state** (not configured, connection failed, timed out or another error): the text below appears exactly, followed by a short reason, with no AI badge.

   > AI summary unavailable. Showing recorded information only. No AI summary was generated. AI-based conflict checking was not performed.
5. **Withheld state** (output guard rejection): the text below appears, with no AI text and no AI badge.

   > AI summary withheld: the response did not pass safety checks. Showing recorded information only.
6. The recorded-facts section from JV-02 is identical in all three states.
7. The POST writes nothing and stores nothing.
   - Row counts in `claims`, `evidence`, `claim_events`, `audit_log` and `payment_instructions` are unchanged.
   - With no role cookie it returns 401.
   - With an invalid CSRF token it returns 403.
8. Fake-gateway tests:
   - for JVM-CL-250902, a correct "not migrated" answer is displayed;
   - an answer containing "$365,000" is withheld.
9. The claim page line "Automation may advise later." is reworded to say that the brief informs and never decides.
10. All existing tests pass unchanged.

## Technical references

- Route patterns: `claim_detail()` and the mutation routes in [app/routes/web.py](../../app/routes/web.py). Extract a shared context helper so GET and POST render the same page.
- Authorization and CSRF: `require_permission()` and `verify_csrf()` in [app/auth.py](../../app/auth.py).
- Template: [claim_detail.html](../../app/templates/claim_detail.html) plus `_claim_brief.html` from JV-02.
- Styles: [app/static/css/app.css](../../app/static/css/app.css).
- New test file: `tests/test_claim_brief_page.py`. Reuse `choose_role` and `csrf_from` from [tests/conftest.py](../../tests/conftest.py).

## Definition of Done

The shared [Definition of Done](README.md#definition-of-done-every-ticket) applies. In addition, all three states are checked once in the browser.
