# Week 3 decision table: next-step requests

**Version 0.4, 2026-12-22.** Replaces version 0.3. Status updated the same day after the claims manager's review: rules and wording are unchanged; only the status entries and a note at the start of part 3 are new. This file is complete on its own; the links are only for engineers.

| Part | Content | Status |
|---|---|---|
| 1 | Rules the application already enforces | In use today; no approval needed |
| 2 | Human review of a draft | Confirmed by the claims manager; not built yet |
| 3 | Scenarios A and B, with exact wording | **Business agreement confirmed by the claims manager by email, 2026-12-22, 17:15. Not switched on yet** |
| 4 | Mandatory items, replacements, priority and other wording | **Not approved. Switched off** |
| 5 | Safeguards | Always apply |
| 6 | Examples on existing claims | For checking parts 1 and 3 |
| 7 | Approval requested | Three texts to approve or correct |

## 1. Rules the application already enforces

| Rule | What the application does | Code |
|---|---|---|
| Claim path | Submitted -> Under review -> Evidence required or Ready for decision. Evidence required goes back to Under review only | [domain.py](../../app/domain.py) |
| Resume review | Leaving Evidence required needs **at least 1 verified** evidence record | [claims.py](../../app/services/claims.py) |
| Ready for decision | Leaving Under review for Ready for decision needs **at least 2 verified** evidence records | [claims.py](../../app/services/claims.py) |
| Claim decision | Only an adjuster can approve or deny, only when the claim is Ready for decision, with a written reason. Approved and denied claims cannot change status | [claims.py](../../app/services/claims.py) |
| Evidence review | Only an evidence reviewer can mark a received record Verified or Rejected, once, with a note | [evidence.py](../../app/services/evidence.py) |

**These are counts, not document requirements.** Any two verified records meet the "2 verified" rule, even two of the same type. The evidence form offers four types (estimate, statement, photo note, report), but the application requires none of them for any claim. A count can say "not enough verified evidence"; it cannot say which document is missing.

## 2. Human review of a draft (confirmed)

- The adjuster approves or rejects every draft.
- **Approving** records that the adjuster accepts the draft. Nothing is sent and the claim status does not change.
- **Rejecting** requires a written reason.
- The adjuster decides who receives a customer request. Until then the draft says "Recipient not confirmed".
- Approving a draft is never a claim decision.

## 3. Scenarios A and B (business agreement confirmed, not switched on)

The claims operations director confirmed that both scenarios meet the business need. The claims manager also wants the evidence already on file to be visible, to help prevent duplicate requests; see "Already on file" in scenario B.

Both apply only to claims that are Submitted, Under review or Evidence required. Ready for decision, approved and denied claims get no draft. The wording is fixed: the assistant cannot add, remove or change a word.

### Scenario A: internal evidence review

| | |
|---|---|
| When | One driver statement is on file with status Received, so it still waits for verification |
| How it is recognised | Evidence type "statement" with the title "Driver statement". Any other statement waiting for review is listed, with no draft |
| Who it is for | The evidence reviewer. It is never a customer request |
| **Exact wording (A)** | **"Please review the driver statement already on file and record the verification outcome."** |
| What it does not do | Recommend an outcome, verify or reject the evidence, make a claim decision or change the claim status |
| After approval | Nothing is sent. The adjuster passes the follow-up to the evidence reviewer |

### Scenario B: customer request chosen by the adjuster

| | |
|---|---|
| When | The claim's adjuster decides that this claim needs a document, and selects it |
| Choices | Statement or repair estimate, one per draft. Nothing is selected in advance and the system recommends neither |
| **Exact wording (B1, statement)** | **"Please send us a statement describing what happened. Thank you."** |
| **Exact wording (B2, repair estimate)** | **"Please send us a repair estimate for the damage. Thank you."** |
| Already on file | Before the choice, the screen lists the claim's evidence and its status, so the adjuster can avoid asking twice. It does not block the choice |
| What it does not do | Make either document mandatory, for this claim or any other |

**Selecting and approving are two separate actions by the adjuster:**

| | 1. Select the document | 2. Approve or reject the draft |
|---|---|---|
| Question answered | "Which document does this claim need?" | "Is this draft right to use?" |
| Result | A draft is prepared. It is not accepted yet | Acceptance, or rejection with a reason, is recorded |
| Can it be skipped? | No. Without a selection there is no customer draft | No. Selecting a document never approves the draft |

