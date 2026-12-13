"""Estado tipado y decisiones del workflow Session 13 – Refined (B01).

Refined usa un estado propio, independiente del `EstimationState` del grafo secuencial de S13 (SR-D01). Solo contiene
datos serializables (lo que persiste el checkpointer): identificadores, revisiones, nombres, horas y referencias
destiladas. Clientes, conexiones, autorizaciones y observadores nunca entran en el estado.

Identidad de una tarea: el par (módulo, tarea) aprobado en Gate 1, único dentro de la revisión. Cada tarea aprobada
recibe además su posición aprobada y un identificador opaco de rama, derivado del UUID del workflow, la revisión y la
posición (no revela nombres de tareas).

Las decisiones humanas son modelos estrictos discriminados por `gate`: validan forma, claves repetidas, techo de tareas
y campos protegidos ANTES de consumir el interrupt. La revisión de estructura distingue `modules` omitido (aceptar la
propuesta) de una lista vacía explícita (ruta de cero tareas).
"""

from __future__ import annotations

import json
import math
import uuid
from collections.abc import Iterable
from typing import Annotated, Literal, TypedDict

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, field_validator, model_validator

from app.generation.rag.schemas import MAX_TASKS_PER_REQUEST, TaskHoursEstimate

# Techo de tareas aprobadas: el mismo que el servicio de horas por tarea (cada tarea cuesta un embedding y una
# búsqueda). A diferencia de ese servicio, Refined admite explícitamente cero tareas.
MAX_REFINED_TASKS = MAX_TASKS_PER_REQUEST
MAX_MODULES = 30
MAX_TASKS_PER_MODULE = 50

Complexity = Literal["low", "medium", "high"]
ExecutionStatus = Literal["running", "paused", "completed", "failed"]
BusinessOutcome = Literal["validated", "needs_review"]
GateName = Literal["structure_review", "final_review"]

_STRICT = ConfigDict(strict=True, extra="forbid", frozen=True)

# Campos que Gate 2 nunca acepta del operador: los deriva el sistema o proceden de la evidencia.
PROTECTED_REVIEW_FIELDS = frozenset(
    {
        "estimated_hours",
        "derived_hours",
        "reliability",
        "has_match",
        "dispersion",
        "neighbors",
        "references",
        "hours_range",
        "position",
        "branch_id",
        "revision",
        "totals",
        "metrics",
        "status",
        "outcome",
        "scope",
    }
)


class RefinedStateError(ValueError):
    """Invariante del estado violada (colisión de claves, techo, desalineación). Mensaje sin datos sensibles."""


def canonical_workflow_id(value: str | uuid.UUID) -> str:
    """UUID canónico (minúsculas, con guiones) que sirve a la vez de `estimation_id` y `thread_id`."""
    if isinstance(value, uuid.UUID):
        return str(value)
    if not isinstance(value, str):
        raise RefinedStateError("workflow id must be a UUID string")
    try:
        parsed = uuid.UUID(value)
    except ValueError as exc:
        raise RefinedStateError("workflow id must be a UUID") from exc
    if str(parsed) != value.lower():
        # Rechaza formas no canónicas (llaves, URN, sin guiones) para que una misma ejecución tenga un único ID.
        raise RefinedStateError("workflow id must be a canonical UUID")
    return str(parsed)


def new_workflow_id() -> str:
    return str(uuid.uuid4())


def task_key(module: str, task: str) -> str:
    """Clave estable y no ambigua de (módulo, tarea): una lista JSON, de modo que ningún separador pueda colisionar."""
    return json.dumps([module, task], ensure_ascii=False, separators=(",", ":"))


def branch_id_for(workflow_id: str, revision: int, position: int) -> str:
    """Identificador opaco y determinista de la rama de una tarea aprobada (igual en cada replay)."""
    namespace = uuid.UUID(canonical_workflow_id(workflow_id))
    return uuid.uuid5(namespace, f"refined-branch:{revision}:{position}").hex


def _check_unique_keys(pairs: Iterable[tuple[str, str]], what: str) -> None:
    seen: set[str] = set()
    for module, task in pairs:
        key = task_key(module, task)
        if key in seen:
            raise ValueError(f"duplicate (module, task) key in {what}")
        seen.add(key)


