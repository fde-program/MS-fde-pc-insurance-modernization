# JV-03 Model privacy boundary and output guard

| Field | Value |
|---|---|
| Priority | P1 |
| Estimate | 3-4h |
| Depends on | JV-02 |
| Status | Done (merged to `dev`) |
| Client approval | Approved 2026-12-10 (email) |

## User story

As the claims operations lead, I want policyholder details and our case references to stay inside Juniper Vale, and I want any AI text that invents facts or leans toward a decision to be withheld. Then the proof of concept cannot leak data or mislead adjusters.

## Acceptance criteria

1. The model input is built only from an explicit allow-list, and a test asserts this exact field set:
   - loss type, incident date and claim status;
   - the claim summary, scrubbed;
   - the frozen coverage lines, each as a label plus an amount or `NOT MIGRATED`;
   - for each evidence record: an alias (E1, E2 and so on), title, category, review status, source and body, each scrubbed.
2. These are never sent:
   - holder name, property address or loss location;
   - `AS400-*` references;
   - any `JVM-*` claim, policy, evidence or instruction number;
   - actor names;
   - live policy coverage.

   For each of the five seeded claims, the captured request contains none of these strings.
3. Scrubbing replaces these items in free text with neutral placeholders:
   - the holder name and the address;
   - `AS400-` followed by digits;
   - `JVM-` identifiers;
   - the `[AS400 DMS migration ...]` tag.

   A test injects each item into the claim summary and into an evidence title, source and body, and asserts that it is absent from the request.
4. Instructions travel in a separate, optional `instructions` field added to `ModelRequest`, which stays backward compatible. Evidence is wrapped as untrusted data. The instructions say:
   - answer only from the supplied facts;
   - cite aliases;
   - state uncertainty;
   - never recommend or determine approval, denial, payment or coverage;
   - write "not migrated" for any missing amount.
5. The whole response is withheld, never partly shown, if any of these is true:
   - it is not valid JSON for the expected schema;
   - a statement has no citation;
   - it cites an unknown alias;
   - a conflict cites fewer than two different records;
   - it contains a dollar amount not present in the supplied facts (for example "$365,000" on JVM-CL-250902);
   - it contains decision or determination language, such as approve, deny, pay, settle, covered, not covered, excluded, recommend or liable (the final list lives in code and is covered by a table-driven test);
   - it echoes any never-sent string.
6. When a response is accepted, aliases are mapped back to evidence numbers on the server for display links.
7. Each AI request writes exactly one log record, containing metadata only:
   - the claim number;
   - provider and model;
   - prompt version;
   - token counts and latency;
   - the outcome and any failing guard rule.

   A log-capture test shows no evidence text, summary text, holder name, address, `AS400-*` reference, prompt or response.
8. The builder and the guard are pure functions with no network access. Their tests pass with no `AWS_*` variables set.

## Technical references

- Extend, do not duplicate: `ModelRequest` and `ModelResult` in [app/modernization/contracts.py](../../app/modernization/contracts.py).
- Facts come from the JV-02 builder in `app/modernization/claim_brief.py`.
- Treat evidence as untrusted: [docs/roles-and-security.md](../roles-and-security.md).
- New module: `app/modernization/claim_brief_model.py` (input builder, output guard, logging), kept apart from the JV-02 facts builder.
- New tests: `tests/test_claim_brief_privacy.py`, `tests/test_claim_brief_guard.py`.
- Decision boundary: [ADR 0002](../adr/0002-human-authority.md). Do not edit it; its hash is pinned.

## Definition of Done

The shared [Definition of Done](README.md#definition-of-done-every-ticket) applies. In addition, the independent review specifically tries to get a forbidden string or a decision phrase past the guard.
