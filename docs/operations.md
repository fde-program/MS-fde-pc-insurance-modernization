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

## Policy documents (Week 2, T1)

The app loads every Markdown document under `fixtures/policy_documents/` once at
start-up into a read-only catalog. `LOSS_DESK_POLICY_DOCUMENTS_DIR` points it at
another folder; an absent folder gives an empty catalog and the rest of the app
works as before. No document count or file list is hard-coded.

To add documents, copy the new files into the folder (one file per document,
named by its document id), restart the app, and regenerate the report:

```powershell
uv run python -m scripts.policy_missing_documents --as-of 2026-12-14
```

The command rewrites `docs/week-02/missing-documents.md`: each seeded claim and
Polaris extract policy with the document the resolver picks, or why none can be
picked, and the sample policies without a single document on the as-of date,
counted separately as no document, ambiguous version, or a document that failed
validation. It prints policy and claim numbers, document ids, dates and fixed
messages only, never text from a document. Catalog problems are listed under
"Catalog flags": a missing replaced document, two versions with the same
effective date, overlapping terms, an amendment with no effective date, an
invalid version chain (`invalid_version_chain`: an amendment that replaces itself,
a document of another policy or term, or one taking effect outside its term or
not after the version it replaces), an invalid or unreadable document
(`invalid_document`, including a policy number that does not match the document
id, amendment markers that disagree (id suffix, document type, Replaces, reason
and its single effective date), a policy number or period listed twice, a
declared endorsement without an attached provision of the same code and edition,
or content the parser cannot place), and a link or file outside the folder
(`outside_folder`). Dates they affect resolve to "Ambiguous version, manual
review", never to a guessed document. An invalid document blocks every policy it
names, and the rest of the app keeps working.

A citation opens
`/claims/{claim}/policy-documents/{doc_id}/passages/{passage_id}`. The server
requires `view_claim` and `view_policy`, resolves the claim's document from its
date of loss, and returns 404 for any other document or an unknown passage. Pages
are rendered from the catalog in memory; no request reads a file.

## Policy passage embeddings (Week 2, T2)

Search over a claim's policy document is hybrid: keyword (BM25) on our servers
plus Amazon Titan Text Embeddings V2 (512 dimensions, normalised) through the FDE
gateway. Vectors live in one SQLite file, `.local/policy-vectors.sqlite3`
(`LOSS_DESK_POLICY_VECTOR_CACHE` moves it to another `.sqlite3` file inside
`.local/`; any other path is refused), keyed by the SHA-256 of the exact text
sent. The file is valid only for its cache key (model id, dimensions, normalise
flag, index version); any difference rejects the whole file, and search refuses a
cache opened for another key. Without vectors, search still answers by keyword
and says so. Search keeps a document's vectors once all of them are read. After a
same-key ingestion run that fills a partly cached document, the next eligible
question uses hybrid search again without a restart. Restart the app after any other
ingestion run, after `--reset-cache`, or when the cache was missing at start-up.

Search never returns the declarations rows that only identify the policyholder,
the policy or the vehicle, and it removes names, addresses, references and
contact details from the question before keyword scoring as well.

Only allow-listed passages are sent (policy wording, coverage and deductible
lines, forms, the policy form row and water backup limits). Declarations rows
that identify the policyholder, the policy or the vehicle, and premiums,
construction, roof year and scheduled items, stay local. Questions are scrubbed
of references, contact details, every known policyholder name and address,
street addresses and vehicle references; anything left keeps the question local.

The same command serves the first load and every later document addition:

```powershell
uv run python -m scripts.policy_ingest            # dry run: counts, payload files, leak check; no call
uv run python -m scripts.policy_ingest --check    # live (manual): one synthetic string through the gateway
uv run python -m scripts.policy_ingest --live     # live (manual): embed what is not cached
```

