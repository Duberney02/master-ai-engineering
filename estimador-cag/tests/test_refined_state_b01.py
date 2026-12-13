"""B01 · Session 13 – Refined: estado tipado, decisiones, reducer idempotente y separación de horas.

Sin red, sin proveedores y sin PostgreSQL: solo modelos, el reducer y un grafo mínimo con MemorySaver.
"""

from __future__ import annotations

import itertools
import json
import math
import uuid

import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph import END, START, StateGraph
from pydantic import ValidationError

from app.domain.graph.state import EstimationState
from app.domain.refined import (
    ACCUMULATED_FIELDS,
    LAST_VALUE_FIELDS,
    LOW_RELIABILITY_THRESHOLD,
    MAX_REFINED_TASKS,
    PROTECTED_REVIEW_FIELDS,
    FinalDecision,
    HoursEdit,
    RefinedState,
    RefinedStateError,
    StructureDecision,
    StructureModuleEdit,
    StructureTaskEdit,
    TaskBranchResult,
    TaskResultConflict,
    apply_hours_edits,
    approve_structure,
    branch_id_for,
    build_review,
    canonical_workflow_id,
    compute_metrics,
    consolidate,
    merge_task_results,
    new_workflow_id,
    parse_decision,
    task_key,
    task_result_update,
)
from app.generation.rag.schemas import HoursRange, TaskHoursEstimate, TaskNeighbor

WF = "3f2b8c1e-6d4a-4b7e-9a0c-1d2e3f4a5b6c"


def _modules(*spec: tuple[str, list[str]]) -> list[StructureModuleEdit]:
    return [StructureModuleEdit(name=m, tasks=[StructureTaskEdit(name=t) for t in tasks]) for m, tasks in spec]


def _approved(revision: int = 1):
    return approve_structure(WF, revision, _modules(("Auth", ["Login", "Logout"]), ("Pagos", ["Checkout"])))


def _estimate(module: str, task: str, *, hours=None, reliability=None, neighbors=0, hours_range=None):
    has_match = hours is not None
    return TaskHoursEstimate(
        module=module,
        task=task,
        estimated_hours=hours,
        reliability=reliability,
        has_match=has_match,
        dispersion=0.1 if has_match else None,
        neighbors=[
            TaskNeighbor(source_id=100 + i, budget_id=f"B-{i}", estimated_hours=hours or 0.0, distance=0.2)
            for i in range(neighbors if has_match else 0)
        ],
        hours_range=hours_range,
    )


def _result(task, revision: int = 1, **kw) -> TaskBranchResult:
    return TaskBranchResult(
        module=task.module,
        task=task.task,
        position=task.position,
        branch_id=task.branch_id,
        revision=revision,
        estimate=_estimate(task.module, task.task, **kw),
    )


# ---------------------------------------------------------------------------------------------------------------
# 1.1 Estado serializable, UUID, revisiones, decisiones discriminadas y último valor
# ---------------------------------------------------------------------------------------------------------------


class TestWorkflowIdentity:
    def test_new_id_is_canonical_uuid4(self):
        wid = new_workflow_id()
        assert canonical_workflow_id(wid) == wid
        assert uuid.UUID(wid).version == 4

    def test_uppercase_is_normalised_and_uuid_instance_accepted(self):
        assert canonical_workflow_id(WF.upper()) == WF
        assert canonical_workflow_id(uuid.UUID(WF)) == WF

    @pytest.mark.parametrize("bad", ["", "not-a-uuid", "{" + WF + "}", WF.replace("-", ""), "urn:uuid:" + WF, 42])
    def test_non_canonical_or_invalid_ids_rejected(self, bad):
        with pytest.raises(RefinedStateError):
            canonical_workflow_id(bad)

    def test_branch_id_is_opaque_deterministic_and_revision_scoped(self):
        first = branch_id_for(WF, 1, 0)
        assert first == branch_id_for(WF, 1, 0)
        assert first != branch_id_for(WF, 1, 1)
        assert first != branch_id_for(WF, 2, 0)
        assert first != branch_id_for(new_workflow_id(), 1, 0)

    def test_task_key_is_unambiguous(self):
        # Un separador ingenuo («a/b» + «c» frente a «a» + «b/c») colisionaría.
        assert task_key("a/b", "c") != task_key("a", "b/c")
        assert task_key("a,", "b") != task_key("a", ",b")
        assert json.loads(task_key("Módulo", "Tarea")) == ["Módulo", "Tarea"]


