"""ReliabilityReport determinista, Analysis Agent y reconciliación tras Gate 2 (B04, R07, SR-D06, SR-D10).

* `build_reliability_report` deriva en Python todos los indicadores: ratio respaldado, confianza, totales, falta de
  análogo, contradicción (`hours_range`) y fiabilidad inferior a 0,35 (umbral ESTRICTO: 0,35 exacto no la activa).
  Con cero tareas el ratio vale 0. Cada tarea proyecta por separado si tiene análogo (`has_analog`) y de dónde procede
  su cifra final (`hours_source`): una tarea con análogo editada a mano conserva su evidencia y su procedencia es
  `manual`.
* El Analysis Agent (LLM, salida estructurada) solo PRIORIZA los puntos débiles ya calculados (A01-R1). Su esquema
  no admite texto libre ni campos numéricos: cada nota es una referencia tipada (posición y señal existentes) con una
  acción y una prioridad de conjuntos cerrados. Una referencia inexistente, repetida o una acción incompatible con la
  señal descarta la narrativa completa (`rejected`). Cifras, indicadores y nombres se renderizan en código desde el
  informe (`render_analysis`), así que el agente no puede atribuir una cifra a otra tarea ni escribirla con palabras.
* `reconcile_final_review` aplica las horas manuales de Gate 2 sobre las filas confirmadas, recalcula indicadores y
  totales, rechaza totales no finitos (p. ej. dos ediciones de 1e308) y reconstruye el informe de la revisión final.
  La narrativa previa se invalida (`stale / input_changed`) si cambió cualquier dato que recibió el agente (huella del
  informe sin la revisión), sin llamadas adicionales.

Ningún error conserva texto del proveedor, de la transcripción ni del payload.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Awaitable, Callable, Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt

from app.domain.refined.review import (
    LOW_RELIABILITY_THRESHOLD,
    HoursSource,
    ReviewMetrics,
    ReviewTask,
    apply_hours_edits,
    compute_metrics,
)
from app.domain.refined.state import HoursEdit, RefinedStateError
from app.foundation.llm.lifecycle import ModelUnavailable
from app.foundation.llm.structured import Generator, generate_structured
from app.foundation.prompts.loader import render_rag_template

_ANALYSIS_MAX_TOKENS = 1500

WeakSignal = Literal["no_match", "contradiction", "low_reliability"]
NarrativeStatus = Literal["not_configured", "not_needed", "accepted", "rejected", "unavailable", "stale"]


class TaskProvenance(BaseModel):
    """Procedencia de una tarea en el informe: evidencia (análogo) y origen de la cifra final, por separado."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    position: StrictInt = Field(ge=0)
    module: str
    task: str
    has_analog: bool
    hours_source: HoursSource
    effective_hours: float | None
    reliability: float | None
    reference_ids: list[int] = Field(default_factory=list)


