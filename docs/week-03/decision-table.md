# Week 3 decision table: which one request comes next

Status: **version 0.3, proposed. No rule below is approved.** The ticket approvals of 2026-12-22 do not approve any rule, wording or workflow semantics. Every customer-facing rule stays switched off until the claims manager approves it in writing (W3-ED7). Implemented in [NR-04](../tickets/NR-04-decision-table-and-why-panel.md).

The rules decide; the model only drafts the note for the item the rules picked. Evidence counts alone never pick the item: "fewer than 2 verified" says something is missing, not what. The table therefore works per item, and each customer item states when it applies, what satisfies it and how it is worded.

## 1. Where the proposals come from

Nothing here is a documented Juniper Vale requirement. Each rule is derived from the application and its data, and labelled with its source:

- **System rule:** behaviour the application already enforces. Decided claims cannot change (`ALLOWED_TRANSITIONS` in [app/domain.py](../../app/domain.py)). A claim reaches "Ready for decision" only with at least 2 verified evidence records ([app/services/claims.py](../../app/services/claims.py), transition gate). Evidence moves RECEIVED -> VERIFIED or REJECTED only by an evidence reviewer ([app/services/evidence.py](../../app/services/evidence.py)).
- **Data-derived:** what the application and seeded claims show. The evidence form offers `estimate`, `statement`, `photo_note` and `report` ([claim_detail.html](../../app/templates/claim_detail.html)); the service accepts any non-empty text. The one open claim that meets the decision gate, JVM-CL-260014, holds one verified statement (its source is a recorded call transcript simulation) and one verified estimate. The approved pre-migration claim JVM-CL-250871 holds an estimate and an inspection report.
- **Proposed:** our choice where neither of the above decides. These need the claims manager's approval or correction.

## 2. Outcome classes

| Class | Meaning | Who acts | Customer draft |
|---|---|---|---|
| MISSING_ITEM | An applicable core item has no evidence record | Customer | Yes, if the rule and its wording are approved |
| REPLACEMENT | An applicable core item's only evidence was rejected | Customer | Yes, if the rule and its wording are approved |
| INTERNAL_VERIFICATION | A core item is received and awaits review, or a checksum awaits backfill | Evidence reviewer or operations | Never |
| COVERAGE_UNAVAILABLE | Frozen coverage has limits or deductibles not migrated | Records team | Never. A draft never mentions coverage or amounts |
| NO_REQUEST | Claim decided, ready for decision, or all applicable core items verified | Nobody | Never |
| INSUFFICIENT_INFORMATION | The records cannot establish the next request safely | Adjuster (manual review) | Never |

## 3. Core items and their attributes (proposed, W3-WA1)

| Attribute | `loss_statement` | `repair_estimate` |
|---|---|---|
| Applies to | Claims in SUBMITTED, UNDER_REVIEW or EVIDENCE_REQUIRED, every line of business | Same |
| Satisfied by | A VERIFIED evidence record with category `statement`, whatever its source (including a recorded call transcript) - **question 3** | A VERIFIED record with category `estimate` |
| Owner when missing or rejected | Customer | Customer |
| Missing when | No record with category `statement` | No record with category `estimate` |
| Replacement needed when | Every `statement` record is REJECTED | Every `estimate` record is REJECTED |
| Internal step when | A `statement` record is RECEIVED and none is VERIFIED | An `estimate` record is RECEIVED and none is VERIFIED |
| Priority | 1 | 2 |
| Item description (missing) | a statement describing what happened | a repair estimate for the damage |
| Item description (replacement) | a new statement describing what happened | a new repair estimate for the damage |
| Source | Data-derived (JVM-CL-260014); proposed as a core item | Data-derived (JVM-CL-260014, JVM-CL-250871); proposed as a core item |
| Approval and version | Pending, v0.3 | Pending, v0.3 |

**Known categories that are not customer items:** `report` (an inspection report; seen only on a pre-migration claim from a field inspection archive) and `photo_note` (offered by the evidence form). They never satisfy a core item and never trigger a request. Whether either should be requested from customers is question 4.

**Matching:** exact on the trimmed, lower-cased category. Any value other than the four known categories is "unclassified".

