# ADR 0003: Policies are a sequenced read-only mirror of Polaris

Status: accepted (inherited; recorded retroactively for the 2026-01 migration)

## Context

Juniper Vale's policy administration lives in the Polaris system. The
Loss Desk never owned policy data; the AS400-era desk read nightly extracts,
and the 2026 rewrite kept that boundary instead of building a live integration
the carrier could not operate. Extracts arrive as pipe-delimited files with
Polaris conventions: MMDDYYYY dates, `LAST, FIRST` uppercase names,
single-letter status codes, and integer-cent amounts keyed by mainframe
coverage codes.

## Decision

Keep policies as a read-only mirror fed by sequenced extract files
(`fixtures/polaris/*.psv`, importer in `app/legacy/polaris.py`):

- Sequences are contiguous. A stale or gapped extract rejects the whole file;
  re-applying the exact recorded file is an idempotent no-op.
- A trailer/row-count mismatch rejects the whole file (truncated transfer).
- A malformed row is quarantined into `mirror_import_rejects` with its reason
  and never blocks healthy rows.
- Claims never read the live mirror: first notice freezes `coverage_json` onto
  the claim, so later mirror changes (including cancellation) affect only new
  intake.

## Consequences

The mirror can be stale, and the System evidence page must say so. Open claims
survive policy cancellation by design, which confuses anyone who expects the
policy row to be authoritative. Quarantined rows need a human workflow nobody
has built. Any extraction of policy or intake services inherits the
sequence, idempotency, and freeze-at-FNOL rules; deleting the mirror or
re-reading live coverage silently breaks decided-claim reproducibility.
