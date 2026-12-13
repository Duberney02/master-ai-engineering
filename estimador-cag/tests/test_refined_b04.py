"""B04 · Session 13 – Refined: segundo Command, ReliabilityReport determinista, Analysis Agent, reconciliación tras
Gate 2, Proposal Agent sobre la revisión validada y runner académico `--memory --stub`.

Offline: `MemorySaver`, pasos y generadores simulados y almacenamiento de propuestas en memoria. Prueban contratos de
ingeniería (cifras, procedencia, enrutado, deduplicación), no la calidad semántica de ningún modelo.
"""

from __future__ import annotations

import asyncio
import json
import math

import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from app.domain.refined.analysis import (
    AnalysisNarrative,
    ReliabilityReport,
    WeakPointNote,
    build_analysis_messages,
    build_reliability_report,
    make_analysis_step,
    reconcile_final_review,
    verify_narrative,
)
from app.domain.refined.classification import RefinedClassification
from app.domain.refined.graph import (
    FINAL_GATE,
    STRUCTURE_GATE,
    InvalidDecision,
    RefinedDeps,
    build_refined_graph,
    initial_state,
    make_refined_nodes,
    pending_gate,
    request_proposal,
    resume_gate,
    run_config,
)
from app.domain.refined.proposal import (
    InMemoryProposalStore,
    LineNote,
    Proposal,
    ProposalBlocked,
    ProposalDisabled,
    ProposalNarrative,
    ProposalNotAllowed,
    ProposalRejected,
    ProposalService,
    ProposalUnavailable,
    build_proposal_messages,
    make_proposal_step,
    validated_basis,
)
from app.domain.refined.review import ReviewTask, compute_metrics
from app.domain.refined.state import HoursEdit, RefinedStateError
from app.foundation.llm.lifecycle import ModelUnavailable
from app.foundation.llm.wrapper import Completion
from app.generation.rag.schemas import (
    EstimationQuery,
    HoursRange,
    StructureModule,
    StructureResult,
    StructureTask,
    TaskHoursEstimate,
    TaskNeighbor,
)
from app.generation.rag.task_hours import TaskHoursOptions

WF = "3f2504e0-4f89-41d3-9a0c-0305e82c3301"
TRANSCRIPT = "Plataforma interna con cinco procesos. CENTINELA-TRANSCRIPCION"
BRIEF = EstimationQuery(function="Internal platform")
OPTIONS = TaskHoursOptions(
    task_hours_top_k=5,
    task_hours_distance_threshold=0.5,
    search_mode="vector",
    rerank=False,
    synthesis_enabled=False,
    synthesis_contradiction_threshold=0.4,
)
TASKS = ["Grounded", "Contra", "Low", "Edge", "Orphan"]
STRUCTURE = StructureResult(modules=[StructureModule(name="Core", tasks=[StructureTask(name=t) for t in TASKS])])
APPROVE = {"gate": STRUCTURE_GATE, "action": "approve"}


def neighbor(source_id: int, hours: float) -> TaskNeighbor:
    return TaskNeighbor(source_id=source_id, budget_id=f"BUD-{source_id}", estimated_hours=hours, distance=0.2)


def estimate_for(module: str, task: str) -> TaskHoursEstimate:
    """Grounded (8 h, 0,8), Contra (rango contradictorio), Low (0,34 < 0,35), Edge (0,35 exacto), Orphan (sin
    análogo)."""
    base = {"module": module, "task": task}
    if task == "Orphan":
        return TaskHoursEstimate(**base, has_match=False)
    hours, reliability, refs = {
        "Grounded": (8.0, 0.8, [neighbor(1, 8.0)]),
        "Contra": (10.0, 0.6, [neighbor(2, 4.0), neighbor(3, 16.0)]),
        "Low": (6.0, 0.34, [neighbor(4, 6.0)]),
        "Edge": (4.0, 0.35, [neighbor(5, 4.0)]),
    }[task]
    return TaskHoursEstimate(
        **base,
        estimated_hours=hours,
        reliability=reliability,
        has_match=True,
        dispersion=0.1,
        neighbors=refs,
        hours_range=HoursRange(low=4.0, high=16.0, reason="conflicto") if task == "Contra" else None,
    )


