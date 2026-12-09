# Handoff to `fde-payments-service-platform`

The team project can consume one small engineering-evidence fixture from this repository. It does not need a running Loss Desk service and must not write into this repository.

## Contract

- Schema: `handoff/engineering-evidence-v1.schema.json`
- Example payload: `handoff/example-engineering-evidence.json`
- Transport: copy the example or a newly generated payload as a file during a separately owned task.
- Content: architecture decisions, quality commands, evaluation contracts, security controls, documentation identity, and known limits.
- Forbidden content: policyholders, addresses, policy or claim identifiers, evidence text, stakeholder messages, cookies, credentials, model prompts containing records, and any live endpoint.

The fixture is deliberately domain-light so a payments team can inherit evidence practices without inheriting insurance customer semantics.

## Payments-compatible projection

`handoff/payments-insurance-evidence.json` is the smallest consumer-specific projection of the producer manifest. It matches the payments repository's committed `insurance-evidence.schema.json` contract exactly:

- `contractVersion`: `1.0`
- `sourceProject`: `fde-pc-insurance-modernization`
- `compatibilityStatus`: `example-only-not-tested`
- decision titles, evaluation baselines, portable graph patterns, and SHA-256-bound source evidence

The projection preserves `handoff/example-engineering-evidence.json` as the richer producer truth. The current export SHA-256 is `c487d5c8b0daedd4d1a0352369a2f4db60f0945f73c17990be00fc76763b8a44`; every listed evidence digest is validated by `tests/test_handoff.py`. `example-only-not-tested` means the source project validated the shape and source bytes locally; it does not claim that the payments owner accepted the exact export.

## Consumer behavior

The team repository may independently validate `handoff/payments-insurance-evidence.json` and convert entries into its own ADR/evidence backlog. It should preserve the source project, contract version, decision IDs, compatibility status, limitations, and evidence digests. It must not call Loss Desk, assume the local SQLite file exists, or treat a passing solo-project command as evidence for the payments project.

## Alignment status

The producer manifest remains `engineering-evidence/v1`. The committed payments projection matches the consumer's existing `contractVersion: 1.0` shape rather than replacing either contract. It now carries all five accepted decisions and executable compatibility/outbox evidence. Any acceptance or change to `compatibilityStatus` belongs to the payments owner after validating the exact export hash above; producer completion does not rewrite consumer history.
