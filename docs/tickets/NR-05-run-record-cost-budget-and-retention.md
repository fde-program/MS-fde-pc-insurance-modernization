# NR-05 Run record, cost budget and retention

| Field | Value |
|---|---|
| Priority | P1 |
| Estimate | 3.5-5h |
| Depends on | NR-04 |
| Blocks | NR-06, NR-07, NR-08 |
| Status | Built, not merged; independent review passed |
| Client approval | Approved 2026-12-22 on the program platform (claims manager) |

Requirements: W3-CR11, W3-CR13, W3-CR15. Design: [architecture sections 5 and 8](../week-03/architecture.md#5-model-call-limits-retries-and-accounting), [security sections 2 and 3](../week-03/security-privacy.md#2-data-inventory-storage-and-retention).

## Who it helps and what changes

- **AI platform administrator:** the cost per claim cannot exceed its budget, even with concurrent clicks, retries or runs that die mid-call, and every run has one ID that ties its audit records together.
- **Security engineer:** each kind of stored data has one place, and expired data is deleted, not hidden.
- **Adjusters:** the "why" shown with a draft stays as it was when the draft was made. No other visible change in this ticket.

## Scope

In: tables `next_request_runs` and `next_request_cost_ledger` (added to `TABLES_IN_DELETE_ORDER`); the explanation snapshot; the run-context contract (run ID, claim ID, actor, deadline, token caps) used by NR-07 and NR-08; atomic run start; the per-attempt worst-case charge; the start-up price check; retention cleanup at start-up and by `scripts/purge_next_requests.py`.

Out: model calls (NR-08); UI (NR-09); deletion of audit rows; cost reservation and settlement; an in-app timer or background worker.

## Acceptance criteria

1. Run start is one `BEGIN IMMEDIATE` transaction that inserts the run `RUNNING` with its explanation snapshot only if the claim has no `RUNNING` run younger than 90 s. Two concurrent starts on one claim produce exactly one run. An older `RUNNING` row does not block and is reported as "did not finish".
2. The explanation snapshot holds the selected line (A, B1 or B2) and table version, item ID, audience, evidence references with normalized category and status, internal findings with owners, intake flag state and reason, observation time, prompt and model version, and the fingerprint; no free text.
3. `charge_attempt(claim, worst_case)` is one short `BEGIN IMMEDIATE` transaction: if the ledger total plus the worst case would exceed USD 0.05 it refuses; otherwise it adds the worst case. Concurrent charges never take the total over the budget.
4. The worst case of an attempt is its size caps ([architecture section 5](../week-03/architecture.md#5-model-call-limits-retries-and-accounting)) at the configured prices. If prices are unset, or the per-run caps would cost more than USD 0.01, AI drafting is reported unavailable (checked at start-up and at run start).
5. Actual usage and cost per attempt are stored on the run for reporting; they never reduce the ledger.
6. The ledger holds totals only and is kept while the claim exists, so the per-claim budget stays cumulative after run rows are deleted.
7. Cleanup sets draft text and rejection reasons to NULL 90 days after the run and deletes run rows after 1 year, with `PRAGMA secure_delete = ON`, at start-up and by the purge command (`--dry-run` shows counts). Audit rows and the ledger are never touched.
8. Tests read the raw tables after cleanup and show the values and rows are gone and other data untouched. The documentation states that copies and backups are outside this deletion.
9. `run_started` and `run_finished` audit records use the run ID; a cleanup error writes a technical-log warning and does not stop start-up.

## Failure scenarios

Concurrent starts; concurrent charges near the budget; database locked; ledger missing for a claim (created at zero); a `RUNNING` row left by a crashed request; prices unset or too high; cleanup error; clock handling (UTC only).

## Testing

Concurrency tests with two connections for run start and for charging; price-check tests; retention tests at the day boundaries with an injected clock; raw-table checks after cleanup.

## Technical references

`transaction()` in [app/db.py](../../app/db.py), `TABLES_IN_DELETE_ORDER` in [app/seed.py](../../app/seed.py), `record_audit()` in [app/services/common.py](../../app/services/common.py), [config.py](../../app/config.py) (`LOSS_DESK_DB`), cost estimate in [bedrock.py](../../app/modernization/bedrock.py).

## Definition of Done

The shared [Definition of Done](README.md#definition-of-done-every-ticket) applies.
