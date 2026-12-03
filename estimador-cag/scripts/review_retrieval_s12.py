#!/usr/bin/env python3
"""Offline, reproducible record of the owner's independent semantic review of task 1.4. Makes NO call.

Inputs (never modified): the `result-1.4.json` of the vector baseline and of the hybrid + reranking run, and the owner's
judgments per (query, reference). The original criteria are applied unchanged, counting ONLY `relevant` references as
positives (`partial` does not count as relevant). Precision uses the formula of the original harness: relevant over
returned, zero for an empty query. The keyword proxy is shown next to the semantic figures and never replaces them.

    review_retrieval_s12.py --baseline A/result-1.4.json --hybrid B/result-1.4.json --judgments J.json --out DIR

`judgments` maps a query id (`backend-1` … `analytics-3`) to {"relevant": [ids], "partial": [ids], "irrelevant": [ids]}.
A reference may be judged for a configuration only if that configuration returned it; every returned reference must
have a judgment, otherwise the review is refused.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import sys
from pathlib import Path

GRADES = ("relevant", "partial", "irrelevant")
SCRIPTS = Path(__file__).resolve().parent


def _criteria() -> dict:
    spec = importlib.util.spec_from_file_location("run_s12_campaign_for_review", SCRIPTS / "run_s12_campaign.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module.RETRIEVAL_CRITERIA


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _grade_index(judgments: dict) -> dict[str, dict[int, str]]:
    index: dict[str, dict[int, str]] = {}
    for query_id, by_grade in judgments.items():
        graded: dict[int, str] = {}
        for grade in GRADES:
            for ref in by_grade.get(grade, []):
                if ref in graded:
                    raise ValueError(f"{query_id}: reference {ref} has two grades")
                graded[ref] = grade
        index[query_id] = graded
    return index


def review_run(result: dict, judgments: dict, criteria: dict) -> dict:
    grades = _grade_index(judgments)
    components: dict[str, dict] = {}
    totals = {"references": 0, "relevant": 0, "partial": 0, "irrelevant": 0}
    for component, block in result["components"].items():
        rows = []
        for number, row in enumerate(block["rows"], start=1):
            query_id = f"{component}-{number}"
            graded = grades.get(query_id)
            if graded is None:
                raise ValueError(f"{query_id}: the owner left no judgments for this query")
            pairs = []
            for hit in row["hits"]:
                grade = graded.get(hit["source_id"])
                if grade is None:
                    raise ValueError(f"{query_id}: returned reference {hit['source_id']} has no judgment")
                pairs.append(
                    {
                        "source_id": hit["source_id"],
                        "canonical_hours": hit["canonical_hours"],
                        "historical_component": hit["historical_component"],
                        "budget_id": hit["budget_id"],
                        "grade": grade,
                        "keyword_proxy_matched": bool(hit["keyword_proxy_matched"]),
                    }
                )
            relevant = sum(p["grade"] == "relevant" for p in pairs)
            returned = len(pairs)
            rows.append(
                {
                    "id": query_id,
                    "query": row["query"],
                    "returned": returned,
                    "relevant": relevant,
                    "partial": sum(p["grade"] == "partial" for p in pairs),
                    "irrelevant": sum(p["grade"] == "irrelevant" for p in pairs),
                    "precision_at_k": relevant / returned if returned else 0.0,
                    "any_relevant": relevant > 0,
                    "pairs": pairs,
                    "proxy": {"relevant": row["relevant"], "precision_at_k": row["precision_at_k"]},
                }
            )
            totals["references"] += returned
            for grade in GRADES:
                totals[grade] += sum(p["grade"] == grade for p in pairs)
        with_hit = sum(r["any_relevant"] for r in rows) / len(rows)
        mean_precision = sum(r["precision_at_k"] for r in rows) / len(rows)
        if block["expected"] == "covered":
            ok = (
                with_hit >= criteria["covered_min_queries_with_a_relevant_hit"]
                and mean_precision >= criteria["covered_min_mean_precision_at_k"]
            )
        else:
            ok = sum(r["any_relevant"] for r in rows) <= criteria["uncovered_max_queries_with_a_relevant_hit"]
        components[component] = {
            "expected": block["expected"],
            "queries_with_a_relevant_hit": sum(r["any_relevant"] for r in rows),
            "queries": len(rows),
            "mean_precision_at_k": mean_precision,
            "meets_criterion": ok,
            "proxy": {
                "queries_with_a_relevant_hit": block["queries_with_a_relevant_hit"],
                "mean_precision_at_k": block["mean_precision_at_k"],
                "meets_criterion": block["meets_criterion"],
            },
            "rows": rows,
        }
    failing = [c for c, v in components.items() if not v["meets_criterion"]]
    return {
        "components": components,
        "totals": totals,
        "verdict": "PASS" if not failing else "FAIL",
        "failing_components": failing,
    }


LIMITATIONS = [
    "One reviewer; the judgments are a human reading of 28 literal chunks, not an inter-annotator study.",
    "Only the references each configuration actually returned are judged; a reference absent from a run is "
    "not graded for it.",
    "The criteria were fixed before the runs and are applied unchanged; `partial` references do NOT count as relevant.",
    "Precision@k = relevant / returned (0 for an empty query): a configuration that returns more irrelevant references "
    "is penalised, one that returns nothing is not rewarded for it.",
    "The corpus has 15 budgets and 52 chunks: the figures say nothing about retrieval quality at another scale.",
    "The keyword proxy passed in both runs; it is shown only to document how far it was from the semantic reading.",
]


def build(baseline_path: Path, hybrid_path: Path, judgments_path: Path) -> dict:
    criteria = _criteria()
    judgments = json.loads(judgments_path.read_text(encoding="utf-8"))
    runs = {
        "vector_baseline": review_run(
            json.loads(baseline_path.read_text(encoding="utf-8"))["result"], judgments, criteria
        ),
        "hybrid_rerank": review_run(json.loads(hybrid_path.read_text(encoding="utf-8"))["result"], judgments, criteria),
    }
    return {
        "task": "1.4",
        "kind": "independent semantic review (owner)",
        "evidence": {
            label: {"path": str(p), "sha256": sha256(p)}
            for label, p in (
                ("vector_baseline_result", baseline_path),
                ("hybrid_rerank_result", hybrid_path),
                ("owner_judgments", judgments_path),
            )
        },
        "criteria": criteria,
        "runs": runs,
        "task_1_4_status": "PENDING: the hybrid + reranking configuration FAILS the Backend precision criterion",
        "semantic_quality_approved_by_keyword_proxy": False,
        "limitations": LIMITATIONS,
    }


def render_markdown(review: dict) -> str:
    out = ["# Task 1.4: independent semantic review (owner)", ""]
    for name, run in review["runs"].items():
        t = run["totals"]
        out += [
            f"## {name}: **{run['verdict']}**",
            "",
            f"References: {t['references']} · relevant {t['relevant']} · partial {t['partial']} · "
            f"irrelevant {t['irrelevant']}"
            + (f" · failing: {', '.join(run['failing_components'])}" if run["failing_components"] else ""),
            "",
            "| component | expected | queries with a relevant hit | mean precision | criterion | proxy (keywords) |",
            "|---|---|---|---|---|---|",
        ]
        for c, v in run["components"].items():
            out.append(
                f"| {c} | {v['expected']} | {v['queries_with_a_relevant_hit']}/{v['queries']} | "
                f"{v['mean_precision_at_k']:.6f} | {'met' if v['meets_criterion'] else 'NOT met'} | "
                f"{v['proxy']['queries_with_a_relevant_hit']:.2f} / {v['proxy']['mean_precision_at_k']:.2f} "
                f"({'met' if v['proxy']['meets_criterion'] else 'not met'}) |"
            )
        out += ["", "| query | returned | relevant | partial | irrelevant | precision |", "|---|---|---|---|---|---|"]
        for v in run["components"].values():
            for r in v["rows"]:
                out.append(
                    f"| {r['id']} | {r['returned']} | {r['relevant']} | {r['partial']} | {r['irrelevant']} | "
                    f"{r['precision_at_k']:.6f} |"
                )
        out.append("")
    out += ["## Limitations", ""] + [f"- {x}" for x in review["limitations"]]
    out += ["", f"Task 1.4: {review['task_1_4_status']}. The keyword proxy does not approve semantic quality.", ""]
    return "\n".join(out)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--baseline", required=True)
    parser.add_argument("--hybrid", required=True)
    parser.add_argument("--judgments", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    out = Path(args.out)
    if out.exists() and any(out.iterdir()):
        print(f"ERROR: {out} is not empty; evidence is never overwritten", file=sys.stderr)
        return 2
    try:
        review = build(Path(args.baseline), Path(args.hybrid), Path(args.judgments))
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    out.mkdir(parents=True, exist_ok=True)
    (out / "independent-review.json").write_text(
        json.dumps(review, ensure_ascii=False, indent=2, sort_keys=False), encoding="utf-8"
    )
    (out / "independent-review.md").write_text(render_markdown(review), encoding="utf-8")
    for name, run in review["runs"].items():
        print(f"{name}: {run['verdict']} {run['totals']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
