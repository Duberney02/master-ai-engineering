#!/usr/bin/env python3
"""Offline comparison of two real retrieval runs of task 1.4 (vector baseline vs hybrid + reranking). Makes NO call.

Inputs are the `result-1.4.json` files of both runs (never modified), optionally the literal text of every chunk
(`--chunks`, exported read-only from the isolated database) and a preliminary human-style review (`--review`). Outputs:
a per-query comparison matrix (JSON) and a Markdown review sheet. Nothing is judged here: the review is a preliminary
reading that the owner confirms, and the keyword proxy is shown only as a proxy.

    compare_retrieval_s12.py --baseline A/result-1.4.json --hybrid B/result-1.4.json --out DIR
        [--chunks chunks.json] [--review review.json]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

GRADES = ("relevant", "partial", "irrelevant", "insufficient")


def _queries(result: dict) -> list[dict]:
    rows = []
    for component, block in result["components"].items():
        for index, row in enumerate(block["rows"], start=1):
            rows.append({"id": f"{component}-{index}", "component": component, **row})
    return rows


def _side(row: dict) -> dict:
    return {
        "returned": row["returned"],
        "relevant_by_keyword_proxy": row["relevant"],
        "precision_proxy": row["precision_at_k"],
        "ids": [h["source_id"] for h in row["hits"]],
        "duration_ms": row["duration_ms"],
        "embedding_tokens_measured": row["embedding_tokens_measured_by_provider"],
        "embedding_cost_usd": row["embedding_cost_usd"],
        "applied": row.get("applied"),
    }


def build_matrix(baseline: dict, hybrid: dict) -> dict:
    base_rows, hyb_rows = _queries(baseline["result"]), _queries(hybrid["result"])
    if [r["query"] for r in base_rows] != [r["query"] for r in hyb_rows]:
        raise ValueError("the two runs do not contain the same queries in the same order")
    matrix = []
    for b, h in zip(base_rows, hyb_rows, strict=True):
        bs, hs = _side(b), _side(h)
        base_pos = {i: p for p, i in enumerate(bs["ids"], start=1)}
        hyb_pos = {i: p for p, i in enumerate(hs["ids"], start=1)}
        matrix.append(
            {
                "id": b["id"],
                "query": b["query"],
                "target_component": b["component"],
                "baseline": bs,
                "hybrid": hs,
                "new_in_hybrid": [i for i in hs["ids"] if i not in base_pos],
                "removed_in_hybrid": [i for i in bs["ids"] if i not in hyb_pos],
                "rank_changes": {
                    str(i): {"baseline": base_pos[i], "hybrid": hyb_pos[i]}
                    for i in base_pos
                    if i in hyb_pos and base_pos[i] != hyb_pos[i]
                },
                "previously_empty": bs["returned"] == 0,
                "still_empty": hs["returned"] == 0,
                "latency_ms_delta": hs["duration_ms"] - bs["duration_ms"],
                "precision_proxy_delta": hs["precision_proxy"] - bs["precision_proxy"],
            }
        )
    components = {}
    for name in baseline["result"]["components"]:
        components[name] = {
            "expected": baseline["result"]["components"][name]["expected"],
            "baseline": {
                k: baseline["result"]["components"][name][k]
                for k in ("queries_with_a_relevant_hit", "mean_precision_at_k", "meets_criterion")
            },
            "hybrid": {
                k: hybrid["result"]["components"][name][k]
                for k in ("queries_with_a_relevant_hit", "mean_precision_at_k", "meets_criterion")
            },
        }
    return {
        "queries": matrix,
        "components": components,
        "automatic_criteria_met": {
            "baseline": baseline["result"]["automatic_criteria_met"],
            "hybrid": hybrid["result"]["automatic_criteria_met"],
        },
        "totals": {
            "baseline_embedding_tokens": sum(q["baseline"]["embedding_tokens_measured"] for q in matrix),
            "hybrid_embedding_tokens": sum(q["hybrid"]["embedding_tokens_measured"] for q in matrix),
            "baseline_mean_latency_ms": sum(q["baseline"]["duration_ms"] for q in matrix) / len(matrix),
            "hybrid_mean_latency_ms": sum(q["hybrid"]["duration_ms"] for q in matrix) / len(matrix),
        },
        "note": "No claim that the hybrid configuration is better: both are reported as they came out. The keyword proxy is not a semantic verdict.",  # noqa: E501
    }


def render_markdown(matrix: dict, baseline: dict, hybrid: dict, chunks: dict, review: dict) -> str:
    out = [
        "# Task 1.4: retrieval review sheet (vector baseline vs hybrid + reranking)",
        "",
        "Preliminary readings are an assistant's draft for the owner to confirm or overturn; the keyword proxy is only a proxy.",  # noqa: E501
        "",
        f"Grades: {', '.join(GRADES)}.",
        "",
    ]
    hits = {}
    for tag, run in (("baseline", baseline), ("hybrid", hybrid)):
        for row in _queries(run["result"]):
            for position, hit in enumerate(row["hits"], start=1):
                hits.setdefault((row["id"], hit["source_id"]), {"hit": hit})[tag] = (position, hit)
    for q in matrix["queries"]:
        out += [
            f"## {q['id']}: {q['query']}",
            "",
            f"Target component: **{q['target_component']}**. Baseline returned {q['baseline']['returned']}; hybrid returned {q['hybrid']['returned']}."  # noqa: E501
            + (" (baseline was empty)" if q["previously_empty"] else "")
            + (" (hybrid is empty)" if q["still_empty"] else ""),
            "",
        ]
        refs = [(k[1], v) for k, v in hits.items() if k[0] == q["id"]]
        if not refs:
            out += ["No reference in either run.", ""]
            continue
        out += [
            "| id | budget | historical component | hours | baseline pos / dist | hybrid pos / dist / rerank | preliminary grade |",  # noqa: E501
            "|---|---|---|---:|---|---|---|",
        ]
        for source_id, v in refs:
            h = v["hit"]

            def cell(tag):
                if tag not in v:
                    return "—"
                pos, hit = v[tag]
                extra = f" / {hit['rerank_score']:.3f}" if hit.get("rerank_score") is not None else ""
                return f"{pos} / {hit['vector_distance']}{' (lexical only)' if hit['lexical_only'] else ''}{extra}"

            grade = review.get(q["id"], {}).get(str(source_id), {}).get("grade", "pending")
            out.append(
                f"| {source_id} | {h['budget_id']} | {h['historical_component']} | {h['canonical_hours']} | {cell('baseline')} | {cell('hybrid')} | {grade} |"  # noqa: E501
            )
        out.append("")
        for source_id, v in refs:
            h = v["hit"]
            text = chunks.get(str(source_id), h["excerpt"])
            why = review.get(q["id"], {}).get(str(source_id), {}).get("why", "no preliminary reading")
            out += [f"**#{source_id}**, `{h['budget_id']}`: {why}", "", "```text", text.strip(), "```", ""]
    return "\n".join(out) + "\n"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--baseline", required=True)
    parser.add_argument("--hybrid", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--chunks")
    parser.add_argument("--review")
    args = parser.parse_args(argv)
    out = Path(args.out)
    if out.exists() and any(out.iterdir()):
        print("ERROR: the output directory is not empty (evidence is never overwritten)", file=sys.stderr)
        return 2
    baseline = json.loads(Path(args.baseline).read_text(encoding="utf-8"))
    hybrid = json.loads(Path(args.hybrid).read_text(encoding="utf-8"))
    chunks = json.loads(Path(args.chunks).read_text(encoding="utf-8")) if args.chunks else {}
    review = json.loads(Path(args.review).read_text(encoding="utf-8")) if args.review else {}
    matrix = build_matrix(baseline, hybrid)
    out.mkdir(parents=True, exist_ok=True)
    (out / "comparison-matrix.json").write_text(json.dumps(matrix, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "review-sheet.md").write_text(render_markdown(matrix, baseline, hybrid, chunks, review), encoding="utf-8")
    print(f"written: {out / 'comparison-matrix.json'} and {out / 'review-sheet.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
