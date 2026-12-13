"""B02 · Session 13 – Refined: clasificación única, Command a estructura, esfuerzo efectivo (F10) y los dos gates.

Sin red ni proveedores reales: fakes inyectados, `MemorySaver` y, para el payload efectivo, el cliente `AsyncOpenAI` real
sobre un `httpx.MockTransport` (se inspecciona el cuerpo JSON que saldría a la red).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command
from openai import AsyncOpenAI as RealAsyncOpenAI

from app.domain.refined import RefinedStateError, branch_id_for, parse_decision
from app.domain.refined.classification import (
    EffortMap,
    RefinedClassification,
    classify_transcript,
    make_classify_step,
    make_structure_step,
)
from app.domain.refined.graph import (
    FINAL_GATE,
    REFINED_RECURSION_LIMIT,
    STRUCTURE_GATE,
    GateConflict,
    InvalidDecision,
    RefinedDeps,
    RefinedFailure,
    build_refined_graph,
    initial_state,
    make_refined_nodes,
    pending_gate,
    resume_gate,
    run_config,
)
from app.foundation.llm.cache import EstimationCache
from app.foundation.llm.lifecycle import ModelUnavailable
from app.foundation.llm.service import generate_from_messages, without_provider_storage
from app.generation.rag.schemas import (
    EstimationQuery,
    StructureModule,
    StructureResult,
    StructureTask,
    TaskHoursEstimate,
    TaskNeighbor,
)
from app.generation.rag.structure import generate_structure
from app.generation.rag.task_hours import TaskHoursOptions
from tests._fakes import openai_settings, patch_settings

WF = "7c9e6679-7425-40de-944b-e07fc1f90ae7"
OPTIONS = TaskHoursOptions(
    task_hours_top_k=5,
    task_hours_distance_threshold=0.5,
    search_mode="vector",
    rerank=False,
    synthesis_enabled=False,
    synthesis_contradiction_threshold=0.4,
)
TRANSCRIPT = "El cliente quiere una tienda online con pagos y login corporativo."
BRIEF = EstimationQuery(function="Online shop with payments", technologies=["Stripe"], sector="ecommerce")
PROPOSAL = StructureResult(
    modules=[
        StructureModule(name="Auth", tasks=[StructureTask(name="Login"), StructureTask(name="Logout")]),
        StructureModule(name="Pagos", description="se descarta", tasks=[StructureTask(name="Checkout")]),
    ]
)


# ---------------------------------------------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------------------------------------------


class Calls:
    def __init__(self, complexity: str = "medium", proposal: StructureResult = PROPOSAL) -> None:
        self.complexity = complexity
        self.proposal = proposal
        self.classify: list[str] = []
        self.structure: list[tuple[EstimationQuery, str]] = []
        # Una llamada por rama (B03): (posición, clave, revisión).
        self.branch_calls: list[tuple[int, str, int]] = []

    async def classify_step(self, transcript: str) -> RefinedClassification:
        self.classify.append(transcript)
        return RefinedClassification(complexity=self.complexity, brief=BRIEF)

    async def structure_step(self, query: EstimationQuery, effort: str) -> StructureResult:
        self.structure.append((query, effort))
        return self.proposal

    @property
    def estimate(self) -> list[tuple[list[str], int]]:
        """Ramas agrupadas por revisión, en orden aprobado: la vista por lotes que usaban las aserciones de B02."""
        by_revision: dict[int, list[tuple[int, str]]] = {}
        for position, key, revision in self.branch_calls:
            by_revision.setdefault(revision, []).append((position, key))
        return [([key for _, key in sorted(items)], revision) for revision, items in sorted(by_revision.items())]

    async def resolve_options(self) -> TaskHoursOptions:
        return OPTIONS

    async def estimate_task_step(self, task, options: TaskHoursOptions) -> TaskHoursEstimate:
        # La revisión de la rama es la del branch_id: se reconstruye para registrar la llamada.
        revision = next(r for r in range(4) if branch_id_for(WF, r, task.position) == task.branch_id)
        self.branch_calls.append((task.position, task.key, revision))
        if task.task == "Checkout":  # sin análogo
            return TaskHoursEstimate(module=task.module, task=task.task, has_match=False)
        return TaskHoursEstimate(
            module=task.module,
            task=task.task,
            estimated_hours=8.0,
            reliability=0.8,
            has_match=True,
            dispersion=0.1,
            neighbors=[TaskNeighbor(source_id=1, budget_id="B-1", estimated_hours=8.0, distance=0.2)],
        )

    def deps(self, effort_map: EffortMap | None = None) -> RefinedDeps:
        return RefinedDeps(
            classify=self.classify_step,
            structure=self.structure_step,
            resolve_options=self.resolve_options,
            estimate_task=self.estimate_task_step,
            effort_map=effort_map or EffortMap(),
        )


async def _start(calls: Calls, effort_map: EffortMap | None = None):
    graph = build_refined_graph(MemorySaver(), calls.deps(effort_map))
    config = run_config(WF)
    result = await graph.ainvoke(initial_state(WF, TRANSCRIPT), config)
    return graph, config, result


async def _to_final(calls: Calls, decision: dict | None = None):
    graph, config, _ = await _start(calls)
    await resume_gate(
        graph,
        config,
        gate=STRUCTURE_GATE,
        revision=0,
        decision=decision or {"gate": STRUCTURE_GATE, "action": "approve"},
    )
    return graph, config


async def _values(graph, config) -> dict:
    return (await graph.aget_state(config)).values


# ---------------------------------------------------------------------------------------------------------------
# 2.1 Clasificación única, Command y esfuerzo efectivo
# ---------------------------------------------------------------------------------------------------------------


class TestClassificationAndStructure:
    async def test_classify_node_hands_off_by_command_to_structure(self):
        calls = Calls()
        nodes = make_refined_nodes(calls.deps())
        command = await nodes["classify"](initial_state(WF, TRANSCRIPT))
        assert isinstance(command, Command) and command.goto == "structure"
        assert command.update == {"complexity": "medium", "brief": BRIEF.model_dump(mode="json")}

    @pytest.mark.parametrize(("complexity", "effort"), [("low", "minimal"), ("medium", "low"), ("high", "medium")])
    async def test_single_classification_brief_and_effort_per_level(self, complexity, effort):
        calls = Calls(complexity=complexity)
        effort_map = EffortMap(low="minimal", medium="low", high="medium")  # distinto de la identidad
        graph, config, result = await _start(calls, effort_map)

        assert calls.classify == [TRANSCRIPT]
        assert calls.structure == [(BRIEF, effort)]  # brief tipado transmitido y esfuerzo mapeado
        assert result["__interrupt__"][0].value == {"gate": STRUCTURE_GATE, "revision": 0}
        state = await _values(graph, config)
        assert state["complexity"] == complexity and state["brief"] == BRIEF.model_dump(mode="json")
        # La propuesta descarta descripciones de módulo (no editables) y conserva nombres y tareas.
        assert state["proposed_modules"][1] == {"name": "Pagos", "tasks": [{"name": "Checkout", "description": None}]}

        # Ninguna reanudación vuelve a clasificar ni a generar la estructura.
        await resume_gate(
            graph, config, gate=STRUCTURE_GATE, revision=0, decision={"gate": STRUCTURE_GATE, "action": "approve"}
        )
        await resume_gate(graph, config, gate=FINAL_GATE, revision=1, decision={"gate": FINAL_GATE, "validated": True})
        assert len(calls.classify) == 1 and len(calls.structure) == 1 and len(calls.estimate) == 1

    async def test_stream_order_is_classify_structure_then_pause(self):
        calls = Calls()
        graph = build_refined_graph(MemorySaver(), calls.deps())
        nodes = [
            next(iter(chunk))
            async for chunk in graph.astream(initial_state(WF, TRANSCRIPT), run_config(WF), stream_mode="updates")
        ]
        assert nodes == ["classify", "structure", "__interrupt__"]

    def test_default_effort_map_and_run_config(self):
        assert [EffortMap().effort_for(c) for c in ("low", "medium", "high")] == ["low", "medium", "high"]
        with pytest.raises(ValueError):
            EffortMap(high="extreme")
        assert run_config(WF) == {
            "configurable": {"thread_id": WF},
            "recursion_limit": REFINED_RECURSION_LIMIT,
            "max_concurrency": 8,
        }

    async def test_invalid_proposed_structure_fails_closed(self):
        duplicated = StructureResult(
            modules=[StructureModule(name="A", tasks=[StructureTask(name="T"), StructureTask(name="T")])]
        )
        with pytest.raises(RefinedFailure) as exc:
            await _start(Calls(proposal=duplicated))
        assert exc.value.kind == "structure_invalid"


# --- Payload efectivo con el adaptador real ----------------------------------------------------------------------


def _wire(mocker, content: str) -> list[dict]:
    sent: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "id": "c",
                "object": "chat.completion",
                "created": 1,
                "model": "gpt-5-mini",
                "choices": [
                    {"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}
                ],
                "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
            },
        )

    def factory(**kwargs):
        return RealAsyncOpenAI(**kwargs, http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))

    mocker.patch("app.foundation.llm.service.AsyncOpenAI", side_effect=factory)
    return sent


STRUCTURE_JSON = json.dumps({"modules": [{"name": "Auth", "tasks": [{"name": "Login"}]}], "assumptions": []})
CLASSIFICATION_JSON = json.dumps({"complexity": "high", "brief": BRIEF.model_dump(mode="json")})


class TestEffectivePayload:
    @pytest.mark.parametrize(("complexity", "effort"), [("low", "minimal"), ("medium", "low"), ("high", "high")])
    async def test_sdk_receives_mapped_effort_and_store_false(self, mocker, complexity, effort):
        patch_settings(mocker, openai_settings(llm_send_temperature=False))
        sent = _wire(mocker, STRUCTURE_JSON)
        step = make_structure_step(without_provider_storage(generate_from_messages), model="gpt-5-mini")
        effort_map = EffortMap(low="minimal", medium="low", high="high")

        result = await step(BRIEF, effort_map.effort_for(complexity))

        assert [m.name for m in result.modules] == ["Auth"]
        assert len(sent) == 1
        body = sent[0]
        assert body["model"] == "gpt-5-mini" and body["reasoning_effort"] == effort and body["store"] is False
        assert "temperature" not in body

    async def test_f10_blocks_incompatible_effort_before_cache_and_dispatch(self, mocker):
        patch_settings(mocker, openai_settings(llm_send_temperature=False))
        sent = _wire(mocker, STRUCTURE_JSON)
        cache_get = mocker.patch.object(EstimationCache, "get", new=AsyncMock(return_value=None))
        step = make_structure_step(without_provider_storage(generate_from_messages), model="gpt-5-mini")

        with pytest.raises(ModelUnavailable) as exc:
            await step(BRIEF, EffortMap(high="xhigh").effort_for("high"))

        assert "xhigh" in exc.value.detail and "gpt-5-mini" in exc.value.detail  # sin sustituir el modelo
        assert sent == [] and cache_get.await_count == 0

    async def test_f10_block_inside_the_graph_dispatches_nothing_and_never_pauses(self, mocker):
        patch_settings(mocker, openai_settings(llm_send_temperature=False))
        sent = _wire(mocker, STRUCTURE_JSON)
        calls = Calls(complexity="high")
        deps = RefinedDeps(
            classify=calls.classify_step,
            structure=make_structure_step(without_provider_storage(generate_from_messages), model="gpt-5-mini"),
            resolve_options=calls.resolve_options,
            estimate_task=calls.estimate_task_step,
            effort_map=EffortMap(high="xhigh"),
        )
        graph = build_refined_graph(MemorySaver(), deps)
        with pytest.raises(ModelUnavailable):
            await graph.ainvoke(initial_state(WF, TRANSCRIPT), run_config(WF))
        assert sent == [] and await pending_gate(graph, run_config(WF)) is None

    async def test_classifier_is_one_structured_call(self, mocker):
        patch_settings(mocker, openai_settings())
        sent = _wire(mocker, CLASSIFICATION_JSON)
        step = make_classify_step(without_provider_storage(generate_from_messages), model="gpt-4o-mini")
        result = await step(TRANSCRIPT)
        assert result.complexity == "high" and result.brief == BRIEF
        assert len(sent) == 1 and sent[0]["store"] is False and "reasoning_effort" not in sent[0]
        assert TRANSCRIPT in sent[0]["messages"][1]["content"]

    async def test_classifier_rejects_unknown_complexity(self):
        async def generate(messages, **_):
            from app.foundation.llm.wrapper import Completion

            return Completion(text=json.dumps({"complexity": "extreme", "brief": {"function": "x"}}))

        with pytest.raises(Exception) as exc:
            await classify_transcript(TRANSCRIPT, generate=generate)
        assert getattr(exc.value, "kind", None) == "classification_failed"

    async def test_historical_structure_stage_payload_is_unchanged(self, mocker):
        patch_settings(mocker, openai_settings())
        sent = _wire(mocker, STRUCTURE_JSON)
        await generate_structure(BRIEF, generate=generate_from_messages, model="gpt-4o-mini")
        body = sent[0]
        assert "reasoning_effort" not in body and "store" not in body
        assert body["temperature"] == 0.3 and body["max_completion_tokens"] == 8000

    async def test_generate_from_messages_rejects_unknown_effort(self):
        with pytest.raises(ValueError):
            await generate_from_messages(
                [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}], reasoning_effort="extreme"
            )


# ---------------------------------------------------------------------------------------------------------------
# 2.2 Gates con interrupt, decisiones tipadas y transiciones autorizadas
# ---------------------------------------------------------------------------------------------------------------


class TestStructureGate:
    async def test_omitted_modules_keep_the_proposal(self):
        calls = Calls()
        graph, config = await _to_final(calls)
        state = await _values(graph, config)
        assert [(t["module"], t["task"]) for t in state["approved_tasks"]] == [
            ("Auth", "Login"),
            ("Auth", "Logout"),
            ("Pagos", "Checkout"),
        ]
        assert {t["position"] for t in state["approved_tasks"]} == {0, 1, 2}
        assert state["revision"] == 1 and calls.estimate[0][1] == 1
        assert await pending_gate(graph, config) == {"gate": FINAL_GATE, "revision": 1}
        assert "modules" not in state["structure_decision"]

    async def test_edited_structure_is_used_exactly(self):
        calls = Calls()
        edit = {
            "gate": STRUCTURE_GATE,
            "action": "approve",
            "modules": [{"name": "Core", "tasks": [{"name": "API", "description": "REST"}]}],
        }
        graph, config = await _to_final(calls, edit)
        state = await _values(graph, config)
        assert [(t["module"], t["task"], t["description"]) for t in state["approved_tasks"]] == [
            ("Core", "API", "REST")
        ]
        assert calls.estimate == [(['["Core","API"]'], 1)]

    async def test_explicit_empty_list_takes_the_zero_task_route(self):
        calls = Calls()
        graph, config = await _to_final(calls, {"gate": STRUCTURE_GATE, "action": "approve", "modules": []})
        state = await _values(graph, config)
        assert state["approved_tasks"] == [] and state["review_tasks"] == []
        assert state["review_metrics"]["backed_ratio"] == 0.0 and state["review_metrics"]["total_hours"] == 0.0
        assert calls.estimate == []  # cero búsquedas
        assert await pending_gate(graph, config) == {"gate": FINAL_GATE, "revision": 1}

    async def test_reject_ends_needs_review_without_estimation(self):
        calls = Calls()
        graph, config, _ = await _start(calls)
        final = await resume_gate(
            graph, config, gate=STRUCTURE_GATE, revision=0, decision={"gate": STRUCTURE_GATE, "action": "reject"}
        )
        assert final["execution_status"] == "completed" and final["outcome"] == "needs_review"
        assert final["approved_tasks"] == [] and not final.get("task_results") and calls.estimate == []
        assert "review_tasks" not in final
        assert await pending_gate(graph, config) is None
        assert (await graph.aget_state(config)).next == ()


class TestFinalGate:
    async def test_reject_ends_needs_review_even_with_proposal_request(self):
        graph, config = await _to_final(Calls())
        final = await resume_gate(
            graph,
            config,
            gate=FINAL_GATE,
            revision=1,
            decision={"gate": FINAL_GATE, "validated": False, "want_proposal": True},
        )
        assert final["outcome"] == "needs_review" and final["execution_status"] == "completed"
        assert final["revision"] == 2 and await pending_gate(graph, config) is None

    async def test_validate_without_edits(self):
        graph, config = await _to_final(Calls())
        final = await resume_gate(
            graph, config, gate=FINAL_GATE, revision=1, decision={"gate": FINAL_GATE, "validated": True}
        )
        assert final["outcome"] == "validated"
        assert final["final_decision"] == {"gate": FINAL_GATE, "validated": True, "hours": [], "want_proposal": False}
        assert final["review_metrics"]["total_hours"] == 16.0 and final["review_metrics"]["backed_ratio"] == 0.667

    async def test_no_duplicate_effects_or_writes_after_resume(self):
        calls = Calls()
        graph, config = await _to_final(calls)
        before = await _values(graph, config)
        await resume_gate(graph, config, gate=FINAL_GATE, revision=1, decision={"gate": FINAL_GATE, "validated": True})
        after = await _values(graph, config)
        assert (len(calls.classify), len(calls.structure), len(calls.estimate)) == (1, 1, 1)
        assert after["task_results"] == before["task_results"] and len(after["task_results"]) == 3
        # Una sola escritura por gate: dos decisiones registradas y dos incrementos de revisión.
        assert after["revision"] == 2 and after["structure_decision"]["action"] == "approve"


class TestInvalidDecisions:
    @pytest.mark.parametrize(
        "decision",
        [
            {"gate": STRUCTURE_GATE, "action": "approve", "modules": None},
            {"gate": STRUCTURE_GATE, "action": "reject", "modules": []},
            {"gate": STRUCTURE_GATE, "action": "maybe"},
            {"gate": STRUCTURE_GATE, "action": "approve", "extra": 1},
            {
                "gate": STRUCTURE_GATE,
                "action": "approve",
                "modules": [{"name": "A", "tasks": [{"name": "T"}, {"name": "T"}]}],
            },
            {
                "gate": STRUCTURE_GATE,
                "action": "approve",
                "modules": [{"name": f"M{m}", "tasks": [{"name": f"T{t}"} for t in range(40)]} for m in range(4)],
            },
            "approve",
        ],
    )
    async def test_gate1_invalid_bodies_keep_the_gate(self, decision):
        calls = Calls()
        graph, config, _ = await _start(calls)
        before = await _values(graph, config)
        with pytest.raises(InvalidDecision):
            await resume_gate(graph, config, gate=STRUCTURE_GATE, revision=0, decision=decision)
        assert await _values(graph, config) == before
        assert await pending_gate(graph, config) == {"gate": STRUCTURE_GATE, "revision": 0}
        # El gate sigue consumible por una decisión válida.
        await resume_gate(
            graph, config, gate=STRUCTURE_GATE, revision=0, decision={"gate": STRUCTURE_GATE, "action": "approve"}
        )
        assert await pending_gate(graph, config) == {"gate": FINAL_GATE, "revision": 1}

    @pytest.mark.parametrize(
        "hours",
        [
            [{"module": "Auth", "task": "Login", "manual_hours": -1.0}],
            [{"module": "Auth", "task": "Login", "manual_hours": float("nan")}],
            [{"module": "Auth", "task": "Login", "manual_hours": float("inf")}],
            [{"module": "Auth", "task": "Login", "manual_hours": 2.0, "references": []}],
            [{"module": "Auth", "task": "Login", "manual_hours": 2.0, "has_match": False}],
            [{"module": "Auth", "task": "Login", "manual_hours": "2"}],
            [
                {"module": "Auth", "task": "Login", "manual_hours": 1.0},
                {"module": "Auth", "task": "Login", "manual_hours": 2.0},
            ],
            [{"module": "Auth", "task": "Desconocida", "manual_hours": 1.0}],
        ],
    )
    async def test_gate2_invalid_edits_keep_the_gate(self, hours):
        graph, config = await _to_final(Calls())
        before = await _values(graph, config)
        with pytest.raises(InvalidDecision):
            await resume_gate(
                graph,
                config,
                gate=FINAL_GATE,
                revision=1,
                decision={"gate": FINAL_GATE, "validated": True, "hours": hours},
            )
        assert await _values(graph, config) == before and before["revision"] == 1
        assert await pending_gate(graph, config) == {"gate": FINAL_GATE, "revision": 1}

    @pytest.mark.parametrize("field", ["total_hours", "status", "outcome", "metrics", "revision"])
    async def test_gate2_protected_top_level_fields(self, field):
        graph, config = await _to_final(Calls())
        with pytest.raises(InvalidDecision):
            await resume_gate(
                graph, config, gate=FINAL_GATE, revision=1, decision={"gate": FINAL_GATE, "validated": True, field: 1}
            )
        assert await pending_gate(graph, config) == {"gate": FINAL_GATE, "revision": 1}

    async def test_wrong_gate_stale_revision_and_finished_workflow_conflict(self):
        graph, config, _ = await _start(Calls())
        approve = {"gate": STRUCTURE_GATE, "action": "approve"}
        with pytest.raises(GateConflict):
            await resume_gate(
                graph, config, gate=FINAL_GATE, revision=0, decision={"gate": FINAL_GATE, "validated": True}
            )
        with pytest.raises(GateConflict):
            await resume_gate(graph, config, gate=STRUCTURE_GATE, revision=1, decision=approve)
        with pytest.raises(InvalidDecision):  # cuerpo de otro gate para el gate vigente
            await resume_gate(
                graph, config, gate=STRUCTURE_GATE, revision=0, decision={"gate": FINAL_GATE, "validated": True}
            )
        await resume_gate(graph, config, gate=STRUCTURE_GATE, revision=0, decision=approve)
        with pytest.raises(GateConflict):  # decisión ya consumida (duplicado)
            await resume_gate(graph, config, gate=STRUCTURE_GATE, revision=0, decision=approve)
        await resume_gate(graph, config, gate=FINAL_GATE, revision=1, decision={"gate": FINAL_GATE, "validated": True})
        with pytest.raises(GateConflict):  # sin gate consumible tras END
            await resume_gate(
                graph, config, gate=FINAL_GATE, revision=1, decision={"gate": FINAL_GATE, "validated": True}
            )

    async def test_node_revalidates_a_resume_that_bypasses_the_service(self):
        calls = Calls()
        graph, config, _ = await _start(calls)
        with pytest.raises(Exception):
            await graph.ainvoke(Command(resume={"gate": STRUCTURE_GATE, "action": "approve", "modules": None}), config)
        state = await _values(graph, config)
        assert state["revision"] == 0 and "approved_tasks" not in state and calls.estimate == []
        assert await pending_gate(graph, config) == {"gate": STRUCTURE_GATE, "revision": 0}


# ---------------------------------------------------------------------------------------------------------------
# 2.3 Ediciones permitidas en Gate 2 e indicadores tras el override
# ---------------------------------------------------------------------------------------------------------------


class TestFinalGateEdits:
    async def test_manual_hours_on_unbacked_and_backed_tasks(self):
        graph, config = await _to_final(Calls())
        before = await _values(graph, config)
        assert before["review_metrics"]["total_hours"] == 16.0 and before["review_metrics"]["unestimated_count"] == 1

        final = await resume_gate(
            graph,
            config,
            gate=FINAL_GATE,
            revision=1,
            decision={
                "gate": FINAL_GATE,
                "validated": True,
                "hours": [
                    {"module": "Pagos", "task": "Checkout", "manual_hours": 24.0},  # sin análogo
                    {"module": "Auth", "task": "Login", "manual_hours": 4.0},  # con análogo
                ],
            },
        )
        rows = {row["task"]: row for row in final["review_tasks"]}
        metrics = final["review_metrics"]
        # Sin análogo: el total incluye las horas manuales y el ratio respaldado no sube.
        assert rows["Checkout"]["hours_source"] == "manual" and rows["Checkout"]["has_match"] is False
        assert metrics["backed_ratio"] == before["review_metrics"]["backed_ratio"] == 0.667
        # Con análogo: evidencia y horas derivadas intactas, la cifra efectiva procede del operador.
        assert rows["Login"]["derived_hours"] == 8.0 and rows["Login"]["effective_hours"] == 4.0
        assert rows["Login"]["has_match"] is True and rows["Login"]["references"][0]["source_id"] == 1
        assert rows["Logout"]["hours_source"] == "derived"
        assert metrics["manual_count"] == 2 and metrics["derived_effective_count"] == 1
        assert metrics["manual_total_hours"] == 28.0 and metrics["derived_total_hours"] == 8.0
        assert metrics["total_hours"] == 36.0 and metrics["unestimated_count"] == 0
        assert final["outcome"] == "validated" and final["task_results"] == before["task_results"]

    async def test_manual_zero_hours_is_allowed(self):
        graph, config = await _to_final(Calls())
        final = await resume_gate(
            graph,
            config,
            gate=FINAL_GATE,
            revision=1,
            decision={
                "gate": FINAL_GATE,
                "validated": True,
                "hours": [{"module": "Pagos", "task": "Checkout", "manual_hours": 0.0}],
            },
        )
        assert final["review_metrics"]["unestimated_count"] == 0 and final["review_metrics"]["total_hours"] == 16.0


class TestDocumentedExamples:
    DOC = Path(__file__).resolve().parents[1] / "docs" / "refined-decisions.md"

    def _blocks(self) -> list[dict]:
        return [json.loads(block) for block in re.findall(r"```json\n(.*?)```", self.DOC.read_text(), re.S)]

    def test_every_documented_decision_matches_its_schema(self):
        blocks = self._blocks()
        decisions = [b for b in blocks if "action" in b or "validated" in b]
        pauses = [b for b in blocks if set(b) == {"gate", "revision"}]
        assert len(decisions) == 7 and len(pauses) == 1
        assert {d["gate"] for d in decisions} == {STRUCTURE_GATE, FINAL_GATE}
        for decision in decisions:
            assert parse_decision(decision, decision["gate"]).gate == decision["gate"]
        with pytest.raises(RefinedStateError):
            parse_decision(decisions[0], FINAL_GATE)

    async def test_documented_decisions_drive_the_graph(self):
        blocks = {json.dumps(b, sort_keys=True): b for b in self._blocks()}
        edited = next(b for b in blocks.values() if b.get("modules"))
        final = next(b for b in blocks.values() if b.get("hours"))
        graph, config = await _to_final(Calls(), edited)
        result = await resume_gate(graph, config, gate=FINAL_GATE, revision=1, decision=final)
        assert result["outcome"] == "validated"
        assert {r["task"]: r["hours_source"] for r in result["review_tasks"]}["Checkout"] == "manual"
