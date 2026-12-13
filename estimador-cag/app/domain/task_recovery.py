"""Selective Agent Task Recovery conductor (Session 12 refined).

The ONE place where `rag` (the deterministic per-task estimator, `weighted_consensus`, the retriever) and `agentic` (the
recovery agent) meet, as `ARCHITECTURE.md` requires. Flow:

1. `TaskHoursEstimator.estimate_all` (unchanged) gives the initial per-task result.
2. Candidates are ONLY the tasks with `has_match=false` (never by low reliability or contradictions).
3. No candidates: the initial result is returned as is; the agent and the provider are not touched.
4. With candidates, the Recovery Agent searches `historical_task` with the SAME effective parameters as the initial pass
   (`task_hours_top_k`, `task_hours_distance_threshold`, search mode and rerank, overrides included) and derives hours
   by `source_id`; Python computes them with `weighted_consensus`.
5. Atomic consolidation: derivations are applied ONLY if the run ended `completed` and every invariant holds. Any other
   ending (limits, timeout, errors, refusal...) discards all partial recoveries and keeps the initial result, with the
   cause and an explicit "not satisfactory" status in the internal evidence (never presented as an agent success).
   Cancellation propagates: it is never turned into a successful response with the initial result.

Not connected to endpoints or to the adaptive conductor. The public `TaskHoursResult` contract is unchanged; the
evidence is internal.

Session 13 – Refined reuses the post-estimation phase (steps 2-5) through `recover_consolidated`: the fan-in supplies
the complete initial result (no `estimate_all`), its identity, order and cardinality are checked before selecting, and
the agent runs in its local continuation mode (`store=False`, no `previous_response_id`). The historical `recover`
keeps its initial pass, authorization and behaviour.
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Literal

import structlog

from app.config import Settings
from app.foundation.llm.responses import ResponsesClient
from app.foundation.llm.runtime_config import RetrievalToggles, RuntimeRetrievalConfig
from app.generation.agentic.agent_trace import AgentTrace
from app.generation.agentic.estimation_agent import StatefulAuthorization
from app.generation.agentic.estimation_tools import ReferenceSearchError, SearchOutcome, SearchSpec
from app.generation.agentic.reference_ledger import ReferenceHit
from app.generation.agentic.task_recovery_agent import ContinuationMode, RecoveryRunResult, TaskRecoveryAgent
from app.generation.agentic.task_recovery_tools import HISTORICAL_TASK_CHUNK_TYPE, RecoveryTask, TaskDerivation
from app.generation.rag.errors import RagError
from app.generation.rag.retriever import NO_VECTOR_DISTANCE, ChunkRetriever, RetrievalFilters
from app.generation.rag.schemas import (
    TaskHoursEstimate,
    TaskHoursModuleInput,
    TaskHoursResult,
    TaskHoursTaskInput,
    TaskNeighbor,
)
from app.generation.rag.task_hours import TaskHoursEstimator, TaskHoursOptions, weighted_consensus

logger = structlog.get_logger(__name__)

RecoveryStatus = Literal["not_needed", "applied", "not_applied_unsatisfactory"]


class RecoveryConsistencyError(Exception):
    """A consolidation invariant failed. Sanitized: carries a kind only, never content."""


class TaskReferenceSearcher:
    """`search_task_references` backend: the same `ChunkRetriever` and the effective parameters of the initial pass.

    The agent can only reformulate the query: top_k, distance threshold, search mode, reranking and filters are fixed by
    the toggles the conductor resolved for the initial pass, and the only filter is `chunk_type=historical_task`.
    """

    def __init__(self, retriever: ChunkRetriever, toggles: RetrievalToggles | TaskHoursOptions) -> None:
        self._retriever = retriever
        self._toggles = toggles

    async def search(self, spec: SearchSpec) -> SearchOutcome:
        toggles = self._toggles
        top_k, threshold = toggles.task_hours_top_k, toggles.task_hours_distance_threshold
        try:
            result = await self._retriever.search(
                spec.query,
                top_k=top_k,
                distance_threshold=threshold,
                filters=RetrievalFilters(chunk_types=[HISTORICAL_TASK_CHUNK_TYPE]),
                search_mode=toggles.search_mode,
                rerank=toggles.rerank,
                rerank_top_n=top_k,
            )
        except RagError:
            raise ReferenceSearchError("reference search failed") from None
        hits: list[ReferenceHit] = []
        other_granularity = no_hours = 0
        for chunk in result.chunks:
            if chunk.chunk_type != HISTORICAL_TASK_CHUNK_TYPE or chunk.collection != "budget":
                other_granularity += 1
                continue
            if chunk.estimated_hours is None:  # same hours source as the initial pass (`estimate_from_chunks`)
                no_hours += 1
                continue
            hits.append(
                ReferenceHit(
                    source_id=chunk.id,
                    hours=float(chunk.estimated_hours),
                    budget_id=chunk.budget_id,
                    document_id=chunk.document_id,
                    sector=chunk.sector,
                    project_year=chunk.project_year,
                    distance=chunk.distance,
                    # The retriever marks lexical-only hits with the sentinel distance.
                    has_vector_distance=chunk.distance != NO_VECTOR_DISTANCE,
                    relevance_score=chunk.relevance_score,
                    content=chunk.content,
                    component_label=None,  # tasks are never merged by historical component label
                )
            )
        applied = {
            "chunk_types": [HISTORICAL_TASK_CHUNK_TYPE],
            "search_mode": toggles.search_mode,
            "rerank": toggles.rerank,
            "top_k": top_k,
            "distance_threshold": threshold,
            "same_as_initial_pass": True,
        }
        return SearchOutcome(
            hits=tuple(hits),
            applied=applied,
            retrieved=len(result.chunks),
            excluded_without_usable_hours=no_hours,
            excluded_other_granularity=other_granularity,
        )


# --- evidence (internal; the public TaskHoursResult does not change) --------------------------------------------


@dataclass(frozen=True)
class TaskEvidence:
    task_id: str
    module: str
    task: str
    # computed: the agent derived hours (diagnostic); accepted: the derivation entered the result (only when applied).
    searched: bool
    derivation: dict | None
    accepted: bool
    outcome: Literal["recovered", "unresolved", "not_applied"]
    references: tuple[int, ...] = ()


@dataclass
class RecoveryEvidence:
    status: RecoveryStatus
    selected: tuple[dict, ...]
    agent_invoked: bool
    stopped_reason: str | None = None
    error_kind: str | None = None
    applied: bool = False
    per_task: tuple[TaskEvidence, ...] = ()
    computed_derivations: tuple[str, ...] = ()
    accepted_recoveries: tuple[str, ...] = ()
    usage: dict = field(default_factory=dict)
    model: str | None = None
    store: bool | None = None
    trace: AgentTrace | None = None


@dataclass
class RecoveryOutcome:
    result: TaskHoursResult
    evidence: RecoveryEvidence


# --- pure consolidation ------------------------------------------------------------------------------------------


def select_candidates(initial: TaskHoursResult) -> list[int]:
    """Indexes of the tasks to recover: exclusively `has_match=false`."""
    return [index for index, estimate in enumerate(initial.tasks) if not estimate.has_match]


def _recompute(derivation: TaskDerivation, run: RecoveryRunResult) -> TaskHoursEstimate | None:
    """Rebuild the recovered fields from the run's canonical evidence; never trust the tool's own output."""
    pairs: list[tuple[float, float]] = []
    neighbors: list[TaskNeighbor] = []
    for n in derivation.neighbors:
        entry = run.ledger.get(n.source_id)
        distance = run.distances.get((derivation.task_id, n.source_id))
        if (
            entry is None
            or distance is None
            or not math.isfinite(distance)
            or entry.hours != n.estimated_hours
            or distance != n.distance
        ):
            raise RecoveryConsistencyError("evidence_mismatch")
        pairs.append((entry.hours, distance))
        neighbors.append(
            TaskNeighbor(
                source_id=n.source_id, budget_id=entry.budget_id, estimated_hours=entry.hours, distance=distance
            )
        )
    if not pairs:
        raise RecoveryConsistencyError("empty_derivation")
    consensus = weighted_consensus(pairs)
    if (consensus.hours, consensus.reliability, consensus.dispersion) != (
        derivation.estimated_hours,
        derivation.reliability,
        derivation.dispersion,
    ):
        raise RecoveryConsistencyError("numeric_mismatch")
    return TaskHoursEstimate(
        module="",
        task="",
        estimated_hours=consensus.hours,
        reliability=consensus.reliability,
        has_match=True,
        dispersion=consensus.dispersion,
        neighbors=neighbors,
        hours_range=None,
    )


def merge(
    initial: TaskHoursResult,
    index_by_task_id: dict[str, int],
    derivations: dict[str, TaskDerivation],
    run: RecoveryRunResult,
) -> TaskHoursResult:
    """New result with the same tasks in the same order. Only selected tasks with a verified derivation change."""
    tasks = list(initial.tasks)
    for task_id, derivation in derivations.items():
        index = index_by_task_id.get(task_id)
        if index is None or initial.tasks[index].has_match:
            raise RecoveryConsistencyError("not_a_selected_task")
        base = initial.tasks[index]
        recovered = _recompute(derivation, run)
        tasks[index] = base.model_copy(
            update={
                "estimated_hours": recovered.estimated_hours,
                "reliability": recovered.reliability,
                "has_match": True,
                "dispersion": recovered.dispersion,
                "neighbors": recovered.neighbors,
                "hours_range": None,
            }
        )
    merged = TaskHoursResult(tasks=tasks)
    _check_invariants(initial, merged, set(index_by_task_id.values()), {index_by_task_id[t] for t in derivations})
    return merged


def _check_invariants(
    initial: TaskHoursResult, merged: TaskHoursResult, selected: set[int], recovered: set[int]
) -> None:
    if len(merged.tasks) != len(initial.tasks):
        raise RecoveryConsistencyError("task_count_changed")
    for index, (before, after) in enumerate(zip(initial.tasks, merged.tasks, strict=True)):
        if (before.module, before.task) != (after.module, after.task):
            raise RecoveryConsistencyError("task_identity_changed")
        if index not in recovered and after != before:
            raise RecoveryConsistencyError("unselected_task_changed")
        if index in recovered:
            if index not in selected or not after.has_match or after.estimated_hours is None:
                raise RecoveryConsistencyError("recovered_task_incoherent")
            if not after.neighbors or after.hours_range is not None:
                raise RecoveryConsistencyError("recovered_task_incoherent")


def _usage(run: RecoveryRunResult) -> dict:
    return {
        "iterations": run.iterations,
        "tool_calls": run.tool_calls,
        "input_tokens": run.input_tokens,
        "output_tokens": run.output_tokens,
        "cached_tokens": run.cached_tokens,
        "reasoning_tokens": run.reasoning_tokens,
        "cost_usd": run.cost_usd,
        "duration_ms": run.duration_ms,
    }


def _derivation_dict(derivation: TaskDerivation) -> dict:
    return {
        "estimated_hours": derivation.estimated_hours,
        "reliability": derivation.reliability,
        "dispersion": derivation.dispersion,
        "neighbors": [
            {
                "source_id": n.source_id,
                "budget_id": n.budget_id,
                "estimated_hours": n.estimated_hours,
                "distance": n.distance,
            }
            for n in derivation.neighbors
        ],
        "call_number": derivation.call_number,
    }


class TaskRecoveryConductor:
    def __init__(
        self,
        settings: Settings,
        estimator: TaskHoursEstimator,
        retriever: ChunkRetriever,
        client: ResponsesClient,
        *,
        runtime_retrieval: RuntimeRetrievalConfig | None = None,
    ) -> None:
        self._settings = settings
        self._estimator = estimator
        self._retriever = retriever
        self._client = client
        self._runtime_retrieval = runtime_retrieval

    async def _toggles(self) -> RetrievalToggles:
        if self._runtime_retrieval is None:
            return RetrievalToggles.from_settings(self._settings)
        return await self._runtime_retrieval.effective()

    async def recover(
        self,
        modules: list[TaskHoursModuleInput],
        *,
        authorization: StatefulAuthorization | None,
        remaining_seconds: float | None = None,
        trace: AgentTrace | None = None,
        on_initial: Callable[[TaskHoursResult], Awaitable[None] | None] | None = None,
    ) -> RecoveryOutcome:
        """Initial pass, selection of `has_match=false` tasks and, only if there are any, the atomic recovery.

        Raises `AgentConfigurationError` (no authorization / model / price) before any provider call of the agent, and
        propagates `asyncio.CancelledError` with no partial result. Retrieval errors of the initial pass propagate as
        they do today. `on_initial` (optional, evidence only) receives the complete initial result right after the
        initial pass and BEFORE any selection or provider call; it cannot change the result.
        """
        toggles = await self._toggles()
        initial = await self._estimator.estimate_all(
            modules, top_k=toggles.task_hours_top_k, distance_threshold=toggles.task_hours_distance_threshold
        )
        flat = [(module.name, task) for module in modules for task in module.tasks]
        if len(flat) != len(initial.tasks):
            raise RecoveryConsistencyError("initial_result_misaligned")
        if on_initial is not None:
            pending = on_initial(initial.model_copy(deep=True))  # a copy: the callback cannot alter the result
            if asyncio.iscoroutine(pending):
                await pending
        return await self._recover_phase(
            flat,
            initial,
            toggles,
            authorization=authorization,
            remaining_seconds=remaining_seconds,
            trace=trace,
            continuation="stored",
        )

    async def recover_consolidated(
        self,
        modules: list[TaskHoursModuleInput],
        initial: TaskHoursResult,
        options: TaskHoursOptions,
        *,
        authorization: StatefulAuthorization | None,
        remaining_seconds: float | None = None,
        trace: AgentTrace | None = None,
    ) -> RecoveryOutcome:
        """Refined entry (fan-in): recovery over an initial result ALREADY computed by the branches.

        Never calls `estimate_all`. Checks cardinality, identity and order of `initial` against `modules` BEFORE any
        selection or provider call (`RecoveryConsistencyError("initial_result_misaligned")`). Selection, the single
        joint recovery and the atomic consolidation are the historical ones; the agent uses the local continuation
        (`store=False`, no `previous_response_id`) and the search reuses the effective `options` snapshot.
        """
        flat = [(module.name, task) for module in modules for task in module.tasks]
        if len(flat) != len(initial.tasks) or any(
            (module_name, task.name) != (estimate.module, estimate.task)
            for (module_name, task), estimate in zip(flat, initial.tasks, strict=False)
        ):
            raise RecoveryConsistencyError("initial_result_misaligned")
        return await self._recover_phase(
            flat,
            initial,
            options,
            authorization=authorization,
            remaining_seconds=remaining_seconds,
            trace=trace,
            continuation="local",
        )

    async def _recover_phase(
        self,
        flat: Sequence[tuple[str, TaskHoursTaskInput]],
        initial: TaskHoursResult,
        toggles: RetrievalToggles | TaskHoursOptions,
        *,
        authorization: StatefulAuthorization | None,
        remaining_seconds: float | None,
        trace: AgentTrace | None,
        continuation: ContinuationMode,
    ) -> RecoveryOutcome:
        """Shared post-estimation phase: selection of `has_match=false`, at most one joint run, atomic merge."""
        candidates = select_candidates(initial)
        if not candidates:
            logger.info("task_recovery_not_needed", tasks=len(initial.tasks))
            return RecoveryOutcome(initial, RecoveryEvidence(status="not_needed", selected=(), agent_invoked=False))

        width = max(2, len(str(len(candidates))))
        selected: list[RecoveryTask] = []
        index_by_task_id: dict[str, int] = {}
        for number, index in enumerate(candidates, start=1):
            module_name, task_input = flat[index]
            task_id = f"t{number:0{width}d}"
            selected.append(RecoveryTask(task_id, module_name, task_input.name, task_input.description))
            index_by_task_id[task_id] = index
        selected_view = tuple({"task_id": t.task_id, "module": t.module, "task": t.name} for t in selected)

        agent = TaskRecoveryAgent(
            self._settings,
            self._client,
            TaskReferenceSearcher(self._retriever, toggles),
            weighted_consensus,
        )
        trace = trace if trace is not None else AgentTrace()  # a caller-owned trace survives failures
        run = await agent.run(
            selected,
            authorization=authorization,
            trace=trace,
            remaining_seconds=remaining_seconds,
            continuation=continuation,
        )
        return self._consolidate(initial, selected, selected_view, index_by_task_id, run)

    @staticmethod
    def _consolidate(initial, selected, selected_view, index_by_task_id, run: RecoveryRunResult) -> RecoveryOutcome:
        computed = tuple(run.derivations)
        error_kind = run.error_kind
        merged: TaskHoursResult | None = None
        if run.satisfactory:
            try:
                merged = merge(initial, index_by_task_id, run.derivations, run)
            except RecoveryConsistencyError as exc:
                error_kind = f"inconsistent_{exc}"
        applied = merged is not None
        accepted = tuple(run.derivations) if applied else ()
        per_task = tuple(
            TaskEvidence(
                task_id=task.task_id,
                module=task.module,
                task=task.name,
                searched=task.task_id in run.searched_tasks,
                derivation=_derivation_dict(run.derivations[task.task_id]) if task.task_id in run.derivations else None,
                accepted=task.task_id in accepted,
                outcome=("recovered" if task.task_id in accepted else ("unresolved" if applied else "not_applied")),
                references=tuple(n.source_id for n in run.derivations[task.task_id].neighbors)
                if task.task_id in run.derivations
                else (),
            )
            for task in selected
        )
        evidence = RecoveryEvidence(
            status="applied" if applied else "not_applied_unsatisfactory",
            selected=selected_view,
            agent_invoked=True,
            stopped_reason=run.stopped_reason,
            error_kind=error_kind,
            applied=applied,
            per_task=per_task,
            computed_derivations=computed,
            accepted_recoveries=accepted,
            usage=_usage(run),
            model=run.model,
            store=run.store,
            trace=run.trace,
        )
        logger.info(
            "task_recovery_finished",
            status=evidence.status,
            stopped_reason=run.stopped_reason,
            error_kind=error_kind,
            selected=len(selected),
            computed=len(computed),
            accepted=len(accepted),
        )
        return RecoveryOutcome(merged if merged is not None else initial, evidence)
