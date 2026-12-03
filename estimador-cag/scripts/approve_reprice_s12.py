#!/usr/bin/env python3
"""Offline: builds the OWNER-APPROVED derived consolidated ledger of stage 10A. Makes NO call, edits NO original.

Inputs (never modified): the consolidated ledger in force (`stage-10A-ledger.after-10.2.json`), the reconciliation
proposal (`reprice-proposal.json`, from `reprice_s12.py`) and the evidence root that holds the original ledgers. The
output carries the historical charges, the repriced entries (previous and new amounts, source sha256) and the derived
balances, so nothing is hidden. It is deterministic: running it twice yields the same bytes. A resumed run accepts it
through `load_carried`, which recomputes every repriced entry from the original ledger.

    approve_reprice_s12.py --evidence-root DIR --ledger-in FILE --proposal FILE --approval TEXT --out FILE
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.foundation.llm.campaign import CampaignRefused, load_carried  # noqa: E402

AUTHORIZED_TOTAL_DIFFERENCE_USD = 0.05899675
AUTHORIZED_RECONCILED_USD = {"10.1": 0.00958, "1.4": 0.00039042, "10.2": 0.02812776}


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build(evidence_root: Path, ledger_in: Path, proposal_path: Path, approval: str) -> dict:
    base = json.loads(ledger_in.read_text(encoding="utf-8"))
    proposal = json.loads(proposal_path.read_text(encoding="utf-8"))
    changed = [e for e in proposal["reconciliation"]["changed_entries"] if e["operation"] == "chat"]
    source = "s12-10.2/ledger.jsonl"
    if proposal["inputs"]["ledger"]["sha256"] != base["sources"][source]["sha256"]:
        raise ValueError("the proposal was computed from another ledger than the one in force")
    if len(changed) != 5 or len(proposal["reconciliation"]["changed_entries"]) != 5:
        raise ValueError("the approved reconciliation covers exactly the five Chat Completions entries")
    adjustments = [
        {
            "source": source,
            "source_sha256": base["sources"][source]["sha256"],
            "activity": "10.2",
            "operation": "chat",
            "attempt": e["attempt"],
            "model": e["model"],
            "input_tokens": e["input_tokens"],
            "output_tokens": e["output_tokens"],
            "original_charged_usd": e["original_charged_usd"],
            "reconciled_usd": e["proposed_usd"],
            "basis": "measured usage x verified tariff (no cache discount: Chat reports no cached count)",
        }
        for e in sorted(changed, key=lambda e: e["attempt"])
    ]
    difference = round(sum(a["original_charged_usd"] - a["reconciled_usd"] for a in adjustments), 9)
    if abs(difference - AUTHORIZED_TOTAL_DIFFERENCE_USD) > 1e-9:
        raise ValueError(f"the difference {difference} is not the approved {AUTHORIZED_TOTAL_DIFFERENCE_USD}")
    activities = {}
    for activity, v in base["activities"].items():
        charged = v["conservative_charge_usd"]
        if activity == "10.2":
            charged = round(charged - difference, 9)
        if abs(charged - AUTHORIZED_RECONCILED_USD[activity]) > 1e-9:
            raise ValueError(f"{activity}: reconciled {charged} differs from the approved figure")
        activities[activity] = {
            "budget_usd": v["budget_usd"],
            "conservative_charge_usd": charged,
            "remaining_usd": round(v["budget_usd"] - charged, 9),
            "historical_charge_usd": v["conservative_charge_usd"],
        }
    total = round(sum(a["conservative_charge_usd"] for a in activities.values()), 9)
    out = {
        "stage": base["stage"],
        "reference": base["reference"],
        "cap_usd": base["cap_usd"],
        "activities": activities,
        "sources": base["sources"],
        "reserves": base["reserves"],
        "total_conservative_charge_usd": total,
        "total_remaining_usd": round(base["cap_usd"] - total, 9),
        "approved_reconciliation": {
            "owner_approval": approval,
            "authorization_reference": base["reference"],
            "proposal_sha256": _sha(proposal_path),
            "ledger_in_force_sha256": _sha(ledger_in),
            "tariffs_usd_per_million": {
                "gpt-5-mini": {"input": 0.25, "cached_input": 0.025, "output": 2.00},
                "text-embedding-3-small": {"input": 0.02},
            },
            "snapshot": "gpt-5-mini-2025-08-07 (authorized alias of gpt-5-mini; no generic suffix stripping)",
            "justification": "The Chat entries were charged at their worst case because the reported snapshot had no "
            "price; the usage was measured. Responses (0.02054955), embeddings (4.96e-06), 10.1 and 1.4 are unchanged.",
            "previous_total_usd": base["total_conservative_charge_usd"],
            "difference_usd": difference,
            "adjustments": adjustments,
        },
        "note": "derived from the original ledgers, which are untouched; estimated from provider usage and configured "
        "tariffs, not an invoice",
    }
    return out


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    for name in ("evidence-root", "ledger-in", "proposal", "approval", "out"):
        parser.add_argument(f"--{name}", required=True)
    args = parser.parse_args(argv)
    out = Path(args.out)
    root = Path(args.evidence_root)
    try:
        result = build(root, Path(args.ledger_in), Path(args.proposal), args.approval)
        text = json.dumps(result, ensure_ascii=False, indent=2, sort_keys=False) + "\n"
        if out.exists():
            if out.read_text(encoding="utf-8") != text:
                print(f"ERROR: {out} exists with different content; evidence is never overwritten", file=sys.stderr)
                return 2
            print(f"idempotent: {out} already holds this exact reconciliation")
        else:
            out.write_text(text, encoding="utf-8")
        carried = load_carried(
            out,
            reference=result["reference"],
            cap_usd=result["cap_usd"],
            budgets_usd={a: v["budget_usd"] for a, v in result["activities"].items()},
            evidence_root=root,
        )
    except (OSError, ValueError, KeyError, CampaignRefused) as exc:
        reasons = exc.reasons if isinstance(exc, CampaignRefused) else [str(exc)]
        print("ERROR: " + "; ".join(reasons), file=sys.stderr)
        return 2
    print(json.dumps({"carried_usd": carried, "total_usd": result["total_conservative_charge_usd"]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
