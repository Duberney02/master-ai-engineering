"""Gate cuantitativo determinista y veredicto por capas (Sesión 11). Offline, sin red ni claves.

Los umbrales son PROVISIONALES para el golden set actual. El cálculo es determinista; la generación no lo es. La validación
histórica usa un fixture versionado con las recolecciones reales de la Sesión 11 (cinco del código corregido, que deben
pasar, y dos previas a corregir la compresión, que deben fallar).
"""

import asyncio
import copy
import json
import math
import re
import sys
from pathlib import Path

import pytest

from tests._grounded import BRIEF, FakeRetriever, ScriptedGenerator, build_estimator, estimate_payload, make_chunk

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import eval_functional_s11 as functional  # noqa: E402
import eval_generation_s11 as semantic_gate  # noqa: E402
import eval_ragas_s11 as collect  # noqa: E402

RUNS = json.loads((ROOT / "tests" / "data" / "functional_gate_runs_s11.json").read_text(encoding="utf-8"))["runs"]
REFERENCE = functional.load_reference()


def collected_from(
    errors: dict[str, float] | None = None,
    *,
    other_used: int = 4,
    drop_relevant: int = 0,
    dangling: int = 0,
    failures: tuple = (),
    abstain: tuple = (),
) -> dict:
    """Recolección sintética: la estimación se desvía `errors[id]` (relativo) de la referencia; `other_used` chunks ajenos."""
    errors = errors or {}
    samples, checks = [], []
    for query_id, ref in REFERENCE["queries"].items():
        if query_id in abstain:
            samples.append({"id": query_id, "response": "Contexto insuficiente: no hay evidencia."})
            confidence = "insufficient"
        else:
            samples.append(
                {"id": query_id, "response": f"Total: {ref['days'] * (1 + errors.get(query_id, 0.0))} jornadas"}
            )
            confidence = "medium"
        relevant = ref["relevant_chunks"] - drop_relevant
        budgets = [ref["budgets"][0]] * relevant + ["BUD-OTRO"] * other_used
        checks.append(
            {
                "id": query_id,
                "confidence": confidence,
                "context_budget_ids": budgets,
                "context_chunk_ids": [],
                "dangling_citations": [999] * dangling if query_id == "G1" else [],
            }
        )
    return {"samples": samples, "checks": checks, "failures": list(failures)}


# --- Validación histórica ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("run", RUNS, ids=[r["name"] for r in RUNS])
def test_the_historical_runs_get_the_expected_verdict(run):
    verdict = functional.evaluate_run(run["collected"], REFERENCE)

    assert ("PASS" if verdict.passed else "FAIL") == run["expected"], verdict.reasons


def test_the_gate_detects_the_compression_defect_and_accepts_the_corrected_runs():
    by_name = {r["name"]: functional.evaluate_run(r["collected"], REFERENCE) for r in RUNS}

    assert all(by_name[n].passed for n in ("baseline", "collect-6.2", "gate-1", "gate-2", "gate-3"))
    assert by_name["pre-fix-G1"].abstentions == 1 and by_name["pre-fix-G1"].mean_error == 1.0  # abstención = error 1,0
    assert by_name["pre-fix-G3"].mean_error == pytest.approx(0.589, abs=0.001)  # 111,25 frente a 70 jornadas


def test_the_calculation_is_deterministic():
    run = RUNS[1]["collected"]

    first, second = functional.evaluate_run(copy.deepcopy(run), REFERENCE), functional.evaluate_run(run, REFERENCE)

    assert first == second and functional.format_report("x", first) == functional.format_report("x", second)


# --- Criterios y fronteras -----------------------------------------------------------------------------------------


def test_the_approved_thresholds_are_the_provisional_ones():
    assert (functional.MAX_MEAN_ERROR, functional.WITHIN_BAND, functional.MIN_RECALL, functional.MIN_PRECISION) == (
        0.15,
        0.10,
        0.95,
        0.45,
    )
    assert math.ceil(functional.MIN_WITHIN_SHARE * 6) == 4
    assert {k: v["days"] for k, v in REFERENCE["queries"].items()} == {
        "G1": 60,
        "G2": 57.5,
        "G3": 70,
        "G4": 62.5,
        "G5": 67.5,
        "G6": 75,
    }


def test_an_exact_run_passes_with_zero_error():
    verdict = functional.evaluate_run(collected_from(), REFERENCE)

    assert verdict.passed and verdict.mean_error == 0 and verdict.within == 6 and verdict.recall == 1.0


def test_a_mean_error_of_exactly_0_15_passes_and_a_slightly_larger_one_fails():
    at_limit = functional.evaluate_run(collected_from({"G1": 0.45, "G2": 0.45}), REFERENCE)
    above = functional.evaluate_run(collected_from({"G1": 0.46, "G2": 0.46}), REFERENCE)

    assert at_limit.mean_error == pytest.approx(0.15) and at_limit.passed
    assert not above.passed and any("error relativo medio" in r for r in above.reasons)


