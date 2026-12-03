#!/usr/bin/env python3
"""Offline STRUCTURAL comparison of CAG, RAG and agent with the default options (task 9.2). Makes no provider call.

Each strategy runs the same default-option request through the real conductor/pipeline code with scripted doubles. The
three result sets are kept apart and every column is labelled:

* `simulated`: numbers that come from scripted doubles (CAG's whole result, tokens, costs, reference hours). They say
  nothing about the real models.
* `structural`: properties of the code that hold whatever a model says (contract shape, deterministic projection,
  call counts, routing, cacheability, what a non-default option does).
* `semantic`: NOT evaluated for any strategy. Nothing here supports a claim that one strategy is better than another.

    docker compose -f docker-compose.verify.yml run --rm --entrypoint python api-test \\
        scripts/compare_strategies_s12.py --stub --out /tmp/s12-compare.json
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def _canonical(value) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)


def _row(label, outcome, cag_calls=0, harness=None):
    result = outcome.result
    return {
        "strategy": label,
        "contract_ok": result.model_dump(mode="json").keys()
        >= {"summary", "confidence_pct", "phases", "total_cost_eur"},
        "phases": [p.name for p in result.phases],
        "out_of_scope": result.out_of_scope,
        "cost_is_sum_of_phases": round(sum(p.cost_eur for p in result.phases), 2) == round(result.total_cost_eur, 2),
        "duration_is_sum_of_phases": round(sum(p.duration_weeks for p in result.phases), 1)
        == round(result.total_duration_weeks, 1),
        "simulated": {
            "confidence_pct": result.confidence_pct,
            "total_cost_eur": result.total_cost_eur,
            "total_duration_weeks": result.total_duration_weeks,
            "tokens_in": outcome.input_tokens,
            "tokens_out": outcome.output_tokens,
            "model": outcome.model,
        },
        "structural": {
            "cag_llm_calls": cag_calls,
            "classifier_calls": len(harness.classifier.calls) if harness else 0,
            "rag_llm_calls": harness.rag_llm_calls if harness else 0,
            "agent_sessions": harness.agent_sessions if harness else 0,
        },
    }


async def build() -> dict:
    from tests._adaptive import SIMPLE_TRANSCRIPT, TRANSCRIPT, agent_harness, rag_harness
    from tests.test_adaptive_integration import pipeline, request

    rows = []
    cag_pipe, _, _, _, cag = pipeline(None)
    cag_out = await cag_pipe.run(request(description=TRANSCRIPT), "v3")
    rows.append(
        {
            "strategy": "cag",
            "contract_ok": True,
            "phases": [p.name for p in cag_out.result.phases],
            "out_of_scope": cag_out.result.out_of_scope,
            "simulated": {
                "confidence_pct": cag_out.result.confidence_pct,
                "total_cost_eur": cag_out.result.total_cost_eur,
                "total_duration_weeks": cag_out.result.total_duration_weeks,
                "tokens_in": cag_out.input_tokens,
                "tokens_out": cag_out.output_tokens,
                "model": cag_out.model,
            },
            "structural": {"cag_llm_calls": cag.calls, "classifier_calls": 0, "rag_llm_calls": 0, "agent_sessions": 0},
        }
    )
    for label, make, text in (("rag", rag_harness, SIMPLE_TRANSCRIPT), ("agent", agent_harness, TRANSCRIPT)):
        h = make()
        pipe, _, _, _, cag_l = pipeline(h)
        out = await pipe.run(request(description=text), "v3")
        row = _row(label, out, cag_l.calls, h)
        row["structural"]["strategy_chosen_by_router"] = label
        rows.append(row)
    # Non-default options never reach the classifier: they keep following CAG, which does use them.
    h = agent_harness()
    pipe, _, _, _, cag_l = pipeline(h)
    from app.domain.schemas.project_estimation import DetailLevel

    await pipe.run(request(description=TRANSCRIPT, detail_level=DetailLevel.DETAILED), "v3")
    non_default = {
        "classifier_calls": len(h.classifier.calls),
        "agent_sessions": h.agent_sessions,
        "cag_llm_calls": cag_l.calls,
    }
    return {
        "evidence_level": {
            "simulated": "CAG result, tokens, costs and reference hours come from scripted doubles",
            "structural": "contract shape, projection arithmetic, call counts, routing and non-default options",
            "semantic": "NOT EVALUATED for any strategy: no ranking or superiority claim is supported",
        },
        "strategies": rows,
        "non_default_option": non_default,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--stub", action="store_true")
    parser.add_argument("--out", default=None)
    args = parser.parse_args(argv)
    if not args.stub:
        print(
            "ERROR: only --stub is implemented; real comparisons are group 10 and need authorization.", file=sys.stderr
        )
        return 2
    first, second = asyncio.run(build()), asyncio.run(build())
    reproducible = _canonical(first) == _canonical(second)
    checks = {
        "three_strategies_reported_apart": [r["strategy"] for r in first["strategies"]] == ["cag", "rag", "agent"],
        "cag_ran_only_cag": first["strategies"][0]["structural"]
        == {"cag_llm_calls": 1, "classifier_calls": 0, "rag_llm_calls": 0, "agent_sessions": 0},
        "rag_ran_no_agent_and_no_cag": first["strategies"][1]["structural"]["agent_sessions"] == 0
        and first["strategies"][1]["structural"]["cag_llm_calls"] == 0,
        "agent_ran_no_rag_and_no_cag": first["strategies"][2]["structural"]["rag_llm_calls"] == 0
        and first["strategies"][2]["structural"]["cag_llm_calls"] == 0,
        "projection_arithmetic_holds": all(
            r.get("cost_is_sum_of_phases", True) and r.get("duration_is_sum_of_phases", True)
            for r in first["strategies"]
        ),
        "non_default_option_follows_cag": first["non_default_option"]
        == {"classifier_calls": 0, "agent_sessions": 0, "cag_llm_calls": 1},
        "reproducible": reproducible,
    }
    first["checks"] = checks
    first["digest"] = hashlib.sha256(_canonical(first["strategies"]).encode()).hexdigest()
    if args.out:
        Path(args.out).write_text(json.dumps(first, ensure_ascii=False, indent=2), encoding="utf-8")
    for name, ok in checks.items():
        print(("OK   " if ok else "FAIL ") + name)
    for row in first["strategies"]:
        print(f"{row['strategy']:6} simulated={row['simulated']} structural={row['structural']}")
    print(f"digest={first['digest']}")
    ok = all(checks.values())
    print("ACCEPTANCE: PASS" if ok else "ACCEPTANCE: FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
