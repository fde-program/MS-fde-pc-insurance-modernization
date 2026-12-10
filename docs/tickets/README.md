# Week 1 tickets

Tickets for the Claim Brief proof of concept ([spec](../week-01/spec.md)). Each ticket file holds its user story, acceptance criteria, dependencies, technical references and client approval status.

## Index

| ID | Title | Priority | Depends on | Estimate | Status | Client approval |
|---|---|---|---|---|---|---|
| [JV-01](JV-01-system-assessment.md) | Inherited system assessment | P1 | None | 2h | In review | Pending |
| [JV-02](JV-02-recorded-facts-brief.md) | Recorded-facts brief (no AI) | P1 | Approval | 3-4h | Not started | Pending |
| [JV-03](JV-03-privacy-boundary-and-output-guard.md) | Model privacy boundary and output guard | P1 | JV-02 | 3-4h | Not started | Pending |
| [JV-04](JV-04-bedrock-gateway-and-fallback.md) | Bedrock gateway with safe fallback | P1 | Approval | 2-3h | Not started | Pending |
| [JV-05](JV-05-ai-answers-on-claim-page.md) | AI answers on the claim page, distinguishable at a glance | P1 | JV-02, JV-03, JV-04 | 3-4h | Not started | Pending |
| [JV-06](JV-06-evaluation-demo-delivery.md) | Evaluation, demo and delivery | P1 | JV-05 | 3-4h, plus about 1.5h of manual measurement | Not started | Pending |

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

**Status: awaiting client approval. Nothing has been approved yet.**

Implementation, JV-02 to JV-06, starts only after a written approval is recorded below and in each ticket's "Client approval" field. JV-01 is documentation and may proceed meanwhile.

### Items the client is asked to confirm

1. Scope and exclusions ([spec section 4](../week-01/spec.md#4-scope)).
2. Tickets JV-01 to JV-06 and their acceptance criteria.
3. Assumptions A1 to A6 ([spec section 2](../week-01/spec.md#2-requirements-ledger)).
4. The labels that separate AI answers, the fallback notice and the withheld notice ([spec section 3](../week-01/spec.md#3-proposed-solution)).
5. Which fields the model may see, as listed in [JV-03](JV-03-privacy-boundary-and-output-guard.md).
6. That the live check runs on synthetic seed data through the Amazon Bedrock access provided for this engagement.
7. The reading-time method ([evaluation section 3](../week-01/evaluation.md#3-reading-time-measurement)).
8. Who owns the inherited defect backlog ([assessment](../week-01/assessment.md)).

### Approval record

| Date | Approver | Channel | Spec version | Tickets covered | Conditions or changes requested |
|---|---|---|---|---|---|
| | | | | | |
