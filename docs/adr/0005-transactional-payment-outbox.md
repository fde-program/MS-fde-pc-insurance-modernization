# ADR 0005: Approvals write a transactional payment outbox

Status: accepted (inherited pattern; local dispatcher is a deliberate stand-in)

## Context

An approved claim must eventually produce exactly one payment on the separate
payments platform. Loss Desk cannot call that platform synchronously inside a
human decision, and this repository does not run a broker or a cloud
queue. No event streaming is wired in yet.

## Decision

`ClaimService.decide` writes a `payment-instruction/v1` row into
`payment_instructions` in the same transaction as the approval
(`app/services/outbox.py`). A local dispatcher
(`uv run python -m scripts.dispatch_outbox`) delivers pending rows to the
ledger file `.local/outbox-dispatch.log`, appending the ledger line before
marking the row `DISPATCHED`. `--crash-after N` aborts in exactly that window
to rehearse an interrupted delivery.

## Consequences

Delivery is at-least-once: a crash between append and status update makes the
re-run deliver the same instruction twice, so consumers must dedupe on
`instructionId`. That duplicate is the contract, not a bug, and the payments
project inherits the same discipline. The ledger file is not Kafka and is
labeled as such everywhere; replacing it with real streaming, retries with
backoff, or a dead-letter path is modernization work that has not been
done. The approved amount is validated against the coverage frozen at
first notice; generation-1 sentinel snapshots cannot be machine-checked, and
the audit trail records `legacy-snapshot-unverified` instead of a fake pass.
