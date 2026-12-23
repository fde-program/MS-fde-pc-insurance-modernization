# NR-06 Partner-intake review flag

| Field | Value |
|---|---|
| Priority | P1 |
| Estimate | 2-3h |
| Depends on | NR-04, NR-05 |
| Blocks | NR-07, NR-09 |
| Status | Built, not merged; independent review passed |
| Client approval | Approved 2026-12-22 on the program platform (claims manager) |

Requirements: W3-CR4, W3-CR16. Design: [security section 6](../week-03/security-privacy.md#6-partner-intake-review-flag).

## Who it helps and what changes

- **Adjusters on overnight partner claims:** a banner says, with the reason in plain words, when the partner's intake record shows a later differing submission or cannot be trusted, so they check it before relying on it.
- **Client technical lead:** `conflict_count` is used only as a human-review signal, with every activation and reason recorded, and never changes claim status or decisions.

## Scope

In: a read-only flag function over `fnol_submissions` and `claims.created_by` with the six states; reason-specific banner messages in the NR-04 panel; the flag as an input to the fingerprint and explanation snapshot; the "withhold intake details" signal that NR-07's tools consume; the `next_request.intake_flag` business audit records: one activation record per claim and reason when the assigned adjuster opens the claim, with no run needed, and one per run.

Out: any schema change, write to `fnol_submissions`, change to the FNOL v1 wire contract or acknowledgement; storing `reportedBy`; resolving conflicts; the approval confirmation (NR-09).

## Acceptance criteria

1. The states and reason codes in [security section 6](../week-03/security-privacy.md#6-partner-intake-review-flag) are produced exactly: not applicable, clear, `count_above_zero`, `missing`, `invalid`, `check_failed`.
2. A missing, NULL, non-integer or negative value, or a query error, raises the flag; none is ever read as "no conflict".
3. Each raised reason shows its own banner message; the banner is part of the panel, so it follows the panel's access rule.
4. The flag state and reason feed the fingerprint `fp1` and the explanation snapshot.
5. **Activation is recorded without a run.** When the assigned adjuster opens a flagged claim, `next_request.intake_flag` is written with claim number, `raised`, reason and resulting action `human_review_shown`. This holds for every outcome that starts no run, each tested: decided or ready, internal-only, manual review, rule pending approval, AI unavailable, and an approved item for which no draft is requested.
6. The activation is recorded once per claim and reason: reopening or refreshing, including two requests at once, adds no record; a different reason adds one.
7. When a run starts on a flagged claim, a further `next_request.intake_flag` record is written with the run ID and resulting actions.
8. No intake-flag record holds policyholder details, an `AS400-*` reference, a policy number or a submission ID. The records are readable only through the business audit (`view_system`).
9. If the activation record cannot be written, the flag and banner stay, a technical-log warning without the claim number is written, and the next opening tries again.
10. The flag never changes claim status, the rule selection or any claim decision; tests compare the claim row and the selected rule with and without the flag.
11. Existing FNOL v1 tests pass unchanged; no write to `fnol_submissions` occurs (checked by row comparison).

## Implementation notes

- **Several submissions on one claim:** a known conflict comes first, so one positive count gives `count_above_zero` even if another row is unreadable. Engineering choice; the flag is raised either way.
- **Resulting actions** are stored as a list of fixed codes, `actions`, in both kinds of record.
- **Page speed:** only the first opening of a flagged claim for a reason writes. Each single wait for a database lock ends after 500 ms. That is not a limit for the whole request: the write can wait once to start and once to commit, and about 1.05 s was measured in review when both happened. Without the record the banner stays and the next opening tries again (criterion 9).
- **Access withdrawn meanwhile:** recording can wait for a lock, and the claim can be reassigned during that wait. `record_activation()` therefore returns the access that holds afterwards, and the route leaves out the whole panel when it is refused. After a failed record, access is read again: the banner stays only if access is confirmed. The access check and the flag are read from one snapshot, after every other read of the page. The final check, on every path, also reads role and assignment in one transaction, so it cannot combine an old role with a new assignment. No transaction stays open while the page is rendered: a change after the final check takes effect at the next request.
- **Runs:** criteria 4 and 7 are built and tested in the run store. No route starts a run before NR-08, which passes the values of `read_intake_flag()` read in the run-start transaction. Follow-ups found in review are in the integration notes of [NR-07](NR-07-server-run-read-only-tools.md), [NR-08](NR-08-draft-run-and-validated-note.md) and [NR-09](NR-09-draft-panel-trace-and-human-review.md).
- **Working assumption W3-WA10 is unchanged:** that a claim created by `fnol.bridge` is partner intake is not confirmed by the client technical lead.

## Failure scenarios

No submission row for a bridge-created claim; NULL (simulated read; the column is NOT NULL), text or negative count; several rows for one claim; query error; staff-entered claim; flagged claim with no run; page refreshed; activation record cannot be written; access withdrawn while the page is prepared.

## Testing

Table-driven tests on the six states with synthetic rows; RB-7731 after `pressure surge` gives `count_above_zero`; RB-7733 and RB-7735 give clear; activation records checked for each no-run outcome, for repeats and for a write failure; audit details checked for excluded fields.

## Technical references

[app/legacy/fnol_v1.py](../../app/legacy/fnol_v1.py), `fixtures/fnol_v1/surge_wind_event.jsonl`, [ADR 0004](../adr/0004-fnol-v1-compatibility.md).

## Definition of Done

The shared [Definition of Done](README.md#definition-of-done-every-ticket) applies.
