# NR-04 Decision table and "Why this request" panel (no AI)

| Field | Value |
|---|---|
| Priority | P1 |
| Estimate | 5-7h |
| Depends on | NR-03 |
| Blocks | NR-05, NR-06, NR-07 |
| Status | Merged to `dev` (PR #27) |
| Client approval | Version for decision table 0.3 approved 2026-12-22 on the program platform (claims manager). **This revision, for decision table 0.4, approved 2026-12-23, 10:24, on the program platform (claims manager).** Scenarios A, B1 and B2 and their wording: business agreement confirmed by email, 2026-12-22, 17:15; not switched on, activation is a separate ticket ([NR-11](NR-11-enable-scenarios-for-synthetic-demo.md)) ([approval record](README.md#week-3-approval-record)) |

Requirements: W3-CR1, W3-CR3, W3-CR4, W3-CR25, W3-CR26. Design: [decision table](../week-03/decision-table.md), [architecture sections 6, 8 and 10](../week-03/architecture.md#6-id-based-drafting-and-validation).

## Who it helps and what changes

- **Adjusters:** on their own claims, a "Next request" panel shows, without AI, the evidence already on file, whether a driver statement is waiting for internal review, and the two documents they may choose to ask the customer for. Seeing what is on file first helps them avoid asking twice.
- **Claims manager:** only the three agreed texts can ever be shown, each with its approval status. Nothing is treated as mandatory.

## Scope

In: canonical claim facts from existing code (`build_facts()`, `coverage_view()`), shared later with the tools; decision table 0.4 as data in one module: lines A, B1 and B2 with audience, exact text, phrase IDs and approval status; one rendering function; which lines are offered on a claim; the check of an adjuster's selection; the approval gate (approved set empty); the versioned fingerprint `fp1`; the panel (GET) with evidence on file, protected by the NR-03 boundary; an isolated demo preview (`scripts/next_request_preview.py`) on its own synthetic database, labelled on every panel, that shows the base text of a chosen line and switches nothing on.

Out: model calls, the submit route and drafts (NR-08, NR-09); the intake flag and its banner (NR-06 adds both to the panel; the fingerprint already takes the flag's state); the switched-off assumptions in [decision table section 4](../week-03/decision-table.md#4-not-approved-switched-off) (mandatory items, automatic replacement, priority, other wording), which stay documented there and are not built; any change to Claim Brief facts or flags; the existing claim-page failure on an unreadable coverage snapshot.

## Acceptance criteria

**Rules and wording**

1. Lines A, B1 and B2 exist as data with ID, audience (evidence reviewer or customer), phrase IDs, exact text and approval status; the table carries version 0.4. No other line can be offered, and the approved set is empty until the switch-on change.
2. The rendering function can produce exactly the three texts in [decision table section 7](../week-03/decision-table.md#7-approval-requested-from-the-claims-manager), character for character, and nothing else. A test compares each one and shows that any other combination of phrase IDs is refused.
3. **Line A** is offered on an open claim (Submitted, Under review, Evidence required) when exactly one record of type `statement` titled "Driver statement" has status Received. Matching ignores case and surrounding spaces. Any other record waiting for review is listed as an internal step, with no draft. With two or more such driver statements they are only listed, because the text would not say which one.
4. **Lines B1 and B2** are offered on every open claim. Neither is preselected, recommended, ranked or called missing, whatever evidence is on file.
5. Ready for decision, approved and denied claims offer nothing ("No request needed"). An unknown claim status, unreadable or unsupported coverage, or an unknown evidence type or status offers nothing ("Manual review", with the reason); these checks never raise. An unknown or conflicting generation marker in either spelling (`schemaVersion`, `schema_version`) is unsupported, even where the existing reader accepts it. The claim page opens for an unknown claim status and offers no transition.
6. `statement`, `estimate`, `photo_note` and `report` are the known evidence types, compared on the trimmed, lower-cased value. Counts of records never select or suggest a document; the panel states the application's own readiness rule for the claim's status (at least 2 verified records, or at least 1 to resume the review and 2 for the later step) as a count that names no document.
7. The server-side selection check accepts only a line that is approved and offered on that claim now. A missing, unknown, switched-off or no longer offered value is refused. NR-08 uses it for the submitted form. Without an explicit list, which only the preview and tests pass, only the approved set counts.

**Evidence on file (W3-CR26)**

8. Before the document choice, the panel lists every evidence record of the claim: number, type, title, status and date added. Nothing is cut off or collapsed; with no records it says "No evidence recorded".
9. Beside each choice (statement, repair estimate) the panel shows the records of that type already on file with their status, or "None on file". This informs only: it never blocks or selects a choice.
10. Evidence titles are shown escaped to the assigned adjuster only. They are never added to the tool results or the prompt.

**Panel and safeguards**

11. The panel is rendered only for the assigned adjuster (route test over every role and the second adjuster: no panel, no rule results). It sits directly below the Claim Brief and above Policy wording; for everyone else the page order is unchanged.
12. Internal review (A) and customer request (B) are visually separate, each naming who acts. A line that is not approved is shown as "Pending approval", with no selection control or button.
13. Coverage not migrated is shown as "no amount on record". No amount appears in the panel, and coverage or a checksum awaiting backfill never triggers a request.
14. The fingerprint `fp1` changes when the claim status, any evidence record (ID, type or status), coverage availability, the intake flag state or reason (an input that NR-06 supplies), the selected line or the table version change, and not otherwise. New evidence therefore makes an open draft stale. One function computes it for every caller.
15. Every example in [decision table section 6](../week-03/decision-table.md#6-examples-on-existing-claims-expected-results-once-approved) gives the stated result, with the lines approved in the test only. The examples are rows in the shared scenario table (NR-10).
16. No model is called anywhere in this ticket. Week 1 and Week 2 panels render as before. The panel uses existing styles and `role="status"` messages, is keyboard-operable and is readable on narrow screens.
17. **Demo preview:** it runs only from its own script, rebuilds its own database, removes the `LOSS_DESK_*`, gateway and AWS variables from its own process, has its own session cookie and form-token secret (a role chosen there does not change the normal application in the same browser), writes no access log, uses the same rules, selection check and access check, writes nothing when a line is chosen, and has no setting in the normal application. Every page carries a "Demo preview" strip and every panel says "Demo preview, synthetic data". A shown text sits in the area it belongs to, is brought into view, and is hidden while another document is chosen. Only the choice is read-only: the other claim forms still work, on the preview database.

## Failure scenarios

Malformed or unsupported coverage; unknown evidence type (for example "photos"); unexpected status; evidence with an empty checksum; two driver statements waiting; a statement already verified when the adjuster looks at B1; markup in an evidence title; a forged or switched-off selection; database read error ("Records could not be read").

## Testing

Table-driven tests of the offer rules on seeded and synthetic claims; exact-text tests; selection-check tests; evidence-on-file tests for none, each status, several of one type, more than 20 records and markup in a title; fingerprint stability tests; template and route tests for each state and for role visibility.

## Decision still open

Whether another role simply opening the claim page is recorded as `next_request.denied`. Built as proposed: the panel is left out silently, and only direct requests to the assistant's own routes are recorded; otherwise ordinary page views would fill the append-only audit log. Owner: security engineer.

## Technical references

[claim_brief.py](../../app/modernization/claim_brief.py) (`build_facts`), [coverage.py](../../app/legacy/coverage.py), [domain.py](../../app/domain.py), [repositories.py](../../app/repositories.py) (`get_claim`, evidence records), [claim_detail.html](../../app/templates/claim_detail.html).

## Definition of Done

The shared [Definition of Done](README.md#definition-of-done-every-ticket) applies. A line is switched on only by a separate reviewed change that cites the recorded confirmation, and only once the draft route (NR-08) exists.
