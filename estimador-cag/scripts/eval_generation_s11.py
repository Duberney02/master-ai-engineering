#!/usr/bin/env python3
"""Gate de regresión y monitor de la calidad de generación (Sesión 11).

* `--gate`: puntúa el golden set con las cuatro métricas de RAGAS (faithfulness, answer relevancy, context precision,
  context recall) y con las comprobaciones propias del servicio (citas colgantes y líneas `degraded`). Sale con código
  DISTINTO DE CERO si alguna métrica cae más de `0,05` por debajo de la línea base versionada
  (`evals/ragas_baseline_s11.json`), si una métrica no se pudo calcular, o si aparece alguna cita colgante. Imprime
  `PASS` o `FAIL` con el motivo de cada fallo.
* `--monitor`: lectura de salud SIN referencia. Calcula solo faithfulness y answer relevancy sobre una muestra de
  consultas (sin `ground_truth`), imprime las dos medias y SIEMPRE sale con 0: es un termómetro, no un bloqueo.

La lógica de decisión (`find_regressions`, `gate_verdict`, `run_gate`, `run_monitor`) son funciones puras que reciben
las puntuaciones: las pruebas la cubren con métricas falsas, sin RAGAS ni claves. Con claves reales y el stack
levantado (ver `eval_ragas_s11.py`)::

    docker compose -f docker-compose.verify.yml run --rm --entrypoint python api-test \
        scripts/eval_generation_s11.py --gate
    docker compose -f docker-compose.verify.yml run --rm --entrypoint python api-test \
        scripts/eval_generation_s11.py --monitor --sample 3

Si la caída es esperada y aceptada, regenera la línea base con `eval_ragas_s11.py --write-baseline` y versiónala.

`--gate --evidence-dir DIR` (opcional) persiste la evidencia INDIVIDUAL de la ejecución, también si es FAIL:
`samples.json` (manifiesto, muestras, comprobaciones y fallos), `scores.json` (puntuaciones por consulta, medias y los
tokens que la API reportó al puntuar) y `verdict.json` (veredicto, tolerancia y línea base usada). Rechaza un directorio
que ya tenga contenido (antes de gastar) y no cambia el veredicto, los umbrales ni el pipeline. Sin la opción, el
comportamiento es el de siempre y no se escribe nada.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import itertools
import json
import random
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from eval_ragas_s11 import (  # importa antes que `app`: pone la raíz del servicio en sys.path
    BASELINE_PATH,
    METRICS,
    Collected,
    build_estimator,
    collect_and_fingerprint,
    collect_samples,
    evaluation_manifest,
    incomplete_scores,
    load_golden,
    mean_scores,
)

# Caída máxima admitida por métrica respecto de la línea base.
TOLERANCE = 0.05
# Las únicas métricas de RAGAS que no necesitan `ground_truth`: las del monitor.
MONITOR_METRICS = ("faithfulness", "answer_relevancy")
DEFAULT_MONITOR_SAMPLE = 3

Scorer = Callable[[list[dict], Sequence[str]], list[dict[str, float | None]]]


@dataclass(frozen=True)
class Regression:
    metric: str
    baseline: float
    current: float | None

    @property
    def drop(self) -> float | None:
        return None if self.current is None else round(self.baseline - self.current, 4)

    def describe(self) -> str:
        if self.current is None:
            return f"{self.metric}: no se pudo calcular (línea base {self.baseline:.3f})"
        return f"{self.metric}: {self.current:.3f} frente a {self.baseline:.3f} de la línea base (cae {self.drop:.3f})"


@dataclass(frozen=True)
class GateVerdict:
    passed: bool
    regressions: list[Regression] = field(default_factory=list)
    dangling_citations: int = 0
    # Fallos de integridad (recolección o puntuación): se deciden ANTES que los umbrales y nunca admiten un PASS.
    integrity: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.passed and self.integrity:
            raise ValueError("un fallo de integridad nunca es un PASS")

    @property
    def exit_code(self) -> int:
        return 0 if self.passed else 1

    def failures(self) -> list[str]:
        reasons = [*self.integrity, *(regression.describe() for regression in self.regressions)]
        if self.dangling_citations:
            reasons.append(f"citas colgantes: {self.dangling_citations} (debe ser 0)")
        return reasons


def load_baseline(path: Path = BASELINE_PATH) -> dict[str, float]:
    """Medias por métrica de la línea base versionada; error claro si no existe."""
    if not path.exists():
        raise FileNotFoundError(
            f"No existe la línea base {path.name}: genérala con `eval_ragas_s11.py --write-baseline` y versiónala."
        )
    return json.loads(path.read_text(encoding="utf-8"))["metrics"]


def find_regressions(
    current: dict[str, float | None], baseline: dict[str, float], tolerance: float = TOLERANCE
) -> list[Regression]:
    """Métricas que caen MÁS de `tolerance` por debajo de la línea base, o que no se pudieron calcular.

    Una caída exactamente igual a la tolerancia es admisible; mejorar nunca es una regresión.
    """
    regressions: list[Regression] = []
    for metric, base in baseline.items():
        if base is None:
            continue
        value = current.get(metric)
        if value is None or round(base - value, 4) > tolerance:
            regressions.append(Regression(metric=metric, baseline=base, current=value))
    return regressions


def gate_verdict(
    current: dict[str, float | None],
    baseline: dict[str, float],
    dangling_citations: int,
    tolerance: float = TOLERANCE,
) -> GateVerdict:
    regressions = find_regressions(current, baseline, tolerance)
    return GateVerdict(
        passed=not regressions and dangling_citations == 0,
        regressions=regressions,
        dangling_citations=dangling_citations,
    )


def format_scores(scores: dict[str, float | None]) -> str:
    return " · ".join(f"{name}={'n/d' if value is None else f'{value:.3f}'}" for name, value in scores.items())


def evaluate_gate(
    collected: Collected, scorer: Scorer, baseline: dict[str, float], *, tolerance: float = TOLERANCE
) -> tuple[GateVerdict, list[dict] | None]:
    """ÚNICA decisión del gate: (veredicto, filas puntuadas o `None` si no se puntuó).

    La integridad de la recolección y de la puntuación se comprueba antes que los umbrales; el código de salida y la
    evidencia persistida salen de este veredicto."""
    dangling = collected.dangling_citations
    if not collected.complete:  # antes de puntuar: no se gasta en un juez sobre una muestra incompleta
        failed = ", ".join(f"{item['id']} ({item['error_type']})" for item in collected.failures)
        reason = f"recolección incompleta, fallaron {len(collected.failures)} consultas: {failed}"
        print(f"FAIL: {reason}.")
        return GateVerdict(passed=False, dangling_citations=dangling, integrity=[reason]), None
    rows = scorer(collected.samples, METRICS)
    problems = incomplete_scores(collected.samples, rows)
    if problems:  # sin medias: un agregado sobre filas inválidas o de más no decide nada
        print("FAIL: puntuación incompleta:")
        for problem in problems:
            print(f"  - {problem}")
        return GateVerdict(passed=False, dangling_citations=dangling, integrity=problems), rows
    current = mean_scores(rows)
    print(f"Medias actuales: {format_scores(current)}")
    print(f"Línea base:      {format_scores(baseline)}")
    verdict = gate_verdict(current, baseline, dangling, tolerance)
    if verdict.passed:
        print(f"PASS: ninguna métrica cae más de {tolerance} y no hay citas colgantes.")
    else:
        print("FAIL:")
        for reason in verdict.failures():
            print(f"  - {reason}")
    return verdict, rows


def run_gate(
    collected: Collected, scorer: Scorer, baseline: dict[str, float], *, tolerance: float = TOLERANCE
) -> int:
    """Puntúa las muestras, decide y devuelve el código de salida (0 = PASS, 1 = FAIL)."""
    return evaluate_gate(collected, scorer, baseline, tolerance=tolerance)[0].exit_code


def write_gate_evidence(
    directory: Path,
    *,
    manifest: dict,
    collected: Collected,
    rows: list[dict[str, float | None]] | None,
    baseline: dict[str, float],
    tolerance: float,
    usage: dict | None,
    verdict: GateVerdict,
) -> None:
    """Persiste la evidencia individual del gate (muestras, puntuaciones por consulta, medias, tokens y veredicto).

    `verdict` es la decisión ya tomada por `evaluate_gate`: se persiste tal cual, con su código de salida, y nunca se
    vuelve a calcular desde las medias. Las filas se conservan sin truncar ni corregir (un infinito consta como tal)."""
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "samples.json").write_text(
        json.dumps(
            {
                "manifest": manifest,
                "samples": collected.samples,
                "checks": collected.checks,
                "failures": collected.failures,
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    # Medias solo de una puntuación íntegra: sobre filas inválidas o de más serían un agregado aparente.
    means = mean_scores(rows) if rows and not verdict.integrity else None
    scores = {
        # Sin truncar: una fila de más (fallo de integridad del puntuador) consta con `id` nulo y no pasa por completa.
        "per_query": [
            {"id": s["id"] if s else None, "scores": r}
            for s, r in itertools.zip_longest(collected.samples, rows or [])
            if r is not None
        ],
        "means": means,
        "usage": usage or None,  # tokens que la API reportó; no es facturación
    }
    if rows:
        # Solo un resultado PUNTUADO registra el hash del archivo de muestras que se acaba de escribir y consumió el
        # puntuador. Una recolección incompleta sale antes de puntuar: su `scores.json` no lleva hash ni es evidencia.
        scores["samples_artifact_sha256"] = hashlib.sha256((directory / "samples.json").read_bytes()).hexdigest()
    (directory / "scores.json").write_text(json.dumps(scores, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    decided = {
        "passed": verdict.passed,
        "failures": verdict.failures(),
        "dangling_citations": verdict.dangling_citations,
        "integrity": verdict.integrity,
    }
    payload = {"exit_code": verdict.exit_code, "tolerance": tolerance, "baseline": baseline, "verdict": decided}
    (directory / "verdict.json").write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def run_monitor(collected: Collected, scorer: Scorer) -> int:
    """Faithfulness y answer relevancy sin referencia; siempre 0 (no bloquea)."""
    if collected.failures:
        print(f"AVISO: {len(collected.failures)} consultas fallaron en el pipeline y no se puntúan.")
    rows = scorer(collected.samples, MONITOR_METRICS)
    means = format_scores(mean_scores(rows, MONITOR_METRICS))
    print(f"Monitor ({len(collected.samples)} consultas, sin referencia): {means}")
    return 0


def main(argv: Sequence[str] | None = None, *, estimator=None, scorer: Scorer | None = None) -> int:
    parser = argparse.ArgumentParser(description="Gate de regresión y monitor de la generación (RAGAS).")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--gate", action="store_true", help="Falla si una métrica cae más de 0,05 o hay citas colgantes.")
    mode.add_argument("--monitor", action="store_true", help="Faithfulness y answer relevancy sin referencia (exit 0).")
    parser.add_argument("--baseline", type=Path, default=BASELINE_PATH)
    parser.add_argument("--tolerance", type=float, default=TOLERANCE)
    parser.add_argument("--sample", type=int, default=DEFAULT_MONITOR_SAMPLE, help="Consultas del monitor.")
    parser.add_argument("--seed", type=int, default=11, help="Semilla del muestreo del monitor.")
    parser.add_argument("--no-judge", action="store_true", help="El gate de alucinaciones sin juez (solo ancla).")
    parser.add_argument(
        "--evidence-dir", type=Path, default=None, help="Con --gate: persiste muestras, puntuaciones y veredicto."
    )
    args = parser.parse_args(argv)

    if args.evidence_dir is not None:
        if not args.gate:
            print("ERROR: --evidence-dir solo se usa con --gate.", file=sys.stderr)
            return 2
        if args.evidence_dir.exists() and any(args.evidence_dir.iterdir()):
            print(f"ERROR: {args.evidence_dir} ya tiene contenido; no se sobrescribe.", file=sys.stderr)
            return 2

    if scorer is None:
        from score_ragas_s11 import has_real_key

        if not has_real_key():  # antes de recolectar: no se gasta en una recolección que no se podrá puntuar
            print("ERROR: hace falta una OPENAI_API_KEY real (el juez de RAGAS es un LLM).", file=sys.stderr)
            return 2

    if args.gate:
        try:
            baseline = load_baseline(args.baseline)
        except FileNotFoundError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
        entries = load_golden()
    else:
        golden = load_golden()
        entries = random.Random(args.seed).sample(golden, k=min(args.sample, len(golden)))

    usage: dict = {}
    injected_scorer = scorer is not None  # las pruebas inyectan un puntuador falso
    if scorer is None:
        from score_ragas_s11 import score_samples

        def scorer(samples, metrics):  # noqa: E306 - cierra sobre `usage`: los tokens de ESTA ejecución, sin estado global
            return score_samples(samples, metrics, usage if args.evidence_dir else None)

    if args.evidence_dir is None:
        collected = asyncio.run(
            collect_samples(
                estimator or build_estimator(), entries, use_judge=not args.no_judge, with_reference=args.gate
            )
        )
        corpus = None
    else:  # la evidencia incluye la identidad del corpus, tomada de la base realmente usada
        session_factory = None
        if estimator is None:
            from app.foundation.persistence.database import SessionLocal

            session_factory = SessionLocal
        used = estimator or build_estimator()
        collected, corpus = asyncio.run(
            collect_and_fingerprint(used, entries, use_judge=not args.no_judge, session_factory=session_factory)
        )

    if not args.gate:
        return run_monitor(collected, scorer)
    verdict, rows = evaluate_gate(collected, scorer, baseline, tolerance=args.tolerance)
    if args.evidence_dir is not None:
        from score_ragas_s11 import JUDGE_MODEL

        manifest = evaluation_manifest(
            used.settings,
            samples=len(collected.samples),
            judge_model="fake" if injected_scorer else JUDGE_MODEL,
            corpus=corpus,
            observed_models=getattr(getattr(used, "observed_models", None), "summary", lambda: None)(),
        )
        write_gate_evidence(
            args.evidence_dir,
            manifest=manifest,
            collected=collected,
            rows=rows,
            baseline=baseline,
            tolerance=args.tolerance,
            usage=usage,
            verdict=verdict,
        )
        print(f"Evidencia del gate escrita en {args.evidence_dir}.")
    return verdict.exit_code


if __name__ == "__main__":
    sys.exit(main())
