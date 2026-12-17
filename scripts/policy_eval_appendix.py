"""Export the recorded T4 results to a committed evidence appendix (final review M05, M06).

    uv run python -m scripts.policy_eval_appendix

Reads only the recorded result files in .local/policy-eval/ (the frozen tuning run, the
single held-out run and the report-check run) and the case labels. Runs no search and
no evaluation, and never changes a result. Writes docs/week-02/evaluation-appendix.md:
identifiers, hashes, per-case and per-category metrics for every method, per-case
retrieval time, citations and post-hoc rank metrics. No question text, passage text,
payload, vector or log is written.
"""

from __future__ import annotations

import json
import sys

from scripts.policy_eval import CASES_PATH, OUT_DIR, PROJECT_ROOT, file_sha256

TUNING_RUN = "tuning-20261217T212144+0000"
HELD_OUT_RUN = "held-out-20261217T214319+0000"
CHECKS_RUN = "report-checks-20261217T221952+0000"
APPENDIX = PROJECT_ROOT / "docs" / "week-02" / "evaluation-appendix.md"
K = 5


def _f(value, digits: int = 2) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def required_ids(case: dict) -> set[str]:
    return {r["passage_id"] for r in case["required"] if r["doc_id"] == case["expected_doc_id"]}


def rank_metrics(row: dict, case: dict) -> dict:
    """Post-hoc, from the recorded ranked list: Hit@1, reciprocal rank, found count."""
    required = required_ids(case)
    ranked = row["ranked"]
    first = next((i + 1 for i, pid in enumerate(ranked) if pid in required), None)
    return {
        "hit1": bool(ranked) and ranked[0] in required,
        "rr": 1 / first if first else 0.0,
        "found": sum(1 for pid in ranked if pid in required),
        "ranked": len(ranked),
    }


def post_hoc(rows: list[dict], cases: dict[str, dict]) -> dict:
    answerable = [r for r in rows if r.get("resolved") and r.get("answerable")]
    metrics = [rank_metrics(r, cases[r["id"]]) for r in answerable]
    found = sum(m["found"] for m in metrics)
    ranked = sum(m["ranked"] for m in metrics)
    n = len(metrics)
    return {
        "n": n,
        "hit1": sum(m["hit1"] for m in metrics) / n,
        "mrr": sum(m["rr"] for m in metrics) / n,
        "micro_precision": found / ranked if ranked else 0.0,
        "precision_fixed_k": sum(m["found"] / K for m in metrics) / n,
    }


