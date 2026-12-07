#!/usr/bin/env python3
"""Recolecta muestras de generación y fija la línea base RAGAS (Sesión 11).

Corre el golden set (`evals/golden_generation_s11.json`) por el pipeline CANÓNICO
(`GroundedEstimator.estimate_with_evidence`, el mismo recorrido que `estimate_from_transcript`: reformulación →
recuperación → ensamblado y aumentación → generación → reintento de citas → reparación de coherencia → gate de
alucinaciones → ajuste de confianza) y guarda por consulta lo que RAGAS necesita: la petición (`user_input`), la
estimación FINAL renderizada como texto (`response`), los chunks que de verdad vio el modelo, ya comprimidos y
reordenados (`retrieved_contexts`) y la respuesta de referencia experta (`reference`). Las comprobaciones propias
(citas colgantes de la estimación final, informe del gate reutilizado de la propia ejecución, reintentos) se guardan
aparte. No hay un segundo pipeline de generación ni se vuelve a llamar al juez.

Una consulta que el pipeline no puede resolver NO produce muestra: se registra en `failures` y la ejecución termina con
código distinto de cero sin puntuar ni versionar nada.

* `--collect-only`: escribe las muestras y su manifiesto en `--samples-out` y termina; no llama al juez de RAGAS. Es la
  fase que necesita la base de datos; la puntuación (`score_ragas_s11.py`) solo necesita `ragas` y una clave de LLM.
  Ninguna salida existente se sobrescribe sin `--overwrite-existing`.
* Sin flags: recolecta y puntúa con las cuatro métricas e imprime la tabla.
* `--ids G1,G3` (excluyente con `--limit`): solo esas consultas, para comparaciones reproducibles; rechaza
  identificadores duplicados o inexistentes antes de gastar, registra la selección en `manifest.golden.selected_ids` y
  NO se puede combinar con `--write-baseline` (una línea base no sale de una selección parcial). No modifica el golden.
* `--write-baseline`: además versiona la línea base (`evals/ragas_baseline_s11.json` y su informe `.md`), la referencia
  contra la que `eval_generation_s11.py --gate` detecta regresiones.

Se ejecuta con una base de datos con los corpus ingestados y claves REALES (nunca desde `pytest`). Necesita la imagen de
pruebas (`estimador-cag:test` / servicio `api-test`): tiene `ragas` (grupo `dev`) y el directorio `evals/`. La imagen
`runtime` NO los incluye, así que `docker compose exec estimador-cag python scripts/eval_ragas_s11.py` no funciona. La
recolección abre la base de datos directamente (`DATABASE_URL`) y usa el embedder real (`OPENAI_API_KEY`); la ingesta
previa de los corpus sí habla con la API por HTTP (`--api`). Usa un proyecto Docker `verify-*` con una base propia y
NUNCA la pila operativa. El procedimiento aislado completo está pendiente de validación y autorización de costos.

Ejemplo de la recolección (los valores de `DATABASE_URL` y `OPENAI_API_KEY` los aporta quien ejecuta)::

    docker compose -p verify-<nombre> -f docker-compose.verify.yml run --rm -e DATABASE_URL -e OPENAI_API_KEY \
        --entrypoint python api-test scripts/eval_ragas_s11.py --collect-only
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
import statistics
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# `python scripts/x.py` solo pone `scripts/` en sys.path: se añade la raíz del servicio para importar `app`.
for path in (str(ROOT / "scripts"), str(ROOT)):
    if path not in sys.path:
        sys.path.insert(0, path)

GOLDEN_PATH = ROOT / "evals" / "golden_generation_s11.json"
SAMPLES_PATH = ROOT / "evals" / "ragas_samples_s11.json"
BASELINE_PATH = ROOT / "evals" / "ragas_baseline_s11.json"
REPORT_PATH = ROOT / "evals" / "ragas_baseline_s11.md"
METRICS = ("faithfulness", "answer_relevancy", "context_precision", "context_recall")


@dataclass
class Collected:
    """Muestras RAGAS y las comprobaciones propias por consulta."""

    samples: list[dict] = field(default_factory=list)
    checks: list[dict] = field(default_factory=list)
    failures: list[dict] = field(default_factory=list)

    @property
    def complete(self) -> bool:
        """True si todas las consultas pedidas produjeron muestra (ninguna falló en el pipeline)."""
        return not self.failures

    @property
    def dangling_citations(self) -> int:
        return sum(len(check["dangling_citations"]) for check in self.checks)

    @property
    def degraded_lines(self) -> int | None:
        """Líneas `degraded` del gate; `None` si el gate no se aplicó en ninguna consulta (está deshabilitado)."""
        values = [check["degraded_lines"] for check in self.checks if check["degraded_lines"] is not None]
        return sum(values) if values else None


def load_golden(path: Path = GOLDEN_PATH) -> list[dict]:
    return json.loads(path.read_text(encoding="utf-8"))["queries"]


def select_entries(entries: Sequence[dict], ids: Sequence[str] | None) -> list[dict]:
    """Las consultas del golden set con esos identificadores (en el orden pedido); todas si `ids` es `None`.

    Rechaza identificadores duplicados o inexistentes ANTES de gastar nada. No modifica el golden set."""
    if ids is None:
        return list(entries)
    by_id = {entry["id"]: entry for entry in entries}
    duplicated = sorted({i for i in ids if list(ids).count(i) > 1})
    unknown = sorted(set(ids) - set(by_id))
    if not ids or duplicated or unknown:
        problems = []
        if duplicated:
            problems.append(f"duplicados: {', '.join(duplicated)}")
        if unknown:
            problems.append(f"inexistentes: {', '.join(unknown)}")
        detail = "; ".join(problems) or "vacía"
        raise ValueError(f"selección de consultas inválida ({detail}); válidos: {', '.join(by_id)}")
    return [by_id[i] for i in ids]


def render_answer(estimate) -> str:
    """La estimación como texto plano: lo que RAGAS evalúa como `response`."""
    if estimate.confidence == "insufficient":
        return f"Contexto insuficiente: {estimate.insufficient_context_explanation or estimate.reasoning}"
    lines = [f"Confianza: {estimate.confidence}. {estimate.reasoning}"]
    if estimate.total_engineer_days is not None:
        lines.append(f"Total: {estimate.total_engineer_days:g} jornadas ({estimate.total_engineer_days * 8:g} horas).")
    for module in estimate.modules:
        lines.append(f"Módulo {module.name}:")
        for task in module.tasks:
            if task.grounded:
                days = f"{task.engineer_days:g} jornadas ({(task.engineer_days or 0) * 8:g} h)"
                evidence = "; ".join(source.evidence for source in task.sources)
                lines.append(f"- {task.name}: {days}. Evidencia: {evidence}")
            else:
                lines.append(f"- {task.name}: sin datos históricos que lo respalden.")
    return "\n".join(lines)


async def collect_one(estimator, entry: dict, *, use_judge: bool, with_reference: bool) -> tuple[dict, dict]:
    """Una consulta por el pipeline canónico; devuelve `(muestra RAGAS, comprobaciones)`.

    Todo sale de UNA `EstimationRun` local a esta llamada: no hay estado compartido entre consultas, así que ejecuciones
    concurrentes no pueden mezclar contextos, estimaciones ni informes. Lanza `RagError` si el pipeline falla."""
    transcript = entry["transcript"]
    run = await estimator.estimate_with_evidence(transcript, use_judge=use_judge)
    estimate = run.estimate
    kept = list(run.kept_chunks)

    citations = estimator.citation_report(estimate, kept)  # función pura sobre el resultado final: sin llamadas al LLM
    gate = run.gate_report  # el informe de ESTA ejecución: el juez no se vuelve a invocar
    sample = {
        "id": entry["id"],
        "user_input": transcript,
        "response": render_answer(estimate),
        "retrieved_contexts": [chunk.content for chunk in kept],
        "reference": entry["ground_truth"] if with_reference else None,
    }
    checks = {
        "id": entry["id"],
        "confidence": estimate.confidence,
        "dangling_citations": citations.dangling_citations,
        "citation_totals": citations.totals.model_dump(),
        "citation_retried": run.citation_retried,
        "coherence_repaired": run.coherence_repaired,
        "retrieved_chunk_ids": [chunk.id for chunk in run.retrieved_chunks],
        "context_chunk_ids": [chunk.id for chunk in kept],
        "context_budget_ids": [chunk.budget_id for chunk in kept],  # presupuesto de origen: lo usa el gate cuantitativo
        "gate_applied": gate is not None,
        "degraded_lines": None if gate is None else gate.totals.degraded,
        "gate_totals": None if gate is None else gate.totals.model_dump(),
        "judge_used": None if gate is None else gate.judge_used,
    }
    return sample, checks


async def collect_samples(
    estimator, entries: Sequence[dict], *, use_judge: bool = True, with_reference: bool = True
) -> Collected:
    """Recolecta las muestras de `entries` en orden (secuencial: cada consulta son varias llamadas al LLM).

    Un fallo del pipeline (`RagError`) se registra en `failures` SIN producir muestra y la recolección continúa con la
    siguiente consulta; quien consume `Collected` debe comprobar `complete` antes de puntuar o versionar."""
    from app.generation.rag.errors import RagError

    collected = Collected()
    for entry in entries:
        try:
            sample, checks = await collect_one(estimator, entry, use_judge=use_judge, with_reference=with_reference)
        except RagError as exc:
            collected.failures.append({"id": entry["id"], "error_type": type(exc).__name__})
            print(f"  {entry['id']}: FALLÓ el pipeline ({type(exc).__name__}); sin muestra")
            continue
        collected.samples.append(sample)
        collected.checks.append(checks)
        print(f"  {entry['id']}: {len(sample['retrieved_contexts'])} chunks, confianza {checks['confidence']}")
    return collected


class ObservedModels:
    """Registra por llamada lo que el ADAPTADOR envió de verdad al SDK en el intento que respondió
    (`Completion.sent_payload`: modelo, muestreo, límites de salida y pensamiento, sin el contenido). No se reconstruye
    desde `Settings` ni desde fallbacks que no se ejecutaron. Los aciertos de caché (sin intento) se anotan aparte."""

    def __init__(self) -> None:
        self.calls: dict[tuple[str, str, str, str, bool], int] = {}

    def wrap(self, generate):
        async def wrapped(messages, **options):
            completion = await generate(messages, **options)
            cached = bool(getattr(completion, "cache_hit", False))
            sent = dict(getattr(completion, "sent_payload", {}) or {})
            key = (
                sent.pop("model", "") or ("(acierto de caché)" if cached else "(no informado)"),
                getattr(completion, "model", "") or "",
                getattr(completion, "provider", "") or "",
                json.dumps(sent, sort_keys=True),
                cached,
            )
            self.calls[key] = self.calls.get(key, 0) + 1
            return completion

        return wrapped

    def summary(self) -> list[dict]:
        return [
            {
                "requested": requested,
                "reported": reported,
                "provider": provider,
                "options": json.loads(sent),
                "served_from_cache": cached,
                "calls": count,
            }
            for (requested, reported, provider, sent, cached), count in sorted(self.calls.items())
        ]


def build_estimator():
    """El orquestador real (recuperador con reranker, caché de idempotencia en memoria) para la recolección."""
    from s08_common import require_embedder

    from app.config import get_settings
    from app.dependencies import get_chunk_retriever, get_reranker
    from app.foundation.llm.service import generate_from_messages
    from app.foundation.persistence.database import SessionLocal
    from app.generation.rag.estimator import GroundedEstimator
    from app.generation.rag.idempotency import IdempotencyStore

    settings = get_settings()
    retriever = get_chunk_retriever(SessionLocal, require_embedder(), get_reranker())
    observed = ObservedModels()
    estimator = GroundedEstimator(
        settings,
        retriever,
        IdempotencyStore(ttl=settings.idempotency_ttl),
        generate=observed.wrap(generate_from_messages),
    )
    estimator.observed_models = observed
    return estimator


def mean_scores(rows: Sequence[dict[str, float | None]], metrics: Sequence[str] = METRICS) -> dict[str, float | None]:
    """Media por métrica ignorando las muestras sin valor; `None` si ninguna lo tiene."""
    means: dict[str, float | None] = {}
    for metric in metrics:
        values = [row[metric] for row in rows if row.get(metric) is not None]
        means[metric] = round(statistics.fmean(values), 4) if values else None
    return means


def incomplete_scores(
    samples: Sequence[dict], rows: Sequence[dict[str, float | None]], metrics: Sequence[str] = METRICS
) -> list[str]:
    """Motivos por los que la puntuación NO es aceptable: filas ausentes o de más, o métricas sin valor (NaN) o con un
    valor que no es una puntuación (booleano, infinito o no numérico) por muestra.

    `mean_scores` ignora los huecos; aquí se exigen: una media sobre menos muestras que las recolectadas no es la línea
    base ni el gate que se creía medir. Una muestra sin `reference` solo debe tener las métricas sin referencia."""
    if len(rows) != len(samples):
        return [f"se puntuaron {len(rows)} filas para {len(samples)} muestras"]
    reference_free = ("faithfulness", "answer_relevancy")
    problems: list[str] = []
    for sample, row in zip(samples, rows, strict=True):
        required = metrics if sample.get("reference") else [m for m in metrics if m in reference_free]
        for metric in required:
            value = row.get(metric)
            if value is None or (isinstance(value, float) and math.isnan(value)):
                problems.append(f"{sample.get('id')}: {metric} sin valor (NaN o no calculada)")
            elif isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                problems.append(f"{sample.get('id')}: {metric} con un valor que no es una puntuación ({value!r})")
    return problems


# --- Configuración reproducible --------------------------------------------------------------------------------

DEPENDENCIES = (
    "ragas", "datasets", "langchain-openai", "langchain-core", "openai", "pydantic", "sqlalchemy", "pgvector",
)
CORPUS_PATH = ROOT / "data" / "budgets_sample.json"


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def dependency_versions(names: Sequence[str] = DEPENDENCIES) -> dict[str, str]:
    versions: dict[str, str] = {}
    for name in names:
        try:
            versions[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            versions[name] = "no instalada"
    return versions


def evaluation_manifest(
    settings,
    *,
    samples: int,
    judge_model: str,
    corpus: dict | None = None,
    now: datetime | None = None,
    selected_ids: Sequence[str] | None = None,
    observed_models: Sequence[dict] | None = None,
) -> dict:
    """Metadatos NO sensibles para reproducir la evaluación: código, datos, modelos y toggles de la baseline.

    Nunca incluye claves ni URLs con credenciales: `database_url` y `openai_api_key` no se leen. El commit lo da quien
    ejecuta (`EVAL_CODE_COMMIT`, `EVAL_CODE_DIRTY`) porque el contenedor solo monta `estimador-cag/`, sin `.git`."""
    from score_ragas_s11 import RAGAS_RUN_CONFIG, SDK_MAX_RETRIES, judge_options  # no importa `ragas` hasta puntuar

    from app.foundation.llm.runtime_config import provider_for_model
    from app.foundation.llm.wrapper import openai_request_options
    from app.generation.rag import estimator as pipeline_module
    from app.generation.rag import query_reformulator as reformulator_module
    from app.generation.rag.quality import hallucination as gate_module

    # Solo el destino PRIMARIO configurado: un fallback no se ejecuta salvo que falle el primario, y entonces consta en
    # `models.observed` con el payload que de verdad envió el adaptador.
    primary_provider = provider_for_model(settings.effective_model(), settings.llm_provider)
    sent = openai_request_options(settings) if primary_provider == "openai" else {}
    llm_source = "configuration"  # solo el primario de BASE: no ve overrides de Redis ni fallbacks
    attempts = [e for e in (observed_models or []) if not e.get("served_from_cache")]
    if attempts:
        # Con intentos observados, el resumen es lo que el adaptador envió de verdad (override y fallback incluidos).
        openai_attempt = next((e["options"] for e in attempts if e["provider"] == "openai"), {})
        sent = {k: v for k, v in openai_attempt.items() if k in ("temperature", "reasoning_effort")}
        llm_source = "observed"
    judge = judge_options()

    from app.foundation.llm.runtime_config import RetrievalToggles

    toggles = RetrievalToggles.from_settings(settings)
    return {
        "executed_at": (now or datetime.now(timezone.utc)).isoformat(timespec="seconds"),
        "code": {
            "commit": os.getenv("EVAL_CODE_COMMIT", "desconocido"),
            "dirty": os.getenv("EVAL_CODE_DIRTY", "desconocido"),
        },
        "dependencies": dependency_versions(),
        "golden": {
            "path": GOLDEN_PATH.name,
            "sha256": sha256_file(GOLDEN_PATH),  # el del archivo ORIGINAL completo, también con una selección
            "queries": samples,
            "selected_ids": None if selected_ids is None else list(selected_ids),  # None = el golden set completo
        },
        "corpus": {"source": CORPUS_PATH.name, "source_sha256": sha256_file(CORPUS_PATH), "database": corpus},
        "models": {
            "provider": settings.llm_provider,
            "fallback": [settings.fallback_provider, settings.fallback_model] if settings.fallback_provider else None,
            "llm_model": settings.llm_model,
            "generation_model": settings.generation_model or settings.effective_model(),
            # La reformulación NO hereda `generation_model`: sin modelo propio usa el primario efectivo.
            "reformulation_model": settings.reformulation_model or settings.effective_model(),
            "hallucination_judge_model": settings.hallucination_judge_model
            or settings.generation_model
            or settings.effective_model(),
            # Modelos solicitados y DEVUELTOS por el proveedor en esta ejecución (vacío si no se recogieron).
            "observed": list(observed_models or []),
            "ragas_judge_model": judge_model,
            "ragas_embedding_model": os.getenv("RAGAS_EMBEDDING_MODEL", "text-embedding-3-small"),
            "embedding_model": settings.embedding_model,
            "embedding_dimensions": settings.embedding_dimensions,
        },
        "retrieval": {
            "search_mode": toggles.search_mode,
            "rerank": toggles.rerank,
            "top_k": settings.retrieval_top_k,
            "distance_threshold": settings.retrieval_distance_threshold,
            "max_context_tokens": settings.max_context_tokens,
        },
        "session11": {
            "citation_verification": "siempre activa en el pipeline",
            "citation_retry": "siempre activo (un reintento)",
            "hallucination_gate_enabled": toggles.hallucination_gate_enabled,
            "hallucination_numeric_tolerance": toggles.hallucination_numeric_tolerance,
            "augmentation_enabled": toggles.augmentation_enabled,
            "augmentation_compress": toggles.augmentation_compress,
            "augmentation_reorder": toggles.augmentation_reorder,
            "synthesis": "no evaluada: actúa solo en POST /v1/estimate/tasks/hours",
        },
        "llm": {
            # `source`: `observed` (deriva de `models.observed`) o `configuration` (primario de base, sin observación).
            "source": llm_source,
            # Valor enviado a la API ("omitida" = no se envía: rige el valor de fábrica del proveedor).
            "temperature": sent.get("temperature", "omitida"),
            "temperature_sent": "temperature" in sent,
            "reasoning_effort": sent.get("reasoning_effort", "sin definir (no se envía)"),
            # Límites de salida (`max_completion_tokens`) que usa el pipeline; no se ajustan para la evaluación.
            "max_completion_tokens": {
                "reformulation": reformulator_module._MAX_TOKENS,
                "reformulation_fallback": reformulator_module._FALLBACK_MAX_TOKENS,
                "generation": pipeline_module._GENERATION_MAX_TOKENS,
                "hallucination_judge": gate_module._JUDGE_MAX_TOKENS,
                "ragas_judge": "sin límite (RAGAS no lo fija)",
            },
            "timeout_seconds": settings.llm_timeout,
            "sdk_retries": settings.llm_retries,
            "semantic_cache_enabled": bool(settings.redis_url),
        },
        "ragas": {
            "run_config": RAGAS_RUN_CONFIG,
            "sdk_max_retries": SDK_MAX_RETRIES,
            "raise_exceptions": True,
            "judge": {
                # RAGAS fija su propia temperatura en cada llamada cuando se envía; con la compatibilidad, se omite.
                "temperature": "gestionada por RAGAS (1e-8 por llamada)" if judge["send_temperature"] else "omitida",
                "temperature_sent": judge["send_temperature"],
                "reasoning_effort": judge["reasoning_effort"] or "sin definir (no se envía)",
            },
            "do_not_track": os.getenv("RAGAS_DO_NOT_TRACK", "no definida"),
            "metrics": list(METRICS),
        },
    }


async def corpus_fingerprint(session_factory) -> dict:
    """Identidad del corpus realmente indexado: conteos, dimensión de los embeddings y hash del contenido ordenado."""
    from sqlalchemy import text

    async with session_factory() as session:
        row = (
            await session.execute(
                text(
                    "SELECT count(*), count(DISTINCT document_id), min(vector_dims(embedding)), "
                    "max(vector_dims(embedding)), md5(string_agg(md5(content), ',' ORDER BY id)) FROM chunks"
                )
            )
        ).one()
    return {
        "chunks": row[0],
        "documents": row[1],
        "embedding_dims": [row[2], row[3]],
        "content_md5": row[4],
    }


def baseline_payload(
    samples: Sequence[dict],
    rows: Sequence[dict],
    collected: Collected,
    *,
    judge_model: str,
    manifest: dict | None = None,
) -> dict:
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "judge_model": judge_model,
        "queries": len(samples),
        "manifest": manifest,
        "metrics": mean_scores(rows),
        "per_query": [{"id": s["id"], "scores": row} for s, row in zip(samples, rows, strict=True)],
        "checks": {
            "dangling_citations": collected.dangling_citations,
            "degraded_lines": collected.degraded_lines,
        },
    }


def format_table(payload: dict) -> str:
    """Tabla Markdown (una fila por consulta y la media); sirve de informe versionado."""
    header = "| consulta | " + " | ".join(METRICS) + " |"
    divider = "|---|" + "---|" * len(METRICS)

    def cell(value: float | None) -> str:
        return "n/d" if value is None else f"{value:.3f}"

    rows = [
        f"| {item['id']} | " + " | ".join(cell(item["scores"].get(m)) for m in METRICS) + " |"
        for item in payload["per_query"]
    ]
    mean = "| **media** | " + " | ".join(f"**{cell(payload['metrics'].get(m))}**" for m in METRICS) + " |"
    return "\n".join([header, divider, *rows, mean])


def refuse_overwrite(*paths: Path) -> list[Path]:
    """Las rutas que ya existen: la evidencia de una ejecución nunca se sobrescribe en silencio."""
    return [path for path in paths if path.exists()]


def write_baseline(payload: dict, baseline_path: Path | None = None, report_path: Path | None = None) -> None:
    baseline_path, report_path = baseline_path or BASELINE_PATH, report_path or REPORT_PATH
    baseline_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    report_path.write_text(
        "# Línea base RAGAS de la generación (Sesión 11)\n\n"
        f"Generada el {payload['generated_at']} con el juez `{payload['judge_model']}` sobre "
        f"{payload['queries']} consultas del golden set.\n\n"
        f"{format_table(payload)}\n\n"
        f"Citas colgantes: {payload['checks']['dangling_citations']} · "
        f"líneas `degraded`: {payload['checks']['degraded_lines']}.\n",
        encoding="utf-8",
    )


async def collect_and_fingerprint(estimator, entries, *, use_judge: bool, session_factory=None):
    """Recolecta y, si hay `session_factory`, toma la identidad del corpus en el MISMO bucle de eventos.

    El pool de conexiones async queda atado al bucle que lo usó por primera vez: una segunda `asyncio.run` con la misma
    fábrica de sesiones falla con «got Future attached to a different loop»."""
    collected = await collect_samples(estimator, entries, use_judge=use_judge)
    corpus = await corpus_fingerprint(session_factory) if session_factory is not None else None
    return collected, corpus


def main(argv: Sequence[str] | None = None, *, estimator=None, scorer=None, session_factory=None) -> int:
    parser = argparse.ArgumentParser(description="Recolecta muestras de generación y puntúa con RAGAS.")
    parser.add_argument("--collect-only", action="store_true", help="Solo recolectar (sin juez de RAGAS).")
    parser.add_argument("--write-baseline", action="store_true", help="Versionar la línea base y su informe.")
    parser.add_argument("--no-judge", action="store_true", help="El gate de alucinaciones sin juez (solo ancla).")
    parser.add_argument("--samples-out", type=Path, default=SAMPLES_PATH)
    parser.add_argument("--limit", type=int, default=None, help="Solo las N primeras consultas.")
    parser.add_argument(
        "--ids", default=None, help="Solo estas consultas, por identificador y separadas por comas (p. ej. G1,G3)."
    )
    parser.add_argument(
        "--overwrite-existing", action="store_true", help="Permite sobrescribir muestras o línea base ya existentes."
    )
    args = parser.parse_args(argv)

    ids = [i.strip() for i in args.ids.split(",")] if args.ids is not None else None
    if ids is not None and args.limit is not None:
        print("ERROR: --ids y --limit son excluyentes.", file=sys.stderr)
        return 2
    if ids is not None and args.write_baseline:
        print("ERROR: una línea base no puede salir de una selección parcial de consultas.", file=sys.stderr)
        return 2
    try:
        entries = select_entries(load_golden(), ids)[: args.limit]
    except ValueError as error:  # antes de gastar: nada se recolecta con una selección inválida
        print(f"ERROR: {error}", file=sys.stderr)
        return 2

    protected = [args.samples_out] + ([BASELINE_PATH, REPORT_PATH] if args.write_baseline else [])
    existing = [] if args.overwrite_existing else refuse_overwrite(*protected)
    if existing:  # antes de gastar: nada se recolecta si el resultado no se puede guardar
        names = ", ".join(path.name for path in existing)
        print(f"ERROR: ya existe {names}; usa otra ruta o --overwrite-existing.", file=sys.stderr)
        return 2

    if not args.collect_only and scorer is None:
        from score_ragas_s11 import has_real_key

        if not has_real_key():  # antes de recolectar: no se gasta en una recolección que no se podrá puntuar
            print("ERROR: hace falta una OPENAI_API_KEY real (el juez de RAGAS es un LLM).", file=sys.stderr)
            return 2

    print(f"Golden set de generación: {len(entries)} consultas" + (f" (selección: {', '.join(ids)})." if ids else "."))
    if estimator is None:  # ejecución real: la identidad del corpus sale de la base realmente usada
        from app.foundation.persistence.database import SessionLocal

        estimator, session_factory = build_estimator(), SessionLocal
    collected, corpus = asyncio.run(
        collect_and_fingerprint(estimator, entries, use_judge=not args.no_judge, session_factory=session_factory)
    )

    if scorer is None:
        from score_ragas_s11 import JUDGE_MODEL

        judge_model = JUDGE_MODEL
    else:
        judge_model = "fake"
    manifest = evaluation_manifest(
        estimator.settings,
        samples=len(collected.samples),
        judge_model=judge_model,
        corpus=corpus,
        selected_ids=ids,
        observed_models=getattr(getattr(estimator, "observed_models", None), "summary", lambda: None)(),
    )

    args.samples_out.write_text(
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
    print(f"Muestras escritas en {args.samples_out}.")
    print(f"Citas colgantes: {collected.dangling_citations} · líneas degraded: {collected.degraded_lines}.")
    if not collected.complete:
        failed = ", ".join(f"{item['id']} ({item['error_type']})" for item in collected.failures)
        print(
            f"ERROR: recolección incompleta, fallaron {len(collected.failures)} consultas: {failed}. No se puntúa.",
            file=sys.stderr,
        )
        return 1
    if args.collect_only:
        return 0

    from score_ragas_s11 import score_samples

    rows = (scorer or score_samples)(collected.samples, METRICS)
    problems = incomplete_scores(collected.samples, rows)
    payload = baseline_payload(collected.samples, rows, collected, judge_model=judge_model, manifest=manifest)
    print(format_table(payload))
    if problems:
        print("ERROR: puntuación incompleta, no se versiona nada:", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1
    if args.write_baseline:
        session11 = manifest["session11"]
        if not (session11["hallucination_gate_enabled"] and session11["augmentation_enabled"]):
            print("AVISO: el gate o la aumentación están deshabilitados; la línea base lo registra en `manifest`.")
        write_baseline(payload)
        print(f"Línea base escrita en {BASELINE_PATH.name} y {REPORT_PATH.name}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