class TestStateShape:
    def test_only_task_results_accumulates(self):
        assert ACCUMULATED_FIELDS == {"task_results"}
        assert "revision" in LAST_VALUE_FIELDS and "structure_decision" in LAST_VALUE_FIELDS
        assert LAST_VALUE_FIELDS.isdisjoint(ACCUMULATED_FIELDS)

    def test_refined_state_is_independent_from_s13(self):
        assert RefinedState is not EstimationState
        assert set(RefinedState.__annotations__).isdisjoint({"budget_matches", "selection", "components"})

    def test_round_trip_through_json_and_checkpoint_serializer(self):
        approved = _approved()
        results = task_result_update(
            _result(approved[0], hours=8.0, reliability=0.7, neighbors=2),
            _result(approved[1]),
            _result(
                approved[2], hours=5.0, reliability=0.3, neighbors=1, hours_range=HoursRange(low=3, high=9, reason="r")
            ),
        )
        rows = build_review(approved, consolidate(approved, results, revision=1))
        state: RefinedState = {
            "workflow_id": WF,
            "revision": 1,
            "complexity": "medium",
            "approved_tasks": [t.model_dump(mode="json") for t in approved],
            "task_results": results,
            "review_tasks": [r.model_dump(mode="json") for r in rows],
            "structure_decision": StructureDecision(gate="structure_review", action="approve").model_dump(mode="json"),
            "final_decision": None,
            "execution_status": "paused",
            "outcome": None,
        }
        assert json.loads(json.dumps(state)) == state
        serde = JsonPlusSerializer()
        assert serde.loads_typed(serde.dumps_typed(state)) == state
        # Los dicts persistidos se revalidan a los mismos modelos.
        assert [type(approved[0]).model_validate(t) for t in state["approved_tasks"]] == approved
        assert [TaskBranchResult.model_validate(v) for v in state["task_results"].values()][0].estimate.neighbors

    def test_graph_applies_reducer_and_last_value_channels(self):
        approved = _approved()
        updates = [
            task_result_update(_result(t, hours=float(i + 1), reliability=0.5, neighbors=1))
            for i, t in enumerate(approved)
        ]

        def branches(_state):
            merged: dict = {}
            for update in reversed(updates):  # llegada fuera de orden
                merged = merge_task_results(merged, update)
            return {"task_results": merged, "revision": 2}

        def replay(_state):
            return {"task_results": updates[0], "revision": 3}  # replay idéntico de una rama

        builder = StateGraph(RefinedState)
        builder.add_node("branches", branches)
        builder.add_node("replay", replay)
        builder.add_edge(START, "branches")
        builder.add_edge("branches", "replay")
        builder.add_edge("replay", END)
        graph = builder.compile(checkpointer=MemorySaver())
        final = graph.invoke(
            {"workflow_id": WF, "revision": 1, "approved_tasks": []}, {"configurable": {"thread_id": WF}}
        )
        assert final["revision"] == 3  # último valor
        assert set(final["task_results"]) == {t.key for t in approved}  # el replay no duplica
        assert [e.estimated_hours for e in consolidate(approved, final["task_results"], revision=1)] == [1.0, 2.0, 3.0]


