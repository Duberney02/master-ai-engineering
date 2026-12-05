"""Selective Agent Task Recovery conductor: selection, retrieval parameters, atomic consolidation (AC01-AC12)."""

import asyncio
import dataclasses

import pytest

from app.domain.task_recovery import (
    RecoveryConsistencyError,
    TaskRecoveryConductor,
    merge,
    select_candidates,
)
from app.generation.agentic.agent_trace import AgentTrace
from app.generation.agentic.estimation_agent import AgentConfigurationError
from app.generation.rag.schemas import TaskHoursEstimate, TaskHoursResult
from app.generation.rag.task_hours import TaskHoursEstimator, weighted_consensus
from tests._agent_fakes import FakeResponsesClient, HangingResponsesClient, message_item
from tests._task_recovery import (
    AUTH,
    ScriptedRetriever,
    client_for,
    derive_call,
    modules,
    resp,
    search_call,
    settings,
    task_chunk,
)

# Alpha is grounded (close chunk). Beta has only a far chunk under its own wording (initial has_match=false) but a
# close pair under the reformulation. Gamma has nothing under any wording.
MODULES = modules(("Ops", ["Alpha task", "Beta task", "Gamma task"]))


def retriever(**extra):
    marks = {
        "Task: Alpha task": [task_chunk(1, 20, 0.10)],
        "Task: Beta task": [task_chunk(50, 99, 0.90)],
        "Task: beta reformulated": [task_chunk(101, 30, 0.20), task_chunk(102, 40, 0.30)],
    }
    marks.update(extra)
    return ScriptedRetriever(marks)


def conductor(ret, script=None, *, fake=None, runtime_retrieval=None, **kw):
    cfg = settings(**kw)
    fake = fake or FakeResponsesClient(script or [])
    estimator = TaskHoursEstimator(cfg, ret, runtime_retrieval=runtime_retrieval)
    return TaskRecoveryConductor(cfg, estimator, ret, client_for(cfg, fake), runtime_retrieval=runtime_retrieval), fake


def success_script():
    return [
        resp([search_call("t01", "beta reformulated", "s1"), search_call("t02", "gamma reformulated", "s2")], 1),
        resp([derive_call("t01", [101, 102], "d1")], 2),
        resp([message_item("Beta derived; Gamma unresolved.")], 3),
    ]


# --- selection (AC01, AC02, AC03) --------------------------------------------------------------------------------


async def test_without_candidates_the_initial_result_is_returned_and_nothing_is_called():
    ret = ScriptedRetriever({"Task:": [task_chunk(1, 20, 0.10)]})
    cond, fake = conductor(ret)
    outcome = await cond.recover(modules(("Ops", ["Alpha task", "Beta task"])), authorization=None)
    assert fake.requests == [] and outcome.evidence.status == "not_needed" and not outcome.evidence.agent_invoked
    assert all(t.has_match for t in outcome.result.tasks)


async def test_low_reliability_and_contradictions_are_not_candidates():
    estimates = [
        TaskHoursEstimate(module="m", task="weak", estimated_hours=5, reliability=0.05, has_match=True),
        TaskHoursEstimate(module="m", task="ranged", estimated_hours=9, reliability=0.9, has_match=True),
        TaskHoursEstimate(module="m", task="none", has_match=False),
    ]
    assert select_candidates(TaskHoursResult(tasks=estimates)) == [2]


async def test_the_agent_receives_only_the_not_grounded_tasks():
    cond, fake = conductor(retriever(), [resp([message_item("nothing")], 1)])
    outcome = await cond.recover(MODULES, authorization=AUTH)
    content = fake.requests[0]["input"][0]["content"]
    assert "Beta task" in content and "Gamma task" in content and "Alpha task" not in content
    assert [s["task"] for s in outcome.evidence.selected] == ["Beta task", "Gamma task"]


# --- successful recovery (AC04, AC05, AC07, AC09) ------------------------------------------------------------------


