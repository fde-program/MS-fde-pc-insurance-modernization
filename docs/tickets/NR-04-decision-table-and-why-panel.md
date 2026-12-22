# NR-04 Decision table and "Why this request" panel (no AI)

| Field | Value |
|---|---|
| Priority | P1 |
| Estimate | 5-7h |
| Depends on | NR-03 |
| Blocks | NR-05, NR-06, NR-07 |
| Status | Approved; not started |
| Client approval | Approved 2026-12-22 on the program platform (claims manager). **The rules and wording in the decision table are not approved and stay switched off** |

Requirements: W3-CR1, W3-CR3, W3-CR4. Design: [decision table](../week-03/decision-table.md), [architecture sections 8 and 10](../week-03/architecture.md#8-run-lifecycle-explanation-snapshot-and-fingerprint).

## Who it helps and what changes

- **Adjusters:** on their own claims, a "Next request" panel shows immediately, without AI, which item is missing, who has to act (customer, evidence reviewer, records team) and which records that rests on. Decided, unclear and internal-only cases are stated plainly.
- **Claims manager:** each rule shows its ID and approval status, so the rules can be checked against real claims before any customer draft uses them.

## Scope

In: canonical claim facts from existing code (`build_facts()`, `coverage_view()`), shared later with the tools; the version 0.3 decision table as data in one module, with the item attributes and the phrase catalog (IDs and text) and its rendering function; the catalog test; selection of at most one customer item; the approval gate (approved set empty until approval is recorded); the versioned fingerprint `fp1`; the panel (GET) with its rule-only states, protected by the NR-03 boundary.

Out: model calls, the generate button's route and drafts (NR-08, NR-09); the intake flag (NR-06; the panel has a slot for its banner); any change to Claim Brief facts or flags; the existing claim-page failure on an unreadable coverage snapshot.

## Acceptance criteria

1. Each rule in the [decision table](../week-03/decision-table.md#5-rules) is implemented with its ID, class, owner and approval status; each customer item with its applicability, satisfaction, conditions, priority and descriptions; the table carries a version.
2. The phrase catalog in [section 4](../week-03/decision-table.md#4-approved-wording-proposed) is data with IDs; one rendering function builds a note from a rule and phrase IDs; a test renders every combination for every customer rule and finds no digit, amount, deadline, decision or coverage word, personal-data pattern (Week 1 private-echo check) or other document name, and nothing over 600 characters.
3. Matching is exact on the trimmed, lower-cased category; `statement`, `estimate`, `photo_note` and `report` are known; `photo_note` and `report` satisfy no item; anything else is unclassified. Counts alone never select an item.
4. Selection follows [section 6](../week-03/decision-table.md#6-choosing-the-one-next-request-proposed); internal findings are listed with owners and never block a different customer item.
5. Every example in [section 7](../week-03/decision-table.md#7-examples-on-existing-claims-expected-results) gives the stated result, including the `photo_note` case. The examples are rows in the shared scenario table (NR-10).
6. A selected rule or catalog not approved shows "Possible gap - rule pending approval"; the "Find next request" button is rendered only when an approved customer item is selected.
7. Coverage not migrated is shown as "no amount on record" and never produces a customer item. No amount appears in the panel.
8. The rule functions return R-COVERAGE-UNREADABLE for a malformed snapshot and for an unsupported shape (tested separately at function level) and never raise.
9. The fingerprint `fp1` changes when status, any evidence record (ID, category or status), coverage availability, the intake flag state or reason (an input that NR-06 supplies), the rule or the table version change, and not otherwise. One function computes it for every caller.
10. **Panel (the "rule result" state):** rendered only for the assigned adjuster (route test over every role and the second adjuster: no panel, no rule results); recorded facts with evidence numbers, categories and statuses; customer items and internal steps visually separate with owners; one message variant each for no request needed, internal steps only, manual review and pending approval; existing styles; `role="status"` messages; readable on narrow screens.
11. No model is called anywhere in this ticket; Week 1 and Week 2 panels render as before.

## Failure scenarios

Malformed or unsupported coverage; unclassified category (for example "photos"); unexpected status; evidence with an empty checksum; decided claim with missing items; database read error ("Records could not be read").

## Testing

Table-driven tests on every rule and example, on seeded claims and synthetic records (rejected statement, photo note only, unclassified category, malformed and unsupported coverage); fingerprint stability tests; template and route tests for each state and for role visibility.

## Technical references

[claim_brief.py](../../app/modernization/claim_brief.py) (`build_facts`, flags), [coverage.py](../../app/legacy/coverage.py), [domain.py](../../app/domain.py), [claims.py](../../app/services/claims.py) (decision gate), [claim_detail.html](../../app/templates/claim_detail.html).

## Definition of Done

The shared [Definition of Done](README.md#definition-of-done-every-ticket) applies. A rule is switched on for customer drafting only by a separate reviewed change that cites the recorded approval.