class TestStructureDecision:
    def test_omitted_modules_keeps_proposal(self):
        decision = parse_decision({"gate": "structure_review", "action": "approve"}, "structure_review")
        assert decision.modules is None and decision.keeps_proposal

    def test_explicit_empty_list_is_zero_tasks(self):
        decision = parse_decision({"gate": "structure_review", "action": "approve", "modules": []}, "structure_review")
        assert decision.modules == [] and not decision.keeps_proposal
        assert approve_structure(WF, 1, decision.modules) == []

    def test_explicit_null_modules_rejected(self):
        with pytest.raises(ValidationError):
            parse_decision({"gate": "structure_review", "action": "approve", "modules": None}, "structure_review")

    def test_reject_cannot_carry_structure(self):
        with pytest.raises(ValidationError):
            parse_decision(
                {"gate": "structure_review", "action": "reject", "modules": [{"name": "M", "tasks": []}]},
                "structure_review",
            )
        assert parse_decision({"gate": "structure_review", "action": "reject"}, "structure_review").action == "reject"

    def test_duplicate_task_keys_rejected(self):
        payload = {
            "gate": "structure_review",
            "action": "approve",
            "modules": [{"name": "M", "tasks": [{"name": "T"}]}, {"name": "M", "tasks": [{"name": "T"}]}],
        }
        with pytest.raises(ValidationError, match="duplicate"):
            parse_decision(payload, "structure_review")

    def test_same_task_name_in_different_modules_is_allowed(self):
        decision = parse_decision(
            {
                "gate": "structure_review",
                "action": "approve",
                "modules": [{"name": "A", "tasks": [{"name": "T"}]}, {"name": "B", "tasks": [{"name": "T"}]}],
            },
            "structure_review",
        )
        assert len(approve_structure(WF, 1, decision.modules)) == 2

    def test_task_ceiling(self):
        at_limit = [{"name": f"M{m}", "tasks": [{"name": f"T{t}"} for t in range(50)]} for m in range(3)]
        assert sum(len(m["tasks"]) for m in at_limit) == MAX_REFINED_TASKS
        parse_decision({"gate": "structure_review", "action": "approve", "modules": at_limit}, "structure_review")
        over = at_limit + [{"name": "Extra", "tasks": [{"name": "T"}]}]
        with pytest.raises(ValidationError, match=f"at most {MAX_REFINED_TASKS}"):
            parse_decision({"gate": "structure_review", "action": "approve", "modules": over}, "structure_review")

    @pytest.mark.parametrize(
        "payload",
        [
            {"gate": "structure_review", "action": "approve", "extra": 1},
            {"gate": "structure_review", "action": "APPROVE"},
            {"gate": "structure_review", "action": 1},
            {"gate": "structure_review", "action": "approve", "modules": [{"name": "", "tasks": []}]},
            {"gate": "structure_review", "action": "approve", "modules": [{"name": "M", "tasks": [{"name": 5}]}]},
            {"gate": "other", "action": "approve"},
            {"action": "approve"},
        ],
    )
    def test_strict_shape(self, payload):
        with pytest.raises(ValidationError):
            parse_decision(payload, "structure_review")

    def test_gate_mismatch_rejected_without_consuming(self):
        with pytest.raises(RefinedStateError, match="pending gate"):
            parse_decision({"gate": "final_review", "validated": True}, "structure_review")


