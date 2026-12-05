"""Task recovery agent loop: limits, authorization, trace, cancellation (AC10, AC11). Offline fakes only."""

import asyncio
import json

import httpx
import openai
import pytest

from app.generation.agentic.estimation_agent import AgentConfigurationError, StatefulAuthorization
from app.generation.agentic.estimation_tools import ReferenceSearchError
from app.generation.agentic.task_recovery_agent import TaskRecoveryAgent
from app.generation.rag.task_hours import weighted_consensus
from tests._agent_fakes import FakeResponsesClient, HangingResponsesClient, message_item, reasoning_item
from tests._task_recovery import (
    AUTH,
    TASKS,
    KeyedSearcher,
    client_for,
    derive_call,
    hit,
    resp,
    search_call,
    settings,
)

REFS = {"t01": [hit(1, 30, 0.2), hit(2, 40, 0.3)]}


async def run(script, refs=REFS, *, fake=None, searcher=None, **kw):
    cfg = settings(**kw)
    fake = fake or FakeResponsesClient(script)
    agent = TaskRecoveryAgent(cfg, client_for(cfg, fake), searcher or KeyedSearcher(refs), weighted_consensus)
    return await agent.run(TASKS, authorization=AUTH), fake


def happy_script():
    return [
        resp([search_call("t01", "plot registry", "s1")], 1),
        resp([derive_call("t01", [1, 2], "d1")], 2),
        resp([message_item("Derived t01; t02 unresolved.")], 3),
    ]


async def test_happy_path_derives_and_completes_with_a_verifiable_trace():
    result, fake = await run(happy_script())
    assert result.satisfactory and result.stopped_reason == "completed" and result.iterations == 3
    assert set(result.derivations) == {"t01"} and result.searched_tasks == ("t01",)
    first, second = fake.requests[0], fake.requests[1]
    assert first["store"] is True and second["previous_response_id"] == "resp_1"
    assert [t["name"] for t in first["tools"]] == ["search_task_references", "derive_task_hours"]
    assert all(t["strict"] for t in first["tools"])
    trace = result.trace
    assert trace.stopped_reason == "completed" and trace.store and trace.model == "gpt-5"
    assert trace.stateful_context == "synthetic" and trace.prompt_version == "v1" and len(trace.prompt_sha256) == 64
    assert [a.tool for s in trace.steps for a in s.actions] == ["search_task_references", "derive_task_hours"]


async def test_the_model_only_receives_the_selected_tasks_not_a_transcript():
    _, fake = await run([resp([message_item("Nothing to do.")], 1)])
    content = fake.requests[0]["input"][0]["content"]
    assert "t01" in content and "Master data CRUD" in content and "Field notebook" in content
    assert "<tasks>" in content and "transcript" not in content.lower()


async def test_finishing_without_any_derivation_is_a_completed_honest_ending():
    result, _ = await run([resp([message_item("No comparable references.")], 1)])
    assert result.satisfactory and result.derivations == {}


async def test_authorization_is_required_before_any_provider_call():
    cfg = settings()
    fake = FakeResponsesClient(happy_script())
    agent = TaskRecoveryAgent(cfg, client_for(cfg, fake), KeyedSearcher(REFS), weighted_consensus)
    for auth in (None, StatefulAuthorization("synthetic", "  ")):
        with pytest.raises(AgentConfigurationError):
            await agent.run(TASKS, authorization=auth)
    assert fake.requests == []


def test_a_model_without_price_or_name_does_not_start_and_is_never_substituted():
    cfg = settings(model_prices={})
    with pytest.raises(AgentConfigurationError):
        TaskRecoveryAgent(cfg, client_for(cfg, FakeResponsesClient()), KeyedSearcher(), weighted_consensus)
    cfg = settings(agent_model=None)
    with pytest.raises(AgentConfigurationError):
        TaskRecoveryAgent(cfg, client_for(cfg, FakeResponsesClient()), KeyedSearcher(), weighted_consensus)


async def test_reasoning_summaries_are_recorded_only_when_the_provider_returned_them():
    script = [
        resp([reasoning_item(summary=["Compared wording."]), search_call("t01", "plot registry", "s1")], 1),
        resp([message_item("done")], 2),
    ]
    result, _ = await run(script)
    steps = result.trace.steps
    assert steps[0].reasoning_summaries == ["Compared wording."] and steps[0].reasoning_summary_available
    assert steps[1].reasoning_summaries == [] and steps[1].reasoning_summary_available is False


# --- limits and unsatisfactory endings (never a success) ---------------------------------------------------------


@pytest.mark.parametrize(
    ("kw", "reason"),
    [
        ({"agent_max_iterations": 1}, "max_iterations"),
        ({"agent_max_tool_calls": 1}, "max_tool_calls"),
        ({"agent_max_total_tokens": 1_000}, "max_tokens"),
        ({"agent_max_cost_usd": 0.0001}, "max_cost"),
    ],
)
async def test_limits_end_the_run_unsatisfactorily(kw, reason):
    script = [resp([search_call("t01", "plot registry", "s1"), derive_call("t01", [1, 2], "d1")], 1)]
    result, _ = await run(script, **kw)
    assert result.stopped_reason == reason and not result.satisfactory


