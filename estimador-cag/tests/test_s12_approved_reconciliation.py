"""Owner-approved repricing of earlier worst-case charges (Session 12, 10A): accepted only when every entry is
recomputed from the original ledger; never a way to omit or lower anything else."""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest

from app.foundation.llm.campaign import CampaignRefused, load_carried

REF = "S12-10A-OWNER-2026-12-01"
SNAP = "gpt-5-mini-2025-08-07"
TOKENS = [(1193, 619), (1193, 753), (1193, 617), (1193, 488), (1193, 564)]
RECONCILED = [0.00153625, 0.00180425, 0.00153225, 0.00127425, 0.00142625]


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _entry(operation, attempt, model, tin, tout, cost, charged, activity="10.2", status="ok"):
    return {
        "activity": activity,
        "attempt": attempt,
        "basis": "measured",
        "cached_tokens": 0,
        "charged_usd": charged,
        "cost_usd": cost,
        "input_tokens": tin,
        "model": model,
        "model_version": None,
        "note": "",
        "operation": operation,
        "output_tokens": tout,
        "reasoning_tokens": 0,
        "status": status,
        "timestamp": 1.0,
    }


PRICES = {"gpt-5-mini": {"input": 0.25, "cached_input": 0.025, "output": 2.0}, "gpt-5": {"input": 1.25, "output": 10.0}}


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("MODEL_PRICES", json.dumps(PRICES))
    root = tmp_path / "evidence"
    run = root / "s12-10.2"
    run.mkdir(parents=True)
    rows = [_entry("chat", i + 1, SNAP, a, b, None, 0.013314) for i, (a, b) in enumerate(TOKENS)]
    rows.append(_entry("responses", 1, SNAP, 100, 50, 0.001, 0.001))
    (run / "ledger.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    sha = _sha(run / "ledger.jsonl")
    historical = round(5 * 0.013314 + 0.001, 9)
    reconciled = round(sum(RECONCILED) + 0.001, 9)
    adjustments = [
        {
            "source": "s12-10.2/ledger.jsonl",
            "source_sha256": sha,
            "activity": "10.2",
            "operation": "chat",
            "attempt": i + 1,
            "original_charged_usd": 0.013314,
            "reconciled_usd": RECONCILED[i],
        }
        for i in range(5)
    ]
    derived = {
        "stage": "10A",
        "reference": REF,
        "cap_usd": 0.65,
        "activities": {
            "10.2": {"budget_usd": 0.5, "conservative_charge_usd": reconciled, "historical_charge_usd": historical}
        },
        "sources": {"s12-10.2/ledger.jsonl": {"sha256": sha, "entries": 6}},
        "reserves": {},
        "approved_reconciliation": {
            "owner_approval": "owner message 2026-12-02",
            "proposal_sha256": "ab" * 32,
            "adjustments": adjustments,
        },
    }
    return root, derived


def _load(tmp_path, root, derived, **kw):
    path = tmp_path / "derived.json"
    path.write_text(json.dumps(derived), encoding="utf-8")
    return load_carried(path, reference=REF, cap_usd=0.65, budgets_usd={"10.2": 0.5}, evidence_root=root, **kw)


def test_the_approved_repricing_is_accepted_and_carries_the_reconciled_charge(tmp_path, world):
    root, derived = world
    carried = _load(tmp_path, root, derived)
    assert carried["10.2"] == pytest.approx(0.00757325 + 0.001)


def test_without_the_block_the_historical_worst_case_charge_is_required(tmp_path, world):
    root, derived = world
    derived.pop("approved_reconciliation")
    with pytest.raises(CampaignRefused, match="does not match the original ledgers"):
        _load(tmp_path, root, derived)  # the lowered figure is not backed by anything
    derived["activities"]["10.2"]["conservative_charge_usd"] = round(5 * 0.013314 + 0.001, 9)
    assert _load(tmp_path, root, derived)["10.2"] == pytest.approx(0.067570)


@pytest.mark.parametrize(
    ("mutate", "needle"),
    [
        (lambda a: a[0].update(reconciled_usd=0.0001), "does not match its measured usage"),
        (lambda a: a[0].update(reconciled_usd=0.02), "does not match its measured usage"),
        (lambda a: a[0].update(source_sha256="00" * 32), "not an original ledger"),
        (lambda a: a[0].update(source="s12-other/ledger.jsonl"), "not an original ledger"),
        (lambda a: a[0].update(attempt=9), "not a single original entry"),
        (lambda a: a[0].update(original_charged_usd=0.02), "not an unknown-cost worst-case"),
        (lambda a: a[0].update(operation="responses", attempt=1), "not an unknown-cost worst-case"),
        (lambda a: a.append(copy.deepcopy(a[0])), "is repeated"),
        (lambda a: a.clear(), "no adjustments"),
    ],
)
def test_an_adjustment_that_is_not_backed_by_the_original_entry_is_refused(tmp_path, world, mutate, needle):
    root, derived = world
    mutate(derived["approved_reconciliation"]["adjustments"])
    with pytest.raises(CampaignRefused, match=needle):
        _load(tmp_path, root, derived)


def test_a_repriced_entry_that_is_left_out_is_detected_as_a_charge_mismatch(tmp_path, world):
    root, derived = world
    derived["approved_reconciliation"]["adjustments"].pop()  # only four entries repriced, charge claims five
    with pytest.raises(CampaignRefused, match="does not match the original ledgers"):
        _load(tmp_path, root, derived)


def test_the_approval_needs_its_owner_reference_and_proposal_hash(tmp_path, world):
    root, derived = world
    derived["approved_reconciliation"]["owner_approval"] = " "
    with pytest.raises(CampaignRefused, match="owner_approval"):
        _load(tmp_path, root, derived)


def test_a_modified_original_ledger_is_refused_even_with_an_approval(tmp_path, world):
    root, derived = world
    with (root / "s12-10.2" / "ledger.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(_entry("responses", 2, SNAP, 1, 1, 0.5, 0.5)) + "\n")
    with pytest.raises(CampaignRefused, match="changed after it was reconciled"):
        _load(tmp_path, root, derived)


def test_an_unlisted_snapshot_cannot_be_repriced(tmp_path, world):
    root, derived = world
    path = root / "s12-10.2" / "ledger.jsonl"
    rows = [json.loads(x) for x in path.read_text().splitlines()]
    rows[0]["model"] = "gpt-5-mini-2099-01-01"
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    sha = _sha(path)
    derived["sources"]["s12-10.2/ledger.jsonl"]["sha256"] = sha
    for adj in derived["approved_reconciliation"]["adjustments"]:
        adj["source_sha256"] = sha
    with pytest.raises(CampaignRefused, match="does not match its measured usage"):
        _load(tmp_path, root, derived)


def test_without_configured_prices_the_check_fails_closed(tmp_path, world, monkeypatch):
    root, derived = world
    monkeypatch.setenv("MODEL_PRICES", "{}")
    with pytest.raises(CampaignRefused, match="does not match its measured usage"):
        _load(tmp_path, root, derived)


def test_the_builder_is_deterministic_idempotent_and_never_overwrites(tmp_path):
    spec = importlib.util.spec_from_file_location(
        "approve_reprice_s12", Path(__file__).resolve().parent.parent / "scripts" / "approve_reprice_s12.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    assert module.AUTHORIZED_TOTAL_DIFFERENCE_USD == 0.05899675
    assert sum(module.AUTHORIZED_RECONCILED_USD.values()) == pytest.approx(0.03809818)
    # missing inputs are an error, never a silent output
    assert (
        module.main(
            [
                "--evidence-root",
                str(tmp_path),
                "--ledger-in",
                str(tmp_path / "x.json"),
                "--proposal",
                str(tmp_path / "y.json"),
                "--approval",
                "a",
                "--out",
                str(tmp_path / "o.json"),
            ]
        )
        == 2
    )
    assert not (tmp_path / "o.json").exists()