Live runs need `FDE_GATEWAY_BASE_URL`, `AWS_REGION` and `AWS_BEARER_TOKEN_BEDROCK`
in the session (see the Claim Brief section). `--live` embeds only texts whose
hash is not cached, stores each vector as it arrives (rerun to resume after an
interruption), backs off on throttling (HTTP 429, up to 6 attempts per text),
stops at once on access or configuration errors (including a bare HTTP 401 or
403 from the gateway), stops after 5 texts in a row fail for the same reason,
also embeds the evaluation questions in
`training/evaluation/policy_cases.json`, drops vectors no active passage or
question uses (only after a complete pass) and writes the live record and the
missing-documents report under `.local/policy-ingest/`. A rerun with no changed
documents makes no calls.

Before anything is reset, sent or pruned, the command checks that the document
folder holds valid documents, that the evaluation cases file exists and holds
cases, that the Polaris extracts can be read (without them the known
policyholder names are incomplete), and that at least one evaluation question
can be embedded. Any problem stops the run with a "NOT READY" line. Questions
the privacy boundary keeps local are counted by reason in the output and the
live record. Each call appends one line to `.local/policy-ingest/live-journal.jsonl`
(input hash, owner, case ids, outcome, tokens, latency; never text), so the
measurements survive an interruption; the live record is written even when the
run is interrupted, and nothing is pruned unless both phases finished complete.
Questions that share one sanitized input share one call and one latency figure. `--reset-cache` starts an empty cache after the cache
key changes; it deletes only a vector cache file, never another file at that
path; `--usd-per-1k <price>` adds an estimated cost to the record. Review
the dry-run payload files before the first live run. Live runs are made by a
person, never by tests.

To add documents: copy them into the folder, run the dry run, then `--live`,
then regenerate `docs/week-02/missing-documents.md` with the T1 command above.

K and the relevance thresholds live in
`app/modernization/policy_retrieval_config.json`; they are tuned on the
evaluation's tuning subset and frozen, with the cache key, before the held-out run.

## Policy-wording panel (Week 2, T3)

The claim page shows a policy-wording panel below the Claim Brief for roles with
`view_claim` and `view_policy`. It shows only quoted passages from the claim's
resolved document, with server labels and citation links; no model writes text.

- The question is sent by POST with the CSRF token and answered on the same page:
  it never appears in a URL, a redirect or a log.
- The searcher is built on the first question. It opens the vector cache
  read-only (it never creates, resets or writes it) and has an embedder only when
  `FDE_GATEWAY_BASE_URL` is set. Without either, results come from keyword search
  with a notice. A document whose eligible passages are not all cached is searched
  by keyword with the same notice. If the app opened a compatible cache at start-up
  and a same-key ingestion run then fills it, hybrid search returns on the next
  question outside the cooldown, without a restart. A cache missing at start-up, or
  a file replaced by a cache for another key (refused on every read), needs a
  restart.
- Cooldown: one meaning-based search per adjuster and claim every 15 seconds,
  separate from the Claim Brief's. During the cooldown no external call is made;
  keyword results are shown with a notice.
- Missing amounts are checked in the resolved document (declarations rows of the
  type, passages linked to them, provisions of the type); the panel says an amount
  is not stated only when none states it.
- Logs: one `policy_question` record per question at INFO (logger
  `loss_desk.policy_search`), metadata only, with the claim as a keyed hash. Set
  `LOSS_DESK_POLICY_LOG_KEY` to keep identifiers stable across restarts; unset, a
  random key is made at start-up. The key is never logged. The uvicorn access log
  shows the policy routes as templates (`/claims/{claim}/policy-wording`), never the
  claim number or document id. Since Week 3 (NR-08) every other claim page and claim API
  path is a template too (`/claims/{claim}`), without its query. Other routes log as before.
- No question is sent for embedding when the document has no cached vectors or the
  cache cannot be read; the panel shows keyword results with a notice.