# ----------------------------------------------------------------------------------------------------------------
# Estructura aprobada
# ----------------------------------------------------------------------------------------------------------------


class ApprovedTask(BaseModel):
    """Tarea aprobada en Gate 1, con posición en el orden aprobado e identificador opaco de rama."""

    model_config = _STRICT

    module: str = Field(min_length=1, max_length=300)
    task: str = Field(min_length=1, max_length=300)
    description: str | None = Field(default=None, max_length=2000)
    position: StrictInt = Field(ge=0, lt=MAX_REFINED_TASKS)
    branch_id: str = Field(min_length=1, max_length=64)

    @property
    def key(self) -> str:
        return task_key(self.module, self.task)


class StructureTaskEdit(BaseModel):
    model_config = _STRICT

    name: str = Field(min_length=1, max_length=300)
    description: str | None = Field(default=None, max_length=2000)


class StructureModuleEdit(BaseModel):
    model_config = _STRICT

    name: str = Field(min_length=1, max_length=300)
    tasks: list[StructureTaskEdit] = Field(default_factory=list, max_length=MAX_TASKS_PER_MODULE)


def _validate_modules(modules: list[StructureModuleEdit], what: str) -> None:
    total = sum(len(module.tasks) for module in modules)
    if total > MAX_REFINED_TASKS:
        raise ValueError(f"at most {MAX_REFINED_TASKS} tasks")
    _check_unique_keys(((m.name, t.name) for m in modules for t in m.tasks), what)


def approve_structure(workflow_id: str, revision: int, modules: list[StructureModuleEdit]) -> list[ApprovedTask]:
    """Aplana módulos → tareas en el orden recibido, rechaza colisiones y asigna posición y rama. Admite cero tareas."""
    try:
        _validate_modules(modules, "approved structure")
    except ValueError as exc:
        raise RefinedStateError(str(exc)) from exc
    approved: list[ApprovedTask] = []
    for module in modules:
        for task in module.tasks:
            position = len(approved)
            approved.append(
                ApprovedTask(
                    module=module.name,
                    task=task.name,
                    description=task.description,
                    position=position,
                    branch_id=branch_id_for(workflow_id, revision, position),
                )
            )
    return approved


# ----------------------------------------------------------------------------------------------------------------
# Decisiones humanas (discriminadas por gate)
# ----------------------------------------------------------------------------------------------------------------


class StructureDecision(BaseModel):
    """Gate 1. `modules` omitido acepta la propuesta; una lista (incluso vacía) sustituye exactamente la estructura."""

    model_config = _STRICT

    gate: Literal["structure_review"]
    action: Literal["approve", "reject"]
    modules: list[StructureModuleEdit] | None = Field(default=None, max_length=MAX_MODULES)

    @model_validator(mode="after")
    def _coherent(self) -> StructureDecision:
        if "modules" in self.model_fields_set and self.modules is None:
            raise ValueError("modules must be omitted or be a list")
        if self.action == "reject" and self.modules is not None:
            raise ValueError("a rejection cannot carry an edited structure")
        if self.modules is not None:
            _validate_modules(self.modules, "structure decision")
        return self

    @property
    def keeps_proposal(self) -> bool:
        return self.action == "approve" and self.modules is None


