# Operations runbook

Three inherited integrations create reproducible operational pressure. Every
case below is deterministic and local; nothing contacts a network.
The technical-lead **System evidence** page is the first screen for all of them.

## Pressure 1: duplicate and conflicting intake (FNOL bridge v1)

Reproduce:

```bash
uv run python -m scripts.pressure surge
```

This replays the recorded wind-event traffic through the real
`POST /api/v1/fnol` contract into the same database the UI reads: an accepted
submission, an exact bridge retry, a payload-drift second call, an expired
policy, a retired cause code, and an ISO date from a misconfigured modern
client.

| Layer | What it is here |
| --- | --- |
| Trigger | The partner bridge retries and replays `submissionId`s out of order; one retry carries changed content. |
| Masking condition | Exact replays answer `DUPLICATE` with the original claim, so queue counts look normal and nobody notices retries. |
| Symptom | A `409 CONFLICT PAYLOADDRIFT` and an `fnol_v1.conflict` audit row: the drifted second call for `RB-7731` reports worse damage than the accepted claim records. |
| Evidence | System evidence bridge card (`duplicate retries`, `conflicts`), `fnol_submissions` counters, audit log, new `JVM-CL-*` rows in the claim register. |

Open decision: who reviews a drifted second call, and
through which state?

## Pressure 2: stale, gapped, and quarantined mirror extracts (Polaris)

Reproduce:

```bash
uv run python -m scripts.mirror_import fixtures/polaris/extract_0041.psv   # stale -> rejected
uv run python -m scripts.mirror_import fixtures/polaris/extract_0042.psv   # recorded -> idempotent
uv run python -m scripts.mirror_import fixtures/polaris/extract_0043.psv   # applies, quarantines 1 row
```

| Layer | What it is here |
| --- | --- |
| Trigger | Polaris ships nightly files that can arrive late, twice, or malformed (extract 0043 line 5 has month 13). |
| Masking condition | Claims validate against the coverage frozen at first notice, so a stale or cancelled mirror changes nothing visible on open claims. |
| Symptom | Extract 0043 cancels `JVM-HO-19307`: its open claim `JVM-CL-260016` shows a mirror-divergence note while new FNOL against the policy fails `NOPOLICY`; the quarantine log carries the rejected row. |
| Evidence | System evidence mirror card and quarantine log, `mirror_extracts`, `mirror_import_rejects`, policy pages showing status and `mirror_updated_at`. |

Recovery rule: sequences are contiguous. After a rejected night, re-request the
missing file from Polaris operations; the importer will not skip.

## Pressure 3: interrupted payment dispatch (outbox)

Reproduce (needs at least one PENDING instruction — approve a
`READY_DECISION` claim first):

```bash
uv run python -m scripts.dispatch_outbox --crash-after 1   # exits 70 mid-window
uv run python -m scripts.dispatch_outbox                   # resumes cleanly
```

| Layer | What it is here |
| --- | --- |
| Trigger | The dispatcher dies after appending the ledger line and before marking the row `DISPATCHED`. |
| Masking condition | The ledger already holds the instruction, so reading the ledger alone suggests delivery succeeded. |
| Symptom | The row is still `PENDING` with an incremented `dispatch_attempts`; the resumed run appends a second ledger line for the same `instructionId`. |
| Evidence | System evidence outbox card, `payment_instructions`, duplicate line in `.local/outbox-dispatch.log` (compare `attempt` values). |

Contract: delivery is at-least-once and consumers dedupe on `instructionId`.
See ADR 0005; the ledger file is a broker stand-in, not Kafka.

## Reset

`uv run python -m scripts.reset_db` recreates the database and clears the
dispatch ledger. Fixtures under `fixtures/` are committed and never mutated by
the scripts.

## Claim Brief model provider (optional)

The Claim Brief works without any model. By default
`LOSS_DESK_MODEL_PROVIDER` is `none`, no AWS client is created, and the page
shows recorded facts with the fallback notice. Tests never need these
variables.

To try Amazon Bedrock, set the variables in the PowerShell session that runs
the app. [.env.example](../.env.example) lists the names; never commit values.

```powershell
$env:LOSS_DESK_MODEL_PROVIDER = "bedrock"
$env:LOSS_DESK_BEDROCK_MODEL_ID = "<model or inference profile ID>"
$env:AWS_REGION = "<region>"
# Credentials: one of the two options below, typed or pasted only in this session.
$env:AWS_BEARER_TOKEN_BEDROCK = "<Bedrock API key>"
# or: $env:AWS_ACCESS_KEY_ID, $env:AWS_SECRET_ACCESS_KEY, $env:AWS_SESSION_TOKEN
uv run python run.py
```

Credentials are read only by the standard AWS SDK chain; the app never stores
or logs them. Close the session or run
`Remove-Item Env:AWS_BEARER_TOKEN_BEDROCK` when finished.

Limits: 5-second connect timeout, 20-second read timeout, one attempt. Any
failure shows the fallback notice and logs one warning with a named reason:
`not_configured`, `missing_credentials`, `connection_failure`, `timeout`,
`throttled`, `access_denied`, `service_error`, `malformed_response`,
`output_truncated`, `content_filtered` or `unexpected_error`. A reply that stops
at the output token limit (`stopReason` `max_tokens`) is `output_truncated`; a
guardrail or content-filter stop is `content_filtered`. Neither reaches the
output guard. The log line never contains the error text, the prompt or
the response.

Cost: the gateway does not estimate cost, so `estimated_cost_usd` is always
0.0, meaning "not estimated" rather than free. Each call logs `tokens_in` and
`tokens_out`; a cost estimate is total tokens times the published model price,
recorded with its source and date, or the words "not estimated".

AI answers are generated only when a user presses "Generate AI answers", are
never saved, and are limited to one model call per user and claim every 15
seconds (a page refresh resends the form).

Live check (manual, by a person only):

```powershell
uv run python -m scripts.brief_live_check          # dry run: writes the exact requests, no call
uv run python -m scripts.brief_live_check --live   # needs the variables above; 2 runs per case
```

Both write only under `.local/brief-live-check/` and use their own seeded
databases, never the working one. Review one dry-run request before the first
live run, and record results in `docs/week-01/evaluation.md` only as observed.