Neither action sends anything or changes the claim status.

## 4. Not approved: switched off

Kept from version 0.3 so nothing is lost. None of these comes from a documented company requirement. **Approving part 3 does not approve anything here.** Each needs its own written approval.

| Assumption | Version 0.3 proposal | Rule names |
|---|---|---|
| Mandatory items | Every open claim needs a verified statement and a verified repair estimate; the system finds the missing one, and says "nothing needed" when both are verified | R-MISSING-STATEMENT, R-MISSING-ESTIMATE, R-ALL-VERIFIED |
| Automatic replacement | If every statement (or estimate) was rejected, the system asks for "a new statement describing what happened" or "a new repair estimate for the damage" | R-REPLACE-STATEMENT, R-REPLACE-ESTIMATE |
| Priority | Replacements before missing items; statement before estimate; an internal review does not hold up a request for a different item | Selection order |
| Other wording | Openings "To continue with your claim, please send us" and "Could you please send us"; closings "Thank you for your help with your claim." and "If you have any questions, please contact your adjuster." | L2, L3, C2, C3 |

**Still open, needed only if these are taken up later:** whether a recorded call transcript counts as a statement; whether an inspection report or photo note is ever requested; whether documents differ by line of business or type of loss.

## 5. Safeguards that always apply

- **Access:** only the claim's assigned adjuster can select a document, or see, approve or reject a draft (the assigned-adjuster rule is a working assumption with the security engineer). Anyone else is refused, sees no claim data, and the refusal is recorded.
- **Unclear records stop drafting:** an unknown claim status, unreadable coverage or an unknown evidence type gives "Manual review" and no draft.
- **Coverage and checksums:** missing coverage amounts and evidence checksums waiting for backfill are shown as recorded facts. They never trigger a request, and no amount is guessed or put in a draft.
- **Privacy:** drafts contain no names, contact details, claim or policy numbers, amounts or deadlines.
- **Changed claims:** if the claim's records change after a draft is prepared, the draft can no longer be approved.
- **Partner claims:** a possible intake conflict shows a warning, and the adjuster must confirm having reviewed the intake before approving. It never selects a document or affects a claim decision.
- **Record keeping:** who approved or rejected, when, and for which claim is recorded. The rejection reason is kept with the draft.

For engineers, version 0.3 rule names: R-DECIDED and R-READY are the status limits in part 3; R-STATUS, R-COVERAGE-UNREADABLE, R-UNCLASSIFIED, R-CHECKSUM and R-COVERAGE-NOT-MIGRATED are the safeguards above; R-VERIFY-ITEM becomes scenario A for driver statements and a listed fact for anything else; R-APPLICABILITY matters only if mandatory items are approved.

## 6. Examples on existing claims (expected results once approved)

| Claim | Records today | Scenario A | Scenario B |
|---|---|---|---|
| JVM-CL-260015, Evidence required | Driver statement received, not verified | Follow-up offered | Available if the adjuster selects a document |
| JVM-CL-260016, Submitted | No evidence | No | Available. The screen says "no evidence recorded", not which document is missing |
| JVM-CL-260014, Under review | Statement and estimate verified, so the "2 verified" rule is met | No | Available, not suggested |
| Overnight partner claim RB-7731, Submitted | No evidence; possible intake conflict | No | Available, with the intake warning and confirmation |
| JVM-CL-250871 (approved), JVM-CL-250902 (denied) | Decided | No | No |

## 7. Approval requested from the claims manager

Please answer "approve", or give a correction, for each line:

| Item | What you approve | Exact wording | Decision |
|---|---|---|---|
| A | Scenario A as described in part 3 | "Please review the driver statement already on file and record the verification outcome." | Business agreement confirmed by email, 2026-12-22, 17:15. Not switched on yet |
| B1 | Scenario B, statement chosen by the adjuster | "Please send us a statement describing what happened. Thank you." | Business agreement confirmed by email, 2026-12-22, 17:15. Not switched on yet |
| B2 | Scenario B, repair estimate chosen by the adjuster | "Please send us a repair estimate for the damage. Thank you." | Business agreement confirmed by email, 2026-12-22, 17:15. Not switched on yet |

- Each line can be approved alone. A line without written approval stays switched off.
- Part 4 stays switched off whatever is decided here.
- After approval, a separate reviewed change records the decision and switches on only the approved lines. Any later change of wording needs a new version and a new approval.