class Fakes:
    def __init__(self, *, structure: StructureResult = STRUCTURE) -> None:
        self.structure_result = structure
        self.analyze_calls: list[ReliabilityReport] = []
        self.narrative: AnalysisNarrative | Exception | None = None
        self.branches = 0

    async def classify(self, transcript):
        return RefinedClassification(complexity="medium", brief=BRIEF)

    async def structure(self, query, effort):
        return self.structure_result

    async def resolve(self):
        return OPTIONS

    async def estimate(self, task, options):
        self.branches += 1
        return estimate_for(task.module, task.task)

    async def analyze(self, report: ReliabilityReport) -> AnalysisNarrative:
        self.analyze_calls.append(report)
        if isinstance(self.narrative, Exception):
            raise self.narrative
        if self.narrative is not None:
            return self.narrative
        point = report.weak_points[0]
        return AnalysisNarrative(
            weak_point_notes=[note(point.position, point.signals[0], "seek_more_evidence", "medium")]
        )

    def deps(self, *, proposal: ProposalService | None = None, analyze: bool = True) -> RefinedDeps:
        return RefinedDeps(
            classify=self.classify,
            structure=self.structure,
            resolve_options=self.resolve,
            estimate_task=self.estimate,
            analyze=self.analyze if analyze else None,
            proposal=proposal,
        )


def note(position: int, signal: str, action: str = "seek_more_evidence", priority: str = "medium") -> WeakPointNote:
    return WeakPointNote(position=position, signal=signal, action=action, priority=priority)


class ProposalGen:
    """Proposal Agent simulado: cuenta despachos y devuelve referencias tipadas ciertas en la base (salvo que se le
    pida inventar un rasgo falso: respaldo histórico de Orphan, que no tiene referencias)."""

    def __init__(self, *, invent: bool = False, fail: Exception | None = None, barrier: asyncio.Event | None = None):
        self.calls = 0
        self.invent = invent
        self.fail = fail
        self.barrier = barrier
        self.bases = []

    async def __call__(self, basis) -> ProposalNarrative:
        self.calls += 1
        self.bases.append(basis)
        if self.barrier is not None:
            await self.barrier.wait()
        if self.fail is not None:
            raise self.fail
        return ProposalNarrative(
            line_notes=[LineNote(position=4 if self.invent else 0, emphasis="historical_backing")],
            assumptions=["scope_limited_to_lines"],
        )


def service(gen: ProposalGen | None = None, *, enabled: bool = True, store=None) -> ProposalService:
    return ProposalService(enabled=enabled, generate=gen or ProposalGen(), store=store or InMemoryProposalStore())


async def start(deps: RefinedDeps):
    graph = build_refined_graph(MemorySaver(), deps)
    config = run_config(WF)
    await graph.ainvoke(initial_state(WF, TRANSCRIPT), config)
    return graph, config


async def to_final(deps: RefinedDeps):
    graph, config = await start(deps)
    await resume_gate(graph, config, gate=STRUCTURE_GATE, revision=0, decision=APPROVE)
    return graph, config


async def values(graph, config) -> dict:
    return (await graph.aget_state(config)).values


async def finish(graph, config, decision: dict) -> list[str]:
    """Reanuda Gate 2 y devuelve los nodos ejecutados."""
    from app.domain.refined.graph import validate_resume

    parsed = await validate_resume(graph, config, gate=FINAL_GATE, revision=1, decision=decision)
    return [
        next(iter(chunk))
        async for chunk in graph.astream(
            Command(resume=parsed.model_dump(mode="json", exclude_unset=True)), config, stream_mode="updates"
        )
    ]


def rows_of(state) -> list[ReviewTask]:
    from app.domain.refined.graph import _review_rows

    return _review_rows(state)


def row(state, task) -> dict:
    return next(item for item in state["review_tasks"] if item["task"] == task)


# ---------------------------------------------------------------------------------------------------------------
# 4.1 Segundo Command, informe determinista y Analysis Agent
# ---------------------------------------------------------------------------------------------------------------


