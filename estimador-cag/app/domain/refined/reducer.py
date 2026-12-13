"""Reducer idempotente de resultados por tarea y consolidación en orden aprobado (B01, AC07).

`merge_task_results` es la unión de un semirretículo por clave (módulo, tarea), de modo que el estado final no depende
del orden de llegada ni de cómo LangGraph agrupe las actualizaciones (idempotente, conmutativo y asociativo):

* Gana la revisión mayor. Un resultado de una revisión superada se descarta sin alterar el vigente.
* Dentro de la misma revisión, dos entradas con contenido canónico idéntico son la misma (replay idempotente).
* Dentro de la misma revisión, dos entradas divergentes (misma rama con otro contenido, u otra rama con la misma clave)
  son un conflicto ambiguo. No gana ninguna: la clave queda marcada como `TaskResultConflict`, marca que solo supera una
  revisión posterior. `consolidate` rechaza la marca, así que el rechazo tampoco depende del orden de llegada.

Las entradas mal formadas o guardadas bajo una clave ajena se rechazan de inmediato: son errores de forma de una
actualización concreta, no conflictos entre actualizaciones.

`consolidate` recompone la lista en el orden aprobado y exige correspondencia exacta (ni faltantes, ni sobrantes, ni
conflictos, ni revisión, rama o posición distintas). Con cero tareas aprobadas devuelve una lista vacía.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt

from app.domain.refined.state import ApprovedTask, RefinedStateError, TaskBranchResult, task_key
from app.generation.rag.schemas import TaskHoursEstimate


class TaskResultConflict(BaseModel):
    """Marca serializable de resultados divergentes para una clave en una revisión. No contiene los valores en pugna."""

    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)

    conflict: Literal[True] = True
    module: str = Field(min_length=1, max_length=300)
    task: str = Field(min_length=1, max_length=300)
    revision: StrictInt = Field(ge=0)

    @property
    def key(self) -> str:
        return task_key(self.module, self.task)


_Entry = TaskBranchResult | TaskResultConflict


def _parse_entry(key: str, raw: Mapping) -> _Entry:
    entry: _Entry = (
        TaskResultConflict.model_validate(raw) if raw.get("conflict") is True else TaskBranchResult.model_validate(raw)
    )
    if entry.key != key:
        raise RefinedStateError("task result stored under a foreign key")
    return entry


def _canonical(entry: _Entry) -> str:
    return json.dumps(entry.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))


def _join(a: _Entry, b: _Entry) -> _Entry:
    if a.revision != b.revision:
        return a if a.revision > b.revision else b
    if isinstance(a, TaskResultConflict):
        return a
    if isinstance(b, TaskResultConflict):
        return b
    if _canonical(a) == _canonical(b):
        return a
    return TaskResultConflict(module=a.module, task=a.task, revision=a.revision)


def task_result_update(*results: TaskBranchResult) -> dict[str, dict]:
    """Actualización parcial para el canal `task_results` (lo que devuelve una rama)."""
    update: dict[str, dict] = {}
    for result in results:
        if result.key in update:
            raise RefinedStateError("duplicate task key in a single update")
        update[result.key] = result.model_dump(mode="json")
    return update


def merge_task_results(left: Mapping[str, dict] | None, right: Mapping[str, dict] | None) -> dict[str, dict]:
    merged: dict[str, _Entry] = {key: _parse_entry(key, raw) for key, raw in (left or {}).items()}
    for key, raw in (right or {}).items():
        incoming = _parse_entry(key, raw)
        current = merged.get(key)
        merged[key] = incoming if current is None else _join(current, incoming)
    # Orden de claves canónico: también la serialización del estado es independiente del orden de llegada.
    return {key: merged[key].model_dump(mode="json") for key in sorted(merged)}


def consolidate(
    approved: Sequence[ApprovedTask], results: Mapping[str, dict] | None, *, revision: int
) -> list[TaskHoursEstimate]:
    """Estimaciones en orden aprobado. Lanza `RefinedStateError` ante cualquier desalineación o conflicto."""
    stored = dict(results or {})
    expected = {task.key for task in approved}
    if len(expected) != len(approved):
        raise RefinedStateError("approved structure has duplicate keys")
    if set(stored) - expected:
        raise RefinedStateError("results contain tasks outside the approved structure")
    consolidated: list[TaskHoursEstimate] = []
    for task in approved:
        raw = stored.get(task.key)
        if raw is None:
            raise RefinedStateError("missing result for an approved task")
        entry = _parse_entry(task.key, raw)
        if entry.revision != revision:
            raise RefinedStateError("result does not belong to the approved revision")
        if isinstance(entry, TaskResultConflict):
            raise RefinedStateError("conflicting results for an approved task")
        if entry.branch_id != task.branch_id or entry.position != task.position:
            raise RefinedStateError("result does not belong to the approved revision")
        consolidated.append(entry.estimate)
    return consolidated
