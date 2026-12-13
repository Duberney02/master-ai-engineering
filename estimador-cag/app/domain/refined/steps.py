"""Pasos inyectables del fan-out y la recuperación de Refined (B03, SR-D04, SR-D05, SR-D07).

El composition root (B05) los construye con el estimador y el conductor de la aplicación; el grafo solo ve callables.

* `make_resolve_options_step` fija una vez la configuración efectiva (overrides de runtime incluidos), con el destino
  de la síntesis congelado aunque no tenga modelo propio (A01-R2 H05).
* `make_estimate_task_step` reutiliza `TaskHoursEstimator.estimate_task`, la misma operación por tarea de
  `estimate_all` (búsqueda, reranking y síntesis), con el snapshot de la rama.
* `make_recovery_step` reutiliza la fase posterior a la estimación del conductor histórico sobre el resultado del
  join (`recover_consolidated`: sin `estimate_all`, continuación local con `store=False`). Una configuración o
  continuación imposible y una desalineación fallan cerradas, sin despacho, con un `RefinedFailure` saneado.
"""

from __future__ import annotations

from collections.abc import Sequence

from app.domain.refined.graph import EstimateTaskStep, RecoverStep, RefinedFailure, ResolveOptionsStep
from app.domain.refined.state import ApprovedTask
from app.domain.task_recovery import RecoveryConsistencyError, RecoveryOutcome, TaskRecoveryConductor
from app.generation.agentic.estimation_agent import AgentConfigurationError, StatefulAuthorization
from app.generation.rag.schemas import TaskHoursEstimate, TaskHoursModuleInput, TaskHoursResult, TaskHoursTaskInput
from app.generation.rag.task_hours import TaskHoursEstimator, TaskHoursOptions


def make_resolve_options_step(estimator: TaskHoursEstimator) -> ResolveOptionsStep:
    async def resolve() -> TaskHoursOptions:
        return await estimator.resolve_options(pin_synthesis=True)

    return resolve


def make_estimate_task_step(estimator: TaskHoursEstimator) -> EstimateTaskStep:
    async def estimate(task: ApprovedTask, options: TaskHoursOptions) -> TaskHoursEstimate:
        return await estimator.estimate_task(task.module, task.task, task.description, options)

    return estimate


def approved_modules(approved: Sequence[ApprovedTask]) -> list[TaskHoursModuleInput]:
    """Módulos en orden aprobado. Un módulo que reaparece tras otro abre un grupo nuevo: conserva el orden plano."""
    modules: list[TaskHoursModuleInput] = []
    for task in sorted(approved, key=lambda item: item.position):
        entry = TaskHoursTaskInput(name=task.task, description=task.description)
        if modules and modules[-1].name == task.module:
            modules[-1].tasks.append(entry)
        else:
            modules.append(TaskHoursModuleInput(name=task.module, tasks=[entry]))
    return modules


def make_recovery_step(conductor: TaskRecoveryConductor, authorization: StatefulAuthorization | None) -> RecoverStep:
    async def recover(
        approved: Sequence[ApprovedTask], initial: TaskHoursResult, options: TaskHoursOptions
    ) -> RecoveryOutcome:
        try:
            return await conductor.recover_consolidated(
                approved_modules(approved), initial, options, authorization=authorization
            )
        except RecoveryConsistencyError as exc:
            raise RefinedFailure("recovery_misaligned") from exc
        except AgentConfigurationError as exc:
            # Sin autorización, modelo o precio, o continuación local no garantizada: cero despachos.
            raise RefinedFailure("recovery_blocked") from exc

    return recover
