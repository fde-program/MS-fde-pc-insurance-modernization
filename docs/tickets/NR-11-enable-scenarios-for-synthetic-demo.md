# NR-11 Enable approved request scenarios for synthetic demo

| Field | Value |
|---|---|
| Priority | P1 |
| Estimate | 2-3h |
| Depends on | NR-08, NR-09; written activation approval for each line |
| Blocks | Nothing |
| Status | Ticket approved. Built and merged to `dev` (PR 31); independent review passed. A, B1 and B2 activated for the synthetic demo in a separate change, not merged; its independent review passed |
| Client approval | **Ticket approved 2026-12-23 by Luis Ortega, Claims Manager, by email** ([approval record](README.md#week-3-approval-record)). **The activation of A, B1 and B2 for the synthetic demo is approved, each dated 2026-12-23** and confirmed in writing on the program platform on 2026-12-24, 09:16 ([table below](#individual-demo-activation-approval--2026-12-23)); code and pull request approval are separate |

Requirements: W3-CR2, W3-CR6, W3-CR25, W3-CR26, W3-CR27. Design: [decision table 0.4, part 3](../week-03/decision-table.md#3-scenarios-a-and-b-business-agreement-confirmed-not-switched-on).

## User story

As the claims manager, I want to see the three agreed requests work from selection to approval or rejection on synthetic claims, so that I can judge them before anyone decides on operational use.

## Who it helps and what changes

- **Claims manager:** sees the exact agreed wording in use, with the human approval step, without touching a real claim or customer.
- **Claims operations director:** the demo can show the adjuster's view, approval and rejection live.
- **Adjusters:** nothing changes in the normal application. Every request there still says "Pending approval".

## Individual demo activation approval — 2026-12-23

Date submitted for approval: 2026-12-23
Approver: Luis Ortega, Claims Manager
Scope: Isolated synthetic demonstration only.
Reference: Decision Table v0.4, Part 3.

| Line | Scenario | Business agreement | Demo activation | Approval date |
|---|---|---|---|---|
| A | Internal driver statement verification follow-up | Confirmed | Approved | 2026-12-23 |
| B1 | Customer statement request | Confirmed | Approved | 2026-12-23 |
| B2 | Customer repair estimate request | Confirmed | Approved | 2026-12-23 |

Each line requires an explicit, individually dated
activation approval from the claims manager.

Only individually approved lines may be enabled through
a separate reviewed implementation change.

All activations are restricted to the isolated synthetic
demo environment using the exact agreed wording.

The following restrictions remain in effect:

- The normal application's approved set remains empty.
- Part 4 remains disabled.
- Neither customer document is mandatory or preselected.
- Human approval is required for every draft.
- Rejection requires a written reason.
- Nothing is sent automatically.
- No claim status changes.
- Operational activation remains outside this approval.

## What changes when a line is enabled

Only in the demo, and only for the claim's assigned adjuster:

| Line | Exact agreed wording | What the adjuster can do |
|---|---|---|
| A, internal follow-up | "Please review the driver statement already on file and record the verification outcome." | Prepare this follow-up for the evidence reviewer, when exactly one driver statement on file is waiting for verification |
| B1, customer request | "Please send us a statement describing what happened. Thank you." | Select Statement and prepare this draft |
| B2, customer request | "Please send us a repair estimate for the damage. Thank you." | Select Repair estimate and prepare this draft |

The adjuster then approves the draft, or rejects it with a reason. Nothing is sent and the claim status does not change.

## Scope

In: a separate demo start command that builds its own synthetic database and runs the existing application with the approved lines enabled; a "Synthetic demo" label on every page; the demo instructions.

Out: operational activation; any change to the wording or rules of decision table 0.4; [part 4](../week-03/decision-table.md#4-not-approved-switched-off), which stays disabled; automatic sending; claim status changes; real data; any change to the draft, review, access or audit rules of NR-03 to NR-09.

## How the demo stays separate

- **Off by default.** The normal application's approved list (`APPROVED_LINES`) stays empty. No setting, form or web address can enable a line there; only the demo command does.
- **Its own database.** The demo command creates a database in its own folder and marks it as a demo database. Lines cannot be enabled on a database without that mark.
- **No overwriting.** If a file already exists at the demo location, the command replaces it only when it carries the demo mark. Otherwise it stops and leaves the file as it is.

Limits: these checks prevent accidental or configured operational use, not a deliberate code change, which needs review. The software cannot recognise real data typed in by hand, so presenters enter synthetic text only.

## Acceptance criteria

**Activation**

1. The demo enables only the lines whose activation approval is recorded above. A line that is not approved shows "Pending approval", and a submitted request for it is refused with no draft and no charge, while approved lines work.
2. In the normal application all three lines stay "Pending approval" and every submission is refused, whatever environment variables are set and even when it opens the demo database. `APPROVED_LINES` is empty.
3. Only A, B1 and B2 can be enabled. No part 4 rule or wording can be.

**Requests**

4. Each draft equals its line's wording above, character for character.
5. A is offered only when exactly one driver statement is waiting for verification, and is addressed to the evidence reviewer. B1 and B2 need the adjuster's selection; neither is preselected or recommended, and the evidence on file is shown first.
6. Claims that are ready for decision, approved, denied or in manual review offer no request.

**Human control, access and audit**

7. Selecting a document never approves a draft. Approval is a separate action, and rejection requires a written reason. Neither sends anything or changes the claim status.
8. Only the claim's assigned adjuster can prepare, see, approve or reject a draft. A request by anyone else is refused without claim data and recorded.
9. The preparation and the approval or rejection of each draft are recorded in the business audit, without the draft text or the rejection reason. Technical logs hold no claim number.
10. On a partner claim with a possible intake conflict, the warning is shown and approval needs the intake confirmation.

**Synthetic data**

11. The demo starts with only the synthetic seed claims and the recorded synthetic partner submissions. Every page says "Synthetic demo" and that nothing is sent.
12. The demo command never reads, changes or deletes the working database or its files, even when the application's settings point to them.
13. If a file without the demo mark exists at the demo location, including a copy of the working database or an unreadable file, the command stops with a clear message and the file is unchanged.

## Failure scenarios

A line without activation approval; lines enabled on a database without the demo mark; an unmarked file at the demo location; the demo database opened by the normal application; a forged submission; the AI unavailable (a plain message and the recorded facts, no draft).

## Testing

Automated tests in new files, with each line enabled alone and all three together; before-and-after comparison of the claim, the payment outbox and any file that must not change. Existing tests pass without modification, including those that require `APPROVED_LINES` to be empty. Tests use no network and no credentials.

## Technical references

[next_request_rules.py](../../app/modernization/next_request_rules.py) (`APPROVED_LINES`, `check_selection`), [next_request_preview.py](../../scripts/next_request_preview.py) (existing isolated demo pattern), [config.py](../../app/config.py), [db.py](../../app/db.py).

## Definition of Done

The shared [Definition of Done](README.md#definition-of-done-every-ticket) applies. Work starts only after this ticket's approval is recorded, and a line is enabled only after its own activation approval is recorded with its date.

## Implementation notes

They describe how the ticket was built. The acceptance criteria are unchanged.

- **A, B1 and B2 are on, in the demo only.** `ACTIVATED_LINES` in [synthetic_demo.py](../../scripts/synthetic_demo.py) holds each line with its approval date from the [approval table](#individual-demo-activation-approval--2026-12-23). A test compares the two. To switch a line off again, change both in one reviewed change: "Pending" and no date in the table, and no entry in the list.
- **Two conditions, checked together.** The demo command hands its lines to the application in `Settings.demo_lines`, which no environment variable can set. They count only on a database with the demo mark. The mark is read again with every check of a selection: on the page, at the start of a run, before each model attempt, when the draft is saved and at the review. `APPROVED_LINES` and the rules are unchanged, and `check_selection` is still the only gate.
- **A draft made in the demo cannot be approved in the normal application,** also when that opens the demo database: there it counts as out of date.
- **Files.** The mark is a row in the existing `app_meta` table, so there is no schema change. Before the command opens or deletes anything, it compares the real places of its files with the working files (the configured and the default ones) and stops on any overlap. It also stops on links, Windows junctions and files with a second name. Only the marked database itself is ever deleted: a SQLite journal, WAL or SHM file beside it stops the command, because nothing shows who owns it.
- **Every error page is labelled.** In the demo, a form with missing fields and an unexpected error give a page with the label, a fixed message and the usual status (422, 500). The normal application and the `/api` addresses answer as before. `/api/docs` and `/openapi.json` are switched off in the demo, because they cannot carry the label.
- **Claim Brief answers are off in the demo;** the recorded facts stay. Their log line holds the claim number (criterion 9), and their cost is not in the next-request ledger. The normal application is unchanged.
- **The recorded partner submissions are checked at every start.** With any other result the command stops.
- **Demo costs are per start.** Each start resets the claim budgets and recorded charges, so they are not a total over several demos.
- **Tested** with every combination of lines, switched on by the test only, and a scripted model. No live model call was made for this ticket.