class TestSecondCommandAndReport:
    async def test_join_hands_off_to_analysis_by_command(self):
        fakes = Fakes()
        graph, config = await start(fakes.deps())
        await resume_gate(graph, config, gate=STRUCTURE_GATE, revision=0, decision=APPROVE)
        state = await values(graph, config)
        nodes = make_refined_nodes(fakes.deps())
        command = await nodes["join"]({**state, "review_tasks": None})
        assert isinstance(command, Command) and command.goto == "analysis"
        assert set(command.update) == {"review_tasks", "review_metrics", "recovery"}

    async def test_node_order_join_analysis_then_gate_two(self):
        fakes = Fakes()
        graph = build_refined_graph(MemorySaver(), fakes.deps())
        config = run_config(WF)
        await graph.ainvoke(initial_state(WF, TRANSCRIPT), config)
        nodes = [
            next(iter(chunk)) async for chunk in graph.astream(Command(resume=APPROVE), config, stream_mode="updates")
        ]
        assert nodes[0] == "structure_review" and nodes[1] == "dispatch"
        assert nodes[-3:] == ["join", "analysis", "__interrupt__"]
        assert nodes.count("estimate_task") == 5 and nodes.count("analysis") == 1
        assert await pending_gate(graph, config) == {"gate": FINAL_GATE, "revision": 1}

    async def test_signals_strict_threshold_and_deterministic_ratio(self):
        fakes = Fakes()
        graph, config = await to_final(fakes.deps())
        state = await values(graph, config)
        report = ReliabilityReport.model_validate(state["reliability_report"])

        assert report == build_reliability_report(rows_of(state), revision=1)  # recalculable en código
        assert report.threshold == 0.35
        assert {point.task: point.signals for point in report.weak_points} == {
            "Contra": ["contradiction"],
            "Low": ["low_reliability"],
            "Orphan": ["no_match"],
        }  # Edge (0,35 exacto) no es punto débil
        metrics = report.metrics
        assert metrics.task_count == 5 and metrics.backed_count == 4 and metrics.backed_ratio == 0.8
        assert metrics.confidence == round((0.8 + 0.6 + 0.34 + 0.35) / 4, 3)
        assert metrics.total_hours == 28.0 and metrics.unestimated_count == 1
        assert metrics.low_reliability_count == 1 and metrics.contradiction_count == 1
        assert [t.reference_ids for t in report.tasks] == [[1], [2, 3], [4], [5], []]
        # El agente recibe el informe determinista, una vez, y nunca la transcripción.
        assert fakes.analyze_calls == [report]
        assert state["analysis"]["status"] == "accepted"

    async def test_zero_tasks_report_ratio_zero_without_calling_the_agent(self):
        fakes = Fakes()
        graph, config = await start(fakes.deps())
        await resume_gate(graph, config, gate=STRUCTURE_GATE, revision=0, decision={**APPROVE, "modules": []})
        state = await values(graph, config)
        report = ReliabilityReport.model_validate(state["reliability_report"])
        assert report.metrics.task_count == 0 and report.metrics.backed_ratio == 0.0 and report.weak_points == []
        assert fakes.analyze_calls == [] and state["analysis"] == {"status": "not_needed", "revision": 1}

    async def test_without_agent_the_report_is_still_computed(self):
        fakes = Fakes()
        graph, config = await to_final(fakes.deps(analyze=False))
        state = await values(graph, config)
        assert state["analysis"] == {"status": "not_configured", "revision": 1}
        assert state["reliability_report"]["metrics"]["backed_ratio"] == 0.8

    async def test_false_attribution_by_the_llm_discards_the_narrative(self):
        fakes = Fakes()
        # Low (posición 2) solo tiene fiabilidad baja: atribuirle una contradicción es una referencia inexistente.
        fakes.narrative = AnalysisNarrative(weak_point_notes=[note(2, "contradiction", "review_references")])
        graph, config = await to_final(fakes.deps())
        state = await values(graph, config)
        assert state["analysis"] == {"status": "rejected", "revision": 1, "reason": "unknown_weak_point"}
        assert "narrative" not in state["analysis"] and "rendered" not in state["analysis"]
        # El informe determinista no cambia por lo que diga el LLM.
        assert state["reliability_report"] == build_reliability_report(rows_of(state), revision=1).model_dump(
            mode="json"
        )
        assert await pending_gate(graph, config) == {"gate": FINAL_GATE, "revision": 1}

    async def test_typed_references_are_rendered_from_the_report(self):
        fakes = Fakes()
        fakes.narrative = AnalysisNarrative(
            weak_point_notes=[note(2, "low_reliability", "review_references", "high"), note(4, "no_match")]
        )
        graph, config = await to_final(fakes.deps())
        state = await values(graph, config)
        assert state["analysis"]["status"] == "accepted"
        assert state["analysis"]["rendered"] == {
            "summary": (
                "4 de 5 tareas con análogo histórico (ratio 0,8, confianza 0,52). "
                "Total 28 h: 28 h derivadas y 0 h manuales; 1 sin estimar."
            ),
            "notes": [
                {
                    "position": 2,
                    "text": "Prioridad alta · Core / Low: fiabilidad 0,34 inferior al umbral 0,35. "
                    "Acción: revisar las referencias históricas.",
                },
                {
                    "position": 4,
                    "text": "Prioridad media · Core / Orphan: sin análogo histórico. "
                    "Acción: buscar más evidencia comparable.",
                },
            ],
        }

    async def test_note_for_a_task_that_is_not_a_weak_point_is_rejected(self):
        fakes = Fakes()
        fakes.narrative = AnalysisNarrative(weak_point_notes=[note(0, "no_match", "add_manual_estimate")])
        graph, config = await to_final(fakes.deps())
        assert (await values(graph, config))["analysis"]["reason"] == "unknown_weak_point"

    async def test_numeric_fields_from_the_llm_are_not_accepted(self):
        report = build_reliability_report([ReviewTask(module="M", task="T", position=0, has_match=False)], revision=1)
        sent: list = []

        async def generate(messages, accept=None, **options):
            sent.append(messages)
            payload = {"weak_point_notes": [], "backed_ratio": 0.99, "total_hours": 1}
            return Completion(text=json.dumps(payload))

        from app.domain.refined.analysis import RefinedAnalysisError, run_analysis

        with pytest.raises(RefinedAnalysisError):
            await make_analysis_step(generate)(report)
        record = await run_analysis(make_analysis_step(generate), report)
        assert record == {"status": "unavailable", "revision": 1, "reason": "analysis_failed"}
        assert len(sent) == 4  # dos intentos estructurados por ejecución, sin más despachos

    async def test_analysis_prompt_carries_the_report_and_never_the_transcript(self):
        fakes = Fakes()
        graph, config = await to_final(fakes.deps())
        report = ReliabilityReport.model_validate((await values(graph, config))["reliability_report"])
        messages = build_analysis_messages(report)
        assert '"backed_ratio": 0.8' in messages[1]["content"] and "<report>" in messages[1]["content"]
        assert "CENTINELA-TRANSCRIPCION" not in json.dumps(messages)

    async def test_f10_in_the_analysis_agent_fails_closed(self):
        fakes = Fakes()
        fakes.narrative = ModelUnavailable("model_unavailable")
        graph, config = await start(fakes.deps())
        with pytest.raises(ModelUnavailable):
            await resume_gate(graph, config, gate=STRUCTURE_GATE, revision=0, decision=APPROVE)
        assert await pending_gate(graph, config) is None and "reliability_report" not in await values(graph, config)


