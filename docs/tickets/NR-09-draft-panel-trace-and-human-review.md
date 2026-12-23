# NR-09 Draft panel, execution trace and human approval or rejection

| Field | Value |
|---|---|
| Priority | P1 |
| Estimate | 5-6h |
| Depends on | NR-06, NR-08 |
| Blocks | NR-10 |
| Status | Revised for decision table version 0.4 (criterion 2); not started |
| Client approval | Approved 2026-12-22 on the program platform (claims manager). The approve and reject workflow is confirmed (2026-12-22). **The revision for decision table 0.4 approved 2026-12-23, 10:48, on the program platform (claims manager)**; changes after the first approval are listed [separately](README.md#week-3-clarifications-after-the-reviewed-version) |

Requirements: W3-CR2, W3-CR3, W3-CR6, W3-CR13, W3-CR16. Design: [architecture section 10](../week-03/architecture.md#10-user-interface), [security section 1](../week-03/security-privacy.md#1-access-control).

## Who it helps and what changes

- **Adjusters:** they see the AI draft clearly marked as a suggestion that has not been sent, why it was drafted, and every step the assistant took; they approve it or reject it with a reason, and are told that nothing was sent and the claim status did not change.
- **Claims manager:** the approval step and required rejection reason exist and are recorded.
- **Claims operations director:** what the assistant looked at is visible for each draft (through the adjuster's view and an authorized demonstration).

## Scope

In: the remaining four panel states (in progress; no AI draft, with one message per reason, including the distinct security-stop message; draft; reviewed: approved, rejected, expired or replaced); the stored explanation snapshot shown as "why"; the execution trace by run ID; `POST .../next-request/{run}/approve` and `.../reject` with one review transaction; the intake confirmation on approve; protection against duplicates and stale drafts.

Out: editing, sending, templates, claim status changes; a director view (pending decision).

## Acceptance criteria

1. The five panel states in [architecture section 10](../week-03/architecture.md#10-user-interface) (the rule-result state comes from NR-04) render with one shared message component, existing styles, `role="status"` messages, keyboard-operable controls, and a trace that collapses to labelled rows on narrow screens. The in-progress text says it can take up to 45 seconds.
2. A customer draft (B1, B2) shows the badge "AI-drafted request - not sent - recipient not confirmed"; an internal follow-up (A) shows "AI-drafted internal follow-up for the evidence reviewer - not sent". Both show the server-rendered note (escaped), and the "why" from the stored snapshot, visually separate from recorded facts; customer request and internal steps are separate.
3. The trace shows the run ID and one row per tool execution and model attempt (step, action, authorization with reason, status, time) and totals (tool executions, attempts, tokens, estimated cost, total time).
4. Panel, trace, approve and reject are available only to the assigned adjuster through the NR-03 boundary; route tests over every role and the second adjuster return no draft, reason or trace.
5. Review is one transaction that checks: actor boundary; the run belongs to this claim; status `DRAFT`; under 7 days (computed from the run time; no expiry job); fingerprint unchanged. Approve also requires "I reviewed the partner intake" when the flag is raised; reject does not.
6. Reject requires a reason that is non-blank after normalization and after the Week 1 scrubber, at most 500 characters; the scrubbed text is stored.
7. Approve and reject never change claim status, send anything or write the outbox; tests compare the claim row and outbox before and after.
8. Refusals (stale, expired, already reviewed, other claim's run, access lost, intake not confirmed) change nothing and write `next_request.review_refused`; successes write `next_request.approved` or `.rejected` without the reason text. A rejection writes `next_request.rejected` in the same transaction that sets the run to `REJECTED`, with the actor ID from the server session, UTC timestamp, claim number, run ID and "reason recorded". The scrubbed reason is stored on that run and found by run ID until it is deleted after 90 days (working assumption); the audit record stays. If the audit write fails, the rejection is not saved. A test checks every field and the link to the reason.
9. Buttons disable on submit; a double submit gives one result.
10. A browser check on a narrow and a wide window is recorded for the draft, rejected and security-stop states.

## Failure scenarios

Stale draft; expired draft; run ID from another claim; reassignment before review; double submit; blank or whitespace reason; reason that scrubs to nothing; missing intake confirmation; markup in the reason; audit write failure on rejection.

## Testing

Route and template tests per state and role; review transaction tests for each refusal; claim and outbox comparison; the recorded browser check.

## Integration notes from the NR-06 review

They detail criterion 5, which is unchanged.

- **Approve** needs the intake confirmation when the flag is raised, checked on the server with the flag read in the review transaction. **Reject** works without it.
- **Every new panel state** keeps the rule from NR-06: when a step can wait for a database lock, the access that holds afterwards decides whether anything of the assistant is shown.

## Technical references

[claim_detail.html](../../app/templates/claim_detail.html), [app.js](../../app/static/js/app.js) (`data-progressive-form`), [app/routes/web.py](../../app/routes/web.py), [claim_brief_model.py](../../app/modernization/claim_brief_model.py) (scrubber).

## Definition of Done

The shared [Definition of Done](README.md#definition-of-done-every-ticket) applies.