class TestFinalDecision:
    def test_defaults(self):
        decision = parse_decision({"gate": "final_review", "validated": False}, "final_review")
        assert isinstance(decision, FinalDecision)
        assert decision.hours == [] and decision.want_proposal is False

    @pytest.mark.parametrize("value", ["true", 1, None])
    def test_strict_booleans(self, value):
        with pytest.raises(ValidationError):
            parse_decision({"gate": "final_review", "validated": value}, "final_review")

    @pytest.mark.parametrize("hours", [-1, -0.1, -1e-9, math.inf, -math.inf, math.nan, "5", True, None])
    def test_manual_hours_must_be_finite_non_negative_numbers(self, hours):
        with pytest.raises(ValidationError):
            HoursEdit(module="M", task="T", manual_hours=hours)

    def test_integer_hours_accepted(self):
        assert HoursEdit(module="M", task="T", manual_hours=0).manual_hours == 0.0

    @pytest.mark.parametrize("hours", [100_000.5, 1e9, 1.7976931348623157e308])
    def test_no_arbitrary_upper_bound(self, hours):
        # B01-R1: sin tope arbitrario; solo se exige un valor finito y no negativo.
        assert HoursEdit(module="M", task="T", manual_hours=hours).manual_hours == hours

    @pytest.mark.parametrize("field", sorted(PROTECTED_REVIEW_FIELDS))
    def test_protected_fields_rejected_on_edit_and_decision(self, field):
        with pytest.raises(ValidationError):
            parse_decision(
                {
                    "gate": "final_review",
                    "validated": True,
                    "hours": [{"module": "M", "task": "T", "manual_hours": 1, field: 1}],
                },
                "final_review",
            )
        with pytest.raises(ValidationError):
            parse_decision({"gate": "final_review", "validated": True, field: 1}, "final_review")

    def test_duplicate_hours_keys_rejected(self):
        edit = {"module": "M", "task": "T", "manual_hours": 1}
        with pytest.raises(ValidationError, match="duplicate"):
            parse_decision({"gate": "final_review", "validated": True, "hours": [edit, edit]}, "final_review")

    def test_decisions_round_trip(self):
        decision = FinalDecision(
            gate="final_review",
            validated=True,
            hours=[HoursEdit(module="M", task="T", manual_hours=4.5)],
            want_proposal=True,
        )
        assert parse_decision(json.loads(decision.model_dump_json()), "final_review") == decision


# ---------------------------------------------------------------------------------------------------------------
# 1.2 Reducer por (módulo, tarea) y consolidación
# ---------------------------------------------------------------------------------------------------------------