async def test_recovery_applies_verified_hours_and_leaves_everything_else_intact():
    ret = retriever()
    cond, _ = conductor(ret, success_script())
    first_pass = await TaskHoursEstimator(settings(), retriever()).estimate_all(MODULES)
    outcome = await cond.recover(MODULES, authorization=AUTH)
    expected = weighted_consensus([(30, 0.2), (40, 0.3)])
    alpha, beta, gamma = outcome.result.tasks
    assert [t.task for t in outcome.result.tasks] == ["Alpha task", "Beta task", "Gamma task"]
    assert alpha == first_pass.tasks[0] and gamma == first_pass.tasks[2] and not gamma.has_match
    assert beta.has_match and (beta.estimated_hours, beta.reliability, beta.dispersion) == (
        expected.hours,
        expected.reliability,
        expected.dispersion,
    )
    assert [(n.source_id, n.estimated_hours, n.distance) for n in beta.neighbors] == [(101, 30, 0.2), (102, 40, 0.3)]
    assert beta.hours_range is None
    ev = outcome.evidence
    assert ev.status == "applied" and ev.applied and ev.accepted_recoveries == ("t01",) == ev.computed_derivations
    assert [(t.task_id, t.outcome) for t in ev.per_task] == [("t01", "recovered"), ("t02", "unresolved")]
    assert ev.stopped_reason == "completed" and ev.trace.stopped_reason == "completed" and ev.store is True


async def test_recovery_searches_only_historical_task_with_the_initial_pass_parameters():
    ret = retriever()
    cond, _ = conductor(ret, success_script(), task_hours_top_k=4, task_hours_distance_threshold=0.5)
    await cond.recover(MODULES, authorization=AUTH)
    initial_calls = [c for c in ret.calls if "reformulated" not in c["query_text"]]
    recovery_calls = [c for c in ret.calls if "reformulated" in c["query_text"]]
    assert len(recovery_calls) == 2 and len(initial_calls) == 3
    keys = ("top_k", "distance_threshold", "filters", "search_mode", "rerank", "rerank_top_n")
    for call in recovery_calls:
        assert {k: call[k] for k in keys} == {k: initial_calls[0][k] for k in keys}
        assert call["filters"].chunk_types == ["historical_task"] and call["top_k"] == 4
        assert call["distance_threshold"] == 0.5


async def test_effective_runtime_overrides_are_reused_not_hardcoded():
    class Overrides:
        async def effective(self):
            from app.foundation.llm.runtime_config import RetrievalToggles

            base = RetrievalToggles.from_settings(settings())
            import dataclasses as dc

            return dc.replace(base, task_hours_top_k=2, task_hours_distance_threshold=0.33, search_mode="hybrid")

    ret = retriever()
    cond, _ = conductor(
        ret,
        [resp([search_call("t01", "beta reformulated", "s1")], 1), resp([message_item("x")], 2)],
        runtime_retrieval=Overrides(),
    )
    await cond.recover(MODULES, authorization=AUTH)
    assert {(c["top_k"], c["distance_threshold"], c["search_mode"]) for c in ret.calls} == {(2, 0.33, "hybrid")}


# --- abstention, rejected evidence, not selected tasks (AC06, AC08) -----------------------------------------------


async def test_persistent_absence_of_references_keeps_the_task_unestimated():
    script = [resp([search_call("t02", "gamma reformulated", "s1")], 1), resp([message_item("none found")], 2)]
    cond, _ = conductor(retriever(), script)
    outcome = await cond.recover(MODULES, authorization=AUTH)
    assert outcome.evidence.status == "applied" and outcome.evidence.accepted_recoveries == ()
    assert [t.has_match for t in outcome.result.tasks] == [True, False, False]


async def test_invented_or_foreign_references_never_reach_the_result():
    script = [
        resp([search_call("t01", "beta reformulated", "s1")], 1),
        resp([derive_call("t01", [424242, 101], "d1")], 2),
        resp([derive_call("t99", [101], "d2")], 3),  # a task that was not selected (e.g. Alpha)
        resp([message_item("gave up")], 4),
    ]
    cond, _ = conductor(retriever(), script)
    outcome = await cond.recover(MODULES, authorization=AUTH)
    assert outcome.evidence.computed_derivations == () and not outcome.result.tasks[1].has_match
    actions = [a.status for s in outcome.evidence.trace.steps for a in s.actions]
    assert actions == ["ok", "unverified_references", "unknown_task"]


# --- atomic consolidation, limits, cancellation (AC10, AC11) --------------------------------------------------------


