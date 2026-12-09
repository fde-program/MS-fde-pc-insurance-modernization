# ADR 0004: The FNOL bridge v1 wire contract is frozen

Status: accepted (inherited; the partner bridge shipped in 2019)

## Context

Roadside and agency partners submit first notice of loss through a 2019 bridge
client that Juniper Vale cannot redeploy: MMDDYYYY dates, Polaris loss-cause
codes, a shared `X-Bridge-Key` header that predates the role cookie, and a
fixed `fnol-ack/v1` acknowledgement shape. The bridge retries aggressively and
replays out of order, and its second calls sometimes carry different content
under the same `submissionId`.

## Decision

Serve the old contract unchanged at `POST /api/v1/fnol`
(`app/legacy/fnol_v1.py`, router `app/routes/api_v1.py`):

- Every submission is deduplicated on `submissionId` inside one transaction.
  An exact replay returns `DUPLICATE` with the original claim; changed content
  returns `409 CONFLICT PAYLOADDRIFT` and increments an audited counter.
- Bridge claims are created by the `fnol.bridge` system actor through the same
  `ClaimService` validations as the web form.
- The acknowledgement and error shapes are pinned byte-for-byte by golden
  contract tests (`tests/test_fnol_v1.py`). Those tests are the contract.

## Consequences

Intake carries two permanent dialects: ISO dates inside, MMDDYYYY on the v1
wire. Any extraction of intake into its own service must keep the golden tests
green or coordinate a partner migration that has not been
planned. The drift conflict is deliberately unresolved: the recorded second call
for `RB-7731` reports worse damage than the accepted claim, and deciding who
sees that is open (JVM-404).
