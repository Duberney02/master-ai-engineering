#!/usr/bin/env python3
"""Análisis OFFLINE de la estabilidad del regression gate de RAGAS (Sesión 11). Sin red ni IA.

Lee las puntuaciones por consulta de varias ejecuciones del MISMO código y estima, por métrica:

* **Variabilidad del juez** (σ²_J): varianza al puntuar las MISMAS muestras varias veces. Está CONDICIONADA a esas
  (las seis de la línea base): no es la variabilidad general del juez sobre cualquier muestra.
* **Variabilidad entre recolecciones** (σ²_B): varianza entre recolecciones independientes del pipeline, cada una
  puntuada una vez; incluye el pipeline y el juez. `σ²_P ≈ σ²_B − σ²_J` es una resta, no una medición directa, y solo es
  tan válida como lo sea σ²_J fuera de las muestras de la línea base (se informa el intervalo [0, σ²_B]).
* **Medias agregadas** (la media de las seis consultas, lo que compara el gate) y su dependencia entre métricas.

La probabilidad de PASS con código SIN cambios se estima de forma CONJUNTA (las cuatro métricas a la vez) con
tres métodos que respetan la dependencia entre métricas y NO tratan las parejas (línea base, ejecución) como
observaciones independientes: (1) normal multivariante con la covarianza residual agrupada, (2) remuestreo por consulta
que conserva el vector de las cuatro métricas y (3) condicionada a la línea base REAL, que es un único valor y no una
variable aleatoria. Los intervalos salen de un bootstrap por consulta (seis consultas = seis grupos: son AMPLIOS).
Todo es evidencia exploratoria.

Uso::

    python scripts/analyze_stability_s11.py --baseline evals/ragas_baseline_s11.json \
        --judge-rescores r1.json r2.json r3.json --collections c1.json c2.json c3.json c4.json \
        --original-gate-means faithfulness=0.368,answer_relevancy=0.308,context_precision=0.545,context_recall=0.508 \
        --md-out informe.md --json-out informe.json
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Sequence
from pathlib import Path

import numpy as np

METRICS = ("faithfulness", "answer_relevancy", "context_precision", "context_recall")
TOLERANCE = 0.05
Z_ONE_SIDED_95 = 1.645
TARGET_PASS = 0.90


# --- Carga -----------------------------------------------------------------------------------------------------


def load_scores(path: Path) -> dict[str, dict[str, float]]:
    """`{id: {métrica: valor}}` desde un JSON de puntuaciones (lista, `per_query` o la línea base)."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    rows = data["per_query"] if isinstance(data, dict) else data
    return {row["id"]: {m: float(row["scores"][m]) for m in METRICS} for row in rows}


def stack(runs: Sequence[dict[str, dict[str, float]]], ids: Sequence[str]) -> np.ndarray:
    """Array `[consulta, ejecución, métrica]`; falla si una ejecución no tiene todas las consultas y métricas."""
    missing = [i for run in runs for i in ids if i not in run]
    if missing:
        raise ValueError(f"faltan consultas en alguna ejecución: {sorted(set(missing))}")
    return np.array([[[run[i][m] for m in METRICS] for run in runs] for i in ids], dtype=float)


# --- Componentes de varianza -----------------------------------------------------------------------------------


def pooled_variance(data: np.ndarray) -> np.ndarray:
    """Varianza intra-consulta agrupada por métrica: media sobre consultas de la varianza muestral entre réplicas."""
    return data.var(axis=1, ddof=1).mean(axis=0)


def pooled_covariance(data: np.ndarray) -> np.ndarray:
    """Covarianza (métricas × métricas) de los residuos respecto de la media de cada consulta."""
    q, r, _ = data.shape
    residuals = (data - data.mean(axis=1, keepdims=True)).reshape(q * r, -1)
    return residuals.T @ residuals / (q * (r - 1))


def to_psd(matrix: np.ndarray) -> np.ndarray:
    """Recorta los autovalores negativos (una resta de covarianzas estimadas puede no ser semidefinida positiva)."""
    values, vectors = np.linalg.eigh((matrix + matrix.T) / 2)
    return (vectors * np.clip(values, 0, None)) @ vectors.T


