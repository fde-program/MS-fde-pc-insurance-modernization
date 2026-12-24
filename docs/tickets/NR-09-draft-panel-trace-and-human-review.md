# NR-09 Draft panel, execution trace and human approval or rejection

| Field | Value |
|---|---|
| Priority | P1 |
| Estimate | 5-6h |
| Depends on | NR-06, NR-08 |
| Blocks | NR-10 |
| Status | Built, not merged; independent review pending |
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

## Implementation notes

They describe how the ticket was built. The acceptance criteria are unchanged.

- **Nothing is switched on.** `APPROVED_LINES` is empty, so the claim page looks as before, with "Pending approval" and no control. All states below were tested and viewed with the lines switched on in the test process only.
- **Panel:** `next_request_view.py` builds what is shown from the stored run and the audit records; `_next_request_run.html` renders it. "Prepare draft" appears only for a line that is switched on. The newest run is shown first, with an open draft also after a later failed attempt. Up to 10 earlier drafts are listed below the panel, without controls.
- **Not reviewable:** an expired or stale draft is still shown, with the reason and without controls.
- **"Why"** comes only from the snapshot stored at the start of the run. "Already on file" shows the records as they are now, so the two can differ.
- **Trace:** tool rows come from the audit records, model attempts from the run. A value that was not stored is shown as "Not recorded", never guessed. An attempt without a usage report is counted beside the tokens and the cost.
- **Abandoned run:** more than 90 s after its start, a run whose end was never stored is shown as the recovery will store it: tools counted from their audit records, total time "Not recorded", and the security message if a stop is on record. The panel and the recovery use the same function (`abandoned_end()`); the panel only reads.
- **Review:** `next_request_review.py` does all checks and both writes in one transaction. Like the save in NR-08, it also requires that the line is still switched on and offered.
- **Reason:** at most 500 characters as typed and as stored; invisible characters are removed before the scrubber runs. A reason that is only personal details counts as blank. A blank or too long reason is a form error with a message, not a recorded refusal, because criterion 8 does not list it.
- **Recorded refusals:** a replaced draft, or a run that never gave one, is recorded as `stale`. A run of another claim and an unknown run ID get the same answer as a claim without access, so the answer does not show whether the run exists. They, and lost access, write both `next_request.denied` and `next_request.review_refused`.
- **Audit failure:** a review is not saved without its record. A refusal stays a refusal if its record fails, and the technical log says so.

## Browser check (criterion 10)

2026-12-23, Chrome, local servers with temporary synthetic databases and a scripted model; the lines were switched on in those processes only. Widths: 1440 px (wide), 820 px (tablet) and 375 px (narrow). The screenshots are kept locally and are not part of the repository.

| State | Wide | Tablet | Narrow |
|---|---|---|---|
| Draft, with the intake confirmation and the trace open | Pass | Pass | Pass; trace as labelled rows |
| Rejected, with the reason | Pass | Pass | Pass |
| Security stop, with the trace open | Pass | Pass | Pass; trace as labelled rows |
| In progress, approved, expired, stale, failed attempt beside an open draft, earlier drafts, no model configured, nothing switched on | Pass | Pass | Pass |

Pass means: no horizontal scrolling and text contrast of at least 4.5 to 1, both measured by script. Also checked at 1440 px: preparing a draft with a model that takes 2 s disables every panel button and shows the progress message; a double submit of prepare, approve and reject each gave one result; the keyboard reaches the review controls in reading order; an empty reason is stopped by the form and a blank one by the server; no script errors.

## Backlog (deferred, not built)

| Item | Effect today | Proposed change |
|---|---|---|
| Run with unreadable details | The panel shows no review controls and says that the run cannot be reviewed, but a direct request to the server can still review it if only its stored attempts are damaged | Make the message and the server agree |
| Landing after a review | If a later attempt failed, the page jumps to that attempt after the review. The reviewed draft is under "Earlier drafts"; the result message is at the top of the page | Jump to the reviewed draft |

## Technical references

[claim_detail.html](../../app/templates/claim_detail.html), [app.js](../../app/static/js/app.js) (`data-progressive-form`), [app/routes/web.py](../../app/routes/web.py), [claim_brief_model.py](../../app/modernization/claim_brief_model.py) (scrubber).

## Definition of Done

The shared [Definition of Done](README.md#definition-of-done-every-ticket) applies.
