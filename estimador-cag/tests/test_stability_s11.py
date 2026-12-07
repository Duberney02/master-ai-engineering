"""Experimento de estabilidad del gate (Sesión 11): persistencia, tokens y análisis estadístico. Todo OFFLINE.

* La evidencia del gate se prueba con el orquestador real sobre dobles guionizados y un puntuador falso.
* El conteo de tokens del puntuador usa RAGAS y LangChain reales sobre un transporte HTTP simulado (en un subproceso: importar
  `ragas` aquí rompería la comprobación de que el puntuador no lo importa hasta puntuar).
* El análisis se compara con valores analíticos y con datos sintéticos de varianza conocida.
"""

import hashlib
import json
import math
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from tests._grounded import BRIEF, FakeRetriever, ScriptedGenerator, build_estimator, estimate_payload

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import analyze_stability_s11 as stability  # noqa: E402
import eval_generation_s11 as gate  # noqa: E402
import eval_ragas_s11 as collect  # noqa: E402

BASELINE = {"faithfulness": 0.90, "answer_relevancy": 0.85, "context_precision": 0.80, "context_recall": 0.75}


class FakeScorer:
    def __init__(self, **overrides) -> None:
        self.row = {**BASELINE, **overrides}

    def __call__(self, samples, metrics):
        return [{m: self.row[m] for m in metrics} for _ in samples]


def baseline_file(tmp_path: Path) -> Path:
    path = tmp_path / "baseline.json"
    path.write_text(json.dumps({"metrics": BASELINE}), encoding="utf-8")
    return path


def estimator(count: int = 6):
    return build_estimator(ScriptedGenerator(*([BRIEF, estimate_payload(source_ids=(1,))] * count)), FakeRetriever())


def run_gate(tmp_path, evidence, scorer=None, extra=()):
    return gate.main(
        ["--gate", "--no-judge", "--baseline", str(baseline_file(tmp_path)), "--evidence-dir", str(evidence), *extra],
        estimator=estimator(),
        scorer=scorer or FakeScorer(),
    )


# --- Evidencia individual del gate ----------------------------------------------------------------------------


def test_the_gate_persists_samples_scores_and_verdict(tmp_path):
    evidence = tmp_path / "gate-1"

    code = run_gate(tmp_path, evidence)

    samples = json.loads((evidence / "samples.json").read_text(encoding="utf-8"))
    scores = json.loads((evidence / "scores.json").read_text(encoding="utf-8"))
    verdict = json.loads((evidence / "verdict.json").read_text(encoding="utf-8"))
    assert code == 0 and [s["id"] for s in samples["samples"]] == ["G1", "G2", "G3", "G4", "G5", "G6"]
    assert samples["manifest"]["golden"]["sha256"] == collect.sha256_file(collect.GOLDEN_PATH)
    assert samples["manifest"]["models"]["ragas_judge_model"] == "fake" and len(samples["checks"]) == 6
    assert [row["id"] for row in scores["per_query"]] == ["G1", "G2", "G3", "G4", "G5", "G6"]
    assert scores["means"] == BASELINE and scores["usage"] is None  # el puntuador falso no reporta tokens
    assert verdict["exit_code"] == 0 and verdict["tolerance"] == 0.05 and verdict["verdict"]["passed"] is True
    assert verdict["baseline"] == BASELINE


def test_a_failing_gate_still_persists_its_evidence(tmp_path):
    evidence = tmp_path / "gate-fail"

    code = run_gate(tmp_path, evidence, FakeScorer(faithfulness=0.70))

    verdict = json.loads((evidence / "verdict.json").read_text(encoding="utf-8"))
    scores = json.loads((evidence / "scores.json").read_text(encoding="utf-8"))
    assert code == 1 and verdict["exit_code"] == 1 and verdict["verdict"]["passed"] is False
    assert any("faithfulness" in reason for reason in verdict["verdict"]["failures"])
    assert scores["means"]["faithfulness"] == 0.70 and verdict["tolerance"] == 0.05


def test_an_incomplete_collection_persists_the_failures_without_scores(tmp_path):
    evidence = tmp_path / "gate-incomplete"
    broken = build_estimator(ScriptedGenerator(BRIEF, RuntimeError("caído")), FakeRetriever())

    code = gate.main(
        ["--gate", "--no-judge", "--baseline", str(baseline_file(tmp_path)), "--evidence-dir", str(evidence)],
        estimator=broken,
        scorer=FakeScorer(),
    )

    samples = json.loads((evidence / "samples.json").read_text(encoding="utf-8"))
    verdict = json.loads((evidence / "verdict.json").read_text(encoding="utf-8"))
    # Un FAIL persiste `passed=false` con su motivo (requisito «Evidencia de un FAIL»), aunque no llegara a puntuarse.
    assert code == 1 and samples["failures"] and verdict["exit_code"] == 1 and verdict["verdict"]["passed"] is False
    assert any("recolección incompleta" in reason for reason in verdict["verdict"]["integrity"])
    assert json.loads((evidence / "scores.json").read_text(encoding="utf-8"))["means"] is None