def components(judge: np.ndarray, collections: np.ndarray) -> dict:
    sigma_j = pooled_variance(judge)
    sigma_b = pooled_variance(collections)
    return {
        "judge_var": sigma_j,
        "between_var": sigma_b,
        "pipeline_var": np.clip(sigma_b - sigma_j, 0, None),
        "judge_df": judge.shape[0] * (judge.shape[1] - 1),
        "between_df": collections.shape[0] * (collections.shape[1] - 1),
        "judge_sd_by_query": np.sqrt(judge.var(axis=1, ddof=1)),
    }


# --- Probabilidad conjunta de PASS -----------------------------------------------------------------------------


def pass_probability(
    mean: np.ndarray, cov: np.ndarray, *, tolerance: float = TOLERANCE, draws: int = 200_000, seed: int = 11
) -> float:
    """P(las cuatro caídas ≤ tolerancia) con `D = gate − línea base ~ N(mean, cov)`; PASS ⇔ D_m ≥ −tolerancia ∀m."""
    rng = np.random.default_rng(seed)
    sample = rng.multivariate_normal(mean, to_psd(cov), size=draws, check_valid="ignore", method="eigh")
    return float(np.mean(np.all(sample >= -tolerance, axis=1)))


def marginal_pass(
    collections: np.ndarray, *, tolerance: float = TOLERANCE, draws: int = 200_000, seed: int = 11
) -> float:
    """PASS con línea base y ejecución AMBAS aleatorias: `D ~ N(0, 2·Σ_agregado)`, `Σ_agregado = Σ_B / consultas`."""
    cov_agg = pooled_covariance(collections) / collections.shape[0]
    return pass_probability(np.zeros(len(METRICS)), 2 * cov_agg, tolerance=tolerance, draws=draws, seed=seed)


def conditional_pass(
    collections: np.ndarray, *, tolerance: float = TOLERANCE, draws: int = 200_000, seed: int = 11
) -> tuple[float, np.ndarray]:
    """PASS frente a la línea base REAL (colección 0, un valor fijo). La media verdadera se estima SIN ella.

    Devuelve `(probabilidad, desplazamiento)` con `desplazamiento = media de las demás − línea base` por métrica."""
    cov_agg = pooled_covariance(collections) / collections.shape[0]
    baseline = collections[:, 0, :].mean(axis=0)
    others = collections[:, 1:, :].mean(axis=(0, 1))
    shift = others - baseline
    return pass_probability(shift, cov_agg, tolerance=tolerance, draws=draws, seed=seed), shift


def resample_pass(
    collections: np.ndarray, *, tolerance: float = TOLERANCE, draws: int = 20_000, seed: int = 11
) -> float:
    """Remuestreo sin normalidad: por consulta se toma una réplica para la «línea base» y otra para el «gate», a la vez
    en las cuatro métricas (conserva su dependencia). Las consultas se tratan como independientes entre sí."""
    rng = np.random.default_rng(seed)
    q, c, _ = collections.shape
    rows = np.arange(q)
    base = collections[rows, rng.integers(0, c, size=(draws, q)), :].mean(axis=1)
    gate = collections[rows, rng.integers(0, c, size=(draws, q)), :].mean(axis=1)
    return float(np.mean(np.all(gate - base >= -tolerance, axis=1)))


def bootstrap_interval(
    collections: np.ndarray, statistic, *, repetitions: int = 1000, seed: int = 11
) -> tuple[float, float]:
    """Intervalo percentil 95 % remuestreando CONSULTAS (los grupos); con pocas consultas es muy ancho."""
    rng = np.random.default_rng(seed)
    q = collections.shape[0]
    values = [statistic(collections[rng.integers(0, q, size=q)]) for _ in range(repetitions)]
    low, high = np.percentile(values, [2.5, 97.5])
    return float(low), float(high)


