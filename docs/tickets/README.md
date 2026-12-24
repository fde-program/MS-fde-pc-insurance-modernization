# Tickets

Each ticket file holds its user story, acceptance criteria, dependencies, technical references and client approval status.

## Week 3 tickets

Tickets for the next-request assistant ([spec](../week-03/spec.md), [decision table](../week-03/decision-table.md), [ADR 0008](../adr/0008-next-request-assistant.md)). Version 4, prepared on 2026-12-22. The claims manager approved tickets NR-01 to NR-10 on 2026-12-22 (recorded below); **decision table lines A, B1 and B2 have the claims manager's business agreement (email, 2026-12-22, 17:15) but are not switched on in the normal application; every other rule is not approved**. NR-04, NR-08 and NR-09 were revised afterwards for decision table 0.4; the claims manager approved the three revised tickets on 2026-12-23. NR-11, added on 2026-12-23, covers activation in a synthetic demo only; the claims manager approved the ticket on 2026-12-23, and also the activation of A, B1 and B2 for that demo, each on its own. Week 3 tickets use the `NR-` prefix because `T1` to `T5` are Week 2 tickets. Each ticket is one focused change, reviewable on its own. Implementation has started; each ticket's status is updated on its own branch. Lines are switched on only one by one as approved.

| ID | Title | Priority | Depends on | Estimate | Status | Client approval |
|---|---|---|---|---|---|---|
| [NR-01](NR-01-week-3-documentation.md) | Week 3 documentation: spec, decision table, ADR and diagrams | P1 | None | 1-2h after approval | Drafted; rule decisions pending | Approved 2026-12-22 |
| [NR-02](NR-02-structured-model-call.md) | One structured model call through the gateway | P1 | NR-01 approval | 1-2h, plus a manual live check | Merged to `dev` (PR #28); live check passed at the third attempt, criterion 5 met ([results](../week-03/evaluation.md)) | Approved 2026-12-22 |
| [NR-03](NR-03-access-control-and-denial-audit.md) | Trusted actor boundary, access control and denial audit | P1 | NR-01 approval | 3-4h | Merged to `dev` (PR #27) | Approved 2026-12-22 |
| [NR-04](NR-04-decision-table-and-why-panel.md) | Decision table and "Why this request" panel (no AI) | P1 | NR-03 | 5-7h | Merged to `dev` (PR #27) | Approved 2026-12-22; revision approved 2026-12-23 |
| [NR-05](NR-05-run-record-cost-budget-and-retention.md) | Run record, cost budget and retention | P1 | NR-04 | 3.5-5h | Merged to `dev` (PR #28) | Approved 2026-12-22 |
| [NR-06](NR-06-partner-intake-review-flag.md) | Partner-intake review flag | P1 | NR-04, NR-05 | 2-3h | Merged to `dev` (PR #29) | Approved 2026-12-22 |
| [NR-07](NR-07-server-run-read-only-tools.md) | Two read-only tools run and checked by the server | P1 | NR-03 to NR-06 | 2-2.5h | Merged to `dev` (PR #29) | Approved 2026-12-22 |
| [NR-08](NR-08-draft-run-and-validated-note.md) | Draft run: one AI call and a validated note | P1 | NR-02, NR-05, NR-07 | 3.5-5h | Merged to `dev` (PR 33); final independent verification passed | Approved 2026-12-22; revision approved 2026-12-23 |
| [NR-09](NR-09-draft-panel-trace-and-human-review.md) | Draft panel, execution trace and human approval or rejection | P1 | NR-06, NR-08 | 5-6h | Merged to `dev` (PR 34) | Approved 2026-12-22; workflow confirmed; revision approved 2026-12-23 |
| [NR-10](NR-10-evaluation-live-check-and-demo.md) | Evaluation, live check and Monday demo | P1 | NR-02 to NR-09 | 4.5-6h, plus a manual live evaluation | Built, not merged; live evaluation done 2026-12-24; end-to-end rehearsal (criterion 10) and effort comparison with pre-generated drafts (criterion 8) completed 2026-12-24; final independent review passed | Approved 2026-12-22 |
| [NR-11](NR-11-enable-scenarios-for-synthetic-demo.md) | Enable approved request scenarios for synthetic demo | P1 | NR-08, NR-09; activation approval per line | 2-3h | Merged to `dev` (PR 31); independent review passed; A, B1 and B2 activated for the synthetic demo in a separate change, its independent review passed | Ticket approved 2026-12-23; demo activation of A, B1 and B2 approved 2026-12-23 |

Total estimate for NR-01 to NR-10: 30.5-42.5h of hand-engineering effort for one engineer, plus 1-3h of manual live checks (judgement, not measured; effort, not elapsed time). Not included: a new identity mechanism, gateway troubleshooting, approval waiting time. NR-11 adds 2-3h.

Order and critical path (one engineer): approval; NR-03, NR-04, NR-05, NR-06, NR-07; NR-08 once NR-02 is also done; then NR-09 and NR-10. NR-02 and its live check run early so a gateway problem is found in time; they do not block NR-03 to NR-07. Evaluation labels and fixtures for NR-10 can be written early. NR-11 follows NR-09; its ticket and the demo activation of each line are approved. NR-10 does not depend on it. Dependency graph: [spec section 8](../week-03/spec.md#8-delivery-plan-estimate-and-critical-path).

Delivery: one branch per ticket. Related tickets may share one combined pull request into `dev` after they are integrated and tested together; ticket dependencies are kept, each ticket stays reviewable on its own, and the pull request maps each ticket's acceptance criteria to its evidence. The requested target is a review-ready delivery pull request from `dev` to the fork's `main` on Thursday 2026-12-24 at 12:00. The hand-engineering effort is more than the working hours between approval and that target; elapsed time also depends on approval, pull request review and the live checks. No change to the date has been agreed. The scope is not reduced to fit; whatever is merged by then is complete and tested, and the pull request states what is and is not done. If the full scope will not be ready, how to handle it is for the claims operations director to decide.

Week 1 and Week 2 functionality is unchanged by every Week 3 ticket. Required regression outcome: the existing test suite passes without modification.

### Week 3 approval record

| Date | Approver | Channel | Spec version | Tickets and rules covered | Conditions or changes requested |
|---|---|---|---|---|---|
| 2026-12-22 | Claims manager | Program platform (verdicts reported by the delivery engineer) | 4, as pushed in commit `fc76e6a` | Tickets NR-01 to NR-10 approved | Asked for section 8 of the decision table, which could not be read in full |
| 2026-12-22 | Claims operations director | Reported by the delivery engineer | Decision table 0.4 | Both scenarios confirmed as meeting the business need; the adjuster controls the recipient; nothing is sent automatically | The demo must show the adjuster's view, approval and rejection, and an unauthorized claim access being denied |
| 2026-12-22, 17:15 | Claims manager | Email on the program platform (reported by the delivery engineer) | Decision table 0.4, commit `7ab854b`, read in full | Approve and reject workflow confirmed. **Business agreement** with A, B1 and B2 and their exact wording | Existing evidence must be visible, to help prevent duplicate requests |
| 2026-12-23, 10:24 | Claims manager | Program platform (reported by the delivery engineer) | Decision table 0.4; link to the `dev` folder provided | Revised NR-04 approved. Agreement with decision table 0.4 and with the wording and workflow of A, B1 and B2 confirmed again | A separate ticket is required before activation is authorized (NR-11) |
| 2026-12-23, 10:47 | Claims manager | Program platform (reported by the delivery engineer) | Decision table 0.4; direct file link provided | Revised NR-08 approved | None reported |
| 2026-12-23, 10:48 | Claims manager | Program platform (reported by the delivery engineer) | Decision table 0.4; direct file link provided | Revised NR-09 approved | None reported |
| 2026-12-23; clarification at 12:54 | Luis Ortega, Claims Manager | Email (reported by the delivery engineer) | [NR-11](NR-11-enable-scenarios-for-synthetic-demo.md) as submitted | **NR-11 ticket approved.** The clarification confirms that the submitted ticket meets this week's requirements: an isolated, marked synthetic demo database; only A, B1 and B2 eligible; the normal application unchanged; the exact agreed wording; assigned adjuster only; human approval, and a written reason for a rejection; nothing sent; part 4 disabled | The repository ticket must stay consistent with the submitted text. Ticket approval is separate from the activation of each line, code approval and pull request approval |
| 2026-12-23; confirmed in writing 2026-12-24, 09:16 | Luis Ortega, Claims Manager | Program platform (screenshot provided by the delivery engineer) | [NR-11](NR-11-enable-scenarios-for-synthetic-demo.md) | **Activation of A, B1 and B2 approved for the synthetic demo only.** The confirmation states that the verdict on NR-11 covers each of the three lines, with 2026-12-23 as the date of each, and also the exact wording, the human approval step, the required rejection reason, and synthetic data only | Operational use is not requested: every line stays switched off in the normal application. The verdict does not cover code or a pull request. Mandatory items, automatic replacement, priority and other wording are not approved |

### Week 3 clarifications after the reviewed version

Made after commit `fc76e6a`, so the approval of 2026-12-22 was given on the text without them. The revised NR-04, NR-08 and NR-09 were approved on 2026-12-23. Except for the decision table 0.4 rows, they add no feature and do not change what adjusters see or do. Any response from the claims manager is recorded here.

| Where | Clarification | Reason |
|---|---|---|
| [NR-02](NR-02-structured-model-call.md), working assumption | Gateway-level structured output enforcement for Nova Lite is not confirmed; the acceptance criteria are unchanged | Client technical lead's clarification, 2026-12-22 (W3-WA14) |
| [NR-04](NR-04-decision-table-and-why-panel.md) | **Changes what adjusters see:** scenarios A and B replace automatic selection of a missing item; evidence on file is shown before and beside each document choice; mandatory-item, replacement and priority rules are not built | Claims manager's and claims operations director's feedback on decision table 0.4 (W3-CR25, W3-CR26) |
| [NR-08](NR-08-draft-run-and-validated-note.md) criteria 6, 7, 9, 15; [NR-09](NR-09-draft-panel-trace-and-human-review.md) criterion 2 | **Changes what adjusters see:** the adjuster's selection is checked by the server and recorded; notes must equal the approved text; internal follow-ups have their own label | Decision table 0.4 |
| [NR-01](NR-01-week-3-documentation.md), [NR-05](NR-05-run-record-cost-budget-and-retention.md), spec, ADR 0008 decisions 1, 2 and 8, architecture, workflow, security, user stories, evaluation plan | Matching wording for decision table 0.4. The model's role is unchanged | Consistency |
| [NR-07](NR-07-server-run-read-only-tools.md), criteria 3 and 8 | Both tools use the adjuster's own permissions, never a service or elevated identity; both records of a run share its run ID; who can read them | Client technical lead's and security engineer's confirmations (W3-CR23, W3-CR24) |
| [NR-08](NR-08-draft-run-and-validated-note.md), criterion 10 | A test follows a saved draft by its run ID to exactly two successful tool calls | Client technical lead's confirmation (W3-CR23) |
| [NR-08](NR-08-draft-run-and-validated-note.md), integration notes | What NR-08 must do when it uses the NR-05 run store; the acceptance criteria are unchanged | Independent review of NR-05 |
| [NR-07](NR-07-server-run-read-only-tools.md), [NR-08](NR-08-draft-run-and-validated-note.md), [NR-09](NR-09-draft-panel-trace-and-human-review.md), integration notes | How they must use the NR-06 intake flag, and the older access-log gap for claim pages; the acceptance criteria are unchanged | Independent review of NR-06 |
| [NR-07](NR-07-server-run-read-only-tools.md), implementation notes; [NR-08](NR-08-draft-run-and-validated-note.md), integration notes | How the tools were built and how NR-08 must use them; the acceptance criteria are unchanged | Implementation of NR-07 |
| [NR-08](NR-08-draft-run-and-validated-note.md), implementation notes | How the draft run was built, its failure codes, and the boundary with NR-09; the acceptance criteria are unchanged | Implementation of NR-08 |
| [NR-09](NR-09-draft-panel-trace-and-human-review.md), implementation notes and browser check | How the panel, trace and review were built, how refusals are recorded, and the recorded browser check; the acceptance criteria are unchanged | Implementation of NR-09 |
| [NR-09](NR-09-draft-panel-trace-and-human-review.md), criterion 8 and failure scenarios | Exact fields recorded for a rejection; the reason stays on the run, unchanged at 90 days; no rejection is saved if its audit write fails | Program trainer's question about the rejection audit trail |
| This index, delivery line | Related tickets may share one combined pull request; still one branch per ticket | Program trainer's guidance |
| [Spec](../week-03/spec.md), [ADR 0008](../adr/0008-next-request-assistant.md), [architecture](../week-03/architecture.md), [security](../week-03/security-privacy.md), [evaluation plan](../week-03/evaluation-plan.md), NR-01 | The same confirmations recorded; what is logged and who can read it | Consistency |

## Week 2 tickets

Tickets for finding the right policy wording for a claim ([spec](../week-02/spec.md)). Version 1 was approved by the coverage review lead by email on 2026-12-15 without changes. Version 2 (2026-12-16) removes model-generated answers: the panel shows ranked policy passages with citations. The program approved resubmitting the tickets. Version 2 was resubmitted as a set. On 2026-12-16 the coverage review lead approved by email all five version 2 tickets (T1 to T5); the approval is recorded below.

| ID | Title | Priority | Depends on | Estimate | Status | Client approval |
|---|---|---|---|---|---|---|
| [T1](T1-policy-document-catalog.md) | Policy document catalog, effective-document resolver and document view | P1 | Approval | 4-6h | Done (merged to `dev`, #16) | v2 approved 2026-12-16 |
| [T2](T2-hybrid-retrieval-and-answerability.md) | Hybrid retrieval, answerability and gateway routing | P1 | T1; manual Titan V2 access check | 5-7h, plus a manual ingestion run | Done (merged to `dev`, #18); K and thresholds frozen in T4 | v2 approved 2026-12-16 |
| [T3](T3-policy-wording-results-on-claim-page.md) | Policy-wording results on the claim page | P1 | T1, T2 | 3-4h | Done (merged to `dev`, #19) | v2 approved 2026-12-16 |
| [T4](T4-evaluation-and-miss-report.md) | Evaluation set and miss report | P1 | Spec; T2 for metrics; T3 for citation and missing-amount results | 3-4h | Done (merged to `dev`, #20); AC4 partly met | v2 approved 2026-12-16 |
| [T5](T5-spec-findings-adr.md) | Spec, data findings and ADR 0007 | P1 | None to start; figures from T1, T2, T4 | 2-3h | Done (merged to `dev`, #21) | v2 approved 2026-12-16 |

Total estimate: 17-24h, plus the manual ingestion run (judgement, not measured).

Order: T4 cases, held-out split and demonstration set, and T5 drafting first (documentation only), then re-approval, then T1, then T2 with the corpus and evaluation-question embedding, then T3, then K and threshold tuning on the tuning subset and the frozen configuration, then the held-out evaluation, the T4 report and T5 findings.

The FDE gateway key expires Thursday 2026-12-17 at 12:05 PM. Corpus and evaluation-question embedding is the only live step; the user runs it manually after re-approval and before then, target 11:00. Afterwards, evaluation reruns offline from stored vectors.

If time runs short, cut polish, not the pipeline: drop the glossary, trim the evaluation from the 40-case target toward the required minimum of 20 custom cases (every group and category kept), and simplify the document view. Retrieval, answerability, the results panel with amount labels and the missing-amount check, clickable citations, the missing-documents report and the miss report stay.

Week 1 functionality is unchanged by every Week 2 ticket: the existing test suite passes without modification.

Delivery: each ticket branch merges into `dev` by pull request. T2 to T5 are stacked (T3 on T2, T4 on T3, T5 on T4), so they merge in that order, one pull request each. The delivery pull request from `dev` to the fork's `main` is due Friday 2026-12-18 at 12:00, for the program's Codex review and the trainer's review.

### Week 2 approval record

| Date | Approver | Channel | Spec version | Tickets covered | Conditions or changes requested |
|---|---|---|---|---|---|
| 2026-12-15 | Coverage review lead | Email | 1 | T1 to T5 approved | None; approved without changes |
| 2026-12-16 | Coverage review lead | Email | 2 | T2 and T4 approved. T1 not re-reviewed; version 1 approval stands | Version 2 removes model-generated answers; resubmission approved by the program |
| 2026-12-16 | Coverage review lead | Email | 2 | All five revised tickets, T1 to T5, approved | No changes requested. One item to watch: record this approval with its date and channel (email); done in this table |

## Week 1 tickets

Tickets for the Claim Brief proof of concept ([spec](../week-01/spec.md)).

### Index

| ID | Title | Priority | Depends on | Estimate | Status | Client approval |
|---|---|---|---|---|---|---|
| [JV-01](JV-01-system-assessment.md) | Inherited system assessment | P1 | None | 2h | Done (merged to `dev`) | Approved 2026-12-10 |
| [JV-02](JV-02-recorded-facts-brief.md) | Recorded-facts brief (no AI) | P1 | Approval | 3-4h | Done (merged to `dev`) | Approved 2026-12-10 |
| [JV-03](JV-03-privacy-boundary-and-output-guard.md) | Model privacy boundary and output guard | P1 | JV-02 | 3-4h | Done (merged to `dev`) | Approved 2026-12-10 |
| [JV-04](JV-04-bedrock-gateway-and-fallback.md) | Bedrock gateway with safe fallback | P1 | Approval | 2-3h | Done (merged to `dev`) | Approved 2026-12-10 |
| [JV-05](JV-05-ai-answers-on-claim-page.md) | AI answers on the claim page, distinguishable at a glance | P1 | JV-02, JV-03, JV-04 | 3-4h | Done (merged to `dev`) | Approved 2026-12-10 |
| [JV-06](JV-06-evaluation-demo-delivery.md) | Evaluation, demo and delivery | P1 | JV-05 | 3-4h, plus about 1.5h of manual measurement | Delivered to `dev` (#10); in the `dev` to `main` delivery PR; AC3 partially met; demo rehearsed 2026-12-10 | Approved 2026-12-10 (after revision) |

Order: JV-01, then client approval, then JV-02, then JV-03 and JV-04 in parallel, then JV-05, then JV-06.

If approval arrives late, JV-02 ships first, because it can be demonstrated on its own. AI answers (JV-05) never ship without JV-03.

## Definition of Done (every ticket)

- Every acceptance criterion is demonstrated by a test, or by recorded manual evidence for the live and timing items.
- These checks pass:
  - `uv run ruff check .`
  - `uv run ruff format --check .`
  - `uv run pytest`
  - `uv run python -m scripts.check_docs`
- New tests go in new files. The files whose hashes `tests/test_handoff.py` pins stay untouched, and that test passes. Those files are ADRs 0001 to 0005, `handoff/example-engineering-evidence.json`, and `tests/test_modernization_baseline.py`, `test_security.py`, `test_fnol_v1.py` and `test_outbox.py`.
- No secrets and no real data. Tests use no network and no credentials. The pre-commit secret scan passes.
- An independent review compares the diff against the acceptance criteria.
- One branch per ticket, merged into `dev` by pull request. The PR description maps each acceptance criterion to its evidence.
- Any doc whose claims the change makes untrue is updated.

## Client approval

**Status: JV-01 to JV-05 approved in writing on 2026-12-10. JV-06 approved on 2026-12-10 after one revision.**

Implementation of a ticket starts only after its written approval is recorded below and in its "Client approval" field.

### Items the client is asked to confirm

| # | Item | Status |
|---|---|---|
| 1 | Scope and exclusions ([spec section 4](../week-01/spec.md#4-scope)) | Not addressed separately; the approved tickets follow it |
| 2 | Tickets JV-01 to JV-06 and their acceptance criteria | All six approved; JV-06 after one revision |
| 3 | Assumptions A1 to A6 ([spec section 2](../week-01/spec.md#2-requirements-ledger)) | Not addressed separately; open |
| 4 | The labels that separate AI answers, the fallback notice and the withheld notice ([spec section 3](../week-01/spec.md#3-proposed-solution)) | Approved with JV-05; the fallback wording was called clear |
| 5 | Which fields the model may see, as listed in [JV-03](JV-03-privacy-boundary-and-output-guard.md) | Approved with JV-03 |
| 6 | That the live check runs on synthetic seed data through the Amazon Bedrock access provided for this engagement | Approved with JV-06 |
| 7 | The reading-time method ([JV-06](JV-06-evaluation-demo-delivery.md) and [evaluation section 3](../week-01/evaluation.md#3-reading-time-measurement)) | Approved with the revised JV-06 |
| 8 | Who owns the inherited defect backlog ([assessment](../week-01/assessment.md)) | Not addressed; open |

### Approval record

| Date | Approver | Channel | Spec version | Tickets covered | Conditions or changes requested |
|---|---|---|---|---|---|
| 2026-12-10 | Client (claims operations lead) | Email reply with per-ticket review | 2 | JV-01, JV-02, JV-03, JV-04, JV-05 approved | JV-06: state in the ticket how each claim is timed, and that the timing is the delivery engineer's own, not the client's supervisors'. The `dev` to `main` pull request is due Friday 2026-12-11 by 12:00 noon and is shown to the client on Monday 2026-12-14 at 10:30. The client does not sign off pull requests; they go to the program's review |
| 2026-12-10 | Client (claims operations lead) | Email reply (reported by the delivery engineer) | 2 | JV-06 approved after revision | None stated |
