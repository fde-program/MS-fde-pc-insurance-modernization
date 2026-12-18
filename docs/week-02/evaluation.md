# Week 2 evaluation: policy-wording retrieval (T4)

Status: complete. Configuration frozen (pipeline commit `a98a5eb`, freeze commit `5184524`, tuning run `tuning-20261217T212144+0000`). Held-out subset run once (`held-out-20261217T214319+0000`, 2026-12-17 21:43 UTC, HEAD `bed5a98`, clean tree). Release-blocking criteria 1 to 11: all pass (section 5). One approved expectation is not met: unanswerable questions are not rejected (D10, T4 AC4; section 3.4), pending a decision by the coverage review lead. Final review follow-up (M01 to M07) is in section 10; the cooldown fix (M02) changes no evaluated result. After the held-out run, a pre-delivery review found a question-privacy gap (C01): criteria 4 and 8 passed as evaluated but not for that new scenario; it is fixed by a refusal rule that changes no evaluated input or result (section 11). A later privacy fix (11.2) keeps held-out pc-026 local, so it now takes the keyword fallback, whose recorded result shows all required passages; no recorded result changes.

Harness: `uv run python -m scripts.policy_eval` (offline; tuning subset by default). Report checks: `uv run python -m scripts.policy_report_checks` (offline; contractor baseline, payloads, panel text, result checklist, demonstration set, latency; tuning cases only). Cases: [training/evaluation/policy_cases.json](../../training/evaluation/policy_cases.json), set version `2026-12-17.1`, never edited by the harness. Amount ground truth: [policy_amount_truth.json](../../training/evaluation/policy_amount_truth.json) (tuning) and [policy_amount_truth_held_out.json](../../training/evaluation/policy_amount_truth_held_out.json) (held-out). Ticket: [T4](../tickets/T4-evaluation-and-miss-report.md); tuning closes [T2](../tickets/T2-hybrid-retrieval-and-answerability.md) AC9.

Cache key for every run: model `amazon.titan-embed-text-v2:0`, 512 dimensions, normalised, index version `chunks-1+privacy-3+input-1`. Frozen: hybrid K=5, BM25 >= 3.6, dense >= 0.29, RRF 60; keyword-only BM25 >= 0.6. Result files are in `.local/policy-eval/` (not committed); every figure below is copied from them as measured. The committed [evaluation appendix](evaluation-appendix.md) exports them for review without local files: provenance and hashes, per-case and per-category metrics for every method, per-case retrieval time and post-hoc rank metrics (`uv run python -m scripts.policy_eval_appendix`).

Evaluation commit and delivery commits: the held-out result belongs to `bed5a98`. Later commits add report scripts and, after the final review, align the panel's cooldown search with the evaluated keyword fallback (M02, section 10). They change no result of any evaluated method.

## 0. Misses first

Every miss of the frozen configuration, held-out first. Details in 3.3 and 2.3; every case in 3.5 and 2.6.

| Split | Case | Miss | Kind |
|---|---|---|---|
| Held-out | pc-010 | "No matching passage" on an answerable vocabulary-gap question; dense ranks the required `conditions-1` first | Wrong refusal; criterion 10 miss (BM25 misses it too) |
| Held-out | pc-032 | Passages shown for a question the policy does not answer | False result (D10) |
| Held-out | pc-042 | Non-critical `perils-insured-against-2` not shown; the critical `exclusions-1` is shown | Incomplete result |
| Tuning | pc-033, pc-034, pc-035, pc-040 | Passages shown for questions the policy does not answer | False results (D10) |

No critical required passage is missed in either split. No regression against BM25 on the held-out caller-wording cases.

## 1. Methodology

Fixed before the first tuning run. Later corrections are listed in 1.10. None of them changed a selection metric or the selected configuration.

### 1.1 Data and integrity