def required_averaging(
    collections: np.ndarray, judge: np.ndarray, *, tolerance: float = TOLERANCE, draws: int = 100_000, seed: int = 11
) -> list[dict]:
    """Cuántas recolecciones (N) y reescorings del juez (k) habría que PROMEDIAR en línea base y gate para PASS ≥ 90 %.

    Escala la covarianza agregada: `(Σ_P + Σ_J/k) / (consultas · N)`. NO es una propuesta de cambiar el gate (hoy es una
    sola ejecución): es el coste de reducir el ruido sin tocar la tolerancia."""
    q = collections.shape[0]
    cov_j = pooled_covariance(judge)
    cov_p = to_psd(pooled_covariance(collections) - cov_j)
    table = []
    for k in (1, 3):
        for n in (1, 2, 3, 5, 8, 12):
            cov_agg = (cov_p + cov_j / k) / (q * n)
            p = pass_probability(np.zeros(len(METRICS)), 2 * cov_agg, tolerance=tolerance, draws=draws, seed=seed)
            table.append(
                {"judge_replicates": k, "collections": n, "pass_probability": p, "meets_target": p >= TARGET_PASS}
            )
    return table


# --- Tokens y costos -------------------------------------------------------------------------------------------


def pipeline_tokens(log_paths: Sequence[Path]) -> dict:
    """Suma los tokens que la API reportó en las líneas `llm_completed` de los registros del pipeline."""
    total = {"input_tokens": 0, "output_tokens": 0, "calls": 0}
    for path in log_paths:
        for line in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
            if "llm_completed" not in line:
                continue
            inp, out = re.search(r"input_tokens=(\d+)", line), re.search(r"output_tokens=(\d+)", line)
            if inp and out:
                total["input_tokens"] += int(inp.group(1))
                total["output_tokens"] += int(out.group(1))
                total["calls"] += 1
    return total


def scoring_tokens(usage_paths: Sequence[Path]) -> dict:
    total = {"input_tokens": 0, "output_tokens": 0, "scorings": 0}
    for path in usage_paths:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        data = data.get("usage") or data  # `gate-N/scores.json` guarda los tokens bajo `usage`
        total["input_tokens"] += int(data.get("input_tokens", 0))
        total["output_tokens"] += int(data.get("output_tokens", 0))
        total["scorings"] += 1
    return total


def calculated_cost(tokens: dict, rate_in: float, rate_out: float) -> float:
    """Costo CALCULADO con tarifas por millón de tokens sobre tokens reportados por la API; no es facturación."""
    return (tokens["input_tokens"] * rate_in + tokens["output_tokens"] * rate_out) / 1_000_000


# --- Informe ---------------------------------------------------------------------------------------------------