class TestReducer:
    def test_empty_inputs(self):
        assert merge_task_results(None, None) == {}
        assert merge_task_results({}, {}) == {}
        base = task_result_update(_result(_approved()[0], hours=1.0, reliability=0.5, neighbors=1))
        assert merge_task_results(base, {}) == base
        assert merge_task_results(base, None) == base

    def test_repeated_update_is_idempotent(self):
        update = task_result_update(_result(_approved()[0], hours=3.0, reliability=0.5, neighbors=1))
        once = merge_task_results({}, update)
        assert merge_task_results(once, update) == once
        assert merge_task_results(merge_task_results(once, update), update) == once

    def test_replace_by_key_with_newer_revision(self):
        old_task, new_task = _approved(revision=1)[0], _approved(revision=2)[0]
        first = task_result_update(_result(old_task, revision=1, hours=3.0, reliability=0.5, neighbors=1))
        second = task_result_update(_result(new_task, revision=2, hours=7.0, reliability=0.6, neighbors=1))
        merged = merge_task_results(merge_task_results({}, first), second)
        assert list(merged) == [old_task.key]
        assert merged[old_task.key]["estimate"]["estimated_hours"] == 7.0
        assert merged[old_task.key]["revision"] == 2

    def test_divergent_same_key_revision_and_branch_is_a_conflict_in_any_order(self):
        task = _approved()[0]
        x = task_result_update(_result(task, hours=3.0, reliability=0.5, neighbors=1))
        y = task_result_update(_result(task, hours=7.0, reliability=0.5, neighbors=1))
        xy = merge_task_results(merge_task_results({}, x), y)
        yx = merge_task_results(merge_task_results({}, y), x)
        assert xy == yx
        assert TaskResultConflict.model_validate(xy[task.key]) == TaskResultConflict(
            module=task.module, task=task.task, revision=1
        )
        assert "estimate" not in xy[task.key]  # la marca no conserva ninguno de los valores en pugna
        assert merge_task_results(xy, x) == xy  # un replay no resuelve el conflicto
        with pytest.raises(RefinedStateError, match="conflicting"):
            consolidate([task], xy, revision=1)

    def test_out_of_order_arrival_gives_same_state(self):
        approved = _approved()
        updates = [
            task_result_update(_result(t, hours=float(i + 1), reliability=0.5, neighbors=1))
            for i, t in enumerate(approved)
        ]
        states = set()
        for order in itertools.permutations(updates):
            merged: dict = {}
            for update in order:
                merged = merge_task_results(merged, update)
            states.add(json.dumps(merged, sort_keys=True))
            assert [e.estimated_hours for e in consolidate(approved, merged, revision=1)] == [1.0, 2.0, 3.0]
        assert len(states) == 1

    def test_stale_revision_does_not_override(self):
        old_task = _approved(revision=1)[0]
        new_task = _approved(revision=2)[0]
        newer = merge_task_results(
            {}, task_result_update(_result(new_task, revision=2, hours=9.0, reliability=0.5, neighbors=1))
        )
        late = task_result_update(_result(old_task, revision=1, hours=1.0, reliability=0.5, neighbors=1))
        assert merge_task_results(newer, late) == newer

    def test_collision_of_two_branches_rejected(self):
        task = _approved()[0]
        own = task_result_update(_result(task, hours=1.0, reliability=0.5, neighbors=1))
        impostor = task_result_update(
            TaskBranchResult(
                module=task.module,
                task=task.task,
                position=task.position,
                branch_id="otra-rama",
                revision=1,
                estimate=_estimate(task.module, task.task, hours=1.0, reliability=0.5, neighbors=1),
            )
        )
        for merged in (merge_task_results(own, impostor), merge_task_results(impostor, own)):
            assert merged[task.key]["conflict"] is True
            with pytest.raises(RefinedStateError, match="conflicting"):
                consolidate([task], merged, revision=1)

    def test_newer_revision_supersedes_conflict_and_stale_conflict_is_dropped(self):
        old_task, new_task = _approved(revision=1)[0], _approved(revision=2)[0]
        conflict = merge_task_results(
            task_result_update(_result(old_task, hours=1.0, reliability=0.5, neighbors=1)),
            task_result_update(_result(old_task, hours=2.0, reliability=0.5, neighbors=1)),
        )
        fresh = task_result_update(_result(new_task, revision=2, hours=5.0, reliability=0.5, neighbors=1))
        assert merge_task_results(conflict, fresh) == merge_task_results(fresh, conflict) == fresh
        assert [
            e.estimated_hours for e in consolidate([new_task], merge_task_results(conflict, fresh), revision=2)
        ] == [5.0]

    def test_malformed_conflict_marker_rejected(self):
        task = _approved()[0]
        with pytest.raises(ValidationError):
            merge_task_results({}, {task.key: {"conflict": True, "module": task.module, "task": task.task}})
        with pytest.raises(RefinedStateError, match="foreign key"):
            merge_task_results({}, {task.key: {"conflict": True, "module": "X", "task": "Y", "revision": 1}})

    def test_single_update_with_duplicate_key_rejected(self):
        task = _approved()[0]
        with pytest.raises(RefinedStateError):
            task_result_update(_result(task), _result(task))

    def test_foreign_key_rejected(self):
        approved = _approved()
        raw = _result(approved[0]).model_dump(mode="json")
        with pytest.raises(RefinedStateError, match="foreign key"):
            merge_task_results({}, {approved[1].key: raw})

    def test_estimate_identity_must_match_branch(self):
        task = _approved()[0]
        with pytest.raises(ValidationError):
            TaskBranchResult(
                module=task.module,
                task=task.task,
                position=0,
                branch_id=task.branch_id,
                revision=1,
                estimate=_estimate("Otro", "Distinta"),
            )

    def test_consolidate_zero_tasks(self):
        assert consolidate([], {}, revision=1) == []
        assert consolidate([], None, revision=1) == []

    def test_consolidate_detects_misalignment(self):
        approved = _approved()
        full = task_result_update(*(_result(t) for t in approved))
        partial = {k: v for k, v in full.items() if k != approved[1].key}
        with pytest.raises(RefinedStateError, match="missing"):
            consolidate(approved, partial, revision=1)
        with pytest.raises(RefinedStateError, match="outside"):
            consolidate(approved[:2], full, revision=1)
        with pytest.raises(RefinedStateError, match="revision"):
            consolidate(approved, full, revision=2)


