# Week 1 user stories

Persona: **Supervisor**, who assigns work after reading evidence. All data is synthetic. R = client requirement, S = safety constraint (see `docs/week-01-spec.md`).

## US-1 Evidence overview (R1, R2, R3)

As a supervisor, I want a short overview of the evidence on a claim, with links, so I can skip notes I don't need.

- Each evidence record is listed with its title, type, review status and source, and links to the full record.
- The overview shows how many records are verified, for example "2 of 2" on JVM-CL-260014 and "0 of 1" on JVM-CL-260015.
- A claim with no evidence (JVM-CL-260016) says so and nothing is invented.
- The overview works for any claim status, including decided claims.

## US-2 Missing and conflicting information (R3)

As a supervisor, I want gaps and conflicts called out, so I know what to chase.

- The brief flags: no evidence recorded, fewer than two verified records, records not yet verified or rejected, and records awaiting checksum backfill (EV-250119, EV-250163).
- The brief does not treat any evidence type as required for every claim.
- When two records disagree, the brief names both evidence IDs and says what differs.
- If the conflict check was not run (model off or failed), the brief says so and does not imply there are no conflicts.
- It flags a claim whose frozen coverage differs from the current policy record, without a false alarm when the values are equal.

## US-3 Frozen coverage (R2, S2, S3)

As a supervisor, I want the coverage limits and deductibles the claim was frozen with, so I see what the claim was judged on.

- It is shown as "Frozen coverage limits and deductibles". The brief states that policy wording and coverage determinations are not part of it. This is a proposed PoC limitation for Dana's confirmation.
- JVM-CL-250871 shows $338,000 dwelling, $33,800 other structures and $1,500 deductible.
- JVM-CL-250902 shows "Not migrated" for dwelling and deductible. No amount appears anywhere in the brief, including the narrative.
- Changes to the live policy never change a claim's frozen coverage values. They may change the divergence warning.
- JVM-CL-260015 lists only what the snapshot contains and does not say whether the loss is covered.

## US-4 Safe and human-led (R1, S1, S4)

As a supervisor and as an adjuster, I want the brief to stay out of decisions and out of policyholder data.

- The brief never recommends approving, denying or paying, and never states a coverage determination.
- Generating a brief changes no claim, evidence, event, audit or payment data.
- No policyholder detail or `AS400-*` reference reaches the model or the logs. This is checked for every field sent to the model (claim summary and evidence titles, sources and bodies, plus the structured fields). Location is not sent. The `AS400-*` reference still appears on the claim page as before.
- Existing claim pages and workflows behave as before; access follows the existing view permission, enforced on the server.

## US-5 Live Bedrock model with a safe fallback (R1, S5, S6)

As the delivery team, I want live Amazon Bedrock summaries without secrets in the repo, and tests that need none.

- A supervisor can generate a live narrative from Bedrock for a claim. It is labelled AI-generated, and each statement cites evidence IDs.
- Bedrock credentials and settings come only from environment variables.
- If Bedrock is not configured or fails, the supervisor still sees the full facts overview with a notice.
- The full test suite passes with no credentials and no network.
- A live check on the 5 seeded claims shows no invented figures, no recommendations, and conflicts named.