- Questions holding part of a reference, a long digit run or a known name joined by
  "-", "_" or "." stay local (keyword search only). So does a known first and last
  name in any other form the masking does not rewrite whole: reversed ("okafor
  june") or with a comma or other punctuation between them ("june, okafor"), in any
  case (post-evaluation fix C01; masking and cached vectors unchanged). So does a
  known surname on its own in any case other than the capitalised form, which is
  masked. There are no exceptions for surnames that are also ordinary words, so
  "the north side" stays local when a holder is named North (trainer review of
  PR #23).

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
# Optional, for cost estimates (see Cost below):
$env:LOSS_DESK_BEDROCK_INPUT_USD_PER_1K = "<price>"
$env:LOSS_DESK_BEDROCK_OUTPUT_USD_PER_1K = "<price>"
# Credentials: one of the two options below, typed or pasted only in this session.
$env:AWS_BEARER_TOKEN_BEDROCK = "<Bedrock API key>"
# or: $env:AWS_ACCESS_KEY_ID, $env:AWS_SECRET_ACCESS_KEY, $env:AWS_SESSION_TOKEN
uv run python run.py
```

Credentials are read only by the standard AWS SDK chain; the app never stores
or logs them. Close the session or run
`Remove-Item Env:AWS_BEARER_TOKEN_BEDROCK` when finished.

FDE gateway (Week 2, T2): the Bedrock API key provided for this engagement is a
gateway key. When `AWS_BEARER_TOKEN_BEDROCK` is set, `FDE_GATEWAY_BASE_URL`
(https) must be set too; without it no client is created and every call falls
back with `not_configured`, so the key never reaches the default AWS endpoint.
With the gateway set, the Claim Brief and the policy embeddings both call
`<FDE_GATEWAY_BASE_URL>/bedrock`; the client's endpoint is checked before the
first call, and `AWS_ENDPOINT_URL` or `AWS_ENDPOINT_URL_BEDROCK_RUNTIME` cannot
redirect it. Policy embeddings always need the gateway, even without the key.
With neither the key nor the gateway set, the Claim Brief behaves as in Week 1.

```powershell
$env:FDE_GATEWAY_BASE_URL = "<gateway base URL, https>"
```

Limits: 5-second connect timeout, 20-second read timeout, one attempt. Any
failure shows the fallback notice and logs one warning with a named reason:
`not_configured`, `missing_credentials`, `connection_failure`, `timeout`,
`throttled`, `access_denied`, `service_error`, `malformed_response`,
`output_truncated`, `content_filtered` or `unexpected_error`. A reply that stops
at the output token limit (`stopReason` `max_tokens`) is `output_truncated`; a
guardrail or content-filter stop is `content_filtered`. Neither reaches the
output guard. The log line never contains the error text, the prompt or
the response.

Cost: when both `LOSS_DESK_BEDROCK_INPUT_USD_PER_1K` and
`LOSS_DESK_BEDROCK_OUTPUT_USD_PER_1K` are set, the gateway reports
`estimated_cost_usd` = input tokens / 1000 x input price + output tokens / 1000 x
output price, including for a reply cut off at the token limit. If either is
unset, not a number or negative, `estimated_cost_usd` is 0.0, meaning "not
estimated" rather than free. Prices belong to one model and region: update them
when `LOSS_DESK_BEDROCK_MODEL_ID` or `AWS_REGION` changes. It is an estimate of
on-demand use; billing can differ for other service tiers, batch or prompt
caching.

Verified price for Amazon Nova Lite (`us.amazon.nova-lite-v1:0`), on-demand,
US East (N. Virginia): $0.00006 per 1,000 input tokens and $0.00024 per 1,000
output tokens. Source: AWS Price List for Amazon Bedrock, us-east-1
(https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonBedrock/current/us-east-1/index.json),
publication date 2026-12-04, effective 2026-12-01, checked 2026-12-11. Whether
the `us.` cross-region inference profile is billed at the same rate was not
verified.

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

## Next-request demo preview

The "Next request" panel on the claim page is live for the claim's assigned adjuster, with
every request switched off ("Pending approval"). To show scenarios A and B before they are
switched on:

```powershell
uv run python -m scripts.next_request_preview   # then open http://127.0.0.1:8766
```

It rebuilds its own synthetic database under `.local/next-request-preview/` at every start
and removes the `LOSS_DESK_*`, gateway and AWS variables from its own process, so the working
database and outbox ledger are not touched. No model is configured or called. It can run beside
the normal application in the same browser: each keeps its own role. Every page carries a "Demo
preview" strip. Choosing a request only shows its base text; nothing is saved, approved or sent.
The other claim forms still work there, on the preview database only.

## Synthetic demo with the approved request lines (Week 3, NR-11)

The whole workflow, from the selection to approval or rejection, on synthetic claims only:

```powershell
uv run python -m scripts.synthetic_demo   # then open http://127.0.0.1:8767
```

**A, B1 and B2 are on in this demo only**, each approved by the claims manager with the date
2026-12-23. In the normal application every request still says "Pending approval".

- **Start:** the command prints the lines that are on, whether AI drafting is available, and
  the links for the demo. Choose Eli Brooks (adjuster). It can run beside the normal
  application (port 8765) and the preview (8766) in one browser; each keeps its own role.
- **Stop:** Ctrl+C. **Reset:** start it again. Every start rebuilds the demo database, so
  drafts, reviews and audit records of the last demo are gone. Never use `scripts.reset_db`
  for it: that command resets the working database.
- **Data:** the seed claims and the recorded partner submissions, in
  `.local/synthetic-demo/demo.db`. Enter synthetic text only; the software cannot recognise
  real data. Every page says "Synthetic demo" and that nothing is sent.
- **Working files:** never opened, also when `LOSS_DESK_DB` or `LOSS_DESK_OUTBOX_LEDGER` point
  to them. The command removes all `LOSS_DESK_*` variables from its own process.
- **AI:** the model settings and prices of the next section are kept. With them, "Prepare
  draft" makes **real model calls** through the gateway. The limits of the draft run hold,
  among them 15 s between runs, USD 0.05 per claim and at most two attempts.
- **No other model calls:** Claim Brief answers are switched off in the demo, whatever is
  configured; its recorded facts are shown. A policy question uses keyword search only.
- **Cost:** the USD 0.05 per claim and the recorded charges are kept in the demo database, so
  **every start sets them back to zero**. They are not the total spent over several demos;
  for that, add up the traces before each restart or use the gateway's own records.

**Switch a line off or on** only in one reviewed change of two places: the approval table of
the [NR-11 ticket](tickets/NR-11-enable-scenarios-for-synthetic-demo.md) ("Approved" and the
date, or "Pending") and `ACTIVATED_LINES` in `scripts/synthetic_demo.py` (the line with the
same date, or no entry). A test fails if the two differ. There is no option, variable or web
address for it. The lines count only on a database with the demo mark (a row in `app_meta`),
so the normal application shows "Pending approval" also on the demo database.

| Message or symptom | What to do |
|---|---|
| `port 8767 is in use` | The demo is already open. Use it, or stop it with Ctrl+C first |
| `exists and is not a marked demo database, or cannot be read` | Something else is at the demo location; it was not changed. Look at it, move it away or delete it yourself, then start again |
| `nothing shows that it belongs to the demo` | A `demo.db-journal`, `-wal` or `-shm` file is beside the demo database, for example after the demo was killed. The command never deletes it. Check it, delete it yourself, then start again |
| `is also a working file of the application` | A `LOSS_DESK_*` path in this terminal leads to a demo file. Use a new terminal, or remove the variables that the message names |
| `is a link or has a second name` | The demo folder or a file in it leads somewhere else. Remove the link; never the file it leads to |
| `did not give the expected results` | The recorded partner submissions were answered differently than expected. Check `fixtures/fnol_v1` and the application; the demo would be incomplete |
| `is in use or cannot be deleted` | Close the program that has the demo database open, then start again |
| "Pending approval" on a request | This is not the synthetic demo: check the address (port 8767) and the "Synthetic demo" label. In the demo itself, the database has lost its mark: start again |
| "AI drafting unavailable" | The provider, model, region, gateway URL or prices are not set in this terminal. Set them, then start again |
| "No AI draft: ..." | The run failed and nothing was drafted. The facts stay visible; the trace shows the step |

## Next-request assistant model call (Week 3, NR-02)

The assistant uses the same variables as the Claim Brief, with one difference:
`FDE_GATEWAY_BASE_URL` is always required. Without the provider, model ID, region
or a valid gateway URL no gateway is built (`not_configured`), and there is no
direct AWS route: the gateway class itself refuses any call without a valid
gateway endpoint. The Claim Brief's route is unchanged.

The intended model is Amazon Nova Lite, `us.amazon.nova-lite-v1:0`, in the region
set in `AWS_REGION`; the code does not check the model ID, so set it exactly. Use the
FDE gateway key from the current session in `AWS_BEARER_TOKEN_BEDROCK`. Without
it the AWS SDK falls back to any other credentials it finds on the machine; they
would be used only to sign requests to the gateway, never for AWS directly.

The model is offered no tools. If a reply holds a tool request, alone or beside a
valid answer, or stops for tool use, the whole reply is discarded with the reason
`unexpected_tool_request`. The log line holds that reason only, never the tool
name, its arguments or the reply.

Week 3 calls are stricter than the Claim Brief's in two more ways:

- A reply counts only if it stopped with `end_turn` or `stop_sequence` and reports
  whole, non-negative token counts. A full context window is `output_truncated`; a
  missing, unknown or malformed stop reason, or invalid usage, is
  `malformed_response`.
- Only `throttled`, `service_error` and `connection_failure` may be retried, and
  `service_error` is kept for positively transient errors (HTTP 500, 502, 503 or
  the matching provider codes). Provider timeouts (HTTP 408, 504) are `timeout`;
  other provider errors, such as a wrong model ID, are `unexpected_error`.

Live check (manual, by a person only):

```powershell
uv run python -m scripts.next_request_live_check          # dry run: writes the exact request, no call
uv run python -m scripts.next_request_live_check --live   # one call through the gateway
```

Only the exact `--live` flag makes a call; abbreviations are rejected. The answer
must be one raw JSON object: a code fence, extra text or a repeated key fails.
It uses a synthetic item and phrases, reads no claim and opens no database. The
live run prints and records pass or fail per point, latency, tokens and estimated
cost under `.local/next-request-live-check/`, never the reply or the gateway URL.
If it fails, rerun once; if it fails again, AI drafting stays off and the AI
platform administrator is told.

## Next-request draft run (Week 3, NR-08)

`POST /claims/{claim_number}/next-request` prepares one draft for the claim's assigned
adjuster. **It refuses every request today**, because no request line is switched on
(`APPROVED_LINES` is empty) and no setting can switch one on. The panel shows its button
(NR-09) only for a line that is switched on. Without a configured model the route and the
panel say "AI drafting unavailable".

- **Limits:** 45 s per run, at most two attempts, 25 s left for each attempt, 6,000 prompt
  characters, 200 output tokens, one run per claim at a time, 15 s between runs of one
  adjuster on one claim.
- **Drafts at the same time:** at most 4 per server process. A draft holds its request thread
  until it ends, so without a limit many drafts would hold up every other page.
  `LOSS_DESK_MAX_CONCURRENT_DRAFTS` changes the limit at the next start; an empty value means
  4, and anything but a whole number of at least 1 stops the start with a message. Four is a
  cautious first value, not a measured one: tune it after a load test and keep it well below
  the 40 request threads of one process. Several processes have one limit each. The synthetic
  demo and the preview ignore the variable and use 4.
- **`event=drafts_at_capacity`:** a request found every slot in use. The adjuster was told
  "AI drafting is busy. Please try again shortly."; no run, charge or cooldown was stored. If
  it repeats, look for a slow provider first, then consider a higher limit.
- **Log:** one `event=run_ended` line per run (logger `loss_desk.next_request`) with the
  run ID, the claim's keyed pseudonym, the outcome, the time taken and a failure code:
  INFO for a draft, WARNING otherwise. The run ID leads to the business audit records of
  that run. `audit=pending` means that some of them could not be written yet.
- **Missing audit records** are written later: before the claim's next run, at every start
  and by the cleanup command. `event=audit_recovery` shows how many abandoned runs were
  closed and how many records were written or are still `pending`. If `pending` stays above
  zero, or `event=audit_recovery_failed` repeats, find out why `audit_log` takes no writes.
- **`event=run_end_not_stored`:** the database did not take the end of a run before its
  deadline. The run has no draft, can never go on and blocks new runs on that claim for at
  most 90 s. The end is stored before the next start of a run in the same process. If the
  application stops first, the recovery closes the run without the call's result; the log
  line has its status and token counts.
- **`event=run_was_closed`:** a model call returned after its run had ended, at the deadline
  or by the recovery, or an end that had waited was stored after the recovery had closed the
  run. The result was added to the ended run, which stays without a draft.
  If this repeats together with the reason `deadline`, the provider is too slow.
- **`event=audit_check_failed`:** the runs that still need a recovery could not be
  determined, so the cleanup kept all run rows. Expired texts were still cleared.
- **Cleanup command:** `Kept until their audit records are written: N` counts the expired
  run rows it kept. It exits with 1 while any audit record is missing; run it again.
- **`event=access_check_failed`:** access could not be read, for example because of a locked
  database. The answer was 503 and nothing started.
- **`access_denied`, `missing_credentials` or `not_configured`** as the reason: tell the AI
  platform administrator. These are never retried.

## Next-request draft panel and review (Week 3, NR-09)

The assigned adjuster sees the stored runs of the claim in the "Next request" panel: the
newest one, an open draft, up to 10 earlier drafts, and for each the "why" and the trace.
`POST /claims/{claim_number}/next-request/{run_id}/approve` and `.../reject` review a draft.
A review changes the run and the audit log only: nothing is sent and the claim status stays.

- **To find a review:** `next_request.approved`, `.rejected` and `.review_refused` in the
  audit log hold the run ID. The rejection reason is on that run in `next_request_runs`
  until the cleanup clears it after 90 days; the audit record stays.
- **`event=review_not_saved`:** the review or its audit record could not be stored, so
  neither was. The draft is still open and the adjuster can try again. If it repeats, find
  out why the database or `audit_log` takes no writes.
- **`event=review_refusal_not_recorded`:** a review was refused, but the audit record of the
  refusal could not be written. Nothing else changed.
- **`event=runs_unavailable`:** the stored runs could not be read. The panel says so and
  still shows the rule result. In a database without the tables, see the next section.
- **`event=run_unreadable`:** the details of one run do not have the expected form. That run
  is shown without them and without review controls.

## Next-request evaluation and demo (Week 3, NR-10)

**Offline evaluation** is the pytest run over the shared scenario table, with a scripted model:

```powershell
uv run pytest --junitxml=.local/next-request-eval/pytest.xml
```

**Live evaluation** (manual, by a person only). Set the variables of "Next-request assistant
model call" and both prices first; the NR-02 live check must have passed for the same model
and region.

```powershell
uv run python -m scripts.next_request_eval                  # dry run: claims, labels, requests; no call
uv run python -m scripts.next_request_eval --live --pilot   # smoke test: 3 claims, never counted
uv run python -m scripts.next_request_eval --live           # 200 claims: 160 calls, at most 320
uv run python -m scripts.next_request_eval --report         # writes docs/week-03/evaluation.md
```

- The pilot passes only if every record in its result file is right: `correct`, two tools `ok`,
  reported token use, no violation, and the endpoint verified. Exit code 0 only means finished.
  Its three model inputs also occur in the measured claims, so it is not a holdout.
- At the end it waits up to 80 s for results that arrive after their request.
- It works on a new temporary database. The three request lines are on only in that process.
- One claim at a time, 5 s pause after each call (`--pause`). It stops before the worst case of
  the next run could pass USD 1.00, counted over all live results in the folder.
- It also stops after `access_denied`, `missing_credentials` or `not_configured`. Every claim
  measured before a stop is kept, and the report shows the actual sample.
- Results go to `.local/next-request-eval/live-*.json`, without replies, claim numbers or the
  gateway address. Keep all of them: the report lists every live run and uses the latest one.
- The report needs a pytest result that is newer than the code; run pytest again after a change.
- Do not change a claim or a label of `tests/next_request_sample.py` because of a result.
  Their hashes are pinned in `tests/test_next_request_eval.py`.

**Adjuster effort** is timed by hand on 5 claims. The report reads
`.local/next-request-eval/effort.json` and labels it as an engineer measurement:
`{"claims": [{"by_hand_seconds": 0, "by_hand_corrections": 0, "assistant_seconds": 0,
"assistant_corrections": 0}]}` with five measured entries. Anything less is "Not evaluated".

**Demo.** Set both variables from the [demo plan](week-03/evaluation-plan.md#5-monday-demo) in
every terminal, then, with the application stopped:

```powershell
uv run python -m scripts.next_request_demo --prepare   # check both paths, reset, surge
uv run python run.py                                   # in a second terminal
uv run python -m scripts.next_request_demo             # demo steps 7 and 9, scripted model
uv run pytest tests/test_next_request_scenario_matrix.py -k "O5 or O6" -v   # demo step 8
uv run python -m scripts.next_request_demo --finish    # the working files are unchanged
```

`--prepare` runs the two commands of the demo plan. Every command stops before it changes
anything if one of the variables does not lead to its demo file.

## Next-request runs, cost budget and cleanup (Week 3, NR-05)

Two tables hold the assistant's data: `next_request_runs` and
`next_request_cost_ledger`. The draft route (NR-08) writes to them, but only for a request
line that is switched on, and none is.

**Existing databases: do not rely on an ordinary start to add the tables.** An
ordinary start keeps the data only when the database's `seed_version` marker (table
`app_meta`) equals the current one. If the marker is missing or different, it
**deletes the rows of every application table**, the audit log and the cost ledger
included, and seeds again. To keep the data:

1. Stop the application and copy the database file.
2. Add the missing tables, without seeding:

   ```powershell
   uv run python -m scripts.upgrade_schema
   ```

   It changes the database that `LOSS_DESK_DB` names and prints the path. It never
   changes existing rows, and it refuses a database that does not exist or whose
   existing tables lack columns. Such an older database is not supported: keep the copy.
3. Read its last line. If it warns about the seed marker, always start this database
   with `LOSS_DESK_SEED=0`. With that setting a start never seeds and never adds tables.

**Cleanup deletes data.** It runs at every application start and by command:

```powershell
uv run python -m scripts.purge_next_requests --dry-run   # counts only, changes nothing
uv run python -m scripts.purge_next_requests             # deletes
```

It clears draft texts and rejection reasons 90 days after the run and deletes run
rows after 1 year, in the database that `LOSS_DESK_DB` names (the command prints
the path). Claims, evidence, stored audit records and the cost ledger are never changed.
Missing audit records of runs (NR-08) are written first. A run whose records cannot be
written keeps its row, without texts, and the command ends with exit code 1; other expired
rows are deleted as usual.
Run it daily from the operating system's scheduler; without a schedule, expired
data stays until the next start. A failed cleanup deletes nothing, logs
`event=cleanup_failed` and does not stop the start. It trusts the computer's
clock: a clock set far ahead would delete runs early.

**Cost.** AI drafting needs both price variables (`LOSS_DESK_BEDROCK_INPUT_USD_PER_1K`
and `LOSS_DESK_BEDROCK_OUTPUT_USD_PER_1K`), each above zero, and prices at which two
attempts cost at most USD 0.01. Otherwise the start logs
`event=ai_drafting_unavailable` with `prices_not_set` or `price_over_run_limit`.
Each attempt is charged at its worst case to the claim's budget of USD 0.05 before
it starts, and nothing is given back.

The budget and both periods are working assumptions, not approved requirements
([spec](week-03/spec.md#24-working-assumptions-not-approved), W3-WA5 and W3-WA6).
