# Troubleshooting and ownership

## The app does not start

1. Confirm `python3 --version` is 3.12 or newer and `uv --version` works.
2. Run `uv sync --locked --group dev` from the repository root.
3. Reset local data with `uv run python -m scripts.reset_db`.
4. Start on the documented loopback listener: `uv run python run.py`.
5. Confirm identity before browsing: `curl -s http://127.0.0.1:8765/api/health` must report `"status":"ok"` and `juniper-vale-loss-desk`.

## A form returns 403

Check the selected role first. If the role should have authority, reload the page before resubmitting so the actor-bound CSRF token matches the current cookie. The role matrix is in `docs/roles-and-security.md`.

## The seed looks stale

Run the reset command. The local database under `.local/` is disposable and ignored by Git; a reset also clears the outbox dispatch ledger. Never replace committed seed definitions with real data.

## A mirror import was rejected

That is usually the importer doing its job. Check the reason on the System evidence quarantine log or `mirror_import_rejects`: stale and gapped sequences reject the whole file, and sequence order cannot be skipped. The recovery rules and all three reproducible pressures are in `docs/operations.md`.

## The outbox shows a pending instruction after a dispatch

The dispatcher was interrupted between the ledger append and the status update (or you ran `--crash-after`). Re-run `uv run python -m scripts.dispatch_outbox`; the duplicate ledger line it produces is expected, and consumers dedupe on `instructionId` (ADR 0005).

## A v1 bridge call returns 409

The same `submissionId` was already accepted with different content. The original claim stands; the conflict is audited as `fnol_v1.conflict`. Do not change the acknowledgement shape to "fix" this: the wire contract is frozen (ADR 0004) and pinned by `tests/test_fnol_v1.py`.

## A change altered code shape

- Run tests and lint.
- Run `uv run python -m scripts.check_docs`.
- Update `docs/repository-map.md` if files moved.
- Update the ADR or the limit in `docs/architecture.md` that explains the change.

## Ownership

Use `docs/architecture.md` for code ownership, `docs/roles-and-security.md` for authority, and the honest limits in `docs/architecture.md` before changing a seam. New contributors should start with `README.md`, then `docs/architecture.md`.