async def test_a_limit_discards_every_partial_recovery_and_keeps_the_initial_result():
    cond, _ = conductor(retriever(), success_script(), agent_max_iterations=2)
    initial = await TaskHoursEstimator(settings(), retriever()).estimate_all(MODULES)
    outcome = await cond.recover(MODULES, authorization=AUTH)
    ev = outcome.evidence
    assert outcome.result == initial
    assert ev.status == "not_applied_unsatisfactory" and not ev.applied and ev.stopped_reason == "max_iterations"
    assert ev.accepted_recoveries == () and all(t.outcome == "not_applied" and not t.accepted for t in ev.per_task)


async def test_derivations_calculated_before_the_limit_stay_as_diagnostics_not_as_accepted():
    script = [
        resp([search_call("t01", "beta reformulated", "s1"), derive_call("t01", [101, 102], "d1")], 1),
        resp([search_call("t02", "gamma wording", "s2")], 2),
        resp([search_call("t02", "gamma other wording", "s3")], 3),  # last allowed iteration: never executed
    ]
    cond, _ = conductor(retriever(), script, agent_max_iterations=3)
    ev = (await cond.recover(MODULES, authorization=AUTH)).evidence
    assert ev.computed_derivations == ("t01",) and ev.accepted_recoveries == () and ev.status != "applied"
    assert ev.per_task[0].derivation is not None and ev.per_task[0].accepted is False


@pytest.mark.parametrize("kw", [{"agent_max_cost_usd": 0.0001}, {"agent_max_total_tokens": 1_000}])
async def test_budget_exhaustion_is_not_presented_as_success(kw):
    cond, _ = conductor(retriever(), success_script(), **kw)
    outcome = await cond.recover(MODULES, authorization=AUTH)
    assert outcome.evidence.status == "not_applied_unsatisfactory" and not outcome.result.tasks[1].has_match


async def test_cancellation_propagates_with_no_partial_result():
    cond, _ = conductor(retriever(), fake=(hang := HangingResponsesClient()))
    task = asyncio.create_task(cond.recover(MODULES, authorization=AUTH))
    await hang.started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_missing_authorization_is_rejected_before_any_agent_provider_call():
    cond, fake = conductor(retriever(), success_script())
    with pytest.raises(AgentConfigurationError):
        await cond.recover(MODULES, authorization=None)
    assert fake.requests == []


async def test_two_runs_do_not_share_evidence():
    cond, _ = conductor(retriever(), success_script() + success_script())
    first = await cond.recover(MODULES, authorization=AUTH)
    second = await cond.recover(MODULES, authorization=AUTH)
    assert first.evidence.trace is not second.evidence.trace
    assert first.evidence.trace.run_id != second.evidence.trace.run_id


# --- merge invariants (fail closed) ------------------------------------------------------------------------------


async def _run_and_parts():
    from app.domain.task_recovery import TaskReferenceSearcher
    from app.foundation.llm.runtime_config import RetrievalToggles
    from app.generation.agentic.task_recovery_agent import TaskRecoveryAgent
    from app.generation.agentic.task_recovery_tools import RecoveryTask

    cfg, ret = settings(), retriever()
    initial = await TaskHoursEstimator(cfg, ret).estimate_all(MODULES)
    tasks = [RecoveryTask("t01", "Ops", "Beta task", None), RecoveryTask("t02", "Ops", "Gamma task", None)]
    agent = TaskRecoveryAgent(
        cfg,
        client_for(cfg, FakeResponsesClient(success_script())),
        TaskReferenceSearcher(ret, RetrievalToggles.from_settings(cfg)),
        weighted_consensus,
    )
    run = await agent.run(tasks, authorization=AUTH, trace=AgentTrace())
    return initial, run, {"t01": 1, "t02": 2}


async def test_merge_rejects_a_tampered_derivation_and_consolidation_falls_back():
    initial, run, index = await _run_and_parts()
    assert merge(initial, index, run.derivations, run).tasks[1].has_match
    tampered = {"t01": dataclasses.replace(run.derivations["t01"], estimated_hours=999.0)}
    with pytest.raises(RecoveryConsistencyError):
        merge(initial, index, tampered, run)
    bad_run = dataclasses.replace(run, derivations=tampered)
    outcome = TaskRecoveryConductor._consolidate(initial, [], (), index, bad_run)
    assert outcome.result is initial and outcome.evidence.status == "not_applied_unsatisfactory"
    assert outcome.evidence.error_kind == "inconsistent_numeric_mismatch"


