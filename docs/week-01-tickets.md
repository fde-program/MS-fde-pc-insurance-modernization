# Week 1 tickets

Each ticket lists the user stories it serves (see `docs/week-01-user-stories.md`). Every ticket adds its own tests. All tickets are required for Week 1, including live Bedrock. Done = `ruff check`, `ruff format --check`, `pytest` and `scripts.check_docs` pass, on `feature/week-01`.

## T1. Facts builder (US-1, 2, 3)

- New module in `app/modernization/` that reads the claim, its evidence and frozen snapshot through a narrow query. It does not use `get_claim` (findings 9, 12).
- Coverage through `coverage_view`, with unmigrated lines carrying no number.
- Evidence inventory with `#EV-…` links, verified counts and checksum state.
- Gap flags per spec D10; divergence compared on normalized views.
- Tests:
  - The 5-claim matrix.
  - After editing the live policy row, frozen coverage values are unchanged; the divergence warning may change.

## T2. Model input and output guards (US-3, 4)

- Build the allow-listed input from T1 facts (spec D4). Location is excluded. Scrub every free-text field sent: claim summary, evidence title, source and body.
- Output validator (spec D5), including conflict statements that must cite at least two evidence IDs.
- Tests:
  - A seeded holder name, address and several `AS400-…` variants placed in every free-text field sent are absent from the captured request.
  - A test asserts the exact set of fields sent, so a new field cannot be added silently; location is not among them.
  - Unknown ID, invented amount, any figure for the 250902 dwelling or deductible, and recommendation language are each rejected.

## T3. Bedrock gateway, fallback and logging (US-4, 5)

- Bedrock gateway implementing the existing `ModelGateway` (D2, D3); add boto3 and regenerate the lockfile. Config from environment variables only.
- Fallback renders the facts with a "narrative and conflict check not run" notice. It does not use the clipping gateway (finding 10).
- Allow-listed logging only (D9).
- Tests: a fake gateway; a patched boto3 client that fails if constructed; suite passes with `AWS_*` unset; captured logs contain only allowed metadata.

## T4. Brief UI (US-1 to 5)

- "Claim brief" section on claim detail under the header, titled "Frozen coverage limits and deductibles" with the D12 wording; links to existing evidence anchors.
- CSRF-protected POST that generates the narrative on demand; it checks `view_claim` on the server and writes nothing.
- Reword the "Automation may advise later" line (finding 17).
- Tests: row counts of claims, evidence, events, audit and outbox are unchanged; a role without `view_claim` is refused on a direct call; existing page tests still pass.

## T5. Conflict case test (US-2)

- In a test database only (the seed is not changed), append two statements to JVM-CL-260014 that disagree, using the existing evidence service.
- Tests: a fake narrative naming both IDs and what differs is accepted and shown; a narrative asserting a conflict citing fewer than two IDs is rejected; fallback shows "conflict check not run".

## T6. Minimal docs and live Bedrock check (US-5)

- Update only the lines made false: `docs/architecture.md:37`, `docs/roles-and-security.md:25,29`. Add the Bedrock environment variable names to the existing operations or README section that needs them. Write with LF endings.
- A manual script, outside pytest, runs the 5 seeded claims plus the T5 conflict case against live Bedrock with environment credentials. It records pass/fail only, with no output or credentials committed.
- Needs Q3 answered (model ID, region, credentials in environment variables).

## Order

T1 → T2 → T3 → T4 → T5 → T6.