def analyze(
    baseline_path: Path,
    judge_paths: Sequence[Path],
    collection_paths: Sequence[Path],
    *,
    original_gate_means: dict[str, float] | None = None,
    tolerance: float = TOLERANCE,
    draws: int = 200_000,
    repetitions: int = 1000,
    seed: int = 11,
) -> dict:
    base = load_scores(baseline_path)
    ids = list(base)
    judge = stack([base, *[load_scores(p) for p in judge_paths]], ids)  # réplica 0 = la puntuación original
    collections = stack([base, *[load_scores(p) for p in collection_paths]], ids)  # colección 0 = la línea base
    comp = components(judge, collections)
    aggregates = collections.mean(axis=0)  # [colección, métrica]
    cov_agg = pooled_covariance(collections) / collections.shape[0]
    sd_diff = np.sqrt(np.diag(2 * cov_agg))
    cond_p, shift = conditional_pass(collections, tolerance=tolerance, draws=draws, seed=seed)
    result = {
        "metrics": list(METRICS),
        "queries": len(ids),
        "judge_replicates": judge.shape[1],
        "collections": collections.shape[1],
        "components": {k: (v.tolist() if hasattr(v, "tolist") else v) for k, v in comp.items()},
        "aggregates": aggregates.tolist(),
        "aggregate_sd_observed": aggregates.std(axis=0, ddof=1).tolist(),
        "aggregate_sd_predicted": np.sqrt(np.diag(cov_agg)).tolist(),
        "sd_gate_minus_baseline": sd_diff.tolist(),
        "metric_correlation_of_residuals": np.corrcoef(
            (collections - collections.mean(axis=1, keepdims=True)).reshape(-1, len(METRICS)).T
        ).tolist(),
        "criterion_b_per_metric": (Z_ONE_SIDED_95 * sd_diff <= tolerance).tolist(),
        "pass_marginal_normal": marginal_pass(collections, tolerance=tolerance, draws=draws, seed=seed),
        "pass_marginal_normal_ci95": bootstrap_interval(
            collections,
            lambda c: marginal_pass(c, tolerance=tolerance, draws=5000, seed=seed),
            repetitions=repetitions,
            seed=seed,
        ),
        "pass_marginal_resampling": resample_pass(collections, tolerance=tolerance, seed=seed),
        "pass_conditional_on_actual_baseline": cond_p,
        "baseline_minus_others_shift": (-shift).tolist(),
        "required_averaging": required_averaging(collections, judge, tolerance=tolerance, seed=seed),
        "original_gate": None,
    }
    if original_gate_means:
        gate = np.array([original_gate_means[m] for m in METRICS])
        result["original_gate"] = {
            "means": gate.tolist(),
            "minus_baseline": (gate - aggregates[0]).tolist(),
            "inside_replicate_range": [
                bool(aggregates[:, i].min() - 1e-9 <= gate[i] <= aggregates[:, i].max() + 1e-9)
                for i in range(len(METRICS))
            ],
        }
    return result


def render_markdown(result: dict, tokens: dict | None = None) -> str:
    metrics = result["metrics"]
    comp = result["components"]
    sd = lambda values: [f"{np.sqrt(v):.3f}" for v in values]  # noqa: E731
    lines = [
        "# Estabilidad del regression gate (evidencia exploratoria)",
        "",
        f"{result['queries']} consultas, {result['collections']} recolecciones independientes y "
        f"{result['judge_replicates']} puntuaciones de las mismas muestras de la línea base. "
        "Seis consultas son seis grupos: "
        "los intervalos son amplios y nada de esto es una prueba estadística.",
        "",
        "## Componentes de varianza (desviación típica por consulta)",
        "",
        "| Métrica | Juez (condicionada a las muestras de la línea base) | Entre recolecciones (pipeline + juez) "
        "| Pipeline (por resta) |",
        "|---|---|---|---|",
    ]
    for i, m in enumerate(metrics):
        lines.append(
            f"| {m} | {sd(comp['judge_var'])[i]} | {sd(comp['between_var'])[i]} | {sd(comp['pipeline_var'])[i]} "
            f"(rango 0–{sd(comp['between_var'])[i]}) |"
        )
    lines += [
        "",
        f"Grados de libertad: juez {comp['judge_df']}, entre recolecciones {comp['between_df']}. "
        "El componente del pipeline "
        "es una resta y solo vale si la variabilidad del juez fuera de estas seis muestras se parece a la medida aquí.",
        "",
        "## Medias agregadas (lo que compara el gate)",
        "",
        "| Métrica | SD observada entre recolecciones | SD predicha por los componentes "
        "| SD de (gate − línea base) | 1,645·SD ≤ 0,05 |",
        "|---|---|---|---|---|",
    ]
    for i, m in enumerate(metrics):
        lines.append(
            f"| {m} | {result['aggregate_sd_observed'][i]:.3f} | {result['aggregate_sd_predicted'][i]:.3f} | "
            f"{result['sd_gate_minus_baseline'][i]:.3f} | {'sí' if result['criterion_b_per_metric'][i] else 'no'} |"
        )
    lo, hi = result["pass_marginal_normal_ci95"]
    lines += [
        "",
        "## Probabilidad conjunta de PASS con código sin cambios (las cuatro métricas a la vez)",
        "",
        "| Estimación | P(PASS) |",
        "|---|---|",
        f"| Normal multivariante, línea base y gate aleatorios | {result['pass_marginal_normal']:.2f} "
        f"(IC95 bootstrap por consulta {lo:.2f}–{hi:.2f}) |",
        "| Remuestreo por consulta (sin normalidad), vector de 4 métricas "
        f"| {result['pass_marginal_resampling']:.2f} |",
        f"| Frente a la línea base REAL (valor fijo) | {result['pass_conditional_on_actual_baseline']:.2f} |",
        "",
        "Desplazamiento «línea base − media de las demás recolecciones» "
        "(positivo = la línea base fue una muestra favorable): "
        + ", ".join(f"{m} {v:+.3f}" for m, v in zip(metrics, result["baseline_minus_others_shift"], strict=True)),
    ]
    if result["original_gate"]:
        og = result["original_gate"]
        lines += [
            "",
            "FAIL original (solo medias): "
            + ", ".join(f"{m} {v:+.3f}" for m, v in zip(metrics, og["minus_baseline"], strict=True))
            + ". ¿Dentro del rango de las recolecciones nuevas? "
            + ", ".join(
                f"{m}: {'sí' if ok else 'no'}" for m, ok in zip(metrics, og["inside_replicate_range"], strict=True)
            ),
        ]
    lines += [
        "",
        f"Criterio B (utilizable tal cual): 1,645·SD ≤ 0,05 en cada métrica y P(PASS) ≥ {TARGET_PASS:.0%}.",
        "",
        "## Coste de reducir el ruido SIN cambiar la tolerancia (promediar repeticiones)",
        "",
        "| Puntuaciones del juez promediadas | Recolecciones promediadas | P(PASS) | ≥ 90 % |",
        "|---|---|---|---|",
    ]
    for row in result["required_averaging"]:
        lines.append(
            f"| {row['judge_replicates']} | {row['collections']} | {row['pass_probability']:.2f} | "
            f"{'sí' if row['meets_target'] else 'no'} |"
        )
    if tokens:
        lines += [
            "",
            "## Tokens y costos",
            "",
            "Los tokens son los que la API reportó; el costo es CALCULADO con las tarifas indicadas. "
            "La facturación observada en el panel de OpenAI no está disponible en este análisis.",
            "",
        ]
        lines += [f"- {k}: {v}" for k, v in tokens.items()]
    return "\n".join(lines) + "\n"