def test_four_of_six_within_ten_percent_pass_and_three_fail():
    four = functional.evaluate_run(
        collected_from({"G1": 0.10, "G2": 0.10, "G3": 0.10, "G4": 0.10, "G5": 0.11, "G6": 0.11}), REFERENCE
    )
    three = functional.evaluate_run(collected_from({q: 0.11 for q in ("G1", "G2", "G3")}), REFERENCE)

    assert four.within == 4 and four.passed  # un error de exactamente 0,10 cuenta como dentro de la banda
    assert three.within == 3 and not three.passed and any("3/6" in r for r in three.reasons)


def test_an_abstention_counts_as_error_one_and_is_reported():
    verdict = functional.evaluate_run(collected_from(abstain=("G1",)), REFERENCE)

    assert verdict.abstentions == 1 and verdict.queries[0].error == 1.0 and verdict.queries[0].estimate is None
    assert verdict.mean_error == pytest.approx(1 / 6) and not verdict.passed  # 0,1667 > 0,15


def test_low_precision_or_low_recall_fail_independently():
    low_precision = functional.evaluate_run(collected_from(other_used=40), REFERENCE)
    low_recall = functional.evaluate_run(collected_from(drop_relevant=1), REFERENCE)

    assert any("precisión por IDs" in r for r in low_precision.reasons) and low_precision.recall == 1.0
    assert any("recall por IDs" in r for r in low_recall.reasons)


def test_dangling_citations_and_pipeline_failures_always_fail():
    dangling = functional.evaluate_run(collected_from(dangling=1), REFERENCE)
    failed = functional.evaluate_run(
        collected_from(failures=({"id": "G9", "error_type": "GenerationError"},)), REFERENCE
    )
    empty = functional.evaluate_run({"samples": [], "checks": [], "failures": []}, REFERENCE)

    assert not dangling.passed and dangling.dangling_citations == 1
    assert not failed.passed and failed.failures == 1
    assert not empty.passed and any("no hay muestras" in r for r in empty.reasons)


def test_the_context_budgets_come_from_the_record_and_fall_back_to_the_ingestion_order():
    ordinal = REFERENCE["ordinal"]

    assert functional.context_budgets({"context_chunk_ids": [1, 5], "context_budget_ids": ["X", "Y"]}, ordinal) == [
        "X",
        "Y",
    ]
    assert functional.context_budgets({"context_chunk_ids": [1, 5, 9]}, ordinal) == [
        "BUD-2024-001",
        "BUD-2024-002",
        "BUD-2024-003",
    ]
    assert len(ordinal) == 52


def test_the_collection_records_the_origin_budget_of_each_used_chunk():
    chunks = [make_chunk(1, budget_id="BUD-A"), make_chunk(2, 0.3, budget_id="BUD-B")]
    estimator = build_estimator(ScriptedGenerator(BRIEF, estimate_payload(source_ids=(1,))), FakeRetriever(chunks))

    _, check = asyncio.run(
        collect.collect_one(estimator, collect.load_golden()[0], use_judge=False, with_reference=True)
    )

    assert check["context_budget_ids"] == ["BUD-A", "BUD-B"] and check["context_chunk_ids"] == [1, 2]


# --- Capa semántica y revisión explícita ---------------------------------------------------------------------------


def verdict_file(tmp_path: Path, name: str, *, passed: bool) -> Path:
    path = tmp_path / name
    path.write_text(
        json.dumps(
            {
                "exit_code": 0 if passed else 1,
                "tolerance": 0.05,
                "verdict": {"passed": passed, "failures": [] if passed else ["x"]},
            }
        ),
        encoding="utf-8",
    )
    return path


def review_for(path: Path, **overrides) -> dict:
    review = {
        **functional.propose_review(path),
        "decision": "accepted",
        "reviewer": "propietario",
        "date": "2026-11-29",
        "rationale": "ruido del juez",
    }
    return {**review, **overrides}


def test_a_semantic_pass_needs_no_review(tmp_path):
    assert functional.semantic_status(verdict_file(tmp_path, "v.json", passed=True), [])["status"] == "PASS"


def test_a_semantic_fail_without_review_is_neither_passed_nor_ignored(tmp_path):
    path = verdict_file(tmp_path, "v.json", passed=False)
    status = functional.semantic_status(path, [])

    assert status["status"] == "FAIL sin revisión explícita"
    assert functional.layered_exit_code([functional.evaluate_run(collected_from(), REFERENCE)], [status]) == 1


def test_an_explicit_accepted_review_bound_to_the_file_allows_the_layered_pass(tmp_path):
    path = verdict_file(tmp_path, "v.json", passed=False)

    status = functional.semantic_status(path, [review_for(path)])

    assert status["status"] == "FAIL revisado y aceptado"
    assert functional.layered_exit_code([functional.evaluate_run(collected_from(), REFERENCE)], [status]) == 0


