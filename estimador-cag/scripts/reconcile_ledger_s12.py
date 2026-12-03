#!/usr/bin/env python3
"""Offline reconciliation of the cumulative ledger of stage 10A with ALL the original per-run ledgers. Makes NO call.

Every `<evidence-root>/*/ledger.jsonl` is counted once (identified by its sha256) and so is every ingestion reserve
(`ingestion-budget-*.json`). The result is the consolidated file a resumed run must carry (`--carry-ledger`); the run
refuses a file that omits a source, cites one that is gone, or does not match the charges those sources add up to.
With `--expect` the result is compared with an earlier consolidated file (for example the manually built one).

    reconcile_ledger_s12.py --evidence-root DIR --authorization AUTH.json --out FILE [--expect FILE]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.foundation.llm.campaign import reconcile_ledgers  # noqa: E402


def build(evidence_root: Path, authorization: dict) -> dict:
    rec = reconcile_ledgers(evidence_root)
    budgets = {k: float(v) for k, v in authorization["activity_budgets_usd"].items()}
    cap = float(authorization["total_cap_usd"])
    unknown = sorted(set(rec["charges"]) - set(budgets))
    if unknown:
        raise ValueError(f"charges for activities without an approved budget: {', '.join(unknown)}")
    activities = {}
    for activity, budget in budgets.items():
        charged = round(rec["charges"].get(activity, 0.0), 9)
        activities[activity] = {
            "budget_usd": budget,
            "conservative_charge_usd": charged,
            "remaining_usd": round(budget - charged, 9),
        }
    total = round(sum(a["conservative_charge_usd"] for a in activities.values()), 9)
    if total > cap:
        raise ValueError("the reconciled charges already exceed the authorized cap")
    return {
        "stage": authorization["stage"],
        "reference": authorization["authorization_reference"],
        "cap_usd": cap,
        "activities": activities,
        "sources": rec["sources"],
        "reserves": rec["reserves"],
        "total_conservative_charge_usd": total,
        "total_remaining_usd": round(cap - total, 9),
        "note": "reconciled from the original ledgers; estimated from provider usage and configured tariffs, "
        "not an invoice",
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--evidence-root", required=True)
    parser.add_argument("--authorization", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--expect")
    args = parser.parse_args(argv)
    out = Path(args.out)
    if out.exists():
        print(f"ERROR: {out} already exists; evidence is never overwritten", file=sys.stderr)
        return 2
    try:
        authorization = json.loads(Path(args.authorization).read_text(encoding="utf-8"))
        result = build(Path(args.evidence_root), authorization)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    if args.expect:
        expected = json.loads(Path(args.expect).read_text(encoding="utf-8"))
        known = expected.get("activities", {})
        diffs = {
            a: (known.get(a, {}).get("conservative_charge_usd"), v["conservative_charge_usd"])
            for a, v in result["activities"].items()
            if abs((known.get(a, {}).get("conservative_charge_usd") or 0.0) - v["conservative_charge_usd"]) > 1e-9
        }
        if diffs:
            print(f"MISMATCH with {args.expect}: {diffs}", file=sys.stderr)
            return 3
        print(f"matches {args.expect}")
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        json.dumps(
            {
                "total_charged_usd": result["total_conservative_charge_usd"],
                "remaining_usd": result["total_remaining_usd"],
                "by_activity": {a: v["conservative_charge_usd"] for a, v in result["activities"].items()},
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