def _update_pool() -> list[dict[str, dict]]:
    """Actualizaciones válidas: dos claves, dos revisiones, replays idénticos, divergencias en la misma revisión y rama,
    otra rama con la misma clave y actualizaciones multi-clave y vacía."""
    rev1, rev2 = _approved(revision=1), _approved(revision=2)
    a1, b1 = rev1[0], rev1[1]
    a2 = rev2[0]
    impostor = TaskBranchResult(
        module=a1.module,
        task=a1.task,
        position=a1.position,
        branch_id="otra-rama",
        revision=1,
        estimate=_estimate(a1.module, a1.task, hours=3.0, reliability=0.5, neighbors=1),
    )
    return [
        {},
        task_result_update(_result(a1, hours=3.0, reliability=0.5, neighbors=1)),
        task_result_update(_result(a1, hours=3.0, reliability=0.5, neighbors=1)),  # replay idéntico
        task_result_update(_result(a1, hours=4.0, reliability=0.5, neighbors=1)),  # divergente, misma rama
        task_result_update(impostor),  # otra rama, misma clave y revisión
        task_result_update(_result(a2, revision=2, hours=6.0, reliability=0.7, neighbors=2)),
        task_result_update(_result(a2, revision=2, hours=8.0, reliability=0.7, neighbors=2)),  # divergente en rev 2
        task_result_update(_result(b1, hours=2.0, reliability=0.4, neighbors=1)),
        task_result_update(
            _result(a1, hours=3.0, reliability=0.5, neighbors=1), _result(b1, hours=2.0, reliability=0.4, neighbors=1)
        ),
    ]


def _canon(state: dict) -> str:
    return json.dumps(state, sort_keys=True)


class TestReducerAlgebra:
    """Propiedades exhaustivas sobre el conjunto de actualizaciones de `_update_pool` (B01-R1)."""

    def test_idempotent(self):
        for u in _update_pool():
            assert merge_task_results(u, u) == merge_task_results({}, u)
            once = merge_task_results({}, u)
            assert merge_task_results(once, once) == once

    def test_commutative(self):
        pool = _update_pool()
        for a, b in itertools.product(pool, repeat=2):
            assert merge_task_results(a, b) == merge_task_results(b, a)

    def test_associative(self):
        pool = _update_pool()
        for a, b, c in itertools.product(pool, repeat=3):
            left = merge_task_results(merge_task_results(a, b), c)
            right = merge_task_results(a, merge_task_results(b, c))
            assert left == right
            assert list(left) == list(right) == sorted(left)  # también el orden de claves es canónico

    def test_any_arrival_order_gives_identical_state_and_verdict(self):
        pool = _update_pool()
        approved_rev1 = _approved(revision=1)[:2]
        approved_rev2 = _approved(revision=2)[:1]
        for subset in itertools.combinations(range(1, len(pool)), 4):
            states, verdicts = set(), set()
            for order in itertools.permutations(subset):
                state: dict = {}
                for i in order:
                    state = merge_task_results(state, pool[i])
                states.add(_canon(state))
                verdict = []
                for approved, revision in ((approved_rev1, 1), (approved_rev2, 2)):
                    try:
                        verdict.append(
                            _canon([e.model_dump() for e in consolidate(approved, state, revision=revision)])
                        )
                    except RefinedStateError as exc:
                        verdict.append(f"error:{exc}")
                verdicts.add(tuple(verdict))
            assert len(states) == 1, subset
            assert len(verdicts) == 1, subset


# ---------------------------------------------------------------------------------------------------------------
# 1.3 Horas derivadas, manuales y referencias
# ---------------------------------------------------------------------------------------------------------------


def _review():
    approved = _approved()
    estimates = [
        _estimate("Auth", "Login", hours=10.0, reliability=0.8, neighbors=2),
        _estimate("Auth", "Logout"),  # sin análogo
        _estimate(
            "Pagos",
            "Checkout",
            hours=20.0,
            reliability=0.35,
            neighbors=1,
            hours_range=HoursRange(low=10, high=30, reason="r"),
        ),
    ]
    return build_review(approved, estimates)