def case_table(methods: dict[str, dict], cases: dict[str, dict]) -> list[str]:
    lines = [
        "| Case | Method | Hit@5 | R@5 | P@5 | Ranked | Hit@1 | All req. | Critical missed"
        " | FQS retr. / panel | Shown | Chars | Time (ms) | Outcome |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    ids = [row["id"] for row in next(iter(methods.values()))["rows"]]
    for cid in ids:
        for name, result in methods.items():
            row = next(r for r in result["rows"] if r["id"] == cid)
            if not row.get("resolved"):
                state = "correct" if row["resolver_ok"] else "WRONG"
                lines.append(f"| {cid} | {name} | | | | | | | | | | | | resolver {state} |")
                continue
            time = _f(row["elapsed_ms"], 1)
            if not row["answerable"]:
                outcome = "false result" if row["panel_results"] else "correct rejection"
                lines.append(
                    f"| {cid} | {name} | | | | {len(row['ranked'])} | | | | |"
                    f" {row['passages_shown']} | {row['chars_shown']} | {time} | {outcome} |"
                )
                continue
            m = rank_metrics(row, cases[cid])
            crit = ", ".join(row["critical_missed"]) or "none"
            if row["empty"]:
                outcome = "wrong refusal"
            elif not row["all_required"]:
                outcome = "incomplete"
            else:
                outcome = "all required shown"
            lines.append(
                f"| {cid} | {name} | {row['hit']} | {_f(row['recall'])} | {_f(row['precision'])}"
                f" | {m['ranked']} | {_f(m['hit1'])} | {_f(row['all_required'])} | {crit}"
                f" | {_f(row['fqs_retrieval'])} / {_f(row['fqs_panel'])}"
                f" | {row['passages_shown']} | {row['chars_shown']} | {time} | {outcome} |"
            )
    return lines


def category_table(methods: dict[str, dict]) -> list[str]:
    lines = [
        "| Category | Method | Cases | Answerable | Hit@5 | R@5 | P@5 | All req."
        " | Critical missed | False results | Wrong refusals | Chars |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    categories = sorted(next(iter(methods.values()))["by_category"])
    for category in categories:
        for name, result in methods.items():
            s = result["by_category"][category]
            req = f"{s['all_required']}/{s['answerable']}" if s["answerable"] else "-"
            lines.append(
                f"| {category} | {name} | {s['cases']} | {s['answerable']} | {_f(s.get('hit'))}"
                f" | {_f(s.get('recall'))} | {_f(s.get('precision'))} | {req}"
                f" | {s.get('critical_missed', 0)} | {s.get('false_results', 0)}"
                f" | {s.get('wrong_refusals', 0)} | {_f(s.get('mean_chars'), 0)} |"
            )
    return lines


def summary_table(methods: dict[str, dict], cases: dict[str, dict]) -> list[str]:
    lines = [
        "| Method | Configuration | Hit@5 | R@5 | P@5 (macro, returned) | P (micro, returned)"
        " | P (fixed K=5) | Hit@1 | MRR@5 | Time mean / max (ms) |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for name, result in methods.items():
        s = result["summary"]
        p = post_hoc(result["rows"], cases)
        lines.append(
            f"| {name} | `{result['config']}` | {_f(s['hit'])} | {_f(s['recall'], 3)}"
            f" | {_f(s['precision'], 3)} | {_f(p['micro_precision'], 3)}"
            f" | {_f(p['precision_fixed_k'], 3)} | {_f(p['hit1'])} | {_f(p['mrr'], 3)}"
            f" | {_f(s['mean_ms'], 1)} / {_f(s['max_ms'], 1)} |"
        )
    return lines


def load(name: str) -> tuple[dict, str]:
    path = OUT_DIR / f"{name}.json"
    return json.loads(path.read_text(encoding="utf-8")), file_sha256(path)


def build() -> str:
    tuning, tuning_sha = load(TUNING_RUN)
    held_out, held_out_sha = load(HELD_OUT_RUN)
    checks, checks_sha = load(CHECKS_RUN)
    data = json.loads(CASES_PATH.read_text(encoding="utf-8"))
    cases = {case["id"]: case for case in data["cases"]}
    tuning_methods = {
        "hybrid": tuning["selected"]["hybrid"],
        "bm25": tuning["selected"]["bm25"],
        "dense": tuning["selected"]["dense"],
        "keyword fallback": tuning["extra"]["keyword_fallback"],
    }
    held_out_methods = {
        "hybrid": held_out["results"]["hybrid"],
        "bm25": held_out["results"]["bm25"],
        "dense": held_out["results"]["dense"],
        "keyword fallback": held_out["results"]["keyword_fallback"],
    }
    frozen = held_out["frozen"]
    key = held_out["cache_key"]
    out = [
        "# Week 2 evaluation appendix: recorded results (T4)",
        "",
        "Generated by `uv run python -m scripts.policy_eval_appendix` from the recorded"
        " result files only. No search or evaluation was run to produce it, and no figure"
        " was changed. Companion to [evaluation.md](evaluation.md). Method definitions are"
        " in evaluation.md section 1.3. Hit@1, MRR@5 and the two other precision variants"
        " are post-hoc descriptive figures computed from the recorded ranked lists after the"
        " held-out run; they took no part in any selection.",
        "",
        "## Provenance",
        "",
        "| Item | Value |",
        "|---|---|",
        f"| Tuning run | `{TUNING_RUN}`, commit `{tuning['git']['head']}`,"
        f" clean: {_f(not tuning['git']['dirty'])}, result SHA-256 `{tuning_sha}` |",
        f"| Held-out run (single) | `{HELD_OUT_RUN}`, commit `{held_out['git']['head']}`,"
        f" clean: {_f(not held_out['git']['dirty'])}, result SHA-256 `{held_out_sha}` |",
        f"| Report checks | `{CHECKS_RUN}`, commit `{checks['git']['head']}` with the report"
        f" check script not yet committed, result SHA-256 `{checks_sha}` |",
        f"| Pipeline / freeze commit | `{frozen['pipeline_commit']}` /"
        " `5184524` (configuration only) |",
        f"| Cache key | `{key['model_id']}`, {key['dimensions']} dimensions, normalise"
        f" {key['normalize']}, index `{key['index_version']}` |",
        f"| Frozen | K={frozen['k']}, BM25 >= {frozen['bm25_threshold']}, dense >="
        f" {frozen['dense_threshold']}, RRF {frozen['rrf_k']}, keyword-only BM25 >="
        f" {frozen['keyword_bm25_threshold']}; baselines BM25 {frozen['baseline_bm25_threshold']},"
        f" dense {frozen['baseline_dense_threshold']} |",
        f"| Case file | set `{held_out['cases']['set_version']}`, SHA-256"
        f" `{held_out['cases']['sha256']}` |",
        f"| Corpus | SHA-256 `{held_out['corpus_sha256']}` |",
        f"| Amount truth | tuning `{held_out['amount_truth_sha256']}`, held-out"
        f" `{held_out['held_out_amount_truth_sha256']}` |",
        "",
        "The evaluation commit is the held-out run's commit above. Later delivery commits"
        " add report scripts and the cooldown fix (final review M02). The fix changes only"
        " the panel's cooldown search; the results of every evaluated method are unchanged"
        " (tested). The held-out guard refuses a new held-out run on those commits because"
        " `scripts/` is a pipeline path.",
        "",
        "## Held-out (frozen configuration)",
        "",
        *summary_table(held_out_methods, cases),
        "",
        "### Per category",
        "",
        *category_table(held_out_methods),
        "",
        "### Per case",
        "",
        "Retrieval-level columns (Hit@5, R@5, P@5, Ranked, Hit@1) are before related-clause"
        " expansion; All req., Critical missed, panel FQS, Shown and Chars are on the panel."
        " Time is the offline retrieval time of the case.",
        "",
        *case_table(held_out_methods, cases),
        "",
        "Citations (hybrid): "
        f"{held_out['results']['hybrid']['citations_opened']['open_ok']} of"
        f" {held_out['results']['hybrid']['citations_opened']['unique_urls']} unique URLs"
        " opened on the cited passage.",
        "",
        "## Tuning (selected configuration of each method)",
        "",
        *summary_table(tuning_methods, cases),
        "",
        "### Per category",
        "",
        *category_table(tuning_methods),
        "",
        "### Per case",
        "",
        *case_table(tuning_methods, cases),
        "",
        "Citations (hybrid): "
        f"{tuning['selected']['hybrid']['citations_opened']['open_ok']} of"
        f" {tuning['selected']['hybrid']['citations_opened']['unique_urls']} unique URLs"
        " opened on the cited passage.",
        "",
    ]
    return "\n".join(out)


def main() -> int:
    try:
        text = build()
    except (OSError, KeyError) as error:
        print(f"Appendix not written: {error}", file=sys.stderr)
        return 2
    APPENDIX.write_text(text, encoding="utf-8", newline="\n")
    print(f"Written: {APPENDIX.relative_to(PROJECT_ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