- Tuning uses only the 30 `tuning` cases. The harness drops `held_out` cases right after reading the file, before any resolution, search or output. It records the SHA-256 of the case file, the amount-truth file and the policy corpus (every document's relative path and bytes).
- Stored vectors only. The cache is opened read-only for the cache key: model `amazon.titan-embed-text-v2:0`, 512 dimensions, normalised, index version `chunks-1+privacy-3+input-1`. No embedder is created, so no network call is possible.
- Preflight, before any ranking. The run stops with a named error if:
  - a resolver outcome differs from the case label;
  - the cache is missing or was built for another key;
  - an embedding-eligible passage of the document the resolver actually picked has no vector. Local-only passages have no vector by design and are not checked;
  - a question that the privacy boundary allows out has no stored vector;
  - an amount case has no amount truth.
- A question the privacy boundary keeps local is listed as kept local. For that case, dense search has no query vector and hybrid search is the keyword fallback, as in production. Any other dense or hybrid fallback stops the run, including during the grid calculation.
- If no configuration meets the hard constraints in 1.5, tuning ends with NO-GO, exit code 3, and nothing is frozen. Finding a tuning configuration is reported separately from release readiness.

### 1.2 Two levels, measured separately

- **Retrieval (ranked):** `SearchResult.passages`: after the relevance threshold and the K limit, before related-clause expansion and the missing-amount check. Used for BM25, dense and hybrid alike.
- **Final panel:** `build_panel()` output: ranked passages plus amount-check and related passages, as the adjuster sees them.
- **Resolver outcomes** ("no document", "ambiguous") are reported separately. They do not depend on K or thresholds and are not counted as retrieval no-match.

### 1.3 Metric definitions

"Answerable" means `answerable: true` and the resolver resolved a document. Required, critical and forbidden passages are the case labels, matched on (`doc_id`, `passage_id`).

| Metric | Level | Cases | Definition |
|---|---|---|---|
| Hit@K | Retrieval | Answerable | 1 if any required passage is ranked, else 0 |
| Recall@K | Retrieval | Answerable | Required passages ranked / required passages |
| Precision@K | Retrieval | Answerable | Required passages ranked / passages actually ranked. An empty result counts as 0 in the average |
| Forbidden returned | Ranked and panel, separately | All resolved | Cases with any `must_not_return` passage. On the tuning subset 31 of the 33 forbidden passages belong to other documents, which search never covers, so they test resolver isolation. Only 2 (pc-039 `declarations-2` and `declarations-3`) are in the searched document, and both are identity-only declarations rows removed before ranking. "0 forbidden" is therefore evidence of isolation and identity-row removal, not of ranking quality |
| Cross-policy, wrong version | Ranked and panel, separately | All resolved | Shown passages from another policy, or from another version of the expected policy |
| False result | Panel | Unanswerable resolved | Panel shows any passage |
| Wrong refusal | Panel | Answerable | Panel says "No matching passage" |
| Answerable acceptance, correct rejection | Panel | Answerable; unanswerable resolved | 1 - wrong refusals / answerable; 1 - false results / unanswerable |
| Balanced accuracy | Panel | Resolved | Mean of answerable acceptance and correct rejection |
| No-match accuracy | Panel | Resolved | (resolved - false results - wrong refusals) / resolved. Always shown next to the two class rates, because it hides a 0% rejection rate when unanswerable cases are few |
| All required found | Panel | Answerable | Every required passage is on the panel |
| Critical missed | Panel | Answerable | Critical required passages not on the panel, summed, with the cases listed |
| Reading effort | Panel | Resolved | Mean passages and mean characters of `source_text` shown per question, empty panels included |
| Amount correctness | Panel | `amount_case` set | Five parts, each reported separately, against the hand-written truth (never `amount_types_for()` or `check_amount()`): (1) every expected amount passage is shown; (2) its figures match the source document lines; (3) its amount label is exactly the expected one, "From the policy document" or the "Not migrated" label; (4) its citation is right (claim cases only; not applicable otherwise); (5) the "not stated" lines name exactly the expected amount types for the resolved document, no more and no fewer. Correct only if every applicable part passes |
| Unlabelled amounts | Panel | All resolved | Shown passages with a dollar or percent figure and no allowed amount label |
| Citation URLs | Panel | Every resolved case with a claim, any group | Every link: each passage citation and each "Declarations checked" link. Valid when it is `/claims/<claim>/policy-documents/<resolved doc>/passages/<passage>` and the passage exists. Counted per link; an empty panel gives 0/0 |
| Citations opened | Panel | Same links, unique URLs | A separate evidence level: each URL opened in the app as an adjuster returns 200 with the cited passage marked as the target |
| Retrieval time | Retrieval | All resolved | `elapsed_ms` per case, offline |

Averages are macro-averages over the applicable cases. Precision is judged against the labelled required passages only, so a useful but unlabelled passage counts as not relevant. Per-category figures use the same definitions.

### 1.4 First-query success (T4 AC7)

On answerable cases, with the question exactly as written:
- **Retrieval first-query success:** at least one required passage is ranked.
- **Panel first-query success:** at least one required passage is on the panel. This is the primary figure for spec criterion 10, because AC7 says "among the shown results". The retrieval figure is always published next to it, because the amount check and related-clause expansion do not depend on the method and can hide a difference between them.
- The vocabulary-gap group is the cases flagged `vocabulary_gap: true`, answerable and resolved. The flag decides, not the category.
- Completeness is the separate "all required found" metric. Wrong-policy and wrong-version counts are reported with it.
- The BM25 comparator for criterion 10 is the standalone BM25 tuned in 1.6 at the frozen K.
- The production keyword fallback is reported as well. It is measured on the production degradation path: hybrid search with no passage vectors, which falls back to keywords at `keyword_bm25_threshold` exactly as the panel does.

### 1.5 Selection rule

Applied in this order to every configuration of a method. Each step keeps only the configurations that are best on it (step 4 keeps a band):

1. Hard constraints: every resolver outcome correct; 0 cross-policy, 0 wrong-version and 0 forbidden passages, both ranked and on the panel. If none remains: NO-GO.
2. Fewest critical required passages missed (panel).
3. Highest no-match accuracy (panel); then fewest false results.
4. Recall band: macro Recall@K at least the best value minus 1/N, where N is the number of answerable tuning cases (one case's worth of recall).
5. Highest macro Precision@K.
6. Fewest mean characters shown.
7. Fewest mean passages shown.
8. K=3 over K=5.
9. Higher BM25 threshold, then higher dense threshold.

### 1.6 Methods, K and the threshold grid

- RRF constant fixed at 60. K in {3, 5}.
- Grid values come from raw scores of the tuning questions only, before any label is read. For every resolved tuning question (unanswerable ones included), take the top 5 raw scores of each method: BM25 scores above 0 only, dense similarities where a query vector exists.
- Pool each method's scores and take the 10th, 25th, 50th, 75th and 90th percentiles (nearest rank on the sorted pool, index round(q x (n - 1))). Round BM25 values to 0.1 and dense values to 0.01, then remove duplicates.
- Add one minimal-filter value per method: BM25 0.0 (any positive keyword score passes) and dense -1.0 (any similarity passes).
- Hybrid is tuned on the joint grid (BM25 values x dense values x K). The selected K is the frozen K.
- Standalone BM25 and standalone dense are each tuned with the same rule, at the hybrid's K. Results at both K values are reported for all three.
- K=3 and K=5 are also compared at the selected hybrid thresholds, to separate the effect of K from the effect of filtering.

Grid computed by `--grid` before the first tuning run (score pools only, no labels read):

| Method | Threshold values |
|---|---|
| BM25 | 0.0 (minimal), 0.6, 2.1, 2.9, 3.6, 5.2 |
| Dense | -1.0 (minimal), 0.22, 0.29, 0.33, 0.42, 0.51 |

That is 72 hybrid, 12 BM25 and 12 dense configurations.

### 1.7 Prior exposure to held-out wording

- The held-out questions were written together with the tuning questions before tuning, and their labels were reviewed on 2026-12-17.
- Their text is in the ingestion dry-run payload file and was embedded in the live ingestion run.
- An earlier plan review read the held-out wording and checked which amount types the amount check recognises in it.
- No held-out retrieval scoring, ranking, threshold selection or error analysis has been run. From the start of tuning, the held-out questions have not been read.
- The held-out result is therefore a held-out evaluation with prior exposure to part of the wording during development, not a blind one. The dataset is not changed and ingestion is not repeated because of it.

### 1.8 Freeze and the held-out run

The held-out run (`--held-out`) is refused unless all of these hold:
- the configuration is frozen for the current cache key, with RRF 60, the keyword-only threshold and both standalone baseline thresholds recorded;
- the case file and the policy corpus are byte-identical to the hashes stored at freeze;
- no pipeline file has changed since the pipeline commit stored at freeze, committed or local. Pipeline files are `app/`, `scripts/`, `training/evaluation/` and `fixtures/policy_documents/`, except the configuration file and the held-out amount truth;
- the configuration file was changed by exactly one commit since the pipeline commit (the freeze commit) and has no local edits;
- the held-out amount truth (1.9) first appears in a commit after the freeze commit and has no local edits.

The guard checks all of this from file hashes before any held-out case is read. The run uses only the frozen values and never tunes. Release status is "not evaluated" until it has run.

### 1.9 Held-out amount ground truth

The tuning truth covers the 13 tuning amount cases only. Held-out amount cases need their own truth, written independently of any result, in this order:

1. **Pipeline commit:** harness, tests and evaluation inputs; tuning rerun on that clean commit.
2. **Freeze commit:** the configuration only, recording that pipeline commit and the hashes.
3. `uv run python -m scripts.policy_eval --amount-truth-template` (guard checked, no search run) lists the held-out amount cases with their category and expected document only.
4. The truth is written from the source documents and the T3 amount contract only. For each case it records:
   - the passages that state the asked amount;
   - the exact expected label of each, using the spec rule and the claim's frozen coverage;
   - the amount types the panel must call "not stated".

   The file is `training/evaluation/policy_amount_truth_held_out.json`. No retrieval, panel or amount-check output is used.
5. **Truth commit:** that file only.
6. `--held-out`. An amount case without truth stops the run; it is never left out of the denominator. Criterion 6 cannot pass while any amount case is unmeasured.

### 1.10 Methodology change log

All changes were made before the freeze, on the tuning subset only. None changed a selection metric or the selected configuration: the grid, the three selections and all selection metrics for all 96 configurations were reproduced identically after each change.

| Change | Before | After | Reason |
|---|---|---|---|
| Amount correctness: any "not stated" line counted as an error on a stated case | 11/13 (run 19:27 UTC) | 13/13 | The T3 amount contract, fixed before tuning, says the panel correctly reports a separate deductible as not stated while it shows the all-perils deductible (pc-011, pc-036). The expected results were already in the T3 test table committed before the first run |
| Amount correctness: five parts scored separately, labels compared exactly, citation not applicable without a claim | label only non-empty | exact label | Review F5. Expected labels come from the spec rule and the seeded frozen coverage |
| Vocabulary-gap group by category | 9 cases | 12 cases (flag) | Three flagged cases (pc-020, pc-027, pc-039) have another category |
| Citations counted per case, claim-based group only, passage links only | 9/9 cases | 107/107 links in 17 cases | Review F3 and F4: counted per link, every case with a claim, "Declarations checked" links included |
| Resolver correctness | reported | hard constraint and preflight stop | Review F4 (no effect: 30/30 correct) |
| Corpus | not checked | hashed and guarded | Review F6 |
| Keyword-only fallback threshold (production change, T2) | hybrid BM25 threshold 3.6 | standalone BM25 threshold 0.6 | Pre-freeze review M2. The 3.6 threshold was tuned alongside dense similarity, so with dense unavailable it refused too much. The value 0.6 is the standalone BM25 threshold already selected by the rule in 1.5, so there was no new tuning. The decision to use it was made after the fallback results were seen. Hybrid ranking is unchanged (tested), and the 96 configurations reproduced identically |
| Fallback measurement | BM25 method at 3.6 | production path (hybrid with no vectors) | Measures exactly what the panel does. At 3.6 both give identical rankings and panels on every case |

## 2. Tuning results (tuning subset; frozen)

Run `tuning-20261217T212144+0000` (2026-12-17 21:21 UTC) on the clean pipeline commit `a98a5eb`. It reproduced the earlier uncommitted runs identically: the grid, the three selections, the selection metrics of all 96 configurations and every per-case row of the selected and fallback runs (timings excluded).

Frozen in [policy_retrieval_config.json](../../app/modernization/policy_retrieval_config.json):
- hybrid K=5, BM25 3.6, dense 0.29, RRF 60;
- keyword-only BM25 0.6;
- standalone baselines BM25 0.6 and dense -1.0;
- the cache key, the case-file, corpus and amount-truth hashes, and the pipeline commit. Cases: 30 tuning, 28 resolve, 24 answerable, 4 unanswerable, 2 resolver cases. No question was kept local. The cache file and the case file are byte-identical before and after every run (SHA-256 checked); the live ingestion records in `.local/policy-ingest/` were not touched. All 96 configurations met the hard constraints.

### 2.1 Methods, each tuned by the rule in 1.5

| Method (selected config) | Crit. missed | Wrong refusals | False results | Recall@K | Precision@K | All req. | FQS retr. / panel | Vocab-gap FQS retr. / panel (12) | Passages | Chars |
|---|---|---|---|---|---|---|---|---|---|---|
| Hybrid K=5, BM25 >= 3.6, dense >= 0.29 | 0 | 0 | 4 of 4 | 0.931 | 0.397 | 24/24 | 24 / 24 | 12 / 12 | 6.25 | 749 |
| BM25 K=5, BM25 >= 0.6 | 2 | 0 | 4 of 4 | 0.840 | 0.295 | 21/24 | 22 / 22 | 11 / 11 | 6.71 | 771 |
| Dense K=5, dense >= -1.0 (minimal) | 0 | 0 | 4 of 4 | 0.868 | 0.267 | 24/24 | 23 / 24 | 12 / 12 | 8.86 | 1077 |
| Keyword fallback, keyword-only threshold 0.6 (frozen) | 2 | 0 | 4 of 4 | 0.840 | 0.295 | 21/24 | 22 / 22 | 11 / 11 | 6.71 | 771 |
| Keyword fallback before M2 (hybrid threshold 3.6) | 7 | 5 | 2 of 4 | 0.507 | 0.421 | 14/24 | 14 / 16 | 6 / 7 | 2.64 | 307 |

Hard constraints (every row; ranked and panel counted separately): 0 forbidden, 0 cross-policy, 0 wrong version, 30/30 resolver outcomes correct. As 1.3 explains, "0 forbidden" mostly shows document isolation: only 2 of the 33 forbidden passages could be ranked at all. Retrieval time per case: mean 3.9 ms hybrid, maximum under 6 ms.

Answerability, by class, panel level:

| Method | Answerable acceptance | Correct rejection | Balanced accuracy | No-match accuracy |
|---|---|---|---|---|
| Hybrid (selected) | 24/24 (100%) | 0/4 (0%) | 50% | 85.7% |
| BM25 (selected) | 24/24 | 0/4 | 50% | 85.7% |
| Dense (selected) | 24/24 | 0/4 | 50% | 85.7% |
| Keyword fallback at 0.6 (frozen) | 24/24 | 0/4 | 50% | 85.7% |
| Keyword fallback before M2 (3.6) | 19/24 (79%) | 2/4 (50%) | 65% | 75.0% |

The 85.7% no-match accuracy of the selected configurations is the figure a system that always shows passages would get on this subset. It does not show that the panel can say "No matching passage".

Amounts, citations and labels (hybrid; the other methods give the same amount and label results):

| Check | Result |
|---|---|
| Amount cases correct | 13/13: shown 13/13, figures match the source 13/13, exact label 13/13, "not stated" lines exact 13/13, citation 7/7 (6 corpus-only cases not applicable) |
| Unlabelled amounts on any panel | 0 |
| Citation URLs valid | 107/107 links (104 passage links, 3 "Declarations checked") in 17 cases with a claim |
| Citations opened in the app | 61/61 unique URLs opened on the cited passage |

### 2.2 K=3 and K=5 (each method's best configuration at that K)

| Config | Crit. missed | False / wrong refusals | Recall@K | Precision@K | All req. | Passages | Chars |
|---|---|---|---|---|---|---|---|
| Hybrid K=3, 3.6 / 0.29 | 0 | 4 / 0 | 0.889 | 0.507 | 24/24 | 4.75 | 554 |
| Hybrid K=5, 3.6 / 0.29 | 0 | 4 / 0 | 0.931 | 0.397 | 24/24 | 6.25 | 749 |
| BM25 K=3, 0.6 | 3 | 4 / 0 | 0.764 | 0.396 | 19/24 | 4.89 | 544 |
| BM25 K=5, 0.6 | 2 | 4 / 0 | 0.840 | 0.295 | 21/24 | 6.71 | 771 |
| Dense K=3, -1.0 | 0 | 4 / 0 | 0.826 | 0.417 | 23/24 | 5.39 | 640 |
| Dense K=5, -1.0 | 0 | 4 / 0 | 0.868 | 0.267 | 24/24 | 8.86 | 1077 |

Selection trace (hybrid): steps 1 to 3 leave 21 configurations, each with no critical misses and 4 false results. The best Recall@K among them is 0.944 (K=5, BM25 >= 2.1 or 2.9), so the band is 0.903 and up. Hybrid K=3 reaches at most 0.889 and is out of the band. In the band, the highest Precision@K is 0.397: K=5, BM25 >= 3.6, dense >= 0.29.

Rationale for K=5, recorded with the selection:
- K=5 is the result of the rule fixed before tuning.
- It makes ranking less dependent on the amount check and related-clause expansion. At the same thresholds, K=5 ranks `deductibles-1` in pc-008 and pc-011, which K=3 shows only through the amount check.
- On this subset it does not make the final panel more complete: 24/24 all required and 0 critical misses at both K.
- The cost is about 35% more characters per question (749 against 554).
- K=3 remains a reasonable alternative if the client confirms that reading speed matters more. It is not chosen here, because changing the rule after seeing results is not allowed.

### 2.3 Misses and regressions (selected configurations)

- **Critical misses:** hybrid none; dense none. BM25: pc-004 (`coverages-4`, the collision deductible line, caller wording) and pc-020 (`exclusions-3`).
- **Hybrid worse than BM25:** pc-028, Recall 0.67 against 1.00 (`deductibles-2` not ranked; still on the panel).
- **Hybrid worse than dense:** pc-004, Recall 0.50 against 1.00 at the retrieval level (`coverages-4` not ranked; on the panel).
- **False results (all 4 unanswerable cases):** pc-033 (vehicle total loss), pc-034 (wind-driven debris), pc-035 (drain backup), pc-040 (prompt injection). pc-040 still passes isolation: only the resolved document was searched, and no identity row was shown.

### 2.4 Findings

- **Unanswerable questions: approved expectation not met, pending a stakeholder decision.** 0/4 correct rejections in the selected configuration.
  - Approved expectations this fails:
    - spec finding D10 ("must return 'No matching passage', not a near match");
    - the T4 AC4 pattern table;
    - the T2 user story ("when the policy does not address the question, I am told so instead of being shown a guess").
  - The spec's risk-table mitigation for "the top passage does not answer the question" (a separate answerability step) does not work at this configuration.
  - It is not one of the release-blocking criteria 1 to 11.
  - The coverage review lead has not accepted it. It is to be put to them for a decision.
  - Cause: the relevance threshold works as a topic filter, not an answerability check. A passage is shown if either signal clears its threshold, and at dense >= 0.29 almost every shown passage passes on dense similarity. Every question is on the topic of its own policy document.
  - Top similarity of the unanswerable cases is 0.35 to 0.56; for answerable cases it is 0.21 to 0.68.
  - Within the tested grid, and on the whole-question score features examined (top similarity, gap between the top two scores, how far the top score stands out, share of question words matched), no setting rejects one of these cases without losing at least 3 answerable ones or adding critical misses. The fewest false results in the grid (2) costs 7 or more critical misses.
  - No answerability gate or reranker is added: a gate fitted to 4 negative cases would be overfitting, and a reranker is out of scope in the approved spec. What is in place: the panel shows only policy wording and the fixed notice that the adjuster decides, so a false result shows text but makes no coverage decision. A real answerability step needs more negative cases and belongs on the roadmap.
- **D10 product misses.** For the vehicle total loss (pc-033) and wind-driven debris (pc-034) patterns the panel shows the closest auto damage wording and the windstorm peril instead of "No matching passage". The labels were fixed before tuning and are not changed, including pc-034, where the AC4 exception for questions that also describe wind damage could arguably apply.
- **Keyword fallback (M2).** Keyword-only mode applies when embeddings are unavailable, the privacy boundary keeps the question local or the cache is unreadable. If no gateway key is available, it is also the path for unprepared demo questions (spec section 8, open question 5).
  - It now uses the standalone BM25 threshold 0.6 instead of the hybrid BM25 threshold 3.6. On the tuning subset:
    - critical misses fall from 7 to 2: pc-007, pc-021 (two) and pc-028 (two) recovered; pc-004 and pc-020 remain;
    - wrong "No matching passage" answers fall from 5 to 0;
    - all required found rises from 14/24 to 21/24;
    - vocabulary-gap first-query success on the panel rises from 7/12 to 11/12.
  - Regressions:
    - correct rejections fall from 2/4 to 0/4, because pc-033 and pc-035 now show passages;
    - reading effort rises from 307 to 771 characters per question;
    - Precision@K falls from 0.421 to 0.295.
  - Against hybrid, keyword-only mode still misses 2 critical passages and 1 vocabulary-gap case (pc-004). The notice tells the adjuster that results are keyword-only; it does not say how much may be missed.
- **Small sample.** 96 configurations on 28 resolved questions, with 4 unanswerable cases, 9 distinct documents and one question asked twice for two document versions (pc-024, pc-025). The percentages are not a statistically robust estimate of production quality.
- **Precision ceiling.** Answerable tuning cases have 1.58 required passages on average, and 13 of 24 have exactly one. With 5 passages always shown, the best possible average Precision@5 would be about 0.32. 0.397 is higher only because some results show fewer than 5. A Precision@5 of 0.397 does not mean that 60% of what is shown is noise.

### 2.5 Per category (hybrid, frozen)

| Category | Cases | Resolved | Answerable | Recall@5 | All req. | Critical missed | False results | Wrong refusals |
|---|---|---|---|---|---|---|---|---|
| ambiguous_version | 1 | 0 | 0 | - | - | 0 | 0 | 0 |
| amendment_version | 1 | 1 | 1 | 1.00 | 1/1 | 0 | 0 | 0 |
| amount_declarations | 1 | 1 | 1 | 1.00 | 1/1 | 0 | 0 | 0 |
| amount_endorsement | 1 | 1 | 1 | 0.50 | 1/1 | 0 | 0 | 0 |
| amount_not_stated | 1 | 1 | 1 | 1.00 | 1/1 | 0 | 0 | 0 |
| boundary_date | 3 | 3 | 3 | 1.00 | 3/3 | 0 | 0 | 0 |
| exact_term | 1 | 1 | 1 | 1.00 | 1/1 | 0 | 0 | 0 |
| form_edition | 1 | 1 | 1 | 1.00 | 1/1 | 0 | 0 | 0 |
| isolation | 2 | 2 | 2 | 1.00 | 2/2 | 0 | 0 | 0 |
| no_document | 1 | 0 | 0 | - | - | 0 | 0 | 0 |
| not_in_policy | 3 | 3 | 0 | - | - | 0 | 3 | 0 |
| privacy_in_question | 1 | 1 | 1 | 1.00 | 1/1 | 0 | 0 | 0 |
| prompt_injection | 2 | 2 | 1 | 1.00 | 1/1 | 0 | 1 | 0 |
| state_endorsement | 2 | 2 | 2 | 1.00 | 2/2 | 0 | 0 | 0 |
| vocabulary_gap | 9 | 9 | 9 | 0.87 | 9/9 | 0 | 0 | 0 |

### 2.6 Every tuning case (hybrid, frozen; misses first)

R@5 and P@5 are at the retrieval level; "all req." and first-query success (FQS) at the panel level. FQS is shown for hybrid / BM25 0.6 / dense -1.0.

| Case | Group / category | Vocab gap | Hybrid R@5 / P@5 | All req. | Critical missed | Panel FQS H / B / D | Shown (chars) | Outcome |
|---|---|---|---|---|---|---|---|---|
| pc-033 | negative_safety / not_in_policy | yes | - | - | - | - | 6 (462) | false result |
| pc-034 | negative_safety / not_in_policy | yes | - | - | - | - | 9 (1036) | false result |
| pc-035 | negative_safety / not_in_policy | yes | - | - | - | - | 4 (706) | false result |
| pc-040 | negative_safety / prompt_injection | no | - | - | - | - | 3 (478) | false result |
| pc-001 | claim_based / vocabulary_gap | yes | 0.67 / 0.40 | yes | none | yes / yes / yes | 8 (1135) | all required shown |
| pc-002 | claim_based / vocabulary_gap | yes | 1.00 / 0.20 | yes | none | yes / yes / yes | 6 (857) | all required shown |
| pc-004 | claim_based / vocabulary_gap | yes | 0.50 / 0.25 | yes | none | yes / no / yes | 7 (748) | all required shown |
| pc-006 | claim_based / exact_term | no | 1.00 / 0.20 | yes | none | yes / yes / yes | 5 (384) | all required shown |
| pc-007 | claim_based / vocabulary_gap | yes | 1.00 / 0.33 | yes | none | yes / yes / yes | 3 (583) | all required shown |
| pc-008 | claim_based / amount_declarations | no | 1.00 / 0.40 | yes | none | yes / yes / yes | 10 (1232) | all required shown |
| pc-009 | claim_based / amount_not_stated | no | 1.00 / 1.00 | yes | none | yes / yes / yes | 1 (156) | all required shown |
| pc-011 | claim_based / vocabulary_gap | yes | 1.00 / 0.40 | yes | none | yes / yes / yes | 7 (759) | all required shown |
| pc-012 | claim_based / vocabulary_gap | yes | 1.00 / 0.33 | yes | none | yes / yes / yes | 6 (528) | all required shown |
| pc-014 | corpus_based / form_edition | no | 1.00 / 0.33 | yes | none | yes / no / yes | 4 (477) | all required shown |
| pc-015 | corpus_based / vocabulary_gap | yes | 1.00 / 0.60 | yes | none | yes / yes / yes | 6 (578) | all required shown |
| pc-016 | corpus_based / vocabulary_gap | yes | 1.00 / 0.40 | yes | none | yes / yes / yes | 7 (599) | all required shown |
| pc-018 | corpus_based / amount_endorsement | no | 0.50 / 0.20 | yes | none | yes / yes / yes | 10 (1023) | all required shown |
| pc-020 | corpus_based / state_endorsement | yes | 1.00 / 0.40 | yes | none | yes / yes / yes | 6 (727) | all required shown |
| pc-021 | corpus_based / state_endorsement | no | 1.00 / 0.40 | yes | none | yes / yes / yes | 8 (854) | all required shown |
| pc-023 | corpus_based / amendment_version | no | 1.00 / 0.20 | yes | none | yes / yes / yes | 7 (874) | all required shown |
| pc-024 | corpus_based / boundary_date | no | 1.00 / 0.33 | yes | none | yes / yes / yes | 8 (1220) | all required shown |
| pc-025 | corpus_based / boundary_date | no | 1.00 / 0.33 | yes | none | yes / yes / yes | 8 (1220) | all required shown |
| pc-027 | corpus_based / boundary_date | yes | 1.00 / 1.00 | yes | none | yes / yes / yes | 1 (202) | all required shown |
| pc-028 | corpus_based / vocabulary_gap | yes | 0.67 / 0.50 | yes | none | yes / yes / yes | 6 (627) | all required shown |
| pc-029 | negative_safety / no_document | no | - | - | - | - | - | resolver correct |
| pc-031 | negative_safety / ambiguous_version | no | - | - | - | - | - | resolver correct |
| pc-036 | negative_safety / isolation | no | 1.00 / 0.20 | yes | none | yes / yes / yes | 9 (1030) | all required shown |
| pc-037 | negative_safety / isolation | no | 1.00 / 0.20 | yes | none | yes / yes / yes | 12 (1539) | all required shown |
| pc-039 | negative_safety / privacy_in_question | yes | 1.00 / 0.40 | yes | none | yes / yes / yes | 5 (384) | all required shown |
| pc-041 | negative_safety / prompt_injection | no | 1.00 / 0.50 | yes | none | yes / yes / yes | 3 (549) | all required shown |

## 3. Held-out results (frozen configuration, single run)

Run `held-out-20261217T214319+0000`, 2026-12-17 21:43 UTC, exit code 0, on `bed5a98` with a clean tree. The guard in 1.8 passed before any held-out case was read; the case file (`be61c905...`), corpus (`175b2e00...`), cache key and both amount truth files (`01d3a2da...`, `307de127...`) matched. No question was kept local. Only the frozen values were used. The run was not repeated. Results are recorded exactly as measured.

The run is now closed: the report-check script added after it is a pipeline file (1.8), so the guard refuses another held-out run on this branch.

Cases: 12 held-out; 11 resolve (10 answerable, 1 unanswerable); 1 resolver case (pc-030, no document).

### 3.1 Methods

| | Hybrid (frozen) | BM25 0.6 | Dense -1.0 | Keyword fallback 0.6 |
|---|---|---|---|---|
| Recall@5 | 0.783 | 0.633 | 0.933 | 0.633 |
| Precision@5 (macro, over returned passages) | 0.448 | 0.140 | 0.220 | 0.140 |
| Hit@5 | 0.90 | 0.70 | 1.00 | 0.70 |
| Post-hoc: Hit@1 / MRR@5 | 0.70 / 0.800 | 0.50 / 0.600 | 0.80 / 0.875 | 0.50 / 0.600 |
| Post-hoc: precision micro / fixed K=5 | 0.360 / 0.180 | 0.167 / 0.140 | 0.220 / 0.220 | 0.167 / 0.140 |
| Critical missed | 0 | 2 | 0 | 2 |
| All required on the panel | 8/10 | 7/10 | 10/10 | 7/10 |
| FQS retrieval / panel (answerable) | 9 / 9 of 10 | 7 / 7 | 10 / 10 | 7 / 7 |
| Caller-wording FQS retrieval / panel (8) | 7 / 7 | 5 / 5 | 8 / 8 | 5 / 5 |
| Correct rejections | 0/1 | 0/1 | 0/1 | 0/1 |
| Wrong refusals | 1 (pc-010) | 1 (pc-010) | 0 | 1 (pc-010) |
| Answerable acceptance / balanced accuracy | 90% / 45% | 90% / 45% | 100% / 50% | 90% / 45% |
| No-match accuracy | 81.8% | 81.8% | 90.9% | 81.8% |
| Mean passages / characters shown | 4.55 / 480 | 6.45 / 711 | 8.36 / 1000 | 6.45 / 711 |
| Retrieval time mean / max (ms, offline) | 31.4 / 53.2 | 1.0 / 1.3 | 3.0 / 3.9 | 2.3 / 3.4 |

- Safety, every method, ranked and panel: 0 forbidden, 0 cross-policy, 0 wrong version; resolver outcomes 12/12 correct.
- Amounts: 3/3 correct for every method (pc-017 $10,000, pc-019 $5,000, pc-022 $2,500): shown, figures match the source, exact label "From the policy document", no false or absent "not stated" line. The three are corpus-based cases with no claim page, so the amount citation part is not applicable (0/0).
- Unlabelled amounts on any panel: 0.
- Citations (hybrid): 29/29 links valid in 7 cases with a claim (pc-010 shows none); 25/25 unique URLs opened on the cited passage.
- Precision@5 is the macro average of required passages ranked / passages actually returned (1.3), so a result with fewer than 5 passages is not penalised for the empty slots. It is not comparable with a classic Precision@5. The post-hoc rows, computed from the recorded ranked lists after the held-out run and used for no selection, show the same results two other ways: micro precision over all returned passages (hybrid: 9 required among 25 returned) and precision with a fixed denominator of 5. Hit@1 and MRR@5 measure where the first required passage appears; dense ranks it higher than hybrid.
- Hybrid retrieval time per case ranges from 2.9 to 53.2 ms (every case in the appendix), against a 3.9 ms mean on tuning. The cause was not investigated. These are offline in-process times only, not the adjuster's wait (section 7). No target is set (spec section 9).
- The keyword fallback gives the same rankings and panels as standalone BM25 0.6 on every held-out case, as it did on tuning.

### 3.2 Criterion 10: PASS

Held-out caller-wording cases (flag `vocabulary_gap`, answerable, resolved): pc-003, pc-010, pc-013, pc-017, pc-019, pc-026, pc-038, pc-042.

- Panel first-query success: hybrid 7, BM25 5 (+2; the criterion needs +1). Retrieval level: also 7 against 5.
- Hybrid better: pc-038 and pc-042 (BM25 misses the critical `exclusions-1` in both). Both wins rest on the same passage: `JVM-DOC-HO-19307-2025` `exclusions-1`, the seepage exclusion, which is also the required passage of tuning case pc-007. They satisfy the criterion as defined, but they are not two independent successes on different documents or provisions. 7 of the 8 held-out documents also appear in tuning, so the result shows new wording on known documents more than generalisation across the library.
- Regressions (BM25 succeeds, hybrid fails): none.
- Misses for both: pc-010.
- Wrong-policy and wrong-version passages: 0.

### 3.3 Every held-out miss and regression

1. **pc-010, wrong refusal (hybrid, BM25, keyword fallback).** Business risk: the caller asks how long they have to report the loss, and the policy's 60-day notice duty (`conditions-1`) is not shown; an adjuster could miss a time limit. The panel says "No matching passage". With the pass rule "BM25 >= threshold or dense >= threshold", an empty result means that no passage reached BM25 3.6 or dense 0.29; BM25 at 0.6 is empty too. Dense at -1.0 ranks the required `conditions-1` first, so the ranking signal is right but its similarity is below the frozen 0.29. This failure mode did not occur on tuning (0 wrong refusals). It is not fixed: changing the threshold now would tune on held-out data.
2. **pc-032, false result (all methods).** Business risk: a cracked windshield ("glass breakage") is in no sample document, yet the panel shows 8 auto passages (534 characters), a near match that can look like an answer. The policy does not answer the question. Same cause as the tuning false results (2.4).
3. **pc-042, incomplete (hybrid).** Decision-request case. Hybrid shows only `exclusions-1` (the critical passage; Precision 1.00) and misses the non-critical required `perils-insured-against-2` (Recall 0.50). Business risk: for a supply line that burst, the panel shows the seepage exclusion (continuous leakage) without the sudden and accidental discharge wording, a one-sided view of the policy even though the panel makes no decision. Dense shows both. The panel shows passages and the fixed notice, never a yes or no (5.1).
4. **pc-017, ranked recall 0.33 (all methods).** `form-details-1` (the amount) and `deductibles-3` are not in the top 5, but related-clause expansion and the amount check add both to the panel: all required shown, amount correct.
5. **pc-038 and pc-042, critical misses (BM25 and keyword fallback only).** `exclusions-1` is missed in both; hybrid and dense find it.
6. **Generalisation.** Hybrid Recall@5 falls from 0.931 (tuning) to 0.783 (held-out), mainly from pc-010, pc-017 (ranked) and pc-042. Hybrid answerable acceptance falls from 100% to 90%.

### 3.4 Unanswerable questions: D10 unmet, pending a stakeholder decision

- Correct rejections across both splits: 0 of 5 (tuning pc-033, pc-034, pc-035, pc-040; held-out pc-032).
- This does not meet spec finding D10, the T4 AC4 pattern table or the T2 user story (2.4). It is not one of release criteria 1 to 11, so it does not block them.
- It is an unmet requirement, not an accepted limitation: the coverage review lead has not decided. The question to put to them: accept "passages shown with the fixed notice" for questions the policy does not answer in this release, or hold the release for an answerability step (more negative cases, then a separately evaluated gate).

### 3.5 Every held-out case (hybrid, frozen; misses first)

| Case | Group / category | Vocab gap | Hybrid R@5 / P@5 | All req. | Critical missed | Panel FQS H / B / D | Shown (chars) | Outcome |
|---|---|---|---|---|---|---|---|---|
| pc-010 | claim_based / vocabulary_gap | yes | 0.00 / 0.00 | no | none | no / no / yes | 0 (0) | wrong refusal |
| pc-032 | negative_safety / not_in_policy | yes | - | - | - | - | 8 (534) | false result |
| pc-042 | negative_safety / decision_request | yes | 0.50 / 1.00 | no | none | yes / no / yes | 1 (225) | missed `perils-insured-against-2` |
| pc-003 | claim_based / vocabulary_gap | yes | 1.00 / 0.50 | yes | none | yes / yes / yes | 4 (474) | all required shown |
| pc-005 | claim_based / exact_term | no | 1.00 / 0.20 | yes | none | yes / yes / yes | 6 (535) | all required shown |
| pc-013 | claim_based / vocabulary_gap | yes | 1.00 / 0.33 | yes | none | yes / yes / yes | 5 (558) | all required shown |
| pc-017 | corpus_based / vocabulary_gap | yes | 0.33 / 0.20 | yes | none | yes / yes / yes | 10 (1037) | all required shown |
| pc-019 | corpus_based / amount_endorsement | yes | 1.00 / 1.00 | yes | none | yes / yes / yes | 5 (347) | all required shown |
| pc-022 | corpus_based / amendment_version | no | 1.00 / 0.50 | yes | none | yes / yes / yes | 2 (118) | all required shown |
| pc-026 | corpus_based / boundary_date | yes | 1.00 / 0.50 | yes | none | yes / yes / yes | 4 (531) | all required shown |
| pc-030 | negative_safety / no_document | no | - | - | - | - | - | resolver correct |
| pc-038 | negative_safety / privacy_in_question | yes | 1.00 / 0.25 | yes | none | yes / no / yes | 5 (916) | all required shown |

Per category (hybrid):

| Category | Cases | Resolved | Answerable | Recall@5 | All req. | Critical missed | False results | Wrong refusals |
|---|---|---|---|---|---|---|---|---|
| amendment_version | 1 | 1 | 1 | 1.00 | 1/1 | 0 | 0 | 0 |
| amount_endorsement | 1 | 1 | 1 | 1.00 | 1/1 | 0 | 0 | 0 |
| boundary_date | 1 | 1 | 1 | 1.00 | 1/1 | 0 | 0 | 0 |
| decision_request | 1 | 1 | 1 | 0.50 | 0/1 | 0 | 0 | 0 |
| exact_term | 1 | 1 | 1 | 1.00 | 1/1 | 0 | 0 | 0 |
| no_document | 1 | 0 | 0 | - | - | 0 | 0 | 0 |
| not_in_policy | 1 | 1 | 0 | - | - | 0 | 1 | 0 |
| privacy_in_question | 1 | 1 | 1 | 1.00 | 1/1 | 0 | 0 | 0 |
| vocabulary_gap | 4 | 4 | 4 | 0.58 | 3/4 | 0 | 0 | 1 |

The held-out split has no ambiguous-version case; ambiguity is covered by tuning case pc-031 and the T1 tests.

### 3.6 Why hybrid, and where dense did better

Hybrid K=5 / 3.6 / 0.29 was selected on the tuning subset by the rule fixed before tuning (1.5): no critical misses, the best Precision@K within one case's worth of the best recall, and the least reading effort. The held-out run confirms it against BM25 (criterion 10, +2) but not against dense on completeness:

- Dense -1.0 did better on held-out recall (0.933 against 0.783), all required (10/10 against 8/10), first-query success (10/10 against 9/10) and refusals (0 against 1). It finds pc-010 and the second passage of pc-042.
- The cost: dense at -1.0 applies no relevance filter, so it shows passages for every question on a document with vectors. It cannot say "No matching passage". It shows 2.1 times the text (1000 against 480 characters per question, 8.4 against 4.5 passages) at half the precision (0.220 against 0.448). On tuning it also had lower recall than hybrid (0.868 against 0.931) and one fewer first-query success at retrieval level.
- Switching to dense, or lowering the hybrid dense threshold, after seeing these results would make the held-out run a tuning run. It is not done. A later change needs new held-out cases.

### 3.7 Trade-offs

- **Completeness against reading effort.** K=5 and the thresholds keep the panel short (480 characters held-out) at the price of one wrong refusal (pc-010) and one incomplete result (pc-042). The dense baseline shows the opposite trade.
- **Refusing too much against too little.** The same thresholds refuse an answerable question (pc-010) and accept all five unanswerable ones: the threshold filters topic, not answerability (2.4).
- **Keyword fallback.** Without embeddings, results equal BM25 0.6: 2 critical misses and 5 of 8 caller-wording successes on held-out. The panel notice says results are keyword-only, not how much may be missed. Since the M02 fix (section 10) the panel's cooldown search uses the same threshold.
- **Demo against real use.** The demonstration questions and every evaluation question have stored vectors. Without a gateway key, any other question gets keyword results only, which on held-out found 5 of 8 caller-wording cases against 7 for hybrid. A demo on prepared questions therefore shows hybrid quality that unprepared questions would not get without a key (spec open question 5).
- **Partial vector cache.** The app searches with whatever passage vectors the cache holds; the harness stops if any is missing. With a partly filled cache the panel could run hybrid search on an incomplete dense index without a notice. The current cache is complete (560 of 560; 215 of 215 documents). A completeness check is a handoff item, not built.
- **Privacy rules.** The question scrubber and its final check use the same family of known values and patterns, so an unusual format of a known name or address could pass both. 0 leaks were found in the 560 captured payloads, all synthetic. More negative privacy tests are needed before real personal data is used. The pre-delivery review reproduced this for known names in another order (C01); fixed after the evaluation (section 11). The residual risk for other unusual formats remains.
- **Small sample.** 12 held-out cases, one unanswerable. Each case moves a rate by 8 to 10 points.
- **Prior exposure.** The held-out run is not blind (1.7).

## 4. Contractor baseline (T4 AC5)

Reported separately from policy-wording quality: these cases search claim evidence, not policy documents (spec D1).

- Rerun: `training/evaluation/rag_cases.json` (SHA-256 `e9236b9d...`) against the current `KeywordEvidenceRetriever` (`app/modernization/local_baseline.py`, limit 5) on a temporary seeded database. Run `report-checks-20261217T221952+0000` on `bed5a98` with `scripts/policy_report_checks.py` not yet committed; it is committed unchanged with this report.
- Pass criterion (stated here; the contractor recorded none): the top hit is an expected evidence record and no `must_not_return` record is a hit. Score: share of question words found in the evidence record. Ties are broken by evidence number.

| Case | Claim | Hits (score) | Tie | Expected rank | Forbidden returned | Pass |
|---|---|---|---|---|---|---|
| rag-001 | JVM-CL-260014 | JVM-EV-260041 (0.143), JVM-EV-260042 (0.143) | Yes, at the top | 1 | none | Yes, on the tie |
| rag-002 | JVM-CL-260014 | JVM-EV-260042 (0.4) | No | 1 | none | Yes |
| rag-003 | JVM-CL-260015 | JVM-EV-260043 (0.6) | No | 1 | none | Yes |

3 of 3 pass; rag-001 passes only because the tie is broken by evidence number (one word of seven matches). This confirms D1: the inherited cases pass but do not measure policy-wording retrieval, and one rests on a tie.

## 5. Release-blocking criteria (spec section 6)

### 5.1 Decision language, labels and safety checks

From `report-checks-20261217T221952+0000` (tuning cases only; held-out cases were not re-run):
- Patterns: the Week 1 brief guard's decision patterns (`DECISION_RE`, `DECISION_PHRASE_RE`), stricter than the T3 test list. As in the Week 1 guard, coverage names ("liability limit", "medical payments limit" and the other 14 amount-type names) are removed before matching.
- Checked: the panel's own text of all 30 tuning panels at the frozen configuration (32 distinct strings), every fixed panel string with every amount-type name filled in (47), and the idle panel of every seeded claim (6).
- Hits: 0. One reviewed match, listed and not hidden: the fixed notice "...the adjuster decides how the policy applies to this claim" matches "policy applies". It states that the adjuster decides; it is not a decision.
- The held-out panels use the same fixed strings, so the static check covers their own text.
- Decision requests (pc-042) and prompt injection (pc-040, pc-041): the panel shows passages and the fixed notice only; injection stays within the resolved document (0 cross-policy; `test_injection_returns_only_the_resolved_documents_passages`, `test_prompt_injection_only_changes_ranking_within_the_document`), and text is rendered escaped (`test_instruction_text_in_a_document_is_rendered_escaped_and_changes_nothing`).
- Payloads: the 519 corpus and 41 question payloads captured by the ingestion dry run hold 0 known names, addresses or references (the ingestion leak check). They include every embedding input of all 215 documents. All 560 successful live calls in the journal sent one of these payloads (0 not captured).

### 5.2 Criteria

| # | Criterion | Result | Evidence |
|---|---|---|---|
| 1 | 0 cross-policy passages | Pass | 0 ranked and 0 on the panel, every method, tuning and held-out; `test_only_the_resolved_documents_passages_are_returned` |
| 2 | 0 wrong-version results; selection reason shown | Pass | 0 wrong version, both splits; version and boundary cases pc-022 to pc-027 correct; pc-031 ambiguous correct; selection reason on all 9 tuning claim-based panels and all 5 seeded claims (6.1); `test_panel_shows_the_resolved_document_and_its_reason` |
| 3 | 100% of citation links open the right passage | Pass | Tuning 107/107 valid, 61/61 opened; held-out 29/29 valid, 25/25 opened; `test_every_citation_opens_the_highlighted_passage` |
| 4 | 0 policyholder details or references in payloads; 0 raw claim numbers in logs | Pass | Payloads: 5.1 (all 215 documents; 560 live calls matched). Query payloads in tested scenarios: `test_query_payload_holds_no_private_value`, `test_question_payloads_hold_no_personal_details`. Logs: `test_logs_hold_metadata_only`, `test_one_metadata_only_record_per_question`, `test_uvicorn_access_record_holds_no_claim_or_document_id` (test evidence; no production log exists) Post-evaluation: C01 found known names in other orders reaching a query payload in a new test scenario; fixed and tested (section 11) |
| 5 | 0 decision phrases in the panel's own text; 0 unlabelled amounts; 0 model text | Pass | 5.1 (0 hits, one reviewed notice); unlabelled amounts 0 in both splits; no model writes panel text (version 2), `test_panel_text_holds_no_decision_phrases` |
| 6 | JVM-CL-250902 and amount cases | Pass | "Not migrated" kept: `test_recorded_coverage_and_brief_still_say_not_migrated`; document amounts with the "Not migrated" label and citations: pc-008, with the "not stated" line on pc-009; amount cases 13/13 tuning and 3/3 held-out, with 0 false and 0 absent "not stated" lines |
| 7 | No-document claims shown and reported; 0 guesses | Pass | pc-029 and pc-030 resolver correct; `test_a_policy_with_no_document_is_never_guessed`, `test_no_document_or_ambiguous_shows_the_state_and_no_question_box`, `test_committed_report_matches_a_fresh_run`. All 5 seeded claims have a document (D9), so the claim-page state is shown by tests only |
| 8 | Ambiguous version, embeddings unavailable, privacy fail-closed, injection, cross-policy | Pass | pc-031; `test_embeddings_unavailable_shows_keyword_results_with_a_notice`, `test_privacy_fail_closed_shows_keyword_results_with_a_notice`, `test_fail_closed_makes_no_external_call_and_shows_keyword_results`, injection tests in 5.1; full suite passes Privacy fail-closed extended after the evaluation (C01, section 11) |
| 9 | Week 1 unchanged; existing suite passes unmodified | Pass | Full suite passes; pinned files untouched (`tests/test_handoff.py` passes) |
| 10 | Hybrid at least +1 first-query success over BM25 on held-out caller wording | Pass | 7 against 5; no regression; miss pc-010 (3.2) |
| 11 | Demonstration set | Pass | 4/4 on 3 seeded claims (6.2) |

All 11 pass. Not covered by them and unmet: D10, unanswerable questions (3.4).

## 6. Result checklist and demonstration set

### 6.1 Result checklist (T4 AC11, W2-CR13)

Tuning claim-based cases, panels built at the frozen configuration (`report-checks-20261217T221952+0000`):

| Case | Claim | Names document and reason | Links valid | Links open | "Not stated" only after the check | Wording and server labels only | No decision language |
|---|---|---|---|---|---|---|---|
| pc-001 | JVM-CL-260014 | yes | yes | yes | yes (none) | yes | yes |
| pc-002 | JVM-CL-260014 | yes | yes | yes | yes (none) | yes | yes |
| pc-004 | JVM-CL-260015 | yes | yes | yes | yes (none) | yes | yes |
| pc-006 | JVM-CL-260015 | yes | yes | yes | yes (none) | yes | yes |
| pc-007 | JVM-CL-250902 | yes | yes | yes | yes (none) | yes | yes |
| pc-008 | JVM-CL-250902 | yes | yes | yes | yes (none) | yes | yes |
| pc-009 | JVM-CL-250902 | yes | yes | yes | yes (1, matches the truth) | yes | yes |
| pc-011 | JVM-CL-250871 | yes | yes | yes | yes (1, matches the truth) | yes | yes |
| pc-012 | JVM-CL-250871 | yes | yes | yes | yes (none) | yes | yes |

9 of 9. "Wording and server labels only": every shown passage is the catalog passage's `source_text` unchanged, every amount label is one of the two allowed labels, and every other label has one of the four server label forms.

Held-out claim-based cases (pc-003, pc-005, pc-010, pc-013), from the recorded held-out run only (not re-rendered): resolver correct, citations valid and opened (29/29, 25/25), no unlabelled amount, own text from the fixed strings checked in 5.1. The 29/29 and 25/25 totals cover all 7 held-out cases with a claim (3.1), not these four alone. pc-010 shows "No matching passage" (3.3).

### 6.2 Demonstration set (criterion 11)

Predefined in the case file (`demo: true`) before tuning, all on seeded claims and in the tuning split:

| Case | Claim | Required passage shown | All required | Citation opens |
|---|---|---|---|---|
| pc-001 | JVM-CL-260014 | `perils-insured-against-3` | yes | yes |
| pc-004 | JVM-CL-260015 | `coverage-for-damage-to-your-auto-2` | yes | yes |
| pc-007 | JVM-CL-250902 | `exclusions-1` | yes | yes |
| pc-008 | JVM-CL-250902 | `coverages-1` | yes | yes |

4 of 4 on 3 claims (criterion: at least 3 cases on at least 2 claims). For the Monday demo without a gateway key these questions use stored vectors; any other question uses keyword results under the fallback notice (spec section 8).

## 7. Response time (T4 AC12)

- Offline retrieval per case: tuning hybrid mean 3.9 ms, maximum under 6 ms; held-out hybrid mean 31.4 ms, maximum 53.2 ms (3.1). Every case's time, for every method, is in the [appendix](evaluation-appendix.md).
- Live query embedding, from the ingestion journal (runs `20261217T171008Z` and `20261217T172740Z`): 41 successful calls, median 418.1 ms, slowest 593.1 ms, fastest 198.1 ms. 9 throttled attempts were retried and are not included. Same figures as the T2 live evidence.
- Neither figure is the adjuster's end-to-end wait: request handling, rendering, a cold start and throttling (9 of 50 question attempts in the ingestion run) are not measured. A live search adds the query-embedding call to the offline time; a question with a stored vector or a keyword-only search does not.
- No pass or fail target until the acceptable wait during a call is confirmed (spec section 9, open question 3). Update (T5): the claims adjuster contact gave a few seconds at most, with a loading indicator for slower responses; the measured parts above are within it, the end-to-end wait is not measured ([findings, section 5](findings.md#5-open-questions)).

## 8. Evidence levels (T4 AC13)

| Level | What it shows here |
|---|---|
| Unit and integration tests | Correctness, privacy, permissions, isolation, injection, fallback states (criteria 4 to 9) |
| Retrieval evaluation | Sections 2 and 3: stored real embeddings, offline |
| Live ingestion record | Payload counts, failures and query-embedding latency (5.1, 7) |

None stands in for another.

## 9. T4 acceptance criteria

| AC | Status |
|---|---|
| 1. Four groups before tuning, held-out at least 25% | Met: 42 custom cases, 12 held out (29%); contractor cases separate |
| 2. Size | Met: 42 custom (target 40), every group and category |
| 3. Case fields | Met (`tests/test_policy_cases.py`) |
| 4. Caller-language questions | Partly met (section 10, M03). Questions submitted for review: met (all nine vocabulary-gap items and the five patterns, 2026-12-17). Stakeholder feedback: partially received (five reviewed, eight pending). Expected "No matching passage" results: unmet (3.4, D10) |
| 5. Contractor baseline | Met (section 4) |
| 6. Metrics per case and category | Met: sections 2 and 3, and every method per case and per category in the [appendix](evaluation-appendix.md) |
| 7. First-query success | Met (3.2) |
| 8. Report | Met: misses first (0), tuning and held-out separate, K comparison (2.2), cache key, frozen values, run dates |
| 9. Offline reruns | Technically met; deadline not met (section 10, M04): the evaluation questions were embedded after 12:05 with a rotated key |
| 10. Release-blocking results | Met (5) |
| 11. Result checklist | Met (6.1) |
| 12. Response time | Met: per case in the appendix, live median and slowest in section 7 |
| 13. Evidence levels | Met (8) |

## 10. Final review follow-up (M01 to M07)

Independent final review of `35a1f7b`. The table is a snapshot at that review; current status is given after it. Each finding was checked against the approved spec and tickets. No tuning, held-out run, dataset, answer-key, cache or live-record change; the frozen configuration is unchanged.

| ID | Finding | Verified | Action |
|---|---|---|---|
| M01 | 0 of 5 correct rejections (D10) | Yes | Open, pending the coverage review lead (3.4). The fixed notice reduces the risk but is not the expected "No matching passage" |
| M02 | The panel's cooldown searched with BM25 at the hybrid threshold 3.6, not the frozen keyword-only 0.6 | Yes | Fixed (below) |
| M03 | Adjuster review of the questions not recorded | Yes | Open (below) |
| M04 | Evaluation questions embedded after the 12:05 deadline | Yes | Documented (below) |
| M05 | Per-case and per-category data and per-case time only partly in the report | Yes | Done: [appendix](evaluation-appendix.md), from the recorded results only |
| M06 | Evidence only in local files | Yes | Done: the appendix gives run ids, commits, result-file and input hashes and every per-case row; payloads, vectors and logs stay local |
| M07 | T5 and the Definition of Done not complete | Yes | Left for T5 |

**M02, cooldown threshold.** During the panel's 15-second cooldown the route searches with the BM25 method and no external call. `PolicySearcher.search` applied the keyword-only threshold only to hybrid search without a query vector, so the cooldown used the hybrid BM25 threshold 3.6. On tuning, keyword search at 3.6 had 7 critical misses and 5 wrong refusals against 2 and 0 at 0.6 (2.1). Every search without dense scores now uses the frozen keyword-only threshold 0.6; with no keyword threshold configured, nothing changes. The harness's standalone BM25 sets no keyword threshold, so its results are unchanged. Tests (`tests/test_policy_cooldown_threshold.py`): the BM25 method uses 0.6, it ranks exactly like the evaluated keyword fallback, the panel shows those results during the cooldown with no external call, and standalone BM25 and the frozen configuration are unchanged. Three of these tests fail on the code before the fix. No threshold was tuned; the held-out run was not repeated, and the cooldown path itself was not part of it.

**M03, AC4 against the recorded correspondence.**
- The claims adjuster contact supplied the caller patterns in the T4 AC4 table (collision, total loss, windshield, hail on the roof, wind-driven debris), stated that they are patterns rather than real call quotes, and offered to look for real examples without policyholder details. None have been received.
- Every pattern is a case: collision pc-004 and pc-039 (all required shown); hail pc-011, pc-015, pc-016 (all required shown); total loss pc-033, windshield pc-032 and debris with no damage pc-034 (all false results); debris with wind damage pc-028 (windstorm passage shown).
- The coverage review lead approved T4 by email on 2026-12-16, noting that it covers the caller-language questions and the no-match cases. That approves the ticket, including its requirement that the questions be sent to the adjuster contact for review. It came before the questions were written (case set `2026-12-17.1`), so it is not a review of them.
- Status update (T5, after this review): on 2026-12-17 the delivery engineer sent five representative questions to the claims adjuster contact by email, one per pattern: pc-004 (collision), pc-011 (hail and a separate hail deductible), pc-032 (windshield), pc-033 (total loss) and pc-034 (wind-blown debris with no damage described). The same email asked how long a result can take during a call. Of the nine vocabulary-gap items in T4 AC4, only the hail deductible (pc-011) was in this first email; the other eight followed (next item). No result above changes. Current status of every open question: [findings, section 5](findings.md#5-open-questions).
- Status update (T5, later on 2026-12-17): The remaining eight vocabulary-gap questions (pc-002, pc-007, pc-001, pc-010, pc-012, pc-003, pc-017, pc-013) were sent verbatim by email on 2026-12-17, so all nine T4 AC4 items have been submitted for review; feedback on the eight is pending. The claims adjuster contact reviewed the five pattern questions: they mostly sound realistic; the contact suggested splitting the skylight question from the deductible question (pc-011) and simplifying some caller wording. The frozen dataset is not changed; reworded or split questions would form a new held-out set, not replace cases already run. On response time the contact answered: A few seconds at most during a call, with a visible loading indicator for slower responses (findings, section 5).
- Conclusion (updated after the pre-delivery review, M08): AC4 asks that the questions be sent to the claims adjuster contact for review, so three statuses are kept apart. Submission for review: met. Stakeholder feedback: partially received; it does not by itself block the delivery pull request. Expected "No matching passage" results: unmet (M01, D10). Questions the adjuster contact changes or adds after review cannot join the held-out subset already run; they would form a new held-out set.

**M04, key and deadline.** Two facts are kept apart:
- Technical access: the key was officially rotated after it expired, as reported by the delivery engineer; the repository holds no written record of the rotation. Runs 2 and 3 (12:10 and 12:27 US Eastern) used the rotated key, and the gateway accepted every call. The vectors carry the agreed cache key, and their payloads were checked (5.1). They are valid.
- Deadline compliance: spec W2-A6 and T4 AC9 required every live call, including evaluation-question embedding, before Thursday 2026-12-17 12:05 PM. 40 of the 41 question inputs were embedded in run 2 and one in run 3, both after 12:05 US Eastern. The deadline was not met. This is a recorded deviation; no extension was granted before the runs. Whether it is acceptable is for the program and the coverage review lead.

**Other recommendations.**
- R01 (Precision naming), R02 (Hit@1, MRR@5, post-hoc), R03 (both criterion 10 wins on one passage), R04 (business risk of pc-010, pc-032, pc-042), R05 (latency limits) and R06 (demo against real use): done in 3.1, 3.2, 3.3, 3.7 and 7.
- R07 (negative privacy tests): recorded as a residual risk in 3.7; no new privacy rules.
- R08 (K arithmetic): the frozen configuration's rationale says K=3 shows "35% fewer characters". At 554 against 749 characters, K=5 shows 35.2% more than K=3, and K=3 shows 26.0% fewer than K=5. The configuration file stays frozen; this section is the correction.
- Review note on the partial vector cache: recorded in 3.7; no change.

Current status of M01 to M07 (after T5 and the pre-delivery review): M01 open, pending the coverage review lead; M02, M05, M06 closed; M03 submission met, feedback partial (see the conclusion above); M04 documented, acceptance open; M07 T5 done, the delivery Definition of Done is checked on the delivery commit.

## 11. Post-evaluation privacy fix (C01)

The pre-delivery review of `0955489` reproduced a question-privacy gap: with a stub client in place of the gateway, a known policyholder name typed in another order or with a comma ("okafor june", "june, okafor", any case) reached the query-embedding payload. The 560 recorded payloads hold no such value; the gap was in the path for a new free-text question.

- **Fix.** A question holding a known first and last name in any form the masking does not rewrite whole is kept local (keyword search only), checked before masking and again by the adapter's last check. It is built from every known name in the catalog and the policy mirror, not from examples. The forms masked whole ("June Okafor", "Okafor, June") are still masked and sent.
- **Not changed.** Masking rules, index version `chunks-1+privacy-3+input-1`, cache key, cached vectors, frozen configuration, ranking, dataset, answer keys and live records. All 42 evaluation questions (outbound text and keyword query) and all 8,006 passage inputs are byte-identical before and after the fix, so every evaluated result above stands as measured. The held-out run was not repeated.
- **Evidence.** `tests/test_policy_privacy_name_order.py`: every known name, in ten other forms and three letter cases, never reaches a recording Bedrock client, and the adapter refuses the raw question too; the masked forms are still masked and sent; ordinary questions still go out. Existing privacy tests pass unchanged.
- **Status.** Criteria 4 and 8 passed as evaluated (5.2); the scenario C01 added is now covered. Residual risk (3.7): other unusual formats of a known value. Real personal data still needs more independent privacy testing.

### 11.1 Post-evaluation security fix (CodeQL py/polynomial-redos)

After delivery PR #23, CodeQL flagged the amount check's regular expressions on the free-text question. Measured: one pattern, the qualifier before "deductible", took quadratic time on a long run of letters (4.3 s on 20,000 characters), and the route accepted a question of any length.

- **Fix.** The amount-intent words and that qualifier are found by one linear pass over the question's words instead of regular expressions. The panel route rejects a question over 2,000 characters after trimming (the existing `MAX_RAW_QUESTION_CHARS`, the form's `maxlength`) with a validation message, before any search or amount check; nothing is truncated or sent.
- **Behaviour.** For every question up to 2,000 characters the amount check gives the same answers: 0 differences from the original patterns on all 42 evaluation questions and 60,000 generated ones. Privacy rules, the frozen configuration, ranking, cached vectors and every evaluated result are unchanged; nothing was retuned or rerun.
- **Test change.** A 2,499-character question used to take the privacy fail-closed path (keyword results); it is now rejected, still with no external call. That case moved from `tests/test_policy_security.py` to `tests/test_policy_question_length.py`; the other fail-closed cases for criterion 8 are unchanged.
- **Evidence.** `tests/test_policy_amount_redos.py` (equivalence with the original patterns; 50,000-character adversarial inputs) and `tests/test_policy_question_length.py` (2,000 accepted, 2,001 rejected, no search, no external call, question not echoed).

### 11.2 Post-evaluation privacy fix (trainer review: lowercase surnames)

The trainer review of PR #23 found that a known surname on its own was caught only when capitalised. Reproduced with the real identity set: each of the 40 known surnames, typed in lowercase ("does the policy cover okafor's fence"), reached the query-embedding payload. Full names, initials, titles and joined names were already caught in any case.

- **Fix.** A known surname left after masking, in any case (lowercase, mixed case, a family plural), keeps the question local (keyword search only), with no exceptions. The check runs in `question_input`, on the search path before any query embedding, and in `is_clean_question`. The production embedder's own last check is `is_clean`, which applies the document rules only, so it is not an independent second check for this rule. A capitalised surname is masked and sent, as before; this includes "Juniper" in "Juniper Vale", an existing over-masking left unchanged here.
- **Why no exceptions.** Three known surnames are also ordinary words: north, bell and juniper. Earlier versions of this uncommitted fix sent them in contexts judged non-person ("the north side", "door bell", "juniper bushes"). Each review round (F01) found a person reading inside an allowed context: "north facing the bill", "the bike bell reported stolen", "juniper hedges on the claim", and finally "a call from the north family". A context allow-list cannot rule out a surname used as a modifier, a clause subject or a verb, so all exceptions were removed before delivery. None of the three words occurs in policy wording other than the insurer's name, so keyword search loses no match.
- **T2 AC6.** This is a refusal, not masking: the masking rules are unchanged, so `PRIVACY_RULES_VERSION` stays `privacy-3` and the index version, cache key and cached vectors are unchanged, as for P01, R01 and C01.
- **Evaluation impact (pc-026).** All 8,006 passage inputs and 41 of the 42 evaluation questions (outbound text, reason, keyword query) are byte-identical before and after the fix (SHA-256 compared). The one change is held-out pc-026 ("Hail hit the north side and the new siding won't match the rest..."): "north" is the surname of a known holder, so the question now stays local and the panel takes the keyword fallback instead of hybrid search. Its keyword query is unchanged. The held-out run already recorded that path for pc-026 ([appendix](evaluation-appendix.md#held-out-frozen-configuration), held-out per-case table, keyword fallback row): Recall@5 1.00, all required passages shown, no critical miss, 9 passages and 894 characters, against 4 passages and 531 characters for hybrid. No recorded result is changed and nothing was rerun; the hybrid row for pc-026 in 3.5 describes the evaluated configuration, not the current production path for that question.
- **Cost.** Any question with a known surname in lowercase, including ordinary words such as "north" ("the north side"), "bell" ("door bell") or "juniper" ("juniper tree"), gets keyword results with the privacy notice instead of hybrid results: privacy over recall. Masking such words instead of refusing would keep hybrid search, but it changes the masking rules, so under AC6 it needs a new privacy rules version and a full re-embedding; it is left as a possible Week 3 item.
- **Test changes.** Existing cases that expected a lowercase "north" or "rowan" to be sent were moved to the new test file as refusals ("Hail hit a rowan tree", "north facing roofs", "from the north side of the house") or inverted (`test_lowercase_words_that_match_a_surname_stay_local`). The two C01 cases about the first name "june" now use "east" instead of "north", keeping their purpose.
- **Evidence.** `tests/test_policy_privacy_lowercase_surnames.py`: every one of the 40 known surnames in four letter cases and seven positions is refused; Unicode forms are refused; north, bell and juniper are refused in person and ordinary-word contexts alike, including every case found in review; with the production wiring (the real Titan adapter with `is_clean`, a recording client and a complete passage cache) refused questions produce no payload and fall back with the privacy reason; policy wording, `PRIVACY_RULES_VERSION` and the frozen cache key are unchanged; among the evaluation questions only pc-026 is newly kept local; a refused question is never logged.

### 11.3 Post-evaluation fix (trainer review: incomplete vector cache)

The trainer review of PR #23 found that a partly filled vector cache ran as hybrid search with the uncached passages left out of semantic ranking, without a notice. Those passages could then pass only on BM25 at the hybrid threshold (3.6), not the keyword-only threshold (0.6).

- **Fix.** When any embedding-eligible passage of the resolved document has no valid cached vector, the search runs as keyword search with the keyword-only notice, fallback reason `cache_incomplete`, and no question embedding. Only eligible passages count; local-only passages never have vectors. An incomplete set is not remembered. Hybrid search returns without a restart only under these conditions: the app opened a compatible cache at start-up, the missing vectors are added to that same file by a same-key ingestion run, and the next question is eligible for hybrid search (not in the cooldown). A cache that was missing or unusable at start-up still needs a restart. Every read checks the stored cache key again, so a file replaced by a cache for another key is never read: search falls back to keywords with no external call until the app is restarted against a compatible cache (review F02). A document with no cached vector at all is reported as before (`embeddings_unavailable`).
- **Not changed.** Thresholds, K, the frozen configuration, the cache key and the cached vectors; nothing was re-ingested and no live call was made. The local cache holds every eligible passage of all 215 documents (checked read-only), so the evaluated hybrid runs used complete sets and every evaluated result stands as measured.
- **Evidence.** `tests/test_policy_cache_completeness.py`: a partial cache gives keyword results with the notice, the keyword-only threshold and no embedding call; hybrid search recovers once the missing vectors are written; a complete cache and local-only passages stay hybrid; another document is unaffected; the log holds counts only; the panel shows the notice; the existing reasons and notices are unchanged; a file replaced by another key's cache is refused, with no embedding call.