class TestReview:
    def test_zero_tasks(self):
        metrics = compute_metrics(build_review([], []))
        assert metrics.task_count == 0
        assert metrics.backed_ratio == 0.0 and metrics.confidence == 0.0 and metrics.total_hours == 0.0

    def test_derived_rows_and_metrics(self):
        rows = _review()
        assert [r.hours_source for r in rows] == ["derived", "none", "derived"]
        assert rows[1].effective_hours is None and rows[1].references == []
        metrics = compute_metrics(rows)
        assert metrics.backed_count == 2 and metrics.backed_ratio == round(2 / 3, 3)
        assert metrics.no_match_count == 1 and metrics.unestimated_count == 1
        assert metrics.total_hours == 30.0 and metrics.manual_total_hours == 0.0
        assert metrics.confidence == round((0.8 + 0.35) / 2, 3)
        assert metrics.contradiction_count == 1
        assert metrics.low_reliability_count == 0  # 0,35 exacto no activa la señal (umbral estricto)
        assert LOW_RELIABILITY_THRESHOLD == 0.35

    def test_low_reliability_strictly_below_threshold(self):
        rows = build_review(_approved()[:1], [_estimate("Auth", "Login", hours=1.0, reliability=0.349, neighbors=1)])
        assert compute_metrics(rows).low_reliability_count == 1

    def test_manual_hours_on_task_without_analog(self):
        rows = _review()
        before = compute_metrics(rows)
        edited = apply_hours_edits(rows, [HoursEdit(module="Auth", task="Logout", manual_hours=6.0)])
        after = compute_metrics(edited)
        assert edited[1].hours_source == "manual" and edited[1].effective_hours == 6.0
        assert edited[1].has_match is False and edited[1].derived_hours is None
        assert after.total_hours == 36.0 and after.manual_total_hours == 6.0
        assert after.backed_ratio == before.backed_ratio  # la edición no fabrica respaldo
        assert after.unestimated_count == 0

    def test_manual_hours_over_backed_task_preserve_evidence(self):
        rows = _review()
        edited = apply_hours_edits(rows, [HoursEdit(module="Auth", task="Login", manual_hours=4.0)])
        row = edited[0]
        assert row.hours_source == "manual" and row.effective_hours == 4.0
        assert row.derived_hours == 10.0 and row.has_match and row.reliability == 0.8
        assert row.references == rows[0].references and len(row.references) == 2
        metrics = compute_metrics(edited)
        assert metrics.backed_count == 2 and metrics.derived_effective_count == 1 and metrics.manual_count == 1
        assert metrics.total_hours == 24.0 and metrics.derived_total_hours == 20.0
        assert rows[0].manual_hours is None  # el original no se muta

    def test_zero_manual_hours_is_a_manual_value(self):
        edited = apply_hours_edits(_review(), [HoursEdit(module="Auth", task="Login", manual_hours=0)])
        assert edited[0].hours_source == "manual" and compute_metrics(edited).total_hours == 20.0

    def test_unknown_key_rejected(self):
        with pytest.raises(RefinedStateError, match="outside"):
            apply_hours_edits(_review(), [HoursEdit(module="Auth", task="Inventada", manual_hours=1)])

    def test_projection_exposes_effective_value_and_source(self):
        dumped = apply_hours_edits(_review(), [HoursEdit(module="Auth", task="Login", manual_hours=4.0)])[0].model_dump(
            mode="json"
        )
        assert (
            dumped["effective_hours"] == 4.0 and dumped["hours_source"] == "manual" and dumped["derived_hours"] == 10.0
        )

    def test_build_review_rejects_misaligned_estimates(self):
        approved = _approved()
        with pytest.raises(RefinedStateError):
            build_review(approved, [])
        swapped = [_estimate("Auth", "Logout"), _estimate("Auth", "Login"), _estimate("Pagos", "Checkout")]
        with pytest.raises(RefinedStateError, match="order"):
            build_review(approved, swapped)
