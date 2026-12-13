"""B03 · Session 13 – Refined: Send por tarea, reducer y join, recuperación sobre el resultado consolidado y
continuación local del agente con `store=False`.

Offline: `MemorySaver`, recuperador guionizado y el SDK de OpenAI sustituido por `FakeResponsesClient` (respuestas
construidas con los modelos reales del SDK). Prueban contratos de ingeniería (recuentos, orden, paralelismo,
payloads), no la calidad semántica de ningún modelo.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json

import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from app.domain.refined import merge_task_results
from app.domain.refined.classification import RefinedClassification
from app.domain.refined.graph import (
    FINAL_GATE,
    REFINED_MAX_CONCURRENCY,
    STRUCTURE_GATE,
    RefinedDeps,
    RefinedFailure,
    build_refined_graph,
    initial_state,
    make_refined_nodes,
    pending_gate,
    run_config,
    validate_resume,
)
from app.domain.refined.state import ApprovedTask, TaskBranchResult, approve_structure, task_key
from app.domain.refined.steps import (
    approved_modules,
    make_estimate_task_step,
    make_recovery_step,
    make_resolve_options_step,
)
from app.domain.task_recovery import RecoveryConsistencyError, TaskRecoveryConductor
from app.foundation.llm import lifecycle
from app.foundation.llm.responses import ResponsesClient, build_request
from app.foundation.llm.runtime_config import RetrievalToggles
from app.generation.agentic.task_recovery_agent import ENCRYPTED_REASONING, LOCAL_CONTINUATION_UNAVAILABLE
from app.generation.rag.errors import RetrievalError
from app.generation.rag.schemas import (
    EstimationQuery,
    StructureModule,
    StructureResult,
    StructureTask,
    TaskHoursEstimate,
    TaskHoursModuleInput,
    TaskHoursResult,
    TaskHoursTaskInput,
)
from app.generation.rag.task_hours import TaskHoursEstimator, TaskHoursOptions
from tests._agent_fakes import FakeResponsesClient, message_item
from tests._grounded import Completion
from tests._task_recovery import (
    AUTH,
    LOCAL_MODEL,
    PRICES,
    ScriptedRetriever,
    client_for,
    derive_call,
    local_continuation_entry,
    local_settings,
    registered_local_destination,
    resp,
    search_call,
    settings,
    task_chunk,
)


@pytest.fixture(autouse=True)
def _local_destination():
    """A01-R2 H04: the local continuation needs positive support; only a FICTITIOUS ID is registered here."""
    with registered_local_destination():
        yield


WF = "0f8fad5b-d9cb-469f-a165-70867728950e"
TRANSCRIPT = "Plataforma de operaciones con tres procesos."
BRIEF = EstimationQuery(function="Operations platform")
OPTIONS = TaskHoursOptions(
    task_hours_top_k=5,
    task_hours_distance_threshold=0.5,
    search_mode="vector",
    rerank=False,
    synthesis_enabled=False,
    synthesis_contradiction_threshold=0.4,
)


def proposal(*groups: tuple[str, list[str]]) -> StructureResult:
    return StructureResult(
        modules=[
            StructureModule(name=name, tasks=[StructureTask(name=t, description=f"About {t}.") for t in tasks])
            for name, tasks in groups
        ]
    )


def grounded(task: ApprovedTask, hours: float = 8.0) -> TaskHoursEstimate:
    return TaskHoursEstimate(
        module=task.module, task=task.task, estimated_hours=hours, reliability=0.8, has_match=True, dispersion=0.1
    )


class Branches:
    """Fake de la operación por tarea con contadores, techo observado, barrera y fallos programados."""

    def __init__(self, *, delay=None, barrier: asyncio.Barrier | None = None, fail_once: set[str] = frozenset()):
        self.delay = delay or (lambda task: 0.0)
        self.barrier = barrier
        self.fail_once = set(fail_once)
        self.calls: list[tuple[str, TaskHoursOptions]] = []
        self.completed: list[int] = []
        self.resolves = 0
        self.inflight = 0
        self.peak = 0

    async def resolve(self) -> TaskHoursOptions:
        self.resolves += 1
        return OPTIONS

    async def estimate(self, task: ApprovedTask, options: TaskHoursOptions) -> TaskHoursEstimate:
        self.calls.append((task.key, options))
        self.inflight += 1
        self.peak = max(self.peak, self.inflight)
        try:
            if self.barrier is not None:
                await asyncio.wait_for(self.barrier.wait(), timeout=2)
            await asyncio.sleep(self.delay(task))
            if task.task in self.fail_once:
                self.fail_once.discard(task.task)
                raise RetrievalError("vector store unavailable")
            self.completed.append(task.position)
            return grounded(task)
        finally:
            self.inflight -= 1


def deps_for(structure: StructureResult, branches: Branches, recover=None, resolve=None, estimate=None) -> RefinedDeps:
    async def classify(transcript: str) -> RefinedClassification:
        return RefinedClassification(complexity="medium", brief=BRIEF)

    async def structure_step(query, effort) -> StructureResult:
        return structure

    return RefinedDeps(
        classify=classify,
        structure=structure_step,
        resolve_options=resolve or branches.resolve,
        estimate_task=estimate or branches.estimate,
        recover=recover,
    )


async def start(deps: RefinedDeps, *, max_concurrency: int = REFINED_MAX_CONCURRENCY):
    graph = build_refined_graph(MemorySaver(), deps)
    config = run_config(WF, max_concurrency=max_concurrency)
    await graph.ainvoke(initial_state(WF, TRANSCRIPT), config)
    return graph, config


async def resume_counting(graph, config, decision: dict) -> list[str]:
    """Reanuda Gate 1 (validado como en el servicio) y devuelve los nodos que emitieron update, en orden."""
    parsed = await validate_resume(graph, config, gate=STRUCTURE_GATE, revision=0, decision=decision)
    nodes: list[str] = []
    async for chunk in graph.astream(
        Command(resume=parsed.model_dump(mode="json", exclude_unset=True)), config, stream_mode="updates"
    ):
        nodes.extend(chunk)
    return nodes


APPROVE = {"gate": STRUCTURE_GATE, "action": "approve"}


async def values(graph, config) -> dict:
    return (await graph.aget_state(config)).values


# ---------------------------------------------------------------------------------------------------------------
# 3.1 · Operación por tarea compartida con estimate_all
# ---------------------------------------------------------------------------------------------------------------

PARITY_MODULES = [
    TaskHoursModuleInput(
        name="Ops",
        tasks=[TaskHoursTaskInput(name=n, description=f"About {n}.") for n in ("Alpha", "Beta", "Gamma", "Delta")],
    ),
    TaskHoursModuleInput(name="Back", tasks=[TaskHoursTaskInput(name="Epsilon")]),
]


def parity_retriever(error_on: str | None = None) -> ScriptedRetriever:
    retriever = ScriptedRetriever(
        {
            "Task: Alpha": [task_chunk(1, 20, 0.10), task_chunk(2, 22, 0.12)],
            "Task: Beta": [task_chunk(3, 99, 0.90)],  # sin análogo bajo el umbral
            "Task: Gamma": [task_chunk(4, 10, 0.10), task_chunk(5, 90, 0.15)],  # contradicción
            "Task: Delta": [task_chunk(6, 12, 0.30)],
        }
    )
    if error_on is not None:
        original = retriever.search

        async def search(query_text, **kw):
            if error_on in query_text:
                raise RetrievalError("vector store unavailable")
            return await original(query_text, **kw)

        retriever.search = search
    return retriever


class ConstantReason:
    """Generador de la síntesis con el mismo contrato que `generate_from_messages`; siempre la misma razón."""

    def __init__(self) -> None:
        self.models: list[str | None] = []

    async def __call__(self, messages, accept=None, **options) -> Completion:
        self.models.append(options.get("model"))
        return Completion(text=json.dumps({"reason": "Los precedentes discrepan."}), model="m", provider="openai")


class Overrides:
    def __init__(self, cfg, **changes) -> None:
        self.toggles = dataclasses.replace(RetrievalToggles.from_settings(cfg), **changes)

    async def effective(self) -> RetrievalToggles:
        return self.toggles


def _sorted_calls(retriever) -> list[str]:
    return sorted(json.dumps(call, sort_keys=True, default=str) for call in retriever.calls)


class TestPerTaskOperation:
    @pytest.mark.parametrize(
        "changes,synthesis_model",
        [
            ({}, None),
            ({"search_mode": "hybrid"}, None),
            ({"rerank": True, "task_hours_top_k": 2}, None),
            ({"synthesis_enabled": True, "synthesis_contradiction_threshold": 0.3}, None),
            ({"synthesis_enabled": True, "rerank": True, "search_mode": "hybrid"}, "gpt-4o"),
            ({"task_hours_distance_threshold": 0.95}, None),
        ],
    )
    async def test_branch_operation_matches_estimate_all(self, changes, synthesis_model):
        cfg = settings(synthesis_model=synthesis_model)
        overrides = Overrides(cfg, **changes)
        gen_all, gen_one = ConstantReason(), ConstantReason()
        ret_all, ret_one = parity_retriever(), parity_retriever()
        historical = await TaskHoursEstimator(cfg, ret_all, runtime_retrieval=overrides, generate=gen_all).estimate_all(
            PARITY_MODULES
        )
        estimator = TaskHoursEstimator(cfg, ret_one, runtime_retrieval=overrides, generate=gen_one)
        options = await estimator.resolve_options()
        branches = [
            await estimator.estimate_task(module.name, task.name, task.description, options)
            for module in PARITY_MODULES
            for task in module.tasks
        ]
        # Mismas tareas, orden, horas, vecinos, rangos y fiabilidad; mismas búsquedas y mismos modelos de síntesis.
        assert TaskHoursResult(tasks=branches) == historical
        assert _sorted_calls(ret_one) == _sorted_calls(ret_all)
        assert sorted(map(str, gen_one.models)) == sorted(map(str, gen_all.models))
        if changes.get("synthesis_enabled"):
            assert any(estimate.hours_range for estimate in branches) and set(gen_one.models) == {synthesis_model}
        else:
            assert gen_one.models == [] and not any(estimate.hours_range for estimate in branches)

    async def test_options_snapshot_is_serializable_and_reflects_runtime_overrides(self):
        cfg = settings(synthesis_model="gpt-4o")
        estimator = TaskHoursEstimator(
            cfg, parity_retriever(), runtime_retrieval=Overrides(cfg, task_hours_top_k=3, rerank=True)
        )
        options = await estimator.resolve_options()
        assert (options.task_hours_top_k, options.rerank, options.synthesis_model) == (3, True, "gpt-4o")
        assert TaskHoursOptions.model_validate(json.loads(options.model_dump_json())) == options
        with pytest.raises(Exception):
            TaskHoursOptions.model_validate({**options.model_dump(), "unexpected": 1})

    async def test_retrieval_failure_propagates_with_the_same_error(self):
        cfg = settings()
        with pytest.raises(RetrievalError):
            await TaskHoursEstimator(cfg, parity_retriever("Task: Gamma")).estimate_all(PARITY_MODULES)
        estimator = TaskHoursEstimator(cfg, parity_retriever("Task: Gamma"))
        options = await estimator.resolve_options()
        assert (await estimator.estimate_task("Ops", "Alpha", None, options)).has_match
        with pytest.raises(RetrievalError):
            await estimator.estimate_task("Ops", "Gamma", None, options)

    async def test_branch_step_uses_the_shared_operation(self):
        cfg = settings()
        estimator = TaskHoursEstimator(cfg, parity_retriever())
        step = make_estimate_task_step(estimator)
        options = await make_resolve_options_step(estimator)()
        task = approve_structure(WF, 1, [_module("Ops", ["Alpha"])])[0]
        assert await step(task, options) == await estimator.estimate_task("Ops", "Alpha", "About Alpha.", options)


def _module(name: str, tasks: list[str]):
    from app.domain.refined.state import StructureModuleEdit, StructureTaskEdit

    return StructureModuleEdit(name=name, tasks=[StructureTaskEdit(name=t, description=f"About {t}.") for t in tasks])


# ---------------------------------------------------------------------------------------------------------------
# 3.2 · Send, reducer y join
# ---------------------------------------------------------------------------------------------------------------


class TestFanOut:
    async def test_n_tasks_give_n_branches_one_snapshot_and_one_join(self):
        branches = Branches()
        graph, config = await start(deps_for(proposal(("A", ["a1", "a2"]), ("B", ["b1", "b2", "b3"])), branches))
        nodes = await resume_counting(graph, config, APPROVE)

        assert nodes.count("estimate_task") == 5 and len(branches.calls) == 5
        assert len({key for key, _ in branches.calls}) == 5  # cada tarea, una sola rama
        assert nodes.count("dispatch") == 1 and nodes.count("join") == 1 and branches.resolves == 1
        assert all(options == OPTIONS for _, options in branches.calls)  # mismo snapshot en todas las ramas
        state = await values(graph, config)
        assert state["task_options"] == OPTIONS.model_dump(mode="json")
        assert await pending_gate(graph, config) == {"gate": FINAL_GATE, "revision": 1}
        assert len(state["task_results"]) == 5 and state["review_metrics"]["task_count"] == 5

    async def test_branches_run_in_parallel(self):
        # La barrera solo se abre si las cuatro ramas están dentro a la vez: con ejecución secuencial vencería el plazo.
        branches = Branches(barrier=asyncio.Barrier(4))
        graph, config = await start(deps_for(proposal(("A", ["a1", "a2", "a3", "a4"])), branches), max_concurrency=4)
        await resume_counting(graph, config, APPROVE)
        assert branches.peak == 4 and len(branches.completed) == 4

    @pytest.mark.parametrize("limit", [1, 3, REFINED_MAX_CONCURRENCY])
    async def test_concurrency_ceiling_is_respected(self, limit):
        branches = Branches(delay=lambda task: 0.01)
        tasks = [f"t{i:02d}" for i in range(12)]
        graph, config = await start(deps_for(proposal(("A", tasks)), branches), max_concurrency=limit)
        await resume_counting(graph, config, APPROVE)
        assert len(branches.calls) == 12 and branches.peak == limit

    async def test_out_of_order_arrival_consolidates_in_approved_order(self):
        tasks = ["first", "second", "third", "fourth"]
        branches = Branches(delay=lambda task: 0.02 * (len(tasks) - task.position))
        graph, config = await start(deps_for(proposal(("A", tasks[:2]), ("B", tasks[2:])), branches))
        await resume_counting(graph, config, APPROVE)
        assert branches.completed == [3, 2, 1, 0]  # llegaron al revés
        rows = (await values(graph, config))["review_tasks"]
        assert [row["task"] for row in rows] == tasks and [row["position"] for row in rows] == [0, 1, 2, 3]

    async def test_zero_tasks_reach_the_join_without_search(self):
        branches = Branches()
        recover_calls = []

        async def recover(*args):
            recover_calls.append(args)

        graph, config = await start(deps_for(proposal(("A", ["a1"])), branches, recover=recover))
        nodes = await resume_counting(graph, config, {**APPROVE, "modules": []})
        assert nodes.count("join") == 1 and "estimate_task" not in nodes
        assert branches.calls == [] and branches.resolves == 0 and recover_calls == []
        state = await values(graph, config)
        assert state["review_metrics"]["backed_ratio"] == 0 and state["recovery"]["status"] == "not_needed"
        assert await pending_gate(graph, config) == {"gate": FINAL_GATE, "revision": 1}

    async def test_rejected_gate_one_dispatches_zero_branches(self):
        branches = Branches()
        graph, config = await start(deps_for(proposal(("A", ["a1", "a2"])), branches))
        nodes = await resume_counting(graph, config, {"gate": STRUCTURE_GATE, "action": "reject"})
        assert not {"dispatch", "estimate_task", "join"} & set(nodes)
        assert branches.calls == [] and branches.resolves == 0
        state = await values(graph, config)
        assert (state["execution_status"], state["outcome"]) == ("completed", "needs_review")

    async def test_150_tasks_fit_the_finite_recursion_limit(self):
        branches = Branches()
        groups = [(f"M{m}", [f"t{t}" for t in range(30)]) for m in range(5)]
        graph, config = await start(deps_for(proposal(*groups), branches))
        nodes = await resume_counting(graph, config, APPROVE)
        assert len(branches.calls) == 150 and nodes.count("join") == 1
        assert config["recursion_limit"] < 150  # las ramas ocupan un único superstep

    def test_run_config_rejects_an_invalid_ceiling(self):
        for bad in (0, -1, True, 2.5):
            with pytest.raises(ValueError):
                run_config(WF, max_concurrency=bad)


class TestBranchIdentityAndReplay:
    def _payload(self, revision: int = 1, **task_changes) -> dict:
        task = approve_structure(WF, 1, [_module("A", ["a1", "a2"])])[1]
        return {
            "workflow_id": WF,
            "revision": revision,
            "task": {**task.model_dump(mode="json"), **task_changes},
            "options": OPTIONS.model_dump(mode="json"),
        }

    async def test_branch_of_an_unauthorized_revision_is_rejected_before_any_search(self):
        branches = Branches()
        nodes = make_refined_nodes(deps_for(proposal(("A", ["a1"])), branches))
        for payload in (
            self._payload(revision=0),  # rama aprobada en la revisión 1 enviada como revisión 0
            self._payload(revision=2),
            self._payload(position=0),  # posición forjada para el mismo branch_id
            self._payload(branch_id="f" * 32),
        ):
            with pytest.raises(RefinedFailure) as exc:
                await nodes["estimate_task"](payload)
            assert exc.value.kind == "branch_revision_unauthorized"
        with pytest.raises(RefinedFailure) as exc:
            await nodes["estimate_task"]({"workflow_id": WF, "revision": 1})
        assert exc.value.kind == "branch_payload_invalid"
        assert branches.calls == []

    async def test_estimate_for_another_task_is_rejected(self):
        async def wrong(task, options):
            return TaskHoursEstimate(module=task.module, task="other", has_match=False)

        nodes = make_refined_nodes(deps_for(proposal(("A", ["a1"])), Branches(), estimate=wrong))
        with pytest.raises(RefinedFailure) as exc:
            await nodes["estimate_task"](self._payload())
        assert exc.value.kind == "estimate_misaligned"

    async def test_replayed_branch_update_is_idempotent(self):
        nodes = make_refined_nodes(deps_for(proposal(("A", ["a1"])), Branches()))
        first = await nodes["estimate_task"](self._payload())
        again = await nodes["estimate_task"](self._payload())
        assert first == again
        merged = merge_task_results({}, first["task_results"])
        assert merge_task_results(merged, again["task_results"]) == merged

    async def test_join_rejects_results_of_another_revision(self):
        approved = approve_structure(WF, 1, [_module("A", ["a1"])])
        stale = TaskBranchResult(
            module="A",
            task="a1",
            position=0,
            branch_id=approved[0].branch_id,
            revision=0,
            estimate=grounded(approved[0]),
        )
        nodes = make_refined_nodes(deps_for(proposal(("A", ["a1"])), Branches()))
        state = {
            "workflow_id": WF,
            "revision": 1,
            "approved_tasks": [approved[0].model_dump(mode="json")],
            "task_results": {stale.key: stale.model_dump(mode="json")},
        }
        with pytest.raises(RefinedFailure) as exc:
            await nodes["join"](state)
        assert exc.value.kind == "estimate_misaligned"

    async def test_partial_failure_keeps_completed_branches_and_resumes_only_the_failed_one(self):
        tasks = ["ok1", "ok2", "bad", "ok3"]
        # La rama que falla es la más lenta: las demás ya confirmaron su escritura cuando falla.
        branches = Branches(delay=lambda task: 0.05 if task.task == "bad" else 0.0, fail_once={"bad"})
        graph, config = await start(deps_for(proposal(("A", tasks)), branches))
        with pytest.raises(RetrievalError):
            await resume_counting(graph, config, APPROVE)
        assert len(branches.calls) == 4 and (await pending_gate(graph, config)) is None

        nodes: list[str] = []
        async for chunk in graph.astream(None, config, stream_mode="updates"):
            nodes.extend(chunk)
        # Solo se reejecuta la rama fallida; las escrituras confirmadas se conservan y el join consolida una vez.
        assert [key for key, _ in branches.calls].count(task_key("A", "bad")) == 2 and len(branches.calls) == 5
        assert nodes.count("join") == 1
        rows = (await values(graph, config))["review_tasks"]
        assert [row["task"] for row in rows] == tasks
        assert await pending_gate(graph, config) == {"gate": FINAL_GATE, "revision": 1}


# ---------------------------------------------------------------------------------------------------------------
# 3.3 · Recuperación sobre el resultado consolidado
# ---------------------------------------------------------------------------------------------------------------

# Alpha fundamentada; Beta solo tiene un vecino lejano (has_match=false) y un par cercano bajo la reformulación;
# Gamma no tiene nada. Delta fundamentada pero contradictoria (rango con síntesis) y de fiabilidad baja.
RECOVERY_PROPOSAL = proposal(("Ops", ["Alpha task", "Beta task", "Gamma task", "Delta task"]))


def recovery_retriever() -> ScriptedRetriever:
    return ScriptedRetriever(
        {
            "Task: Alpha task": [task_chunk(1, 20, 0.10)],
            "Task: Beta task": [task_chunk(50, 99, 0.90)],
            "Task: Delta task": [task_chunk(60, 5, 0.40), task_chunk(61, 95, 0.42)],
            "Task: beta reformulated": [task_chunk(101, 30, 0.20), task_chunk(102, 40, 0.30)],
        }
    )


def encrypted(n: int) -> dict:
    return {"type": "reasoning", "id": f"rs_{n}", "summary": [], "encrypted_content": f"opaque-{n}"}


def local_script(*, with_reasoning=True) -> list:
    reasoning = (lambda n: [encrypted(n)]) if with_reasoning else (lambda n: [])
    return [
        resp(
            [
                *reasoning(1),
                search_call("t01", "beta reformulated", "s1"),
                search_call("t02", "gamma reformulated", "s2"),
            ],
            1,
        ),
        resp([*reasoning(2), derive_call("t01", [101, 102], "d1")], 2),
        resp([message_item("Beta derived; Gamma unresolved.")], 3),
    ]


class Wiring:
    """Estimador y conductor reales sobre el recuperador guionizado y el SDK simulado, con `estimate_all` vigilado."""

    def __init__(self, script=None, *, client_cls=ResponsesClient, authorization=AUTH, **cfg_kw):
        cfg_kw.setdefault("synthesis_enabled", True)
        cfg_kw.setdefault("synthesis_contradiction_threshold", 0.3)
        self.cfg = local_settings(**cfg_kw)
        self.retriever = recovery_retriever()
        self.estimator = TaskHoursEstimator(self.cfg, self.retriever)
        self.estimate_all_calls = 0
        original = self.estimator.estimate_all

        async def watched(*args, **kwargs):
            self.estimate_all_calls += 1
            return await original(*args, **kwargs)

        self.estimator.estimate_all = watched
        self.fake = FakeResponsesClient(script or [])
        self.conductor = TaskRecoveryConductor(
            self.cfg, self.estimator, self.retriever, client_cls(self.cfg, client=self.fake)
        )
        self.recover_runs = 0
        step = make_recovery_step(self.conductor, authorization)

        async def counted(*args):
            self.recover_runs += 1
            return await step(*args)

        self.deps = RefinedDeps(
            classify=_classify,
            structure=_structure(RECOVERY_PROPOSAL),
            resolve_options=make_resolve_options_step(self.estimator),
            estimate_task=make_estimate_task_step(self.estimator),
            recover=counted,
        )

    async def run(self, decision=APPROVE):
        graph, config = await start(self.deps)
        nodes = await resume_counting(graph, config, decision)
        return graph, config, nodes


async def _classify(transcript):
    return RefinedClassification(complexity="medium", brief=BRIEF)


def _structure(result):
    async def structure(query, effort):
        return result

    return structure


def _row(state, task):
    return next(row for row in state["review_tasks"] if row["task"] == task)


class TestRecoveryAfterJoin:
    async def test_joint_recovery_uses_the_consolidated_result_without_a_second_initial_pass(self):
        wiring = Wiring(local_script())
        graph, config, nodes = await wiring.run()
        state = await values(graph, config)

        assert wiring.estimate_all_calls == 0  # cero pasadas iniciales nuevas
        assert wiring.recover_runs == 1 and len(wiring.fake.requests) == 3  # una recuperación conjunta
        assert nodes.count("join") == 1
        first_input = wiring.fake.requests[0]["input"][0]["content"]
        assert "Beta task" in first_input and "Gamma task" in first_input  # solo has_match=false
        assert "Alpha task" not in first_input and "Delta task" not in first_input
        beta, gamma = _row(state, "Beta task"), _row(state, "Gamma task")
        assert beta["has_match"] and [r["source_id"] for r in beta["references"]] == [101, 102]
        assert not gamma["has_match"] and gamma["references"] == []
        assert state["recovery"] == {
            "status": "applied",
            "candidates": 2,
            "recovered": 1,
            "agent_invoked": True,
            "stopped_reason": "completed",
            "error_kind": None,
            "store": False,
        }
        assert "Beta" not in json.dumps(state["recovery"])  # resumen sin contenido

    async def test_grounded_tasks_with_contradiction_or_low_reliability_are_preserved(self):
        baseline = Wiring()
        # Sin candidatas recuperables: Beta y Gamma tienen análogo en este recuperador.
        baseline.retriever.by_marker["Task: Beta task"] = [task_chunk(70, 12, 0.2)]
        baseline.retriever.by_marker["Task: Gamma task"] = [task_chunk(71, 14, 0.2)]
        graph, config, _ = await baseline.run()
        state = await values(graph, config)
        delta = _row(state, "Delta task")
        assert delta["hours_range"] is not None and delta["reliability"] < 0.35  # señalada pero fundamentada
        assert baseline.recover_runs == 1 and baseline.fake.requests == []  # sin candidatas: ni agente ni SDK
        assert state["recovery"]["status"] == "not_needed" and state["recovery"]["agent_invoked"] is False

        wiring = Wiring(local_script())
        graph, config, _ = await wiring.run()
        recovered = await values(graph, config)
        # Con candidatas recuperadas, las tareas fundamentadas (incluida la contradictoria y poco fiable) no cambian.
        assert wiring.recover_runs == 1 and recovered["recovery"]["status"] == "applied"
        for task in ("Alpha task", "Delta task"):
            assert _row(recovered, task) == _row(state, task)

    async def test_a_limit_discards_every_partial_recovery_atomically(self):
        wiring = Wiring(local_script()[:1], agent_max_iterations=1)
        graph, config, _ = await wiring.run()
        state = await values(graph, config)
        assert len(wiring.fake.requests) == 1
        assert state["recovery"]["status"] == "not_applied_unsatisfactory"
        assert state["recovery"]["stopped_reason"] == "max_iterations" and state["recovery"]["recovered"] == 0
        assert not _row(state, "Beta task")["has_match"] and not _row(state, "Gamma task")["has_match"]

    async def test_misaligned_initial_result_fails_before_the_agent(self):
        wiring = Wiring(local_script())
        approved = approve_structure(WF, 1, [_module("Ops", ["Alpha task", "Beta task"])])
        initial = TaskHoursResult(
            tasks=[TaskHoursEstimate(module="Ops", task=t, has_match=False) for t in ("Beta task", "Alpha task")]
        )
        step = make_recovery_step(wiring.conductor, AUTH)
        with pytest.raises(RefinedFailure) as exc:
            await step(approved, initial, OPTIONS)
        assert exc.value.kind == "recovery_misaligned"
        for bad in (TaskHoursResult(tasks=initial.tasks[:1]), TaskHoursResult(tasks=[])):
            with pytest.raises(RecoveryConsistencyError):
                await wiring.conductor.recover_consolidated(
                    approved_modules(approved), bad, OPTIONS, authorization=AUTH
                )
        assert wiring.fake.requests == [] and wiring.estimate_all_calls == 0

    async def test_recovery_search_reuses_the_snapshot_of_the_branches(self):
        wiring = Wiring(local_script())
        overrides = Overrides(wiring.cfg, task_hours_top_k=4, task_hours_distance_threshold=0.5, search_mode="hybrid")
        wiring.estimator._runtime_retrieval = overrides
        resolve = make_resolve_options_step(wiring.estimator)

        async def resolve_then_change():
            options = await resolve()
            overrides.toggles = dataclasses.replace(overrides.toggles, task_hours_top_k=9)  # cambio tras el snapshot
            return options

        graph, config = await start(dataclasses.replace(wiring.deps, resolve_options=resolve_then_change))
        await resume_counting(graph, config, APPROVE)
        assert len(wiring.fake.requests) == 3  # ramas y recuperación ejecutadas tras el cambio
        assert {(c["top_k"], c["distance_threshold"], c["search_mode"]) for c in wiring.retriever.calls} == {
            (4, 0.5, "hybrid")
        }

    def test_approved_modules_preserve_the_flat_order(self):
        approved = approve_structure(WF, 1, [_module("A", ["x"]), _module("B", ["y"]), _module("A", ["z"])])
        flat = [(m.name, t.name) for m in approved_modules(approved) for t in m.tasks]
        assert flat == [("A", "x"), ("B", "y"), ("A", "z")]


# ---------------------------------------------------------------------------------------------------------------
# 3.4 · Continuación local del agente con store=False
# ---------------------------------------------------------------------------------------------------------------


class LegacyAdapter(ResponsesClient):
    supports_local_continuation = False


class TestLocalContinuation:
    async def test_two_continuations_carry_correlated_tool_calls_locally(self):
        wiring = Wiring(local_script())
        await wiring.run()
        requests = wiring.fake.requests
        assert len(requests) == 3
        for request in requests:
            assert request["store"] is False and "previous_response_id" not in request
            assert request["include"] == [ENCRYPTED_REASONING]

        second = requests[1]["input"]
        assert second[0]["role"] == "user"
        assert {"type": "reasoning", "encrypted_content": "opaque-1"}.items() <= second[1].items()
        calls = [item["call_id"] for item in second if item.get("type") == "function_call"]
        outputs = [item["call_id"] for item in second if item.get("type") == "function_call_output"]
        assert calls == outputs == ["s1", "s2"]  # cada salida correlacionada con su llamada

        third = requests[2]["input"]
        assert third[: len(second)] == second  # el contexto anterior viaja completo
        tail = third[len(second) :]
        assert tail[0]["encrypted_content"] == "opaque-2"
        assert [item["call_id"] for item in tail[1:]] == ["d1", "d1"]
        assert [item["type"] for item in tail[1:]] == ["function_call", "function_call_output"]

    @pytest.mark.parametrize("cause", ["adapter", "destination", "unverified", "real_model", "unknown_model"])
    async def test_incompatible_target_receives_zero_dispatches(self, cause, monkeypatch):
        cfg_kw: dict = {}
        if cause == "destination":
            entry = lifecycle.REGISTRY[("openai", LOCAL_MODEL)]
            monkeypatch.setitem(
                lifecycle.REGISTRY,
                ("openai", LOCAL_MODEL),
                dataclasses.replace(entry, rejected_params=entry.rejected_params | {"include"}),
            )
        elif cause == "unverified":  # registered without the accredited use: no positive support
            monkeypatch.setitem(
                lifecycle.REGISTRY, ("openai", LOCAL_MODEL), local_continuation_entry(verified_uses=frozenset())
            )
        elif cause == "real_model":  # a real ID without an accredited local continuation (A01-R2 H04)
            cfg_kw = {"agent_model": "gpt-5", "model_prices": PRICES}
        elif cause == "unknown_model":  # an ID without an entry is not evidence of support
            cfg_kw = {"agent_model": "gpt-4.1", "model_prices": {"gpt-4.1": PRICES["gpt-5"]}}
        wiring = Wiring(local_script(), client_cls=LegacyAdapter if cause == "adapter" else ResponsesClient, **cfg_kw)
        graph, config = await start(wiring.deps)
        with pytest.raises(RefinedFailure) as exc:
            await resume_counting(graph, config, APPROVE)
        assert exc.value.kind == "recovery_blocked"
        assert wiring.fake.requests == []  # cero despachos
        assert await pending_gate(graph, config) is None
        # La evidencia de las ramas sigue en el checkpoint: el fallo no la descarta.
        assert len((await values(graph, config))["task_results"]) == 4

    async def test_missing_encrypted_reasoning_stops_before_the_next_call(self):
        wiring = Wiring(
            [
                resp(
                    [{"type": "reasoning", "id": "rs_1", "summary": []}, search_call("t01", "beta reformulated", "s1")],
                    1,
                )
            ]
        )
        graph, config, _ = await wiring.run()
        state = await values(graph, config)
        assert len(wiring.fake.requests) == 1  # la continuación no se despacha
        assert state["recovery"]["status"] == "not_applied_unsatisfactory"
        assert state["recovery"]["error_kind"] == LOCAL_CONTINUATION_UNAVAILABLE
        assert not _row(state, "Beta task")["has_match"]

    async def test_missing_authorization_blocks_before_any_call(self):
        wiring = Wiring(local_script(), authorization=None)
        graph, config = await start(wiring.deps)
        with pytest.raises(RefinedFailure) as exc:
            await resume_counting(graph, config, APPROVE)
        assert exc.value.kind == "recovery_blocked" and wiring.fake.requests == []

    async def test_historical_payload_keeps_store_and_previous_response_id(self):
        cfg = settings()
        retriever = recovery_retriever()
        fake = FakeResponsesClient(local_script(with_reasoning=False))
        conductor = TaskRecoveryConductor(cfg, TaskHoursEstimator(cfg, retriever), retriever, client_for(cfg, fake))
        modules = [
            TaskHoursModuleInput(name="Ops", tasks=[TaskHoursTaskInput(name=t) for t in ("Beta task", "Gamma task")])
        ]
        outcome = await conductor.recover(modules, authorization=AUTH)
        assert outcome.evidence.status == "applied" and outcome.evidence.store is True
        assert [r["store"] for r in fake.requests] == [True, True, True]
        assert "previous_response_id" not in fake.requests[0]
        assert [r.get("previous_response_id") for r in fake.requests[1:]] == ["resp_1", "resp_2"]
        assert all("include" not in r for r in fake.requests)
        assert fake.requests[1]["input"][0]["type"] == "function_call_output"  # sin contexto local

    def test_build_request_without_include_is_the_historical_payload(self):
        base = {"model": "gpt-5", "input": "x"}
        assert "include" not in build_request(**base)
        assert build_request(**base, include=[ENCRYPTED_REASONING])["include"] == [ENCRYPTED_REASONING]