# ---------------------------------------------------------------------------------------------------------------
# Reconciliación tras Gate 2: horas manuales frente a evidencia y totales finitos
# ---------------------------------------------------------------------------------------------------------------


class TestReconciliation:
    async def test_manual_hours_are_distinguished_from_evidence(self):
        fakes = Fakes()
        graph, config = await to_final(fakes.deps())
        nodes = await finish(
            graph,
            config,
            {
                "gate": FINAL_GATE,
                "validated": True,
                "hours": [
                    {"module": "Core", "task": "Orphan", "manual_hours": 12.0},
                    {"module": "Core", "task": "Grounded", "manual_hours": 20.0},
                ],
            },
        )
        assert nodes == ["final_review"]
        state = await values(graph, config)
        report = ReliabilityReport.model_validate(state["reliability_report"])
        by_task = {t.task: t for t in report.tasks}

        assert report.revision == 2 == state["revision"]
        assert report.metrics.backed_ratio == 0.8  # la edición sin análogo no sube el ratio
        assert report.metrics.manual_total_hours == 32.0 and report.metrics.derived_total_hours == 20.0
        assert report.metrics.total_hours == 52.0 and report.metrics.unestimated_count == 0
        orphan, grounded = by_task["Orphan"], by_task["Grounded"]
        assert (orphan.has_analog, orphan.hours_source, orphan.reference_ids) == (False, "manual", [])
        assert (grounded.has_analog, grounded.hours_source, grounded.reference_ids) == (True, "manual", [1])
        assert row(state, "Grounded")["derived_hours"] == 8.0  # la evidencia se conserva
        assert state["review_metrics"] == report.metrics.model_dump(mode="json")
        assert {p.task for p in report.weak_points} == {"Contra", "Low", "Orphan"}  # la edición no borra señales

    async def test_non_finite_totals_are_rejected_before_consuming_the_gate(self):
        fakes = Fakes()
        graph, config = await to_final(fakes.deps())
        decision = {
            "gate": FINAL_GATE,
            "validated": True,
            "hours": [
                {"module": "Core", "task": "Orphan", "manual_hours": 1e308},
                {"module": "Core", "task": "Grounded", "manual_hours": 1e308},
            ],
        }
        before = await values(graph, config)
        with pytest.raises(InvalidDecision):
            await resume_gate(graph, config, gate=FINAL_GATE, revision=1, decision=decision)
        assert await pending_gate(graph, config) == {"gate": FINAL_GATE, "revision": 1}
        assert await values(graph, config) == before
        # Un resume que esquiva el servicio también lo rechaza el nodo.
        with pytest.raises(RefinedStateError):
            await graph.ainvoke(Command(resume=decision), config)
        assert await pending_gate(graph, config) == {"gate": FINAL_GATE, "revision": 1}

    def test_reconcile_rejects_non_finite_and_unknown_keys(self):
        rows = [ReviewTask(module="M", task="A", position=0, has_match=False)]
        big = HoursEdit(module="M", task="A", manual_hours=1.7e308)
        assert math.isfinite(reconcile_final_review(rows, [big], revision=2).report.metrics.total_hours)
        rows2 = [*rows, ReviewTask(module="M", task="B", position=1, has_match=False)]
        with pytest.raises(RefinedStateError):
            reconcile_final_review(rows2, [big, HoursEdit(module="M", task="B", manual_hours=1.7e308)], revision=2)
        with pytest.raises(RefinedStateError):
            reconcile_final_review(rows, [HoursEdit(module="M", task="Z", manual_hours=1.0)], revision=2)

    async def test_narrative_whose_input_changes_becomes_stale(self):
        fakes = Fakes()
        graph, config = await to_final(fakes.deps())
        assert (await values(graph, config))["analysis"]["status"] == "accepted"
        await finish(
            graph,
            config,
            {
                "gate": FINAL_GATE,
                "validated": True,
                "hours": [{"module": "Core", "task": "Grounded", "manual_hours": 20}],
            },
        )
        state = await values(graph, config)
        assert state["analysis"] == {"status": "stale", "revision": 2, "reason": "input_changed"}
        assert len(fakes.analyze_calls) == 1  # sin llamadas adicionales

    async def test_unchanged_narrative_survives_reconciliation(self):
        fakes = Fakes()
        graph, config = await to_final(fakes.deps())
        before = (await values(graph, config))["analysis"]
        await finish(graph, config, {"gate": FINAL_GATE, "validated": True})
        state = await values(graph, config)
        assert state["analysis"]["status"] == "accepted" and state["analysis"]["revision"] == 2
        assert state["analysis"]["rendered"] == before["rendered"] and len(fakes.analyze_calls) == 1

    def test_verify_narrative_checks_signal_position_and_action(self):
        report = build_reliability_report(
            [
                ReviewTask(module="M", task="A", position=0, derived_hours=8.0, has_match=True, reliability=0.2),
                ReviewTask(module="M", task="B", position=1, has_match=False),
            ],
            revision=1,
        )

        def verify(*notes):
            return verify_narrative(AnalysisNarrative(weak_point_notes=list(notes)), report)

        assert verify(note(0, "low_reliability", "review_references"), note(1, "no_match", "confirm_scope")) is None
        assert verify(note(1, "low_reliability")) == "unknown_weak_point"  # señal de otra posición
        assert verify(note(1, "no_match"), note(1, "no_match", "confirm_scope")) == "duplicate_note"
        assert verify(note(1, "no_match", "review_references")) == "action_mismatch"  # B no tiene referencias


