#!/usr/bin/env python3
"""Offline renderer of the academic trace (Session 12). Makes NO call: it reads the `result-10.3.json` evidence of the
single real run and writes a sanitized JSON copy plus a readable Markdown trace.

    render_trace_s12.py --result result-10.3.json --out-dir docs/session-12
"""

# ruff: noqa: E501
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path

SECRET = re.compile(r"sk-[A-Za-z0-9_-]{10,}")


def _clean(text: str) -> str:
    return SECRET.sub("[redacted]", text)


def _one_line(value: object, limit: int = 600) -> str:
    text = _clean(json.dumps(value, ensure_ascii=False)) if not isinstance(value, str) else _clean(value)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _observation(action: dict) -> str:
    obs = action.get("observation") or {}
    if action["tool"] == "search_budgets":
        refs = [
            f"#{r['source_id']} {r.get('budget_id')} {r.get('estimated_hours')} h" for r in obs.get("references", [])
        ]
        return (
            f"status={action['status']}; {obs.get('count', 0)} reference(s): "
            + (", ".join(refs) or "none")
            + (f"; evidence_status={obs.get('evidence_status')}" if obs.get("evidence_status") else "")
        )
    if action["tool"] == "calculate_estimate":
        parts = [
            f"{c['name']}: {c['estimated_hours']} h ({c['reference_count']} ref)"
            if not c["unbudgeted"]
            else f"{c['name']}: unbudgeted"
            for c in obs.get("components", [])
        ]
        return (
            f"status={action['status']}; "
            + "; ".join(parts)
            + f"; known subtotal {obs.get('total_hours')} h; complete={obs.get('complete')}"
        )
    return _one_line(obs)


def render(data: dict) -> str:
    result, trace = data["result"], data["result"]["evidence"]["trace"]
    evidence = result["evidence"]
    out = [
        "# Session 12 — Execution trace for the complex academic transcript",
        "",
        f"Model `{trace['model']}` (reasoning effort `{data['settings']['agent_reasoning_effort']}`, summary `auto`), "
        f"Responses API, strict function calling, `previous_response_id`, `store=True` (academic data, isolated stack), "
        "hybrid retrieval + reranking over the original 52-chunk corpus. One run; nothing scripted.",
        "",
    ]
    for step in trace["steps"]:
        out += [f"## STEP {step['iteration']}", ""]
        summaries = step.get("reasoning_summaries") or []
        out.append(
            "- **Reasoning summary:** "
            + (
                " / ".join(_one_line(s, 900) for s in summaries)
                if summaries
                else "not returned by the provider in this step"
            )
        )
        actions = step.get("actions") or []
        if not actions:
            out += [
                "- **Action:** none (final answer)",
                f"- **Observation:** final text of {step.get('text_chars')} characters (see the end of this document)",
                "",
            ]
            continue
        for a in actions:
            out += [
                f"- **Action:** `{a['tool']}({_one_line(a['arguments'], 500)})`",
                f"- **Observation:** {_observation(a)}",
            ]
        out.append("")
    matrix = evidence["component_matrix"]
    out += (
        ["## Component Manifest", ""]
        + [f"- {c['name']}: {c.get('description', '')}" for c in evidence["manifest"]]
        + [""]
    )
    out += [
        "## Selected references and deterministic calculation",
        "",
        "| Component | Selected references (historical hours) | Result |",
        "|---|---|---|",
    ]
    for row in matrix:
        hours = {r["source_id"]: r["estimated_hours"] for r in row["retrieved_references"]}
        selected = ", ".join(f"#{i} ({hours.get(i)} h)" for i in row["selected_source_ids"]) or "none"
        calc = row.get("calculation") or {}
        res = (
            "unbudgeted (no pertinent reference selected)"
            if calc.get("unbudgeted")
            else f"median {calc.get('median_hours')} h × 1.15 = {calc.get('estimated_hours')} h"
        )
        out.append(f"| {row['component']} | {selected} | {res} |")
    calc = evidence["calculation"]
    out += [
        "",
        f"Known subtotal: **{calc['total_hours']} h** (not a total budget). Unbudgeted: {', '.join(evidence['unbudgeted_components']) or 'none'}. "
        f"`complete={evidence['estimate_complete']}`.",
        "",
        "## Termination and cost",
        "",
        f"- Stop reason: `{result['stopped_reason']}` after {result['iterations']} iterations, {result['tool_calls']} tool calls "
        f"({result['searches']} `search_budgets`, {result['calculations']} `calculate_estimate`), {result['reasoning_summaries']} reasoning summaries.",
        f"- Duration: {result['duration_ms'] / 1000:.1f} s. Agent cost: {result['cost_usd']} USD. Ledger total (manifest classification + agent + embeddings): "
        f"{data['ledger']['total_charged_usd']} USD of {data['ledger']['total_cap_usd']}.",
        "",
        "## Final answer of the agent",
        "",
        _clean(evidence["final_text"] or ""),
        "",
    ]
    return "\n".join(out)


def sanitize(value):
    if isinstance(value, str):
        return _clean(value)
    if isinstance(value, list):
        return [sanitize(v) for v in value]
    if isinstance(value, dict):
        return {k: sanitize(v) for k, v in value.items()}
    return value


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--result", required=True)
    parser.add_argument("--out-dir", required=True)
    args = parser.parse_args(argv)
    raw = Path(args.result)
    data = json.loads(raw.read_text(encoding="utf-8"))
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "trace-complex-gpt5.json").write_text(
        json.dumps(sanitize(data), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (out / "trace-complex-gpt5.md").write_text(render(data), encoding="utf-8")
    print("source sha256", hashlib.sha256(raw.read_bytes()).hexdigest())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
