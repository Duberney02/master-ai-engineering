"""Builder de Refined: clasificación, estructura, dos human gates, fan-out, recuperación, análisis y propuesta.

Secuencia (B02–B04)::

    START -> classify --Command--> structure -> structure_review (interrupt)
        -> reject: END (completed / needs_review, cero ramas)
        -> approve: dispatch --Send x N--> estimate_task (una rama por tarea) -> join --Command--> analysis
                    dispatch --(cero tareas)--> join
    analysis -> final_review (interrupt)
        -> rechazo, validación sin propuesta o propuestas deshabilitadas: END
        -> validated + want_proposal + propuestas habilitadas: proposal -> END

* `dispatch` resuelve UNA vez el snapshot efectivo (`TaskHoursOptions`) y emite un `Send` por tarea aprobada con su
  identidad estable (posición, rama, revisión). Con cero tareas va directo al join, sin búsquedas.
* `estimate_task` es la operación por tarea que comparte `TaskHoursEstimator.estimate_all` (búsqueda, reranking y
  síntesis con el mismo snapshot). Comprueba que la rama pertenece a la revisión aprobada antes de cualquier efecto y
  escribe su resultado en el reducer por clave (módulo, tarea).
* `join` consolida una vez en orden aprobado (independiente del orden de llegada o del replay) y entrega el resultado
  inicial completo a la recuperación selectiva, que solo puede cambiar tareas `has_match=false` (sin otra pasada
  inicial) y entrega la estimación consolidada al análisis con un segundo `Command`.
* `analysis` construye en código el `ReliabilityReport` (ratio, confianza, totales, señales con umbral estricto 0,35)
  y, solo si hay puntos débiles, pide al Analysis Agent referencias tipadas a sus señales; cifras y nombres se
  renderizan en código desde el informe (A01-R1).
* `final_review` reconcilia las horas manuales (totales finitos), reconstruye el informe de la revisión final,
  invalida la narrativa si cambiaron los datos que recibió el agente y enruta la propuesta. `proposal` usa el mismo
  `ProposalService` que la petición explícita posterior.
* La concurrencia de las ramas se acota con `max_concurrency` en la invocación (`REFINED_MAX_CONCURRENCY`), aparte
  del techo de tareas aprobadas.

Reglas de los gates:

* `interrupt()` es la PRIMERA instrucción del nodo: al reanudar, LangGraph reejecuta el nodo desde el principio, así
  que nada anterior a la pausa produce efectos ni escrituras duplicadas. El valor del interrupt solo lleva gate y
  revisión (sin nombres de tareas ni transcripción).
* `resume_gate` valida gate, revisión y decisión tipada ANTES de reanudar (sin consumir el gate ni avanzar la
  revisión ante un error). El nodo vuelve a validar como defensa en profundidad. La reclamación atómica en PostgreSQL
  (SR-D08) y la traducción HTTP (409/422) corresponden a B05.
* Tras la decisión el nodo escribe solo campos de último valor y avanza `revision` en 1. La estructura aprobada recibe
  la revisión posterior a Gate 1, que es la que llevan las ramas y el reducer.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field

import structlog
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, Send, interrupt
from pydantic import ValidationError

from app.domain.refined.analysis import (
    AnalyzeStep,
    build_reliability_report,
    reconcile_analysis,
    reconcile_final_review,
    run_analysis,
)
from app.domain.refined.classification import ClassifyStep, EffortMap, StructureStep
from app.domain.refined.proposal import Proposal, ProposalError, ProposalNotAllowed, ProposalService
from app.domain.refined.reducer import consolidate, task_result_update
from app.domain.refined.review import ReviewTask, build_review, compute_metrics
from app.domain.refined.state import (
    ApprovedTask,
    FinalDecision,
    GateName,
    RefinedState,
    RefinedStateError,
    StructureDecision,
    StructureModuleEdit,
    StructureTaskEdit,
    TaskBranchResult,
    approve_structure,
    branch_id_for,
    canonical_workflow_id,
    parse_decision,
)
from app.domain.task_recovery import RecoveryEvidence, RecoveryOutcome, select_candidates
from app.generation.rag.schemas import EstimationQuery, StructureResult, TaskHoursEstimate, TaskHoursResult
from app.generation.rag.task_hours import MAX_CONCURRENT_SEARCHES, TaskHoursOptions

logger = structlog.get_logger(__name__)

STRUCTURE_GATE: GateName = "structure_review"
FINAL_GATE: GateName = "final_review"
# Límite finito de supersteps por invocación (R05). Las N ramas de Send ocupan UN superstep: el recorrido más largo
# (classify, structure, structure_review, dispatch, ramas, join, analysis, final_review, proposal) son nueve,
# independiente de N.
REFINED_RECURSION_LIMIT = 50
# Techo de ramas simultáneas (SR-D12): misma referencia que las búsquedas concurrentes de `estimate_all`, sin relación
# con el pool de checkpoints.
REFINED_MAX_CONCURRENCY = MAX_CONCURRENT_SEARCHES

ResolveOptionsStep = Callable[[], Awaitable[TaskHoursOptions]]
EstimateTaskStep = Callable[[ApprovedTask, TaskHoursOptions], Awaitable[TaskHoursEstimate]]
RecoverStep = Callable[[Sequence[ApprovedTask], TaskHoursResult, TaskHoursOptions], Awaitable[RecoveryOutcome]]


class RefinedFailure(RuntimeError):
    """Fallo saneado del workflow (estructura inválida, desalineación). `kind` no contiene datos."""

    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


class GateConflict(RuntimeError):
    """No hay gate consumible o la petición no corresponde al gate o a la revisión pendientes (409 en B05)."""


class InvalidDecision(ValueError):
    """Decisión mal formada o edición inválida para el gate vigente (422 en B05). Sin eco del payload."""


@dataclass(frozen=True)
class RefinedDeps:
    """Dependencias inyectadas desde el composition root: sin estado mutable compartido entre ejecuciones."""

    classify: ClassifyStep
    structure: StructureStep
    resolve_options: ResolveOptionsStep
    estimate_task: EstimateTaskStep
    # Recuperación selectiva del join. Sin ella (None) no se recupera y el resumen lo declara (`disabled`).
    recover: RecoverStep | None = None
    # Analysis Agent (narrativa sobre el informe determinista). Sin él, el informe se calcula igual.
    analyze: AnalyzeStep | None = None
    # Operación de propuesta compartida con la petición explícita. Sin ella o deshabilitada, no hay nodo efectivo.
    proposal: ProposalService | None = None
    effort_map: EffortMap = field(default_factory=EffortMap)


def run_config(workflow_id: str, *, max_concurrency: int = REFINED_MAX_CONCURRENCY) -> RunnableConfig:
    """Config de invocación: `thread_id` = UUID canónico, `recursion_limit` finito y techo de ramas simultáneas."""
    if not isinstance(max_concurrency, int) or isinstance(max_concurrency, bool) or max_concurrency < 1:
        raise ValueError("max_concurrency must be a positive integer")
    return {
        "configurable": {"thread_id": canonical_workflow_id(workflow_id)},
        "recursion_limit": REFINED_RECURSION_LIMIT,
        "max_concurrency": max_concurrency,
    }


def initial_state(workflow_id: str, transcript: str) -> RefinedState:
    return {
        "workflow_id": canonical_workflow_id(workflow_id),
        "revision": 0,
        "transcript": transcript,
        "execution_status": "running",
        "outcome": None,
    }


def _gate_payload(gate: GateName, revision: int) -> dict:
    return {"gate": gate, "revision": revision}


def _proposed_modules(result: StructureResult, workflow_id: str) -> list[dict]:
    modules = [
        StructureModuleEdit(
            name=module.name,
            tasks=[StructureTaskEdit(name=task.name, description=task.description) for task in module.tasks],
        )
        for module in result.modules
    ]
    try:
        # Misma validación que una edición del operador: techo de tareas y claves (módulo, tarea) únicas. Una
        # propuesta que no cumple falla cerrada, sin deduplicar ni recortar la salida del modelo.
        approve_structure(workflow_id, 0, modules)
    except RefinedStateError as exc:
        raise RefinedFailure("structure_invalid") from exc
    return [module.model_dump(mode="json") for module in modules]


def _review_rows(state: RefinedState) -> list[ReviewTask]:
    # Las filas persistidas proyectan además `effective_hours` y `hours_source` (campos calculados): se recalculan.
    computed = set(ReviewTask.model_computed_fields)
    return [
        ReviewTask.model_validate({key: value for key, value in row.items() if key not in computed})
        for row in state.get("review_tasks") or []
    ]


def make_refined_nodes(deps: RefinedDeps) -> dict[str, Callable]:
    async def classify(state: RefinedState) -> Command:
        transcript = state.get("transcript")
        if not transcript:
            raise RefinedFailure("missing_transcript")
        classification = await deps.classify(transcript)
        logger.info("refined_classified", complexity=classification.complexity)
        return Command(
            goto="structure",
            update={"complexity": classification.complexity, "brief": classification.brief.model_dump(mode="json")},
        )

    async def structure(state: RefinedState) -> dict:
        complexity, brief = state.get("complexity"), state.get("brief")
        if complexity is None or brief is None:
            raise RefinedFailure("missing_classification")
        result = await deps.structure(EstimationQuery.model_validate(brief), deps.effort_map.effort_for(complexity))
        return {"proposed_modules": _proposed_modules(result, state["workflow_id"])}

    async def structure_review(state: RefinedState) -> Command:
        revision = state["revision"]
        value = interrupt(_gate_payload(STRUCTURE_GATE, revision))
        decision = parse_decision(value, STRUCTURE_GATE)
        assert isinstance(decision, StructureDecision)
        update: dict = {"structure_decision": decision.model_dump(mode="json", exclude_unset=True)}
        if decision.action == "reject":
            update |= {
                "revision": revision + 1,
                "approved_tasks": [],
                "execution_status": "completed",
                "outcome": "needs_review",
            }
            return Command(goto=END, update=update)
        modules = (
            [StructureModuleEdit.model_validate(m) for m in state.get("proposed_modules") or []]
            if decision.keeps_proposal
            else decision.modules
        )
        approved = approve_structure(state["workflow_id"], revision + 1, modules)
        update |= {"revision": revision + 1, "approved_tasks": [task.model_dump(mode="json") for task in approved]}
        return Command(goto="dispatch", update=update)

    async def dispatch(state: RefinedState) -> dict:
        # Snapshot efectivo resuelto una sola vez para todas las ramas, el join y la recuperación. Con cero tareas no
        # hace falta: el join no busca.
        if not state.get("approved_tasks") or state.get("task_options") is not None:
            return {}
        options = await deps.resolve_options()
        return {"task_options": TaskHoursOptions.model_validate(options.model_dump()).model_dump(mode="json")}

    async def estimate_task(payload: dict) -> dict:
        try:
            workflow_id, revision = payload["workflow_id"], payload["revision"]
            task = ApprovedTask.model_validate(payload["task"])
            options = TaskHoursOptions.model_validate(payload["options"])
        except (KeyError, TypeError, ValidationError) as exc:
            raise RefinedFailure("branch_payload_invalid") from exc
        if not isinstance(revision, int) or task.branch_id != branch_id_for(workflow_id, revision, task.position):
            # Rama de otra revisión o identidad forjada: se rechaza antes de buscar o escribir nada.
            raise RefinedFailure("branch_revision_unauthorized")
        estimate = await deps.estimate_task(task, options)
        try:
            result = TaskBranchResult(
                module=task.module,
                task=task.task,
                position=task.position,
                branch_id=task.branch_id,
                revision=revision,
                estimate=estimate,
            )
        except ValidationError as exc:
            raise RefinedFailure("estimate_misaligned") from exc
        return {"task_results": task_result_update(result)}

    async def join(state: RefinedState) -> Command:
        revision = state["revision"]
        approved = [ApprovedTask.model_validate(task) for task in state.get("approved_tasks") or []]
        try:
            # Una única consolidación en orden aprobado: exige un resultado por tarea de ESTA revisión.
            initial = TaskHoursResult(tasks=consolidate(approved, state.get("task_results"), revision=revision))
        except (RefinedStateError, ValidationError) as exc:
            raise RefinedFailure("estimate_misaligned") from exc
        final, recovery = initial, _recovery_summary(None, initial)
        if approved and deps.recover is not None:
            options = TaskHoursOptions.model_validate(state.get("task_options"))
            outcome = await deps.recover(approved, initial, options)
            final, recovery = outcome.result, _recovery_summary(outcome.evidence, initial)
        elif approved and select_candidates(initial):
            recovery = {**recovery, "status": "disabled"}
        try:
            rows = build_review(approved, final.tasks)
        except RefinedStateError as exc:
            raise RefinedFailure("recovery_misaligned") from exc
        # Segundo traspaso: la estimación consolidada pasa al análisis.
        return Command(
            goto="analysis",
            update={
                "review_tasks": [row.model_dump(mode="json") for row in rows],
                "review_metrics": compute_metrics(rows).model_dump(mode="json"),
                "recovery": recovery,
            },
        )

    async def analysis(state: RefinedState) -> dict:
        try:
            report = build_reliability_report(_review_rows(state), revision=state["revision"])
        except RefinedStateError as exc:
            raise RefinedFailure("report_invalid") from exc
        record = await run_analysis(deps.analyze, report)
        logger.info(
            "refined_analysis",
            weak_points=len(report.weak_points),
            narrative=record["status"],
            reason=record.get("reason"),
        )
        return {"reliability_report": report.model_dump(mode="json"), "analysis": record}

    async def final_review(state: RefinedState) -> Command:
        revision = state["revision"]
        value = interrupt(_gate_payload(FINAL_GATE, revision))
        decision = parse_decision(value, FINAL_GATE)
        assert isinstance(decision, FinalDecision)
        # Reconciliación: horas manuales, totales finitos e informe de la revisión final. La narrativa previa solo
        # sobrevive si no cambió ningún dato que recibió el agente (sin llamadas adicionales).
        reconciled = reconcile_final_review(_review_rows(state), decision.hours, revision=revision + 1)
        update = {
            "final_decision": decision.model_dump(mode="json"),
            "review_tasks": [row.model_dump(mode="json") for row in reconciled.rows],
            "review_metrics": reconciled.report.metrics.model_dump(mode="json"),
            "reliability_report": reconciled.report.model_dump(mode="json"),
            "analysis": reconcile_analysis(state.get("analysis"), reconciled.report),
            "revision": revision + 1,
            "execution_status": "completed",
            "outcome": "validated" if decision.validated else "needs_review",
            "proposal": None,
        }
        # Las ediciones válidas se registran siempre; `validated` decide el resultado de negocio. Un rechazo termina
        # en needs_review y nunca llega a la propuesta, aunque se solicite.
        if not decision.want_proposal:
            return Command(goto=END, update=update)
        if not decision.validated:
            return Command(goto=END, update=update | {"proposal": {"status": "not_allowed", "kind": "review_rejected"}})
        if deps.proposal is None or not deps.proposal.enabled:
            return Command(goto=END, update=update | {"proposal": {"status": "disabled"}})
        return Command(goto="proposal", update=update)

    async def proposal(state: RefinedState) -> dict:
        # Misma operación que la petición explícita: revisión validada, informe coherente y una generación por
        # revisión. Un fallo se registra aparte y conserva el resultado de negocio ya validado.
        if deps.proposal is None:
            return {"proposal": {"status": "disabled"}}
        try:
            result = await deps.proposal.request(state)
        except ProposalError as exc:
            logger.info("refined_proposal", status=exc.status, kind=exc.kind)
            return {"proposal": {"status": exc.status, "kind": exc.kind, "revision": state["revision"]}}
        logger.info("refined_proposal", status="completed")
        return {"proposal": _proposal_record(result)}

    return {
        "classify": classify,
        "structure": structure,
        "structure_review": structure_review,
        "dispatch": dispatch,
        "estimate_task": estimate_task,
        "join": join,
        "analysis": analysis,
        "final_review": final_review,
        "proposal": proposal,
    }


def _proposal_record(result: Proposal) -> dict:
    return {
        "status": "completed",
        "revision": result.basis.revision,
        "basis_sha256": result.basis_sha256,
        "proposal": result.model_dump(mode="json"),
    }


def fan_out(state: RefinedState) -> list[Send] | str:
    """Un `Send` por tarea aprobada, con identidad estable y el snapshot; con cero tareas, directo al join."""
    approved = state.get("approved_tasks") or []
    if not approved:
        return "join"
    return [
        Send(
            "estimate_task",
            {
                "workflow_id": state["workflow_id"],
                "revision": state["revision"],
                "task": task,
                "options": state["task_options"],
            },
        )
        for task in approved
    ]


def _recovery_summary(evidence: RecoveryEvidence | None, initial: TaskHoursResult) -> dict:
    """Resumen persistible y saneado: estado, recuentos y causa; nunca nombres de tareas ni contenido."""
    candidates = len(select_candidates(initial))
    if evidence is None:
        return {"status": "not_needed", "candidates": candidates, "recovered": 0, "agent_invoked": False}
    return {
        "status": evidence.status,
        "candidates": candidates,
        "recovered": len(evidence.accepted_recoveries),
        "agent_invoked": evidence.agent_invoked,
        "stopped_reason": evidence.stopped_reason,
        "error_kind": evidence.error_kind,
        "store": evidence.store,
    }


def build_refined_graph(checkpointer: BaseCheckpointSaver, deps: RefinedDeps):
    nodes = make_refined_nodes(deps)
    builder = StateGraph(RefinedState)
    builder.add_node("classify", nodes["classify"], destinations=("structure",))
    builder.add_node("structure", nodes["structure"])
    builder.add_node("structure_review", nodes["structure_review"], destinations=("dispatch", END))
    builder.add_node("dispatch", nodes["dispatch"])
    builder.add_node("estimate_task", nodes["estimate_task"])
    builder.add_node("join", nodes["join"], destinations=("analysis",))
    builder.add_node("analysis", nodes["analysis"])
    builder.add_node("final_review", nodes["final_review"], destinations=("proposal", END))
    builder.add_node("proposal", nodes["proposal"])
    builder.add_edge(START, "classify")
    builder.add_edge("structure", "structure_review")
    builder.add_conditional_edges("dispatch", fan_out, ["estimate_task", "join"])
    builder.add_edge("estimate_task", "join")
    builder.add_edge("analysis", "final_review")
    builder.add_edge("proposal", END)
    return builder.compile(checkpointer=checkpointer)


# ----------------------------------------------------------------------------------------------------------------
# Pausa y reanudación
# ----------------------------------------------------------------------------------------------------------------


async def pending_gate(graph, config: RunnableConfig) -> dict | None:
    """Gate consumible confirmado en el checkpoint (`{"gate", "revision"}`) o `None` si no hay pausa."""
    snapshot = await graph.aget_state(config)
    for item in snapshot.interrupts:
        value = item.value
        if isinstance(value, dict) and value.get("gate") in (STRUCTURE_GATE, FINAL_GATE):
            return {"gate": value["gate"], "revision": value["revision"]}
    return None


async def validate_resume(graph, config: RunnableConfig, *, gate: str, revision: int, decision: object):
    """Valida la reanudación sin consumir nada: gate y revisión pendientes (`GateConflict`) y decisión tipada con sus
    reglas de edición sobre el estado confirmado (`InvalidDecision`)."""
    pending = await pending_gate(graph, config)
    if pending is None or pending["gate"] != gate or pending["revision"] != revision:
        raise GateConflict("no consumable gate for this request")
    try:
        parsed = parse_decision(decision, pending["gate"])
        if isinstance(parsed, FinalDecision):
            snapshot = await graph.aget_state(config)
            # Misma reconciliación que el nodo: claves aprobadas y totales finitos, antes de consumir el gate.
            reconcile_final_review(_review_rows(snapshot.values), parsed.hours, revision=revision + 1)
    except (ValidationError, RefinedStateError) as exc:
        raise InvalidDecision("invalid decision for the pending gate") from exc
    return parsed


async def resume_gate(graph, config: RunnableConfig, *, gate: str, revision: int, decision: object) -> dict:
    """Valida y, solo entonces, reanuda con `Command(resume=decision)`. Devuelve el estado tras la siguiente pausa
    o END."""
    parsed = await validate_resume(graph, config, gate=gate, revision=revision, decision=decision)
    return await graph.ainvoke(Command(resume=parsed.model_dump(mode="json", exclude_unset=True)), config)


async def request_proposal(graph, config: RunnableConfig, service: ProposalService) -> Proposal:
    """Petición explícita posterior sobre la revisión confirmada, sin volver a ejecutar el grafo. Un workflow con un
    gate pendiente no tiene revisión validada (`ProposalNotAllowed`)."""
    if await pending_gate(graph, config) is not None:
        raise ProposalNotAllowed("review_not_validated")
    snapshot = await graph.aget_state(config)
    return await service.request(snapshot.values)