def test_a_review_of_another_file_or_a_modified_file_does_not_apply(tmp_path):
    first, second = verdict_file(tmp_path, "a.json", passed=False), verdict_file(tmp_path, "b.json", passed=False)
    second.write_text(second.read_text(encoding="utf-8").replace('"x"', '"y"'), encoding="utf-8")

    assert functional.semantic_status(second, [review_for(first)])["status"] == "FAIL sin revisión explícita"
    stale = review_for(first)
    first.write_text(first.read_text(encoding="utf-8") + " ", encoding="utf-8")  # cambia el hash tras la revisión
    assert functional.semantic_status(first, [stale])["status"] == "FAIL sin revisión explícita"


def test_rejected_or_incomplete_reviews_keep_the_fail(tmp_path):
    path = verdict_file(tmp_path, "v.json", passed=False)

    rejected = functional.semantic_status(path, [review_for(path, decision="rejected")])
    blank_rationale = functional.semantic_status(path, [review_for(path, rationale=" ")])
    template = functional.semantic_status(path, [functional.propose_review(path)])  # plantilla sin decidir

    assert rejected["status"] == "FAIL revisado y rechazado"
    assert blank_rationale["status"] == template["status"] == "FAIL con revisión incompleta"
    ok = functional.evaluate_run(collected_from(), REFERENCE)
    assert all(functional.layered_exit_code([ok], [s]) == 1 for s in (rejected, blank_rationale, template))


def test_a_functional_fail_blocks_the_layered_verdict_even_with_a_semantic_pass(tmp_path):
    bad = functional.evaluate_run(collected_from(abstain=("G1", "G2")), REFERENCE)
    good = {"status": "PASS"}

    assert functional.layered_exit_code([bad], [good]) == 1


def test_the_review_template_has_the_hash_and_no_decision(tmp_path):
    path = verdict_file(tmp_path, "v.json", passed=False)

    template = functional.propose_review(path)

    assert template["verdict_sha256"] == functional.sha256_file(path) and template["decision"] == ""


def test_the_shipped_reviews_file_is_complete_and_loading_a_missing_one_is_empty(tmp_path):
    data = json.loads(functional.REVIEWS_PATH.read_text(encoding="utf-8"))
    reviews = functional.load_reviews(functional.REVIEWS_PATH)

    assert reviews == data["reviews"] and len({r["verdict_sha256"] for r in reviews}) == len(reviews)
    for review in reviews:
        assert re.fullmatch(r"[0-9a-f]{64}", review["verdict_sha256"])
        assert review["decision"] in {"accepted", "rejected"}
        assert all(str(review[k]).strip() for k in ("reviewer", "date", "rationale", "scope", "evidence"))
    for documented in data.get("documented_fails", []):  # el FAIL sin `verdict.json` se documenta aparte
        assert re.fullmatch(r"[0-9a-f]{64}", documented["evidence_sha256"]) and documented["note"].strip()
    assert functional.load_reviews(tmp_path / "no-existe.json") == []


# --- CLI y código de salida del gate semántico ---------------------------------------------------------------------


def test_the_cli_exit_codes(tmp_path, capsys):
    ok = tmp_path / "ok.json"
    ok.write_text(json.dumps(collected_from()), encoding="utf-8")
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(collected_from(abstain=("G1", "G2", "G3"))), encoding="utf-8")

    assert functional.main(["--samples", str(ok)]) == 0
    assert functional.main(["--samples", str(bad)]) == 1
    assert functional.main([]) == 2
    out = capsys.readouterr().out
    assert "PASS" in out and "FAIL" in out and "Veredicto por capas" in out


def test_the_cli_requires_the_review_for_a_semantic_fail(tmp_path, capsys):
    ok = tmp_path / "ok.json"
    ok.write_text(json.dumps(collected_from()), encoding="utf-8")
    verdict = verdict_file(tmp_path, "v.json", passed=False)
    reviews = tmp_path / "reviews.json"
    reviews.write_text(json.dumps({"reviews": []}), encoding="utf-8")

    without = functional.main(["--samples", str(ok), "--semantic-verdict", str(verdict), "--reviews", str(reviews)])
    reviews.write_text(json.dumps({"reviews": [review_for(verdict)]}), encoding="utf-8")
    with_review = functional.main(["--samples", str(ok), "--semantic-verdict", str(verdict), "--reviews", str(reviews)])

    assert (without, with_review) == (1, 0) and "sin revisión explícita" in capsys.readouterr().out


def test_the_semantic_gate_keeps_its_tolerance_and_exit_code():
    assert semantic_gate.TOLERANCE == 0.05
    verdict = semantic_gate.gate_verdict({"faithfulness": 0.80}, {"faithfulness": 0.90}, 0)
    assert verdict.passed is False
