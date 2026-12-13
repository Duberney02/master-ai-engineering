"""Filas de revisión: horas derivadas, horas manuales y referencias separadas (B01, SR-D10, R07).

Cada tarea conserva la estimación derivada de la evidencia (horas, fiabilidad, vecinos, rango) y, aparte, las horas
manuales que aporte el operador en Gate 2. El valor efectivo es el manual si existe y, si no, el derivado; su
procedencia (`manual`, `derived` o `none`) se proyecta explícitamente. Una edición manual NUNCA altera la evidencia:
`has_match` y las referencias se mantienen, de modo que el ratio respaldado no sube por una edición y una tarea con
análogo editada a mano se distingue de una cuya cifra procede del análogo.

Los indicadores se calculan en código y son deterministas; con cero tareas el ratio y la confianza valen 0.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, computed_field

from app.domain.refined.state import ApprovedTask, HoursEdit, RefinedStateError, task_key
from app.generation.rag.schemas import HoursRange, TaskHoursEstimate, TaskNeighbor

# Umbral ESTRICTO de fiabilidad baja: el valor exacto 0,35 no activa la señal.
LOW_RELIABILITY_THRESHOLD = 0.35

HoursSource = Literal["manual", "derived", "none"]


class ReviewTask(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    module: str
    task: str
    position: StrictInt = Field(ge=0)
    derived_hours: float | None = Field(default=None, ge=0)
    manual_hours: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    has_match: bool
    reliability: float | None = Field(default=None, ge=0, le=1)
    hours_range: HoursRange | None = None
    references: list[TaskNeighbor] = Field(default_factory=list)

    @property
    def key(self) -> str:
        return task_key(self.module, self.task)

    @computed_field
    @property
    def effective_hours(self) -> float | None:
        return self.manual_hours if self.manual_hours is not None else self.derived_hours

    @computed_field
    @property
    def hours_source(self) -> HoursSource:
        if self.manual_hours is not None:
            return "manual"
        return "derived" if self.derived_hours is not None else "none"

    @property
    def low_reliability(self) -> bool:
        return self.has_match and self.reliability is not None and self.reliability < LOW_RELIABILITY_THRESHOLD


class ReviewMetrics(BaseModel):
    """Indicadores cuantitativos deterministas de la revisión."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    task_count: int
    backed_count: int  # tareas con análogo (`has_match`), independientemente de la edición manual
    backed_ratio: float  # backed_count / task_count; 0 con cero tareas
    derived_effective_count: int  # tareas cuya cifra final procede del análogo (sin override)
    manual_count: int
    no_match_count: int
    unestimated_count: int  # sin cifra efectiva (sin análogo ni horas manuales)
    contradiction_count: int  # tareas con `hours_range`
    low_reliability_count: int  # fiabilidad < 0,35 (estricto)
    confidence: float  # media de la fiabilidad de las tareas respaldadas; 0 si no hay ninguna
    derived_total_hours: float  # suma de las cifras efectivas de origen derivado
    manual_total_hours: float  # suma de las horas manuales
    total_hours: float  # derived_total_hours + manual_total_hours


def build_review(approved: Sequence[ApprovedTask], estimates: Sequence[TaskHoursEstimate]) -> list[ReviewTask]:
    """Filas de revisión en orden aprobado a partir de las estimaciones consolidadas (misma longitud y claves)."""
    if len(approved) != len(estimates):
        raise RefinedStateError("estimates do not match the approved structure")
    rows: list[ReviewTask] = []
    for task, estimate in zip(approved, estimates, strict=True):
        if task_key(estimate.module, estimate.task) != task.key:
            raise RefinedStateError("estimates do not match the approved order")
        rows.append(
            ReviewTask(
                module=task.module,
                task=task.task,
                position=task.position,
                derived_hours=estimate.estimated_hours if estimate.has_match else None,
                has_match=estimate.has_match,
                reliability=estimate.reliability if estimate.has_match else None,
                hours_range=estimate.hours_range,
                references=list(estimate.neighbors),
            )
        )
    return rows


def apply_hours_edits(rows: Sequence[ReviewTask], edits: Sequence[HoursEdit]) -> list[ReviewTask]:
    """Aplica horas manuales por clave existente sin tocar evidencia ni horas derivadas. Clave desconocida o repetida:
    `RefinedStateError` (el gate no se consume)."""
    by_key = {edit.key: edit for edit in edits}
    if len(by_key) != len(edits):
        raise RefinedStateError("duplicate (module, task) key in hours edits")
    known = {row.key for row in rows}
    if set(by_key) - known:
        raise RefinedStateError("hours edit for a task outside the approved structure")
    return [
        row.model_copy(update={"manual_hours": by_key[row.key].manual_hours}) if row.key in by_key else row
        for row in rows
    ]


def compute_metrics(rows: Sequence[ReviewTask]) -> ReviewMetrics:
    count = len(rows)
    backed = [row for row in rows if row.has_match]
    reliabilities = [row.reliability for row in backed if row.reliability is not None]
    derived_total = sum(row.derived_hours for row in rows if row.hours_source == "derived" and row.derived_hours)
    manual_total = sum(row.manual_hours for row in rows if row.manual_hours is not None)
    return ReviewMetrics(
        task_count=count,
        backed_count=len(backed),
        backed_ratio=round(len(backed) / count, 3) if count else 0.0,
        derived_effective_count=sum(1 for row in rows if row.hours_source == "derived"),
        manual_count=sum(1 for row in rows if row.hours_source == "manual"),
        no_match_count=count - len(backed),
        unestimated_count=sum(1 for row in rows if row.hours_source == "none"),
        contradiction_count=sum(1 for row in rows if row.hours_range is not None),
        low_reliability_count=sum(1 for row in rows if row.low_reliability),
        confidence=round(sum(reliabilities) / len(reliabilities), 3) if reliabilities else 0.0,
        derived_total_hours=round(derived_total, 1),
        manual_total_hours=round(manual_total, 1),
        total_hours=round(derived_total + manual_total, 1),
    )