def parse_means(text: str) -> dict[str, float]:
    pairs = dict(item.split("=") for item in text.split(","))
    return {k.strip(): float(v) for k, v in pairs.items()}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Estabilidad del gate de RAGAS (offline).")
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--judge-rescores", type=Path, nargs="+", required=True)
    parser.add_argument("--collections", type=Path, nargs="+", required=True)
    parser.add_argument("--original-gate-means", default=None, help="métrica=valor,… del FAIL original (solo medias).")
    parser.add_argument("--pipeline-logs", type=Path, nargs="*", default=[])
    parser.add_argument("--usage", type=Path, nargs="*", default=[], help="JSON de tokens del puntuador (--usage-out).")
    parser.add_argument("--rates", type=float, nargs=2, metavar=("IN", "OUT"), default=None, help="USD por 1M tokens.")
    parser.add_argument("--md-out", type=Path, default=None)
    parser.add_argument("--json-out", type=Path, default=None)
    parser.add_argument("--seed", type=int, default=11)
    args = parser.parse_args(argv)

    result = analyze(
        args.baseline,
        args.judge_rescores,
        args.collections,
        original_gate_means=parse_means(args.original_gate_means) if args.original_gate_means else None,
        seed=args.seed,
    )
    tokens = None
    if args.pipeline_logs or args.usage:
        tokens = {"pipeline": pipeline_tokens(args.pipeline_logs), "scoring": scoring_tokens(args.usage)}
        if args.rates:
            tokens["calculated_cost_usd"] = {
                name: round(calculated_cost(tokens[name], *args.rates), 6) for name in ("pipeline", "scoring")
            }
        result["tokens"] = tokens
    text = render_markdown(result, tokens)
    print(text)
    if args.md_out:
        args.md_out.write_text(text, encoding="utf-8")
    if args.json_out:
        args.json_out.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