async def test_merge_rejects_modifying_a_task_that_was_not_selected_or_is_already_grounded():
    initial, run, index = await _run_and_parts()
    alpha_derivation = dataclasses.replace(run.derivations["t01"], task_id="t00")
    with pytest.raises(RecoveryConsistencyError):
        merge(initial, index, {"t00": alpha_derivation}, run)
    with pytest.raises(RecoveryConsistencyError):
        merge(initial, {"t01": 0}, run.derivations, run)  # index 0 is Alpha, already has_match


async def test_logs_never_contain_task_or_transcript_content(capsys):
    cond, _ = conductor(retriever(), success_script())
    await cond.recover(MODULES, authorization=AUTH)
    captured = capsys.readouterr()
    text = captured.out + captured.err
    assert "Beta task" not in text and "About Beta" not in text


# --- TaskReferenceSearcher (AC04) ----------------------------------------------------------------------------------


async def test_searcher_keeps_only_historical_task_chunks_with_hours_and_flags_lexical_hits():
    from app.domain.task_recovery import TaskReferenceSearcher
    from app.foundation.llm.runtime_config import RetrievalToggles
    from app.generation.agentic.estimation_tools import ReferenceSearchError, SearchSpec
    from app.generation.rag.errors import RetrievalError
    from tests._task_recovery import lexical_chunk

    chunks = [
        task_chunk(1, 20, 0.2),
        task_chunk(2, 30, 0.2, chunk_type="budget_component"),  # other granularity: never mixed in
        task_chunk(3, 30, 0.2, collection="transcript"),
        task_chunk(4, None, 0.2),
        lexical_chunk(5, 15),
    ]
    searcher = TaskReferenceSearcher(ScriptedRetriever({"x": chunks}), RetrievalToggles.from_settings(settings()))
    outcome = await searcher.search(SearchSpec(query="x"))
    assert [(h.source_id, h.has_vector_distance) for h in outcome.hits] == [(1, True), (5, False)]
    assert outcome.excluded_other_granularity == 2 and outcome.excluded_without_usable_hours == 1
    assert outcome.applied["chunk_types"] == ["historical_task"] and outcome.applied["same_as_initial_pass"]

    class Failing:
        async def search(self, *a, **k):
            raise RetrievalError("SQL secret")

    with pytest.raises(ReferenceSearchError) as err:
        await TaskReferenceSearcher(Failing(), RetrievalToggles.from_settings(settings())).search(SearchSpec(query="x"))
    assert "secret" not in str(err.value)


# --- STOP-04: `on_initial` is evidence only ------------------------------------------------------------------------------


async def test_on_initial_receives_the_initial_result_before_any_provider_call_and_cannot_alter_it():
    ret = retriever()
    cond, fake = conductor(ret, success_script())
    seen = {}

    def on_initial(initial):
        seen["requests_at_callback"] = len(fake.requests)
        seen["hours"] = [t.estimated_hours for t in initial.tasks]
        initial.tasks[0].estimated_hours = 999.0  # a copy: this must not leak into the result
        initial.tasks.pop()

    outcome = await cond.recover(MODULES, authorization=AUTH, on_initial=on_initial)
    assert seen["requests_at_callback"] == 0 and seen["hours"][0] == 20 and len(seen["hours"]) == 3
    assert len(outcome.result.tasks) == 3 and outcome.result.tasks[0].estimated_hours != 999.0


async def test_on_initial_also_runs_when_no_task_needs_recovery_and_may_be_async():
    ret = ScriptedRetriever({"Task:": [task_chunk(1, 20, 0.10)]})
    cond, fake = conductor(ret)
    seen = []

    async def on_initial(initial):
        seen.append(len(initial.tasks))

    outcome = await cond.recover(
        modules(("Ops", ["Alpha task", "Beta task"])), authorization=None, on_initial=on_initial
    )
    assert seen == [2] and outcome.evidence.status == "not_needed" and fake.requests == []


async def test_without_on_initial_the_behaviour_is_identical():
    ret = retriever()
    with_cb, _ = conductor(ret, success_script())
    without_cb, _ = conductor(retriever(), success_script())
    a = await with_cb.recover(MODULES, authorization=AUTH, on_initial=lambda initial: None)
    b = await without_cb.recover(MODULES, authorization=AUTH)
    assert a.result == b.result
    assert dataclasses.replace(a.evidence, trace=None) == dataclasses.replace(b.evidence, trace=None)  # run ids differ