class HoursEdit(BaseModel):
    """Horas manuales de una tarea aprobada existente: finitas y no negativas. Ningún otro campo es editable."""

    model_config = ConfigDict(strict=True, extra="forbid", frozen=True, allow_inf_nan=False)

    module: str = Field(min_length=1, max_length=300)
    task: str = Field(min_length=1, max_length=300)
    manual_hours: float = Field(ge=0)

    @field_validator("manual_hours")
    @classmethod
    def _finite(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("manual_hours must be finite")
        return value

    @property
    def key(self) -> str:
        return task_key(self.module, self.task)


class FinalDecision(BaseModel):
    """Gate 2: `validated` decide el resultado, `hours` edita por clave existente y `want_proposal` es opcional."""

    model_config = _STRICT

    gate: Literal["final_review"]
    validated: StrictBool
    hours: list[HoursEdit] = Field(default_factory=list, max_length=MAX_REFINED_TASKS)
    want_proposal: StrictBool = False

    @model_validator(mode="after")
    def _unique(self) -> FinalDecision:
        _check_unique_keys(((edit.module, edit.task) for edit in self.hours), "hours edits")
        return self


GateDecision = Annotated[StructureDecision | FinalDecision, Field(discriminator="gate")]


class _DecisionEnvelope(BaseModel):
    model_config = _STRICT

    decision: GateDecision


def parse_decision(payload: object, expected_gate: GateName) -> StructureDecision | FinalDecision:
    """Valida una decisión para el gate vigente. Lanza `pydantic.ValidationError` (forma) o `RefinedStateError` (gate
    distinto) sin consumir nada: quien llama traduce a 422/409 sin eco del payload."""
    decision = _DecisionEnvelope.model_validate({"decision": payload}).decision
    if decision.gate != expected_gate:
        raise RefinedStateError("decision does not match the pending gate")
    return decision


# ----------------------------------------------------------------------------------------------------------------
# Resultado por rama (lo que escribe cada Send en el reducer)
# ----------------------------------------------------------------------------------------------------------------


class TaskBranchResult(BaseModel):
    """Resultado de una rama: identidad de la tarea, revisión y la estimación derivada (horas, vecinos, rango)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    module: str = Field(min_length=1, max_length=300)
    task: str = Field(min_length=1, max_length=300)
    position: StrictInt = Field(ge=0, lt=MAX_REFINED_TASKS)
    branch_id: str = Field(min_length=1, max_length=64)
    revision: StrictInt = Field(ge=0)
    estimate: TaskHoursEstimate

    @model_validator(mode="after")
    def _estimate_matches_identity(self) -> TaskBranchResult:
        if (self.estimate.module, self.estimate.task) != (self.module, self.task):
            raise ValueError("estimate identity does not match the branch task")
        return self

    @property
    def key(self) -> str:
        return task_key(self.module, self.task)


# ----------------------------------------------------------------------------------------------------------------
# Estado del grafo
# ----------------------------------------------------------------------------------------------------------------


def _merge_task_results(left: dict[str, dict] | None, right: dict[str, dict] | None) -> dict[str, dict]:
    # Import diferido: el reducer vive en su módulo, que importa los modelos de este.
    from app.domain.refined.reducer import merge_task_results

    return merge_task_results(left, right)


class RefinedState(TypedDict, total=False):
    """Estado persistido de Refined. Todos los campos son de último valor salvo `task_results` (reducer por clave).

    Los valores son JSON (dicts de `model_dump(mode="json")`): el checkpointer los serializa sin tipos propios.
    """

    workflow_id: str
    revision: int
    transcript: str
    complexity: Complexity | None
    brief: dict | None
    proposed_modules: list[dict]  # StructureModuleEdit
    structure_decision: dict | None  # StructureDecision
    approved_tasks: list[dict]  # ApprovedTask, en orden aprobado
    task_options: dict | None  # TaskHoursOptions: snapshot efectivo de las ramas, el join y la recuperación (B03)
    task_results: Annotated[dict[str, dict], _merge_task_results]  # task_key -> TaskBranchResult
    recovery: dict | None  # resumen saneado de la recuperación del join (estado, recuentos, causa; sin contenido)
    review_tasks: list[dict]  # ReviewTask, en orden aprobado
    review_metrics: dict | None  # ReviewMetrics de la revisión vigente (recalculado tras cada override)
    reliability_report: dict | None  # ReliabilityReport determinista de la revisión vigente (B04)
    analysis: dict | None  # narrativa del Analysis Agent: estado, revisión y texto solo si se aceptó (B04)
    proposal: dict | None  # resultado del nodo de propuesta: estado saneado y propuesta confirmada (B04)
    final_decision: dict | None  # FinalDecision
    execution_status: ExecutionStatus
    outcome: BusinessOutcome | None


ACCUMULATED_FIELDS = frozenset({"task_results"})
LAST_VALUE_FIELDS = frozenset(RefinedState.__annotations__) - ACCUMULATED_FIELDS
