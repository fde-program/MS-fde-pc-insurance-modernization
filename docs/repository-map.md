# Repository map

```text
.
├── app/
│   ├── legacy/          # Inherited surfaces: snapshot generations, Polaris import, FNOL v1
│   ├── modernization/   # Extension contracts and local baselines
│   ├── routes/          # HTML, read-only JSON, and the pinned /api/v1 bridge adapter
│   ├── services/        # Transactional claim/evidence workflows and the payment outbox
│   ├── static/          # Local design tokens, application CSS, progressive JS
│   ├── templates/       # Role-aware Jinja workbench
│   ├── auth.py          # Actor, CSRF, and permission enforcement
│   ├── db.py            # SQLite schema and transaction helper
│   ├── domain.py        # Roles, permissions, statuses, transition rules
│   ├── main.py          # FastAPI application factory
│   ├── repositories.py  # Joined reads, operations posture, transactional write facade
│   └── seed.py          # Deterministic mixed-generation seed
├── docs/                # Architecture, security, operations, handoff, ADRs
├── fixtures/            # Recorded Polaris extracts and FNOL v1 surge traffic
├── handoff/             # Producer evidence contract plus payments-compatible projection
├── scripts/             # Reset, pressure, mirror import, outbox dispatch, docs checks, Claim Brief live check
├── tests/               # Journey, security, fixture, page, seam, legacy-contract, handoff tests
├── training/evaluation/ # Retrieval evaluation cases
├── pyproject.toml       # Runtime and validation dependencies
└── run.py               # Loopback development entry point
```

## Dependency direction

```text
run.py
  -> app.main
     -> routes
        -> auth + domain
        -> claim/evidence services
           -> repositories
              -> SQLite transaction helper
```

Templates and static assets depend on route-provided view models. They do not call the database or own authorization. Modernization adapters depend on contracts and read repositories but cannot record claim decisions.

## Start points by task

