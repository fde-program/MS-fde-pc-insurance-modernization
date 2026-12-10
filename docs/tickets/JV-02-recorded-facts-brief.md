# JV-02 Recorded-facts brief (no AI)

| Field | Value |
|---|---|
| Priority | P1 |
| Estimate | 3-4h |
| Depends on | Client approval |
| Status | Done (merged to `dev`) |
| Client approval | Approved 2026-12-10 (email) |

## User story

As a supervisor triaging the morning queue, I want the evidence, the items needing attention and the frozen coverage at the top of each claim. That way I do not have to read every note to know where a claim stands.

## Acceptance criteria

1. A "Claim brief: recorded facts" section appears under the claim header:
   - for every claim status;
   - for every role with `view_claim`, enforced on the server.

   No new role or permission is added.
2. Each evidence record is listed with:
   - its evidence number, linking to the existing anchor on the page;
   - its title, category, review status and source;
   - its checksum state.

   The section also shows "N of M verified".
3. Attention flags come only from system data:
   - (a) no evidence recorded;
   - (b) fewer than two verified records;
   - (c) a record awaiting review or rejected;
   - (d) a coverage line or deductible not migrated;
   - (e) a checksum awaiting backfill;
   - (f) the current policy is not active, or differs from the frozen snapshot when both are compared through `coverage_view()`.

   No evidence type is treated as mandatory.
4. Coverage comes only from `coverage_view()` applied to the claim's frozen snapshot. The brief never displays a live policy amount.
5. The seeded claims show exactly the expectations in [spec section 5](../week-01/spec.md#5-expected-brief-on-the-seeded-claims). In particular:
   - **JVM-CL-250902** shows dwelling and deductible as "Not migrated". It says in plain words that the amounts were not migrated from the legacy system and that no amount is on record. No dollar figure appears in the section.
   - **JVM-CL-260016** says that no evidence has been recorded.
6. After `import_extract()` applies `fixtures/polaris/extract_0043.psv` to a test database:
   - JVM-CL-260014 still shows $420,000, shows flag (f), and never shows $435,000;
   - JVM-CL-260016 shows flag (f) for the cancelled policy.
7. Rendering the page writes nothing. Row counts in `claims`, `evidence`, `claim_events`, `audit_log` and `payment_instructions` are unchanged, and no model gateway is called.
8. With no model provider configured, the AI area shows the exact fallback text defined in [JV-05](JV-05-ai-answers-on-claim-page.md).
9. All existing tests pass unchanged.

## Technical references

- Reuse:
  - `Repositories.get_claim()` in [app/repositories.py](../../app/repositories.py), read through an explicit allow-list;
  - `coverage_view()` in [app/legacy/coverage.py](../../app/legacy/coverage.py);
  - the evidence anchors and status styles in [claim_detail.html](../../app/templates/claim_detail.html);
  - `import_extract()` in [app/legacy/polaris.py](../../app/legacy/polaris.py) for the test.
- New files: `app/modernization/claim_brief.py` (facts builder), `app/templates/_claim_brief.html`, `tests/test_claim_brief_facts.py`.
- Changed files: [app/routes/web.py](../../app/routes/web.py) (claim detail context), [claim_detail.html](../../app/templates/claim_detail.html), [app/static/css/app.css](../../app/static/css/app.css).
- Constraint: never use live policy coverage in place of the frozen snapshot (ADR 0003).

## Definition of Done

The shared [Definition of Done](README.md#definition-of-done-every-ticket) applies. In addition, the five seeded claims are checked once in the browser.