# ---------------------------------------------------------------------------------------------------------------
# 4.2 Proposal Agent sobre la revisión validada
# ---------------------------------------------------------------------------------------------------------------


VALIDATE = {"gate": FINAL_GATE, "validated": True}
ORPHAN_12 = [{"module": "Core", "task": "Orphan", "manual_hours": 12.0}]


class TestProposal:
    async def test_node_generates_from_the_validated_revision(self):
        gen = ProposalGen()
        svc = service(gen)
        graph, config = await to_final(Fakes().deps(proposal=svc))
        nodes = await finish(graph, config, {**VALIDATE, "hours": ORPHAN_12, "want_proposal": True})
        assert nodes == ["final_review", "proposal"]
        state = await values(graph, config)
        assert state["outcome"] == "validated" and state["execution_status"] == "completed"
        record = state["proposal"]
        assert record["status"] == "completed" and record["revision"] == 2
        proposal = Proposal.model_validate(record["proposal"])

        # Cifras, alcance y referencias proceden de la revisión, no del LLM.
        rows = rows_of(state)
        assert [(ln.module, ln.task, ln.hours, ln.hours_source, ln.has_analog) for ln in proposal.basis.lines] == [
            (r.module, r.task, r.effective_hours, r.hours_source, r.has_match) for r in rows
        ]
        assert [[(ref.source_id, ref.budget_id) for ref in ln.references] for ln in proposal.basis.lines] == [
            [(ref.source_id, ref.budget_id) for ref in r.references] for r in rows
        ]
        metrics = compute_metrics(rows)
        assert proposal.basis.total_hours == metrics.total_hours == 40.0
        assert proposal.basis.manual_total_hours == 12.0 and proposal.basis.derived_total_hours == 28.0
        assert proposal.basis_sha256 == proposal.basis.fingerprint()
        assert gen.calls == 1 and gen.bases[0] == proposal.basis
        # La petición explícita posterior reutiliza la propuesta de esa revisión sin otro despacho.
        again = await request_proposal(graph, config, svc)
        assert again == proposal and gen.calls == 1

    async def test_validation_without_request_skips_the_node_then_explicit_request_generates_once(self):
        gen = ProposalGen()
        svc = service(gen)
        graph, config = await to_final(Fakes().deps(proposal=svc))
        nodes = await finish(graph, config, {**VALIDATE, "want_proposal": False})
        assert nodes == ["final_review"] and gen.calls == 0
        state = await values(graph, config)
        assert state["outcome"] == "validated" and state["proposal"] is None

        first = await request_proposal(graph, config, svc)
        second = await request_proposal(graph, config, svc)
        assert first == second and gen.calls == 1 and first.basis.revision == 2
        assert (await values(graph, config)) == state  # no se reejecuta el grafo

    async def test_rejected_review_never_generates(self):
        gen = ProposalGen()
        svc = service(gen)
        graph, config = await to_final(Fakes().deps(proposal=svc))
        nodes = await finish(graph, config, {"gate": FINAL_GATE, "validated": False, "want_proposal": True})
        assert nodes == ["final_review"]
        state = await values(graph, config)
        assert state["outcome"] == "needs_review"
        assert state["proposal"] == {"status": "not_allowed", "kind": "review_rejected"}
        with pytest.raises(ProposalNotAllowed):
            await request_proposal(graph, config, svc)
        assert gen.calls == 0

    async def test_pending_review_is_not_allowed(self):
        gen = ProposalGen()
        svc = service(gen)
        graph, config = await to_final(Fakes().deps(proposal=svc))
        with pytest.raises(ProposalNotAllowed):
            await request_proposal(graph, config, svc)
        with pytest.raises(ProposalNotAllowed):
            await svc.request(await values(graph, config))
        assert gen.calls == 0

    async def test_flag_off_skips_the_node_and_refuses_explicit_requests(self):
        gen = ProposalGen()
        svc = service(gen, enabled=False)
        graph, config = await to_final(Fakes().deps(proposal=svc))
        nodes = await finish(graph, config, {**VALIDATE, "want_proposal": True})
        assert nodes == ["final_review"]
        state = await values(graph, config)
        assert state["outcome"] == "validated" and state["proposal"] == {"status": "disabled"}
        with pytest.raises(ProposalDisabled):
            await request_proposal(graph, config, svc)
        assert gen.calls == 0

    async def test_without_service_the_request_is_recorded_as_disabled(self):
        graph, config = await to_final(Fakes().deps())
        await finish(graph, config, {**VALIDATE, "want_proposal": True})
        assert (await values(graph, config))["proposal"] == {"status": "disabled"}

    async def test_invented_figure_rejects_the_proposal_and_keeps_the_validated_outcome(self):
        gen = ProposalGen(invent=True)
        svc = service(gen)
        graph, config = await to_final(Fakes().deps(proposal=svc))
        await finish(graph, config, {**VALIDATE, "want_proposal": True})
        state = await values(graph, config)
        assert state["outcome"] == "validated"
        assert state["proposal"] == {"status": "rejected", "kind": "emphasis_mismatch", "revision": 2}
        with pytest.raises(ProposalUnavailable):
            await request_proposal(graph, config, svc)
        assert gen.calls == 1  # un intento rechazado no origina otro despacho

    async def test_out_of_scope_line_note_is_rejected(self):
        class OutOfScope(ProposalGen):
            async def __call__(self, basis):
                self.calls += 1
                return ProposalNarrative(
                    line_notes=[LineNote(position=99, emphasis="pending_estimate")],
                    assumptions=["scope_limited_to_lines"],
                )

        svc = service(OutOfScope())
        graph, config = await to_final(Fakes().deps())
        await finish(graph, config, VALIDATE)
        with pytest.raises(ProposalRejected) as exc:
            await request_proposal(graph, config, svc)
        assert exc.value.kind == "out_of_scope_line"

    async def test_concurrent_requests_dispatch_once(self):
        barrier = asyncio.Event()
        gen = ProposalGen(barrier=barrier)
        svc = service(gen)
        graph, config = await to_final(Fakes().deps())
        await finish(graph, config, VALIDATE)
        first = asyncio.create_task(request_proposal(graph, config, svc))
        await asyncio.sleep(0)
        while gen.calls == 0:
            await asyncio.sleep(0)
        with pytest.raises(ProposalUnavailable) as competitor:
            await request_proposal(graph, config, svc)
        assert competitor.value.kind == "in_progress"
        barrier.set()
        proposal = await first
        assert await request_proposal(graph, config, svc) == proposal and gen.calls == 1

    async def test_uncertain_generation_is_not_redispatched(self):
        gen = ProposalGen(fail=TimeoutError("lost response CENTINELA"))
        svc = service(gen)
        graph, config = await to_final(Fakes().deps(proposal=svc))
        await finish(graph, config, {**VALIDATE, "want_proposal": True})
        state = await values(graph, config)
        assert state["proposal"] == {"status": "uncertain", "kind": "generation_failed", "revision": 2}
        assert "CENTINELA" not in json.dumps(state["proposal"])
        with pytest.raises(ProposalUnavailable):
            await request_proposal(graph, config, svc)
        assert gen.calls == 1

    async def test_f10_block_releases_the_reservation(self):
        gen = ProposalGen(fail=ModelUnavailable("model_unavailable"))
        store = InMemoryProposalStore()
        graph, config = await to_final(Fakes().deps())
        await finish(graph, config, VALIDATE)
        with pytest.raises(ProposalBlocked):
            await request_proposal(graph, config, service(gen, store=store))
        assert await store.get(WF, 2) is None
        retry = ProposalGen()
        assert (await request_proposal(graph, config, service(retry, store=store))).basis.revision == 2

    async def test_inconsistent_or_unauthorized_state_is_refused_without_generation(self):
        gen = ProposalGen()
        svc = service(gen)
        graph, config = await to_final(Fakes().deps())
        await finish(graph, config, VALIDATE)
        state = await values(graph, config)

        tampered_total = {**state, "review_metrics": {**state["review_metrics"], "total_hours": 999.0}}
        forged_decision = {**state, "final_decision": {**state["final_decision"], "validated": False}}
        stale_report = {**state, "reliability_report": {**state["reliability_report"], "revision": 1}}
        rows = [dict(r) for r in state["review_tasks"]]
        rows[0]["derived_hours"] = 1e308
        rows[1]["derived_hours"] = 1e308
        non_finite = {**state, "review_tasks": rows}
        edited_hours = {
            **state,
            "review_tasks": [{**state["review_tasks"][0], "manual_hours": 1.0}, *state["review_tasks"][1:]],
        }
        cases = {
            "report_inconsistent": [tampered_total, stale_report, edited_hours],
            "review_not_validated": [forged_decision, {**state, "outcome": "needs_review"}],
            "non_finite_totals": [non_finite],
        }
        for kind, states in cases.items():
            for bad in states:
                with pytest.raises(ProposalNotAllowed) as exc:
                    await svc.request(bad)
                assert exc.value.kind == kind
        assert gen.calls == 0

    async def test_reused_proposal_must_match_the_revision_basis(self):
        gen = ProposalGen()
        store = InMemoryProposalStore()
        svc = service(gen, store=store)
        graph, config = await to_final(Fakes().deps())
        await finish(graph, config, VALIDATE)
        proposal = await request_proposal(graph, config, svc)
        forged = proposal.model_copy(update={"basis_sha256": "0" * 64})
        await store.complete(WF, 2, forged)
        with pytest.raises(ProposalNotAllowed):
            await request_proposal(graph, config, svc)
        assert gen.calls == 1

    async def test_proposal_step_prompt_and_strict_schema(self):
        graph, config = await to_final(Fakes().deps())
        await finish(graph, config, {**VALIDATE, "hours": ORPHAN_12})
        basis = validated_basis(await values(graph, config))
        messages = build_proposal_messages(basis)
        assert "<basis>" in messages[1]["content"] and '"hours_source": "manual"' in messages[1]["content"]
        assert "CENTINELA-TRANSCRIPCION" not in json.dumps(messages)

        async def extra_numbers(messages, accept=None, **options):
            payload = {"assumptions": ["scope_limited_to_lines"], "total_hours": 1.0}
            return Completion(text=json.dumps(payload))

        with pytest.raises(RuntimeError):
            await make_proposal_step(extra_numbers)(basis)

        async def valid(messages, accept=None, **options):
            payload = {
                "line_notes": [{"position": 4, "emphasis": "manual_estimate"}],
                "assumptions": ["manual_hours_consultant"],
            }
            return Completion(text=json.dumps(payload))

        narrative = await make_proposal_step(valid)(basis)
        assert narrative.line_notes == [LineNote(position=4, emphasis="manual_estimate")]