def test_an_evidence_directory_with_content_is_never_overwritten(tmp_path, capsys):
    evidence = tmp_path / "gate-1"
    evidence.mkdir()
    (evidence / "previo.txt").write_text("evidencia anterior", encoding="utf-8")
    generator = ScriptedGenerator()  # cualquier llamada al LLM lanzaría AssertionError

    code = gate.main(
        ["--gate", "--baseline", str(baseline_file(tmp_path)), "--evidence-dir", str(evidence)],
        estimator=build_estimator(generator, FakeRetriever()),
        scorer=FakeScorer(),
    )

    assert code == 2 and generator.calls == [] and [p.name for p in evidence.iterdir()] == ["previo.txt"]
    assert "no se sobrescribe" in capsys.readouterr().err


def test_the_evidence_directory_is_only_for_the_gate(tmp_path):
    code = gate.main(["--monitor", "--evidence-dir", str(tmp_path / "x")], estimator=estimator(), scorer=FakeScorer())

    assert code == 2 and not (tmp_path / "x").exists()


def test_without_the_option_nothing_is_written_and_the_verdict_is_unchanged(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    code = gate.main(
        ["--gate", "--no-judge", "--baseline", str(baseline_file(tmp_path))], estimator=estimator(), scorer=FakeScorer()
    )

    assert code == 0 and sorted(p.name for p in tmp_path.iterdir()) == ["baseline.json"]


def test_the_baseline_and_the_tolerance_are_not_modified_by_the_evidence(tmp_path):
    path = baseline_file(tmp_path)
    before = hashlib.sha256(path.read_bytes()).hexdigest()

    run_gate(tmp_path, tmp_path / "gate-1")

    assert hashlib.sha256(path.read_bytes()).hexdigest() == before and gate.TOLERANCE == 0.05


# --- Tokens del puntuador -----------------------------------------------------------------------------------------

SCORER_PROGRAM = r"""
import httpx, json, sys
sys.path.insert(0, "scripts")
import score_ragas_s11 as s

calls = []
def handler(request):
    body = json.loads(request.content); calls.append(body)
    text = json.dumps({"classifications": [{"statement": "a", "reason": "r", "attributed": 1}]})
    return httpx.Response(200, json={"id": "c", "object": "chat.completion", "created": 1, "model": body["model"],
        "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10}})

real = s.build_judge_llm
s.build_judge_llm = lambda *a, **k: real("gpt-6-luna", http_client=httpx.Client(transport=httpx.MockTransport(handler)),
                                         http_async_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
SAMPLE = [{"id": "G1", "user_input": "q", "response": "r", "retrieved_contexts": ["c"], "reference": "ref"}]
MODE = sys.argv[1]
if MODE == "usage":
    usage = {}
    rows = s.score_samples(SAMPLE, ["context_recall"], usage)
    print(json.dumps({"rows": rows, "usage": usage, "calls": len(calls)}))
elif MODE == "default":
    rows = s.score_samples(SAMPLE, ["context_recall"])
    print(json.dumps({"rows": rows, "calls": len(calls)}))
else:
    import pathlib
    pathlib.Path(sys.argv[2]).write_text(json.dumps(SAMPLE))
    code = s.main([sys.argv[2], "--metrics", "context_recall", "--out", sys.argv[3], "--usage-out", sys.argv[4]])
    print(json.dumps({"code": code, "calls": len(calls)}))
"""


def run_scorer(*args: str) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("RAGAS_")}
    env.update({"OPENAI_API_KEY": "sk-fake-real", "RAGAS_DO_NOT_TRACK": "true", "PYTHONDONTWRITEBYTECODE": "1"})
    result = subprocess.run(
        [sys.executable, "-I", "-c", SCORER_PROGRAM, *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert result.returncode == 0, result.stderr[-1500:]
    return json.loads(result.stdout.strip().splitlines()[-1])


def test_the_scorer_reports_the_tokens_the_api_returned():
    out = run_scorer("usage")

    assert out["rows"] == [{"context_recall": 1.0}]
    assert out["usage"] == {"input_tokens": 7 * out["calls"], "output_tokens": 3 * out["calls"], "evaluations": 1}
    assert out["calls"] >= 1


def test_without_a_usage_dictionary_the_scorer_behaves_as_before():
    out = run_scorer("default")

    assert out["rows"] == [{"context_recall": 1.0}] and "usage" not in out


def test_the_scorer_cli_writes_the_usage_file(tmp_path):
    out = run_scorer("cli", str(tmp_path / "samples.json"), str(tmp_path / "scores.json"), str(tmp_path / "usage.json"))

    usage = json.loads((tmp_path / "usage.json").read_text(encoding="utf-8"))
    scores = json.loads((tmp_path / "scores.json").read_text(encoding="utf-8"))
    digest = hashlib.sha256((tmp_path / "samples.json").read_bytes()).hexdigest()  # el archivo realmente consumido
    assert out["code"] == 0 and scores == [
        {"id": "G1", "scores": {"context_recall": 1.0}, "samples_artifact_sha256": digest}
    ]
    assert usage["samples_artifact_sha256"] == digest
    assert (
        usage["input_tokens"] == 7 * out["calls"]
        and usage["output_tokens"] == 3 * out["calls"]
        and usage["samples"] == 1
    )


# --- Análisis estadístico -----------------------------------------------------------------------------------------


def phi(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def synthetic(q=200, c=6, k=5, sd_judge=0.05, sd_pipeline=0.10, seed=1):
    rng = np.random.default_rng(seed)
    truth = rng.uniform(0.3, 0.7, size=(q, 1, 4))
    pipeline = rng.normal(0, sd_pipeline, size=(q, c, 4))
    judge = truth + pipeline[:, :1, :] + rng.normal(0, sd_judge, size=(q, k, 4))
    collections = truth + pipeline + rng.normal(0, sd_judge, size=(q, c, 4))
    return judge, collections


def test_variance_components_recover_the_known_standard_deviations():
    judge, collections = synthetic()

    comp = stability.components(judge, collections)

    assert np.allclose(np.sqrt(comp["judge_var"]), 0.05, rtol=0.1)
    assert np.allclose(np.sqrt(comp["between_var"]), math.hypot(0.05, 0.10), rtol=0.1)
    assert np.allclose(np.sqrt(comp["pipeline_var"]), 0.10, rtol=0.15)
    assert comp["judge_df"] == 200 * 4 and comp["between_df"] == 200 * 5


def test_the_joint_pass_probability_matches_the_analytic_value_for_independent_metrics():
    sigma = 0.04

    p = stability.pass_probability(np.zeros(4), np.eye(4) * sigma**2, draws=400_000)

    assert p == pytest.approx(phi(0.05 / sigma) ** 4, abs=0.005)


def test_positive_dependence_between_metrics_raises_the_joint_pass_probability():
    sigma = 0.06
    independent = np.eye(4) * sigma**2
    correlated = sigma**2 * (0.2 * np.eye(4) + 0.8 * np.ones((4, 4)))  # correlación 0,8, mismas varianzas

    p_independent = stability.pass_probability(np.zeros(4), independent, draws=300_000)
    p_correlated = stability.pass_probability(np.zeros(4), correlated, draws=300_000)

    assert p_correlated > p_independent + 0.05  # tratar las métricas como independientes SUBESTIMA el PASS


def test_a_favourable_baseline_lowers_the_conditional_pass_probability():
    _, collections = synthetic(q=6, c=5, sd_pipeline=0.05)
    favourable = collections.copy()
    favourable[:, 0, :] += 0.08  # la línea base real salió 0,08 por encima de las demás

    marginal = stability.marginal_pass(favourable, draws=100_000)
    conditional, shift = stability.conditional_pass(favourable, draws=100_000)

    assert conditional < marginal and np.all(shift < 0)


def test_the_resampling_estimate_is_one_without_variability():
    flat = np.tile(np.array([0.5, 0.4, 0.6, 0.3]), (6, 5, 1))

    assert stability.resample_pass(flat) == 1.0 and stability.marginal_pass(flat, draws=1000) == 1.0


def test_averaging_more_collections_increases_the_pass_probability():
    judge, collections = synthetic(q=6, c=5, k=4, sd_pipeline=0.08)

    table = stability.required_averaging(collections, judge, draws=40_000)

    one = [r["pass_probability"] for r in table if r["judge_replicates"] == 1]
    assert one == sorted(one) and one[-1] > one[0]


def test_the_bootstrap_interval_is_wide_with_six_queries_and_contains_the_estimate():
    _, collections = synthetic(q=6, c=5, sd_pipeline=0.08)

    point = stability.marginal_pass(collections, draws=50_000)
    low, high = stability.bootstrap_interval(
        collections, lambda c: stability.marginal_pass(c, draws=4000), repetitions=200
    )

    assert low <= point <= high and high - low > 0.1


def write_scores(path: Path, values: np.ndarray, ids) -> Path:  # values: [consulta, métrica]
    rows = [
        {"id": i, "scores": dict(zip(stability.METRICS, map(float, values[n]), strict=True))} for n, i in enumerate(ids)
    ]
    path.write_text(json.dumps({"per_query": rows}), encoding="utf-8")
    return path


def test_analyze_runs_end_to_end_and_the_report_is_reproducible_and_exploratory(tmp_path):
    judge, collections = synthetic(q=6, c=5, k=4, sd_pipeline=0.07)
    ids = [f"G{i}" for i in range(1, 7)]
    base = write_scores(tmp_path / "base.json", collections[:, 0, :], ids)
    rescores = [write_scores(tmp_path / f"j{k}.json", judge[:, k, :], ids) for k in range(1, 4)]
    others = [write_scores(tmp_path / f"c{c}.json", collections[:, c, :], ids) for c in range(1, 5)]
    original = {"faithfulness": 0.368, "answer_relevancy": 0.308, "context_precision": 0.545, "context_recall": 0.508}

    first = stability.analyze(base, rescores, others, original_gate_means=original, draws=20_000, repetitions=50)
    second = stability.analyze(base, rescores, others, original_gate_means=original, draws=20_000, repetitions=50)

    assert first == second  # misma semilla, mismo resultado
    assert first["collections"] == 5 and first["judge_replicates"] == 4 and first["queries"] == 6
    assert 0.0 <= first["pass_marginal_normal"] <= 1.0 and first["original_gate"]["means"][0] == 0.368
    text = stability.render_markdown(first)
    assert "evidencia exploratoria" in text and "Probabilidad conjunta de PASS" in text and "seis grupos" in text
    assert "condicionada a las muestras" in text and "REAL" in text


def test_load_scores_accepts_a_list_or_a_baseline_and_requires_every_query(tmp_path):
    as_list = tmp_path / "list.json"
    as_list.write_text(json.dumps([{"id": "G1", "scores": dict.fromkeys(stability.METRICS, 0.5)}]), encoding="utf-8")

    assert stability.load_scores(as_list)["G1"]["faithfulness"] == 0.5
    with pytest.raises(ValueError, match="faltan consultas"):
        stability.stack([stability.load_scores(as_list)], ["G1", "G2"])


# --- Tokens y costos ----------------------------------------------------------------------------------------------


def test_tokens_and_costs_are_separated_from_billing(tmp_path):
    log = tmp_path / "run.log"
    log.write_text(
        "x llm_completed cache_hit=False input_tokens=387 latency_ms=1 model=m output_tokens=65 provider=openai\n"
        "otra línea\nx llm_completed input_tokens=100 output_tokens=50\n",
        encoding="utf-8",
    )
    usage = tmp_path / "usage.json"
    usage.write_text(json.dumps({"input_tokens": 1000, "output_tokens": 200}), encoding="utf-8")

    pipeline = stability.pipeline_tokens([log])
    scoring = stability.scoring_tokens([usage, usage])

    nested = tmp_path / "scores.json"
    nested.write_text(json.dumps({"means": {}, "usage": {"input_tokens": 5, "output_tokens": 1}}), encoding="utf-8")
    assert stability.scoring_tokens([nested]) == {"input_tokens": 5, "output_tokens": 1, "scorings": 1}
    assert pipeline == {"input_tokens": 487, "output_tokens": 115, "calls": 2}
    assert scoring == {"input_tokens": 2000, "output_tokens": 400, "scorings": 2}
    assert stability.calculated_cost(scoring, 0.10, 0.50) == pytest.approx(0.0004)
    text = stability.render_markdown(
        {**_minimal_result(), "required_averaging": []}, {"pipeline": pipeline, "scoring": scoring}
    )
    assert "CALCULADO" in text and "facturación observada" in text and "no está disponible" in text


def _minimal_result() -> dict:
    zeros = [0.0] * 4
    comp = {"judge_var": zeros, "between_var": zeros, "pipeline_var": zeros, "judge_df": 1, "between_df": 1}
    return {
        "metrics": list(stability.METRICS),
        "queries": 6,
        "judge_replicates": 4,
        "collections": 5,
        "components": comp,
        "aggregate_sd_observed": zeros,
        "aggregate_sd_predicted": zeros,
        "sd_gate_minus_baseline": zeros,
        "criterion_b_per_metric": [True] * 4,
        "pass_marginal_normal": 1.0,
        "pass_marginal_normal_ci95": (1.0, 1.0),
        "pass_marginal_resampling": 1.0,
        "pass_conditional_on_actual_baseline": 1.0,
        "baseline_minus_others_shift": zeros,
        "original_gate": None,
    }
