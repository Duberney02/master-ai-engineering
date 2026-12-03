#!/usr/bin/env python3
"""Offline economic reconciliation proposal and 10B plan (Session 12 stabilization). Makes NO call, writes nothing
over existing files and NEVER modifies a ledger.

    reprice_s12.py --ledger A/ledger.jsonl --prices-file .env.example --out DIR [--plan-10b]

* Re-prices the entries of an original ledger with the verified tariff and the authorized-snapshot table
  (`app.foundation.llm.pricing`). An entry is re-priced only when it carries measured usage; an entry without usage
  keeps its original charge. The result is a PROPOSAL, separate from the ledger in force: no reserve is released and no
  budget changes without the owner's approval.
* With `--plan-10b`, estimates the 10.7 classification campaign (14 transcripts x 3 repetitions) from the measured
  usage of the 10.2 classifications and the repository's labelled dataset. It plans nothing that runs.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import Settings  # noqa: E402
from app.foundation.llm.campaign import STAGE_PLAN, response_worst_case_usd  # noqa: E402
from app.foundation.llm.pricing import resolve_price, token_cost_usd  # noqa: E402

REPETITIONS = 3
CLASSIFIER_MAX_TOKENS = 6000


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_settings(prices_file: Path) -> Settings:
    line = next(x for x in prices_file.read_text(encoding="utf-8").splitlines() if x.startswith("MODEL_PRICES="))
    prices = json.loads(line.split("=", 1)[1])
    return Settings(llm_provider="openai", openai_api_key="sk-offline", _env_file=None, model_prices=prices)


EMBEDDING_PRICE = {"text-embedding-3-small": 0.02}  # USD per million tokens, as in the campaign module


def reprice(ledger_path: Path, settings: Settings) -> dict:
    entries = [json.loads(x) for x in ledger_path.read_text(encoding="utf-8").splitlines() if x.strip()]
    rows, original, proposed = [], 0.0, 0.0
    by_operation: dict[str, dict] = {}
    for e in entries:
        price = resolve_price(settings, e["model"])
        if e["model"] in EMBEDDING_PRICE and e["basis"] == "measured":
            new = round(e["input_tokens"] / 1e6 * EMBEDDING_PRICE[e["model"]], 9)
            how = "embedding tariff"
        elif price is not None and e["basis"] == "measured" and e["input_tokens"] + e["output_tokens"] > 0:
            # `output_tokens` already contains the reasoning tokens; cached tokens are a subset of the input.
            new = token_cost_usd(price, e["input_tokens"], e["output_tokens"], e.get("cached_tokens", 0))
            how = "measured usage x verified tariff"
        else:
            new, how = e["charged_usd"], "unchanged (no measured usage or no price)"
        changed = abs(new - e["charged_usd"]) > 1e-12
        original += e["charged_usd"]
        proposed += new
        slot = by_operation.setdefault(e["operation"], {"calls": 0, "original_usd": 0.0, "proposed_usd": 0.0})
        slot["calls"] += 1
        slot["original_usd"] = round(slot["original_usd"] + e["charged_usd"], 9)
        slot["proposed_usd"] = round(slot["proposed_usd"] + new, 9)
        if changed:
            rows.append(
                {
                    "operation": e["operation"],
                    "attempt": e["attempt"],
                    "model": e["model"],
                    "input_tokens": e["input_tokens"],
                    "output_tokens": e["output_tokens"],
                    "original_charged_usd": e["charged_usd"],
                    "original_basis": f"cost_usd={e['cost_usd']} (unknown: charged at worst case)"
                    if e["cost_usd"] is None
                    else "measured",
                    "proposed_usd": new,
                    "how": how,
                }
            )
    return {
        "original_total_usd": round(original, 9),
        "proposed_total_usd": round(proposed, 9),
        "difference_usd": round(original - proposed, 9),
        "by_operation": by_operation,
        "changed_entries": rows,
    }


def plan_10b(ledger_path: Path, settings: Settings) -> dict:
    from app.foundation.prompts.complexity_router import load_router_instructions
    from app.generation.agentic.complexity_router import _wrap_transcript
    from app.generation.agentic.router_evaluation import load_dataset

    chats = [
        e
        for e in (json.loads(x) for x in ledger_path.read_text(encoding="utf-8").splitlines() if x.strip())
        if e["operation"] == "chat" and e["basis"] == "measured"
    ]
    price = resolve_price(settings, "gpt-5-mini-2025-08-07")
    system = load_router_instructions().text
    dataset = load_dataset()
    sizes = {c.id: len(system.encode()) + len(_wrap_transcript(c.transcript).encode()) for c in dataset.cases}
    # calibration on the only measured classification input (c01): tokens per UTF-8 byte of the messages
    calibration = chats[0]["input_tokens"] / sizes["c01_academic_simple"] if "c01_academic_simple" in sizes else None
    if calibration is None:
        first = dataset.cases[0].id
        calibration = chats[0]["input_tokens"] / sizes[first]
    outputs = [e["output_tokens"] for e in chats]
    out_mean, out_max = sum(outputs) / len(outputs), max(outputs)
    per_case, expected, conservative, worst = [], 0.0, 0.0, 0.0
    for c in dataset.cases:
        tokens_in = round(sizes[c.id] * calibration)
        exp = token_cost_usd(price, tokens_in, round(out_mean))
        cons = token_cost_usd(price, tokens_in, round(out_max * 2))  # complex transcripts may need more reasoning
        wc = response_worst_case_usd(
            price.input, price.output, input_tokens_bound=sizes[c.id], max_output_tokens=CLASSIFIER_MAX_TOKENS
        )
        per_case.append(
            {
                "case": c.id,
                "input_tokens_estimated": tokens_in,
                "expected_usd": exp,
                "conservative_usd": cons,
                "worst_case_preflight_usd": round(wc, 6),
            }
        )
        expected += exp * REPETITIONS
        conservative += cons * REPETITIONS
        worst += wc * REPETITIONS
    return {
        "classifications": len(dataset.cases) * REPETITIONS,
        "transcripts": len(dataset.cases),
        "repetitions": REPETITIONS,
        "measured_basis": {
            "classifications_measured_in_10_2": len(chats),
            "output_tokens_mean": round(out_mean, 1),
            "output_tokens_max": out_max,
            "input_tokens_per_utf8_byte_of_c01": round(calibration, 6),
        },
        "assumptions": [
            "input tokens scale with the UTF-8 size of system prompt + wrapped transcript "
            "(calibrated on one measured input)",
            "expected: mean output of the five measured classifications; "
            "conservative: twice the maximum measured output",
            "worst case = preflight reserve per call (all input bytes as tokens, output capped at 6000); the "
            "ledger keeps charging the MEASURED cost now that the snapshot price resolves, and the worst case only "
            "if usage is missing",
        ],
        "expected_total_usd": round(expected, 6),
        "conservative_total_usd": round(conservative, 6),
        "worst_case_total_usd_if_every_call_were_charged_at_the_reserve": round(worst, 6),
        "proposed_stage_budget_usd": STAGE_PLAN["10B"]["10.7"],
        "per_case": per_case,
        "status": "PROPOSAL: 10B needs a new explicit owner authorization; nothing here authorizes a call",
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--ledger", required=True)
    parser.add_argument("--prices-file", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--plan-10b", action="store_true")
    args = parser.parse_args(argv)
    out = Path(args.out)
    if out.exists() and any(out.iterdir()):
        print(f"ERROR: {out} is not empty; evidence is never overwritten", file=sys.stderr)
        return 2
    ledger_path, prices_file = Path(args.ledger), Path(args.prices_file)
    settings = load_settings(prices_file)
    proposal = {
        "kind": "reconciliation PROPOSAL (not applied): the ledger in force is unchanged",
        "inputs": {
            "ledger": {"path": str(ledger_path), "sha256": sha256(ledger_path)},
            "prices_file": str(prices_file),
        },
        "tariff_check": "official model pages read 2026-12-02: gpt-5-mini 0.25/0.025/2.00, "
        "gpt-5 1.25/0.125/10.00 USD per M tokens",
        "reconciliation": reprice(ledger_path, settings),
        "reserve_policy": "no reserve is released and no budget is expanded or redistributed without "
        "the owner's approval",
    }
    if args.plan_10b:
        proposal["plan_10b"] = plan_10b(ledger_path, settings)
    out.mkdir(parents=True, exist_ok=True)
    (out / "reprice-proposal.json").write_text(json.dumps(proposal, indent=2, ensure_ascii=False), encoding="utf-8")
    rec = proposal["reconciliation"]
    print(
        f"original {rec['original_total_usd']} -> proposed {rec['proposed_total_usd']} "
        f"(difference {rec['difference_usd']})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