| Task | Start here | Follow next |
|---|---|---|
| Run the product | `README.md` | `run.py`, `app/main.py` |
| Change a workflow rule | `app/domain.py` | relevant service and journey test |
| Change a page | relevant route | template, CSS, page/security tests |
| Extend a modernization seam | `app/modernization/contracts.py` | `app/modernization/local_baseline.py`, `docs/architecture.md` limits |
| Change the Claim Brief | `app/modernization/claim_brief.py` (facts), `app/modernization/claim_brief_model.py` (model input and output guard), `app/modernization/bedrock.py` (model gateway and fallback reasons) | `app/templates/_claim_brief.html`, `claim_brief_answers()` in `app/routes/web.py`, `tests/test_claim_brief_*.py`, `docs/tickets/` |
| Run the Claim Brief live check | `scripts/brief_live_check.py` (dry run by default) | `docs/week-01/evaluation.md`, `tests/test_claim_brief_eval.py`, `docs/adr/0006-claim-brief-model-boundary.md` |
| Run the next-request live gateway check | `scripts/next_request_live_check.py` (dry run by default) | `NextRequestGateway` in `app/modernization/bedrock.py`, `tests/next_request_fakes.py`, `docs/adr/0008-next-request-assistant.md` |
| Run the next-request evaluation or its report | `scripts/next_request_eval.py` (live run, dry run by default), `scripts/next_request_eval_report.py` | `tests/next_request_scenarios.py`, `tests/test_next_request_scenario_matrix.py` (offline scenarios), `tests/next_request_sample.py` (live claims and labels), `docs/week-03/evaluation-plan.md`, `docs/operations.md` |
| Prepare or run the Week 3 demo | `scripts/next_request_demo.py` | `docs/week-03/evaluation-plan.md` section 5, `tests/test_next_request_demo.py` |
| Change policy-wording search | `app/modernization/policy_documents.py` (catalog, resolver), `app/modernization/policy_retrieval.py` (hybrid search; frozen `policy_retrieval_config.json`), `app/modernization/policy_privacy.py`, `app/modernization/policy_results.py` (panel, amount check) | `app/routes/policy_documents.py`, `app/templates/_policy_wording.html`, `tests/test_policy_*.py`, `docs/adr/0007-policy-wording-retrieval.md` |
| Add policy documents or rerun ingestion | `scripts/policy_ingest.py` (dry run by default) | `scripts/policy_missing_documents.py`, `docs/operations.md`, `docs/week-02/findings.md` |
| Rerun the policy-wording evaluation | `scripts/policy_eval.py` (offline, stored vectors) | `scripts/policy_report_checks.py`, `scripts/policy_eval_appendix.py`, `docs/week-02/evaluation.md` |
| Reproduce an operational pressure | `docs/operations.md` | `scripts/pressure.py`, `scripts/mirror_import.py`, `scripts/dispatch_outbox.py` |
| Touch a legacy contract | `docs/adr/0004-fnol-v1-compatibility.md` | `app/legacy/`, `tests/test_fnol_v1.py`, `tests/test_mirror_import.py` |
| Inspect security | `docs/roles-and-security.md` | `app/auth.py`, route mutation, security tests |
| Change the next-request draft panel, trace or review | `app/modernization/next_request_view.py`, `app/modernization/next_request_review.py`, `app/templates/_next_request_run.html` | `docs/tickets/NR-09-draft-panel-trace-and-human-review.md`, `tests/test_next_request_review.py`, `tests/test_next_request_run_panel.py` |
| Change the next-request rules, wording or panel | `app/modernization/next_request_rules.py`, `app/templates/_next_request.html` | `docs/week-03/decision-table.md`, `tests/next_request_scenarios.py`, `tests/test_next_request_rules.py`, `tests/test_next_request_panel.py`, `scripts/next_request_preview.py` |
| Run the synthetic demo or activate a request line for it | `scripts/synthetic_demo.py` (`ACTIVATED_LINES`), `app/modernization/next_request_demo.py` (database mark) | `docs/tickets/NR-11-enable-scenarios-for-synthetic-demo.md` (approval table), `docs/operations.md`, `tests/test_synthetic_demo.py` |
| Change next-request runs, the cost budget or retention | `app/modernization/next_request_store.py`, tables in `app/db.py` | `scripts/purge_next_requests.py`, `scripts/upgrade_schema.py`, `tests/test_next_request_store.py`, `docs/week-03/security-privacy.md`, `docs/operations.md` |
| Change the partner-intake review flag | `app/modernization/next_request_intake.py`, `_next_request_panel` in `app/routes/web.py` | `app/legacy/fnol_v1.py` (read only), `tests/test_next_request_intake.py`, `docs/week-03/security-privacy.md` section 6 |
| Change the next-request read-only tools | `app/modernization/next_request_tools.py` | `tests/test_next_request_tools.py`, `docs/week-03/architecture.md` sections 3 and 4, `docs/week-03/security-privacy.md` section 4 |
| Change the next-request draft run, audit recovery, prompt or answer check | `app/modernization/next_request_draft.py`, `app/modernization/next_request_audit.py`, `app/modernization/next_request_prompt.py`, `prepare_next_request` in `app/routes/web.py` | `tests/test_next_request_draft.py`, `tests/test_next_request_draft_faults.py`, `tests/test_next_request_draft_races.py`, `tests/test_next_request_draft_recovery.py`, `tests/test_next_request_draft_deadline.py`, `tests/test_next_request_draft_helper.py`, `tests/test_next_request_prompt.py`, `tests/test_next_request_route.py`, `tests/test_next_request_capacity.py`, `docs/week-03/architecture.md` sections 5 to 9 |
| Change what the access log shows | `app/modernization/policy_logging.py` | `tests/test_next_request_route.py`, `tests/test_policy_review_b_p.py` |
| Protect a next-request assistant route or tool | `app/modernization/next_request_access.py` | `tests/test_next_request_access.py`, `tests/next_request_access_support.py`, `docs/week-03/security-privacy.md` |
| Validate the team handoff | `docs/handoff.md` | producer manifest, payments projection, handoff tests |
| Reset local data | `scripts/reset_db.py` | `app/seed.py` |