# ---------------------------------------------------------------------------------------------------------------
# 4.3 Runner académico
# ---------------------------------------------------------------------------------------------------------------


class TestAcademicRunner:
    def _main(self):
        import importlib.util
        from pathlib import Path

        path = Path(__file__).resolve().parent.parent / "scripts" / "run_refined_s13.py"
        spec = importlib.util.spec_from_file_location("run_refined_s13", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    @pytest.mark.parametrize("argv", [[], ["--stub"], ["--memory"]])
    def test_refuses_without_memory_and_stub(self, argv, capsys):
        assert self._main().main(argv) == 2
        assert "Refused" in capsys.readouterr().err

    @pytest.mark.parametrize("scenario", ["aligned", "meridiano"])
    async def test_full_walk_reaches_end_with_both_gates(self, scenario):
        report, ok = await self._main().run(scenario)
        assert ok, report["evidence_levels"]["structural"]
        assert [g["gate"] for g in report["gates"]] == [STRUCTURE_GATE, FINAL_GATE]
        assert report["recursion_limit"] == 50 and report["proposal"]["status"] == "completed"
        assert report["llm_calls"].count("classification") == 1 and report["llm_calls"].count("proposal") == 1
        if scenario == "aligned":
            assert report["recovery"]["status"] == "applied" and report["recovery_requests"] == 3
