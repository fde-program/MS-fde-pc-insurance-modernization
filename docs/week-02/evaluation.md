# Week 2 evaluation: policy-wording retrieval (T4)

Status: configuration frozen (pipeline commit `a98a5eb`, tuning run `tuning-20261217T212144+0000`). The held-out subset has not been run. Release-blocking criteria are not evaluated yet; "Not evaluated" counts as not met.

Harness: `uv run python -m scripts.policy_eval` (offline; tuning subset by default). Cases: [training/evaluation/policy_cases.json](../../training/evaluation/policy_cases.json), set version `2026-12-17.1`, never edited by the harness. Amount ground truth: [training/evaluation/policy_amount_truth.json](../../training/evaluation/policy_amount_truth.json). Ticket: [T4](../tickets/T4-evaluation-and-miss-report.md); tuning closes [T2](../tickets/T2-hybrid-retrieval-and-answerability.md) AC9.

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

### 2.5 Not yet evaluated

The following come after the freeze, with the same harness:
- the held-out run, with criterion 10;
- the contractor baseline rerun, with its git commit;
- decision-phrase checks on the panel text;
- the result checklist;
- release-blocking criteria 1 to 11;
- the demonstration set;
- the live query-embedding latency from the T2 ingestion record.
