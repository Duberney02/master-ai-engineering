#!/usr/bin/env python3
"""Gate cuantitativo DETERMINISTA y veredicto por capas de la evaluación de generación (Sesión 11).

Evalúa las muestras que ya recolectó el pipeline canónico (`eval_ragas_s11.py --collect-only`, o la evidencia del
gate de RAGAS) SIN juez LLM, sin red y sin claves. El CÁLCULO es determinista: las mismas muestras dan siempre el mismo
veredicto. La GENERACIÓN no lo es (Luna responde con temperatura de fábrica y la reformulación varía entre ejecuciones),
así que dos recolecciones del mismo código pueden dar veredictos distintos; este gate mide cada recolección, no promete
que todas pasen.

Criterios (PROVISIONALES para el golden set actual de seis consultas; no son estándares de producción):

* D1. Sin fallos del pipeline, sin citas colgantes y sin muestras incompletas.
* D2. Error relativo de la estimación frente a la referencia (en jornadas): media ≤ 0,15 y al menos 2/3 de las consultas
  (4 de 6) dentro de ±10 %. Una abstención (`insufficient` o sin «Total») cuenta como error 1,0.
* D3. Por IDs, sobre los chunks que de verdad vio el modelo: recall ≥ 0,95 (de los chunks de los presupuestos
  relevantes,
  los usados) y precisión ≥ 0,45 (de los usados, los de presupuestos relevantes).

Veredicto por capas (`--semantic-verdict`, `--reviews`): la capa semántica sigue siendo la evaluación de RAGAS real
(`eval_generation_s11.py --gate`, con tolerancia 0,05 y su código de salida intactos). Un FAIL semántico NO se
convierte en
PASS ni se ignora: exige una REVISIÓN EXPLÍCITA registrada en `evals/semantic_reviews_s11.json`, atada por hash al
`verdict.json` revisado y con decisión `accepted` o `rejected`. Sin revisión, o con `rejected`, el veredicto es FAIL.

Uso::

    python scripts/eval_functional_s11.py --samples samples.json [más.json …]
    python scripts/eval_functional_s11.py --samples samples.json --semantic-verdict gate-1/verdict.json \
        --reviews evals/semantic_reviews_s11.json
    python scripts/eval_functional_s11.py --propose-review gate-1/verdict.json   # plantilla con el hash, sin decidir
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GOLDEN_PATH = ROOT / "evals" / "golden_generation_s11.json"
CORPUS_PATH = ROOT / "data" / "budgets_sample.json"
REVIEWS_PATH = ROOT / "evals" / "semantic_reviews_s11.json"

# Umbrales provisionales (golden set actual). Cambiarlos exige una enmienda de la especificación.
MAX_MEAN_ERROR = 0.15
WITHIN_BAND = 0.10
MIN_WITHIN_SHARE = 2 / 3
MIN_RECALL = 0.95
MIN_PRECISION = 0.45

_TOTAL = re.compile(r"Total:\s*([\d.]+)\s*jornadas")
_REFERENCE = re.compile(r"\(([\d.,]+)\s*jornadas\)")


@dataclass(frozen=True)
class QueryResult:
    id: str
    estimate: float | None
    reference: float
    error: float  # error relativo; 1,0 si hay abstención
    precision: float
    recall: float


@dataclass
class FunctionalVerdict:
    passed: bool
    queries: list[QueryResult]
    mean_error: float
    within: int
    precision: float
    recall: float
    abstentions: int
    dangling_citations: int
    failures: int
    reasons: list[str] = field(default_factory=list)


# --- Datos de referencia (corpus y golden set) ------------------------------------------------------------------


def load_reference(golden_path: Path = GOLDEN_PATH, corpus_path: Path = CORPUS_PATH) -> dict:
    """Referencia en jornadas, presupuestos relevantes y orden del corpus (respaldo de la evidencia histórica)."""
    queries = json.loads(golden_path.read_text(encoding="utf-8"))["queries"]
    corpus = json.loads(corpus_path.read_text(encoding="utf-8"))
    components = {b["budget_id"]: len(b["components"]) for b in corpus}
    ordinal: dict[int, str] = {}
    for budget_id, count in components.items():  # la ingesta crea un chunk por componente, en el orden del corpus
        for _ in range(count):
            ordinal[len(ordinal) + 1] = budget_id
    reference = {}
    for query in queries:
        match = _REFERENCE.search(query["ground_truth"])
        if not match:
            raise ValueError(f"{query['id']}: la referencia no declara «(N jornadas)»")
        reference[query["id"]] = {
            "days": float(match.group(1).replace(",", ".")),
            "budgets": list(query["relevant_budget_ids"]),
            "relevant_chunks": sum(components[b] for b in query["relevant_budget_ids"]),
        }
    return {"queries": reference, "ordinal": ordinal}


def _le(value: float, limit: float) -> bool:
    """`value <= limit` sin que el ruido de coma flotante (0,10000000000000009 frente a 0,10) cambie el veredicto."""
    return round(value, 9) <= round(limit, 9)


def estimated_days(response: str) -> float | None:
    """Jornadas totales de la respuesta, o `None` si es una abstención (no hay línea «Total: … jornadas»)."""
    match = _TOTAL.search(response)
    return float(match.group(1)) if match else None


def context_budgets(check: dict, ordinal: dict[int, str]) -> list[str]:
    """Presupuesto de cada chunk usado: del registro si existe; si no (evidencia histórica), por el orden de ingesta."""
    if check.get("context_budget_ids") is not None:
        return list(check["context_budget_ids"])
    return [ordinal[chunk_id] for chunk_id in check["context_chunk_ids"]]


# --- Gate cuantitativo ------------------------------------------------------------------------------------------


def evaluate_run(collected: dict, reference: dict | None = None) -> FunctionalVerdict:
    """Veredicto de UNA recolección (el objeto que escribe `--collect-only`: muestras, comprobaciones y fallos)."""
    reference = reference or load_reference()
    results: list[QueryResult] = []
    dangling = 0
    for sample, check in zip(collected["samples"], collected["checks"], strict=True):
        ref = reference["queries"][sample["id"]]
        days = None if check["confidence"] == "insufficient" else estimated_days(sample["response"])
        used = context_budgets(check, reference["ordinal"])
        relevant_used = sum(1 for budget in used if budget in ref["budgets"])
        results.append(
            QueryResult(
                id=sample["id"],
                estimate=days,
                reference=ref["days"],
                error=1.0 if days is None else abs(days - ref["days"]) / ref["days"],
                precision=relevant_used / len(used) if used else 0.0,
                recall=relevant_used / ref["relevant_chunks"],
            )
        )
        dangling += len(check["dangling_citations"])
    failures = len(collected.get("failures") or [])
    n = len(results)
    mean_error = sum(r.error for r in results) / n if n else 1.0
    within = sum(1 for r in results if _le(r.error, WITHIN_BAND))
    precision = sum(r.precision for r in results) / n if n else 0.0
    recall = sum(r.recall for r in results) / n if n else 0.0
    abstentions = sum(1 for r in results if r.estimate is None)

    reasons: list[str] = []
    if failures:
        reasons.append(f"D1: {failures} consultas fallaron en el pipeline")
    if dangling:
        reasons.append(f"D1: citas colgantes: {dangling} (debe ser 0)")
    if n == 0:
        reasons.append("D1: no hay muestras")
    if not _le(mean_error, MAX_MEAN_ERROR):
        reasons.append(f"D2: error relativo medio {mean_error:.3f} > {MAX_MEAN_ERROR}")
    needed = math.ceil(MIN_WITHIN_SHARE * n)
    if within < needed:
        reasons.append(f"D2: {within}/{n} consultas dentro de ±{WITHIN_BAND:.0%} (mínimo {needed})")
    if not _le(MIN_RECALL, recall):
        reasons.append(f"D3: recall por IDs {recall:.3f} < {MIN_RECALL}")
    if not _le(MIN_PRECISION, precision):
        reasons.append(f"D3: precisión por IDs {precision:.3f} < {MIN_PRECISION}")
    return FunctionalVerdict(
        passed=not reasons,
        queries=results,
        mean_error=mean_error,
        within=within,
        precision=precision,
        recall=recall,
        abstentions=abstentions,
        dangling_citations=dangling,
        failures=failures,
        reasons=reasons,
    )


# --- Capa semántica y revisión explícita ------------------------------------------------------------------------


def sha256_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_reviews(path: Path = REVIEWS_PATH) -> list[dict]:
    if not Path(path).exists():
        return []
    return json.loads(Path(path).read_text(encoding="utf-8")).get("reviews", [])


def semantic_status(verdict_path: Path, reviews: Sequence[dict]) -> dict:
    """PASS, o FAIL con su revisión. Un FAIL solo cuenta como revisado con una entrada atada a ESE archivo (hash)."""
    data = json.loads(Path(verdict_path).read_text(encoding="utf-8"))
    verdict = data.get("verdict")
    digest = sha256_file(verdict_path)
    if verdict is not None and verdict.get("passed") and data.get("exit_code") == 0:
        return {"path": str(verdict_path), "status": "PASS", "sha256": digest}
    review = next((r for r in reviews if r.get("verdict_sha256") == digest), None)
    if review is None:
        return {"path": str(verdict_path), "status": "FAIL sin revisión explícita", "sha256": digest}
    complete = all(str(review.get(key, "")).strip() for key in ("decision", "reviewer", "date", "rationale"))
    if not complete or review["decision"] not in {"accepted", "rejected"}:
        return {"path": str(verdict_path), "status": "FAIL con revisión incompleta", "sha256": digest}
    status = "FAIL revisado y aceptado" if review["decision"] == "accepted" else "FAIL revisado y rechazado"
    return {"path": str(verdict_path), "status": status, "sha256": digest, "review": review}


def layered_exit_code(functional: Sequence[FunctionalVerdict], semantic: Sequence[dict]) -> int:
    """0 solo si toda recolección pasa el gate cuantitativo y todo FAIL semántico fue revisado y aceptado."""
    functional_ok = all(v.passed for v in functional)
    semantic_ok = all(s["status"] in {"PASS", "FAIL revisado y aceptado"} for s in semantic)
    return 0 if functional_ok and semantic_ok else 1


def propose_review(verdict_path: Path) -> dict:
    """Plantilla de revisión con el hash ya calculado y la decisión SIN rellenar (la toma el propietario)."""
    return {
        "verdict_sha256": sha256_file(verdict_path),
        "evidence": str(verdict_path),
        "decision": "",
        "reviewer": "",
        "date": "",
        "rationale": "",
    }


# --- Salida ---------------------------------------------------------------------------------------------------


def format_report(name: str, verdict: FunctionalVerdict) -> str:
    rows = "\n".join(
        f"| {q.id} | {'abstención' if q.estimate is None else f'{q.estimate:g}'} | {q.reference:g} | {q.error:.3f} "
        f"| {q.precision:.3f} | {q.recall:.3f} |"
        for q in verdict.queries
    )
    head = (
        f"### {name}: {'PASS' if verdict.passed else 'FAIL'}\n"
        f"error medio {verdict.mean_error:.3f} · dentro de ±10 %: {verdict.within}/{len(verdict.queries)} · "
        f"recall {verdict.recall:.3f} · precisión {verdict.precision:.3f} · abstenciones {verdict.abstentions} · "
        f"citas colgantes {verdict.dangling_citations} · fallos {verdict.failures}\n"
    )
    header = "| consulta | estimación | referencia | error | precisión IDs | recall IDs |\n|---|---|---|---|---|---|\n"
    table = f"{header}{rows}\n"
    reasons = "".join(f"- {reason}\n" for reason in verdict.reasons)
    return head + table + reasons


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Gate cuantitativo determinista y veredicto por capas (offline).")
    parser.add_argument("--samples", type=Path, nargs="*", default=[], help="Recolecciones (`--collect-only`).")
    parser.add_argument("--semantic-verdict", type=Path, nargs="*", default=[], help="verdict.json del gate de RAGAS.")
    parser.add_argument("--reviews", type=Path, default=REVIEWS_PATH)
    parser.add_argument("--propose-review", type=Path, default=None, help="Plantilla de revisión para un verdict.json.")
    args = parser.parse_args(argv)

    if args.propose_review:
        print(json.dumps(propose_review(args.propose_review), indent=2, ensure_ascii=False))
        return 0
    if not args.samples and not args.semantic_verdict:
        print("ERROR: indica --samples y/o --semantic-verdict.", file=sys.stderr)
        return 2

    reference = load_reference()
    functional = []
    for path in args.samples:
        verdict = evaluate_run(json.loads(path.read_text(encoding="utf-8")), reference)
        functional.append(verdict)
        print(format_report(str(path), verdict))
    reviews = load_reviews(args.reviews)
    semantic = [semantic_status(path, reviews) for path in args.semantic_verdict]
    for item in semantic:
        print(f"Capa semántica (RAGAS) {item['path']}: {item['status']}")
    code = layered_exit_code(functional, semantic)
    print(f"Veredicto por capas: {'PASS' if code == 0 else 'FAIL'}")
    return code


if __name__ == "__main__":
    sys.exit(main())