async def test_a_derivation_made_before_a_limit_stays_diagnostic_only():
    script = [
        resp([search_call("t01", "plot registry", "s1"), derive_call("t01", [1, 2], "d1")], 1),
        resp([search_call("t02", "notebook wording", "s2")], 2),
        resp([search_call("t02", "another notebook wording", "s3")], 3),  # last allowed iteration: never executed
    ]
    result, _ = await run(script, agent_max_iterations=3)
    assert result.stopped_reason == "max_iterations" and not result.satisfactory
    assert "t01" in result.derivations and result.searched_tasks == ("t01", "t02")


async def test_overconsumption_invalidates_the_run():
    script = [resp([message_item("x")], 1, input_tokens=190_000, output_tokens=20_000)]
    result, _ = await run(script)
    assert result.stopped_reason == "max_tokens" and result.error_kind == "budget_exceeded" and not result.satisfactory


async def test_unknown_usage_fails_closed():
    result, _ = await run([resp([message_item("x")], 1, input_tokens=None)])
    assert result.stopped_reason == "cost_unknown" and not result.satisfactory


async def test_repeated_identical_calls_stop_the_run():
    call = lambda n: search_call("t01", "same wording", f"s{n}")  # noqa: E731
    script = [resp([call(n)], n) for n in range(1, 5)]
    result, _ = await run(script)
    assert result.stopped_reason == "repeated_calls" and not result.satisfactory


def _sdk_error(cls, status):
    request = httpx.Request("POST", "https://api.openai.com/v1/responses")
    return cls("secret provider body", response=httpx.Response(status, request=request), body=None)


async def test_provider_error_ends_the_run_without_hidden_retries_or_leaks():
    fake = FakeResponsesClient([_sdk_error(openai.InternalServerError, 500), resp([message_item("x")], 1)])
    result, _ = await run(None, fake=fake)
    assert result.stopped_reason == "provider_error" and len(fake.requests) == 1
    assert "secret" not in json.dumps(result.trace.to_dict())


async def test_refusal_and_incomplete_responses_are_not_successes():
    refusal, _ = await run([resp([message_item(refusal="I cannot help.")], 1)])
    assert refusal.stopped_reason == "refusal" and not refusal.satisfactory
    truncated = resp(
        [search_call("t01", "plot registry", "s1")], 1, status="incomplete", incomplete_reason="max_output_tokens"
    )
    result, _ = await run([truncated])
    assert result.stopped_reason == "incomplete_response" and result.searched_tasks == ()


async def test_repeated_search_failures_end_with_tool_error():
    script = [resp([search_call("t01", f"wording {n}", f"s{n}")], n) for n in range(1, 6)]
    result, _ = await run(script, searcher=KeyedSearcher(error=ReferenceSearchError("down")))
    assert result.stopped_reason == "tool_error" and result.error_kind == "search_unavailable"


async def test_global_deadline_is_one_clock():
    cfg = settings()
    fake = FakeResponsesClient(happy_script())
    agent = TaskRecoveryAgent(cfg, client_for(cfg, fake), KeyedSearcher(REFS), weighted_consensus)
    result = await agent.run(TASKS, authorization=AUTH, remaining_seconds=0)
    assert result.stopped_reason == "timeout" and result.error_kind == "global_timeout" and fake.requests == []


async def test_cancellation_propagates_and_the_trace_keeps_the_evidence():
    from app.generation.agentic.agent_trace import AgentTrace

    cfg = settings()
    fake = HangingResponsesClient()
    agent = TaskRecoveryAgent(cfg, client_for(cfg, fake), KeyedSearcher(REFS), weighted_consensus)
    trace = AgentTrace()
    task = asyncio.create_task(agent.run(TASKS, authorization=AUTH, trace=trace))
    await fake.started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert fake.cancelled and trace.stopped_reason == "cancelled"


async def test_runs_are_isolated_ledger_and_trace_are_per_run():
    cfg = settings()
    agent = TaskRecoveryAgent(
        cfg,
        client_for(cfg, FakeResponsesClient(happy_script() + happy_script())),
        KeyedSearcher(REFS),
        weighted_consensus,
    )
    first = await agent.run(TASKS, authorization=AUTH)
    second = await agent.run(TASKS, authorization=AUTH)
    assert first.ledger is not second.ledger and first.trace.run_id != second.trace.run_id


def test_the_component_agent_is_untouched_by_the_recovery_modules():
    """D2/AC12: importing and using the recovery agent changes nothing in `EstimationAgent` or its tools."""
    from app.generation.agentic.estimation_agent import EstimationAgent
    from app.generation.agentic.estimation_tools import BUDGET_COMPONENT_CHUNK_TYPE, TOOL_NAMES
    from app.generation.agentic.task_recovery_tools import TOOL_NAMES as RECOVERY_TOOL_NAMES

    cfg = settings()
    agent = EstimationAgent(cfg, client_for(cfg, FakeResponsesClient()), KeyedSearcher())
    assert [t["name"] for t in agent._tools] == ["search_budgets", "calculate_estimate"] == list(TOOL_NAMES)
    assert set(RECOVERY_TOOL_NAMES).isdisjoint(TOOL_NAMES) and BUDGET_COMPONENT_CHUNK_TYPE == "budget_component"
    assert agent._instructions.version == "v1"  # the recovery prompt lives in its own directory
