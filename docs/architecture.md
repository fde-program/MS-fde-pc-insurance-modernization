# Architecture and limits

## Chosen shape

Loss Desk is one FastAPI modular monolith with server-rendered HTML, progressive JavaScript, and SQLite. The application has one process, one database file, one authorization model, and no background worker. This is intentionally smaller than a microservice platform.

```text
Browser                         Legacy FNOL bridge v1 (pinned wire contract)
  -> FastAPI web/API routes       -> POST /api/v1/fnol + X-Bridge-Key
     -> authorization and CSRF       -> submissionId dedupe / drift conflict
     -> claim/evidence services  <---'
     -> repositories
     -> SQLite state
          ^                             v (same decision transaction)
Polaris extract files             payment_instructions outbox
  -> scripts.mirror_import         -> scripts.dispatch_outbox
     (sequenced, quarantine)          -> .local/outbox-dispatch.log (at-least-once)

Modernization seams
  -> deterministic ModelGateway fallback
  -> keyword EvidenceRetriever
  -> read-only tool schemas
  -> empty workflow checkpoint protocol
  -> relational relationship export (predates bridge/outbox/mirror tables)
```

## Why this stack

- The team and its tooling are Python-first.
- Server rendering keeps the first-day journey usable without JavaScript or a Node build.
- FastAPI exposes clear request, service, authorization, and JSON seams.
- SQLite makes reset and inspection deterministic with no Docker requirement.
- A single deployment unit makes ownership and inherited coupling visible before anyone decides where a seam deserves extraction.

## Honest limits

SQLite is not PostgreSQL. It serializes writes differently, lacks comparable operational behavior, and is not a production scaling claim. The keyword retriever is not Chroma or semantic retrieval. The relationship export is not Neo4j or GraphRAG. The deterministic gateway is not a model. The Claim Brief can call Amazon Bedrock when a person configures it in the shell; it is off by default, has no tools, stores nothing, and its output passes a deterministic guard that cannot catch every possible error (ADR 0006). The outbox dispatcher writes a local ledger file; it is not Kafka, a broker, or a payments connection. The Polaris mirror is fed by committed fixture files; there is no live policy-administration feed. The application has no production identity provider, network integration, hosted telemetry backend, cloud resources, or external document store. Policy wording is searched per claim document, in memory, with vectors from a local SQLite cache; there is no vector database or hosted search service (ADR 0007). The outbound calls are the optional Claim Brief model request described above and Titan text embeddings for policy-wording search (manual ingestion and the panel's question), both through the configured FDE gateway and both behind a privacy boundary.

## Inherited constraints

These are executable, not narrative; each has tests and a reproducible pressure (see `docs/operations.md`).

- Policy data is a read-only mirror of the Polaris policy-administration system, fed by sequenced pipe-delimited extracts. Stale or gapped files are rejected whole, malformed rows are quarantined, and re-applying a recorded file is an idempotent no-op (ADR 0003).
- Claim creation freezes the policy coverage JSON at the loss date. Later mirror changes, including cancellation, affect only new intake.
- Coverage snapshots exist in two permanent generations: pre-migration `schemaVersion: 1` (cents, mainframe codes, and the `lim: 0` unmigrated sentinel) and current `schema_version: 2`. `app/legacy/coverage.py` is the only reader.
- Partners submit first notice through the frozen 2019 v1 wire contract: MMDDYYYY dates, cause codes, `X-Bridge-Key`, pinned acknowledgements, idempotent `submissionId` dedupe, and audited payload-drift conflicts (ADR 0004).
- Approvals require a settlement amount checked against the frozen snapshot and queue a `payment-instruction/v1` outbox row in the same transaction. Dispatch is at-least-once; consumers dedupe on `instructionId` (ADR 0005).
- The evidence-sha256 backfill paused mid-run: migrated evidence may carry an empty checksum, and the `backfill_jobs` ledger says so.
- Legacy case references remain visible because downstream reconciliation still expects them; `AS400-000000` marks a pre-migration unknown.
- Evidence is append-only. Review changes status and appends events; it never edits submitted text or checksum.
- Decided claims are immutable and the audit log is append-only, which is why none of the above history can be cleaned up.
- Claims require two verified evidence records before decision review, and only adjusters change claim state or record a decision.
- The local role switcher demonstrates authorization behavior; it is explicitly not production authentication. The `fnol.bridge` system actor is not a persona.

## Service ownership

| Area | Authoritative code | Owns |
| --- | --- | --- |
| HTTP and security headers | `app/main.py`, `app/routes/` | local entrypoints, CSP, forms, JSON responses |
| Authorization | `app/auth.py`, `app/domain.py` | role permissions, CSRF, actor cookie lookup |
| Next-request rules and panel | `app/modernization/next_request_rules.py` | decision table 0.4, exact wording, evidence on file, fingerprint; no model, every line switched off |
| Next-request runs, cost and retention | `app/modernization/next_request_store.py` | run record, per-claim cost ledger, saving a checked draft, deletion of expired drafts and runs; no model call |
| Partner-intake review flag | `app/modernization/next_request_intake.py` | yes/no human-review flag read from `fnol_submissions`, its banner text and activation record; never an input to status, rules or decisions |
| Next-request read-only tools | `app/modernization/next_request_tools.py` | the two tools with their access check and audit record, listed values only; no model call |
| Next-request prompt and answer check | `app/modernization/next_request_prompt.py` | fixed instructions, the model request, strict check of the IDs in the answer; no input or output |
| Next-request audit trail | `app/modernization/next_request_audit.py` | complete trail before a draft; missing records written later from the run row; abandoned runs closed; never repeats a tool or model call |
| Next-request draft run | `app/modernization/next_request_draft.py` | run start, both tools, one model call with at most one retry, save; every line is switched off, so the route refuses each request |
| Next-request draft review | `app/modernization/next_request_review.py` | approve, or reject with a scrubbed reason, in one transaction with its audit record; never the claim, its evidence or the outbox |
| Next-request panel and trace | `app/modernization/next_request_view.py` | stored runs as panel states, the "why" and the trace; read-only, for the assigned adjuster |
| Next-request assistant access | `app/modernization/next_request_access.py` | assigned-adjuster check, denial audit |
| Claim behavior | `app/services/claims.py` | first notice, state gates, human decisions, frozen-limit checks, audit events |
| Evidence behavior | `app/services/evidence.py` | append-only evidence and review outcomes |
| Legacy integrations | `app/legacy/` | snapshot generations, Polaris extract import, v1 bridge contract |
| Payment outbox | `app/services/outbox.py`, `scripts/dispatch_outbox.py` | transactional enqueue and at-least-once local dispatch |
| Persistence | `app/db.py`, `app/repositories.py`, `app/seed.py` | schema, deterministic fixtures, query shape |
| Modernization seams | `app/modernization/` | deterministic baseline interfaces and planned extension points |
| Fixtures | `fixtures/`, `training/evaluation/` | recorded extracts, surge traffic, policy documents, retrieval evaluation cases |

## Request trace

For one first-notice request, follow:

1. `app/templates/claim_new.html` submits a same-origin form with a CSRF token.
2. `app/routes/web.py:create_claim` checks the current role and token.
3. `app/services/claims.py:ClaimService.create_claim` validates policy term and business fields.
4. The service copies `policies.coverage_json` into `claims.coverage_snapshot_json`.
5. The same transaction appends `claim_events` and `audit_log`.
6. The route redirects to the claim detail, which reads through `app/repositories.py`.

The JSON API is inspectable but does not bypass these mutation rules; mutations are form endpoints with the same server checks.