class WeakPoint(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    position: StrictInt = Field(ge=0)
    module: str
    task: str
    signals: list[WeakSignal]


class ReliabilityReport(BaseModel):
    """Informe determinista de una revisión. Ninguna cifra procede del LLM."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    revision: StrictInt = Field(ge=0)
    threshold: float = LOW_RELIABILITY_THRESHOLD
    metrics: ReviewMetrics
    tasks: list[TaskProvenance]
    weak_points: list[WeakPoint]


def _check_finite(metrics: ReviewMetrics, rows: Sequence[ReviewTask]) -> None:
    values = [value for value in metrics.model_dump().values() if isinstance(value, float)]
    values += [row.effective_hours for row in rows if row.effective_hours is not None]
    if not all(math.isfinite(value) for value in values):
        raise RefinedStateError("review totals must be finite")


def _signals(row: ReviewTask) -> list[WeakSignal]:
    signals: list[WeakSignal] = []
    if not row.has_match:
        signals.append("no_match")
    if row.hours_range is not None:
        signals.append("contradiction")
    if row.low_reliability:
        signals.append("low_reliability")
    return signals


def build_reliability_report(rows: Sequence[ReviewTask], *, revision: int) -> ReliabilityReport:
    """Informe de la revisión en orden aprobado. Lanza `RefinedStateError` ante totales no finitos."""
    metrics = compute_metrics(rows)
    _check_finite(metrics, rows)
    ordered = sorted(rows, key=lambda row: row.position)
    return ReliabilityReport(
        revision=revision,
        metrics=metrics,
        tasks=[
            TaskProvenance(
                position=row.position,
                module=row.module,
                task=row.task,
                has_analog=row.has_match,
                hours_source=row.hours_source,
                effective_hours=row.effective_hours,
                reliability=row.reliability,
                reference_ids=[ref.source_id for ref in row.references],
            )
            for row in ordered
        ],
        weak_points=[
            WeakPoint(position=row.position, module=row.module, task=row.task, signals=signals)
            for row in ordered
            if (signals := _signals(row))
        ],
    )


# ----------------------------------------------------------------------------------------------------------------
# Analysis Agent: referencias tipadas, sin texto libre (A01-R1)
# ----------------------------------------------------------------------------------------------------------------

AnalysisAction = Literal["review_references", "add_manual_estimate", "confirm_scope", "seek_more_evidence"]
AnalysisPriority = Literal["high", "medium", "low"]

# Acciones admitidas por señal: una recomendación que no encaja con el dato (p. ej. revisar referencias de una tarea
# sin análogo) es una atribución falsa y descarta la narrativa.
_ACTIONS_BY_SIGNAL: dict[str, frozenset[str]] = {
    "no_match": frozenset({"add_manual_estimate", "confirm_scope", "seek_more_evidence"}),
    "contradiction": frozenset({"review_references", "add_manual_estimate", "seek_more_evidence"}),
    "low_reliability": frozenset({"review_references", "add_manual_estimate", "seek_more_evidence"}),
}
_ACTION_TEXT = {
    "review_references": "revisar las referencias históricas",
    "add_manual_estimate": "aportar una estimación manual",
    "confirm_scope": "confirmar el alcance de la tarea",
    "seek_more_evidence": "buscar más evidencia comparable",
}
_PRIORITY_TEXT = {"high": "Prioridad alta", "medium": "Prioridad media", "low": "Prioridad baja"}


def format_number(value: float | int | None) -> str:
    """Formato determinista de una cifra autorizada (coma decimal, hasta dos decimales)."""
    if value is None:
        return "sin cifra"
    text = f"{float(value):.2f}".rstrip("0").rstrip(".")
    return text.replace(".", ",")


class WeakPointNote(BaseModel):
    """Referencia tipada a una señal concreta de un punto débil del informe, con acción y prioridad cerradas."""

    model_config = ConfigDict(extra="forbid")

    position: StrictInt = Field(ge=0)
    signal: WeakSignal
    action: AnalysisAction
    priority: AnalysisPriority


class AnalysisNarrative(BaseModel):
    """Salida estructurada del Analysis Agent: solo referencias tipadas. No admite texto libre ni campos numéricos;
    cifras, indicadores y nombres se renderizan en código desde el informe."""

    model_config = ConfigDict(extra="forbid")

    weak_point_notes: list[WeakPointNote] = Field(min_length=1, max_length=150)


AnalyzeStep = Callable[[ReliabilityReport], Awaitable[AnalysisNarrative]]


class RefinedAnalysisError(RuntimeError):
    """Fallo saneado del Analysis Agent. `kind` sin contenido."""

    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


def verify_narrative(narrative: AnalysisNarrative, report: ReliabilityReport) -> str | None:
    """Motivo de rechazo (`unknown_weak_point`, `duplicate_note`, `action_mismatch`) o `None` si cada referencia
    apunta a una señal existente de su posición y la acción es compatible con ella."""
    signals = {(point.position, signal) for point in report.weak_points for signal in point.signals}
    keys = [(note.position, note.signal) for note in narrative.weak_point_notes]
    if set(keys) - signals:
        return "unknown_weak_point"
    if len(set(keys)) != len(keys):
        return "duplicate_note"
    if any(note.action not in _ACTIONS_BY_SIGNAL[note.signal] for note in narrative.weak_point_notes):
        return "action_mismatch"
    return None


def _signal_fact(signal: str, task: TaskProvenance, report: ReliabilityReport) -> str:
    if signal == "no_match":
        return "sin análogo histórico"
    if signal == "contradiction":
        return "referencias con horas contradictorias"
    return f"fiabilidad {format_number(task.reliability)} inferior al umbral {format_number(report.threshold)}"


def render_analysis(narrative: AnalysisNarrative, report: ReliabilityReport) -> dict:
    """Texto del análisis renderizado en código: resumen desde las métricas y una línea por referencia tipada con la
    tarea, la cifra de su señal y la acción. Exige una narrativa ya verificada contra `report`."""
    metrics = report.metrics
    summary = (
        f"{metrics.backed_count} de {metrics.task_count} tareas con análogo histórico "
        f"(ratio {format_number(metrics.backed_ratio)}, confianza {format_number(metrics.confidence)}). "
        f"Total {format_number(metrics.total_hours)} h: {format_number(metrics.derived_total_hours)} h derivadas y "
        f"{format_number(metrics.manual_total_hours)} h manuales; {metrics.unestimated_count} sin estimar."
    )
    by_position = {task.position: task for task in report.tasks}
    notes = []
    for note in narrative.weak_point_notes:
        task = by_position[note.position]
        notes.append(
            {
                "position": note.position,
                "text": (
                    f"{_PRIORITY_TEXT[note.priority]} · {task.module} / {task.task}: "
                    f"{_signal_fact(note.signal, task, report)}. Acción: {_ACTION_TEXT[note.action]}."
                ),
            }
        )
    return {"summary": summary, "notes": notes}


def analysis_input_sha256(report: ReliabilityReport) -> str:
    """Huella de los datos que recibe el Analysis Agent, sin el número de revisión (cambia en cada gate)."""
    canonical = json.dumps(report.model_dump(mode="json", exclude={"revision"}), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def analysis_record(narrative: AnalysisNarrative | None, report: ReliabilityReport, status: NarrativeStatus) -> dict:
    """Registro persistible: solo se guardan referencias tipadas y su renderizado si se aceptó."""
    record: dict = {"status": status, "revision": report.revision}
    if narrative is not None and status == "accepted":
        record["narrative"] = narrative.model_dump(mode="json")
        record["rendered"] = render_analysis(narrative, report)
        record["input_sha256"] = analysis_input_sha256(report)
    return record


async def run_analysis(analyze: AnalyzeStep | None, report: ReliabilityReport) -> dict:
    """Ejecuta el agente solo si hay puntos débiles. F10 (`ModelUnavailable`) se propaga sin sustituir el modelo; un
    fallo saneado del agente deja el informe determinista y marca la narrativa como `unavailable`."""
    if analyze is None:
        return analysis_record(None, report, "not_configured")
    if not report.weak_points:
        return analysis_record(None, report, "not_needed")
    try:
        narrative = await analyze(report)
    except ModelUnavailable:
        raise
    except RefinedAnalysisError as exc:
        return {**analysis_record(None, report, "unavailable"), "reason": exc.kind}
    reason = verify_narrative(narrative, report)
    if reason is not None:
        return {**analysis_record(None, report, "rejected"), "reason": reason}
    return analysis_record(narrative, report, "accepted")


def build_analysis_messages(report: ReliabilityReport) -> list[dict[str, str]]:
    data = json.dumps(report.model_dump(mode="json"), ensure_ascii=False, sort_keys=True)
    system = render_rag_template("refined_analysis", "system", {})
    user = render_rag_template("refined_analysis", "user", {"report": data})
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def make_analysis_step(generate: Generator, model: str | None = None) -> AnalyzeStep:
    async def analyze(report: ReliabilityReport) -> AnalysisNarrative:
        options: dict = {"max_tokens": _ANALYSIS_MAX_TOKENS}
        if model:
            options["model"] = model
        try:
            narrative, _ = await generate_structured(
                generate, build_analysis_messages(report), AnalysisNarrative, **options
            )
        except ModelUnavailable:
            raise
        except Exception as exc:
            raise RefinedAnalysisError("analysis_failed") from exc
        return narrative

    return analyze


# ----------------------------------------------------------------------------------------------------------------
# Reconciliación tras Gate 2
# ----------------------------------------------------------------------------------------------------------------


class Reconciliation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    rows: list[ReviewTask]
    report: ReliabilityReport


def reconcile_final_review(rows: Sequence[ReviewTask], edits: Sequence[HoursEdit], *, revision: int) -> Reconciliation:
    """Horas manuales sobre claves aprobadas, indicadores recalculados e informe de la revisión final. Lanza
    `RefinedStateError` (sin consumir el gate) ante una clave desconocida o repetida o un total no finito."""
    edited = apply_hours_edits(rows, edits)
    return Reconciliation(rows=edited, report=build_reliability_report(edited, revision=revision))


def reconcile_analysis(previous: dict | None, report: ReliabilityReport) -> dict | None:
    """Invalida conservadoramente la narrativa aceptada si cambió cualquier dato que recibió el agente (huella del
    informe sin la revisión): pasa a `stale` y se excluye. Sin cambios se conserva y se vuelve a renderizar con la
    revisión final. Nunca vuelve a llamar al agente."""
    if not previous or previous.get("status") != "accepted":
        return {**previous, "revision": report.revision} if previous else None
    if previous.get("input_sha256") != analysis_input_sha256(report):
        return {**analysis_record(None, report, "stale"), "reason": "input_changed"}
    narrative = AnalysisNarrative.model_validate(previous["narrative"])
    if verify_narrative(narrative, report) is not None:
        return {**analysis_record(None, report, "stale"), "reason": "input_changed"}
    return analysis_record(narrative, report, "accepted")