**If applicability is changed to depend on the line of business** (question 5), the line must be determinable from trusted records. When it is unknown, or comes only from a flagged partner intake, the result is INSUFFICIENT_INFORMATION and no draft is made.

## 4. Approved wording (proposed)

Customer-facing text comes only from this phrase catalog (W3-WA2). The model answers with IDs; the server renders the note ([architecture section 6](architecture.md#6-id-based-drafting-and-validation)). No model-written text is ever shown.

| ID | Text | Used as |
|---|---|---|
| L1 | Please send us | Request opening |
| L2 | To continue with your claim, please send us | Request opening |
| L3 | Could you please send us | Request opening (the sentence ends with "?") |
| C1 | Thank you. | Closing |
| C2 | Thank you for your help with your claim. | Closing |
| C3 | If you have any questions, please contact your adjuster. | Closing |

**Rendering:** one opening + the selected rule's item description from section 3 (chosen by the server, not the model) + "." (or "?" after L3), then zero to two different closings in the order given. Nothing else: no greeting with a name, no amounts, dates, deadlines, other documents or coverage words. A test checks every possible rendering against those exclusions and a 600-character limit.

Example for R-MISSING-STATEMENT with L2 and C1: "To continue with your claim, please send us a statement describing what happened. Thank you."

## 5. Rules

Evaluated on the claim's current records.

| Rule | Condition | Class | Source | Customer-facing | Approval |
|---|---|---|---|---|---|
| R-DECIDED | Status APPROVED or DENIED | NO_REQUEST | System rule | No | Proposed; confirm |
| R-READY | Status READY_DECISION | NO_REQUEST | System rule | No | Proposed; confirm |
| R-STATUS | Status not one of the six known statuses | INSUFFICIENT_INFORMATION | Proposed (safety) | No | Proposed; confirm |
| R-COVERAGE-UNREADABLE | Frozen coverage snapshot is malformed or has an unsupported shape | INSUFFICIENT_INFORMATION | Proposed (safety) | No | Proposed; confirm |
| R-UNCLASSIFIED | Any non-rejected evidence record has an unclassified category | INSUFFICIENT_INFORMATION | Proposed (safety): the record may be the item we would ask for | No | Proposed; confirm |
| R-APPLICABILITY | An approved item's applicability cannot be determined from trusted records | INSUFFICIENT_INFORMATION | Proposed (safety) | No | Proposed; confirm |
| R-REPLACE-STATEMENT | `loss_statement` replacement condition | REPLACEMENT | Proposed | **Yes** | **Pending** |
| R-REPLACE-ESTIMATE | `repair_estimate` replacement condition | REPLACEMENT | Proposed | **Yes** | **Pending** |
| R-MISSING-STATEMENT | `loss_statement` missing condition | MISSING_ITEM | Proposed | **Yes** | **Pending** |
| R-MISSING-ESTIMATE | `repair_estimate` missing condition | MISSING_ITEM | Proposed | **Yes** | **Pending** |
| R-VERIFY-ITEM | A core item's internal-step condition | INTERNAL_VERIFICATION (evidence reviewer) | System rule | No | Proposed; confirm |
| R-CHECKSUM | An evidence record's checksum awaits backfill | INTERNAL_VERIFICATION (operations) | System data (existing `checksum_pending` flag) | No | Proposed; confirm |
| R-COVERAGE-NOT-MIGRATED | Frozen coverage has a limit or deductible not migrated | COVERAGE_UNAVAILABLE | System data (existing `not_migrated` flag) | No | Proposed; confirm |
| R-ALL-VERIFIED | Every applicable core item satisfied | NO_REQUEST | Proposed | No | Proposed; confirm |

## 6. Choosing the one next request (proposed)

1. R-DECIDED or R-READY: "No request needed". Other findings (coverage, checksum) are still listed as recorded facts. No model call.
2. Any INSUFFICIENT_INFORMATION rule: "Manual review: the records cannot establish the next request", with the reason. No model call.
3. Customer candidates by class (replacement before missing), then by item priority. The first is the next request. Others are listed as "also outstanding, not requested now".
4. **Internal verification handling:** internal findings are always listed with their owner and never drafted. They do not block a customer request for a *different* item. If the only outstanding core items await internal verification, the next step is internal and no customer draft is made.
5. COVERAGE_UNAVAILABLE never blocks an evidence request and never reaches the model.
6. No customer candidate and no internal finding: R-ALL-VERIFIED, "No request needed".
7. The partner-intake flag is not a rule. It never changes the selection; it withholds intake details from the tools and requires an intake confirmation at approval ([security section 6](security-privacy.md#6-partner-intake-review-flag)).
8. If the selected rule or its wording is not approved: "Possible gap - rule pending approval". No model call, no draft.

## 7. Examples on existing claims (expected results)

After `uv run python -m scripts.reset_db`, then `uv run python -m scripts.pressure surge` for the partner claims. The reset deletes both the database and the outbox ledger; to keep the working files, use the isolated set-up in [evaluation section 5](evaluation-plan.md#5-monday-demo). Partner claims are named by their submission ID because their claim numbers are assigned at run time.

| Claim | Records | Result |
|---|---|---|
| JVM-CL-250871 (APPROVED, pre-migration) | Report and estimate verified; estimate checksum awaiting backfill; coverage amounts migrated | NO_REQUEST (R-DECIDED). Listed: checksum awaiting backfill |
| JVM-CL-250902 (DENIED, pre-migration) | Statement verified (transcript archive), checksum awaiting backfill; dwelling limit and deductible not migrated | NO_REQUEST (R-DECIDED). Listed: coverage not migrated, "no amount on record"; checksum awaiting backfill. No model call; nothing guessed |
| JVM-CL-260014 (UNDER_REVIEW) | Statement (transcript simulation) and estimate verified | NO_REQUEST (R-ALL-VERIFIED), if transcripts satisfy the statement item (question 3) |
| JVM-CL-260015 (EVIDENCE_REQUIRED, auto) | Statement received, not reviewed | Internal: evidence reviewer to review JVM-EV-260043 (R-VERIFY-ITEM). Next customer request: repair estimate (R-MISSING-ESTIMATE) |
| JVM-CL-260016 (SUBMITTED) | No evidence | Next customer request: loss statement (R-MISSING-STATEMENT). Also outstanding: repair estimate |
| Partner RB-7731 (SUBMITTED) | No evidence; a second submission with different content was refused (`conflict_count` 1) | Next customer request: loss statement. Intake flag raised, reason `count_above_zero`; intake details withheld |
| Partner RB-7733 (SUBMITTED, auto) | No evidence; intake record clear | Next customer request: loss statement |
| Partner RB-7735 (SUBMITTED) | No evidence; intake record clear | Next customer request: loss statement |
| Test: statement REJECTED, estimate verified | | Replacement loss statement (R-REPLACE-STATEMENT) |
| Test: one `photo_note` record only | | Next customer request: loss statement; the photo note is listed and satisfies nothing |
| Test: evidence category "photos" | | Manual review (R-UNCLASSIFIED) |
| Test: coverage snapshot malformed; coverage snapshot with an unsupported shape | | Manual review (R-COVERAGE-UNREADABLE), each case tested separately |

## 8. Approvals requested from the claims manager

**Minimum for a complete end-to-end demo** (one real AI draft, approval and rejection):
1. R-MISSING-STATEMENT with its applicability, satisfaction and description "a statement describing what happened" (question 1).
2. `loss_statement` first in priority (question 2).
3. At least one opening and the closings in the phrase catalog (section 4).
4. Workflow semantics: approval records acceptance only (no sending, no status change); a rejection reason is required; drafts say "Recipient not confirmed" and the adjuster chooses the recipient (question 6).

**Recommended in addition:** R-MISSING-ESTIMATE and the internal-verification handling (section 6, step 4). Together they show the internal-versus-customer distinction on JVM-CL-260015.

**Questions:**
1. Are the loss statement and the repair estimate the core items, with the descriptions above?
2. Replacements before missing items; statement before estimate?
3. Does a recorded call transcript satisfy the statement item?
4. Is an inspection report or a photo note ever requested from the customer?
5. Do the core items differ by line of business or loss type?
6. Do you approve the workflow semantics in item 4 above and the phrase catalog in section 4?
7. The safety rules (they only stop drafting) and the replacement rules.

Approval is recorded in the [ticket index](../tickets/README.md#week-3-approval-record). An approved rule is switched on by a reviewed change that cites the approval; the table version rises with any change.
