"""Group 6 corrections to the agent loop: a response that goes OVER a budget is never a success (Session 12).

Boundary policy under test: consumption exactly AT a limit is within it (a final answer is accepted, but there is no
budget left for another call, so no tool runs); consumption strictly ABOVE a limit ends the run as `max_cost` or
`max_tokens` and is kept only as diagnostic evidence. The cost is a technical estimate, not a hard billing limit.
"""

import pytest

from app.config import Settings
from app.domain.agent_estimate import EstimateAssemblyError, assemble_estimate
from app.foundation.llm.responses import ResponsesClient
from app.generation.agentic.estimation_agent import EstimationAgent
from tests._agent_fakes import FakeResponsesClient, message_item
from tests._agent_scope import (
    AUTH,
    BACKEND,
    TRANSCRIPT,
    Searcher,
    calc_call,
    manifest_of,
    ref,
    resp,
    search_call,
    settings,
)

MANIFEST = manifest_of(BACKEND)
REFS = {BACKEND: [ref(1, 940, "Auth"), ref(2, 1150, "Ledger")]}


def script(final):
    """search -> calculate (each costs 0.00625 USD at gpt-5 prices) -> the scripted final response."""
    return [
        resp([search_call(BACKEND, "s")], 1),
        resp([calc_call("c", (BACKEND, [940, 1150], [1, 2]))], 2),
        final,
    ]


async def run(fake, **kw):
    cfg: Settings = settings(**kw)
    agent = EstimationAgent(cfg, ResponsesClient(cfg, client=fake), Searcher(REFS))
    return await agent.run(TRANSCRIPT, authorization=AUTH, manifest=MANIFEST)


async def test_final_response_over_the_cost_limit_is_not_a_success_and_keeps_diagnostics():
    # 0.0125 spent + 0.02025 (10 000 in, 2 000 cached, 1 000 out) = 0.03275 > 0.03
    final = resp([message_item("Done.")], 3, input_tokens=10_000, cached_tokens=2_000, output_tokens=1_000)
    fake = FakeResponsesClient([*script(final), resp([message_item("never")], 4)])
    result = await run(fake, agent_max_cost_usd=0.03)
    assert result.stopped_reason == "max_cost" and result.error_kind == "budget_exceeded"
    assert not result.loop_completed and len(fake.requests) == 3  # no call after the breach
    assert result.cost_usd == pytest.approx(0.03275)
    assert result.calculation is not None and result.final_text == "Done."  # diagnostic evidence kept
    assert [s.iteration for s in result.trace.steps] == [1, 2, 3] and result.trace.stopped_reason == "max_cost"
    with pytest.raises(EstimateAssemblyError) as info:
        assemble_estimate(result, MANIFEST)
    assert info.value.code == "run_not_successful"


async def test_final_response_over_the_token_limit_is_not_a_success():
    final = resp([message_item("Done.")], 3, input_tokens=150_000, output_tokens=60_000)
    fake = FakeResponsesClient([*script(final), resp([message_item("never")], 4)])
    result = await run(fake, agent_max_cost_usd=100)
    assert result.stopped_reason == "max_tokens" and result.error_kind == "budget_exceeded"
    assert not result.loop_completed and len(fake.requests) == 3 and result.calculation is not None


async def test_a_tool_calling_response_that_goes_over_the_limit_executes_no_tool():
    big = resp([search_call(BACKEND, "s")], 1, input_tokens=150_000, output_tokens=60_000)
    fake = FakeResponsesClient([big, resp([message_item("never")], 2)])
    result = await run(fake, agent_max_cost_usd=100)
    assert result.stopped_reason == "max_tokens" and len(fake.requests) == 1
    assert result.trace.steps[0].actions[0].status == "skipped_budget"
    assert len(result.ledger) == 0  # the search never ran


async def test_exactly_at_the_token_limit_is_within_it():
    limit = 60_000  # 1 500 + 1 500 already used; the final response uses the remaining 57 000 exactly
    final = resp([message_item("Done.")], 3, input_tokens=40_000, output_tokens=17_000)
    result = await run(FakeResponsesClient(script(final)), agent_max_total_tokens=limit, agent_max_cost_usd=100)
    assert result.total_tokens == limit and result.stopped_reason == "completed" and result.loop_completed


async def test_one_token_over_the_limit_is_not():
    final = resp([message_item("Done.")], 3, input_tokens=40_000, output_tokens=17_001)
    result = await run(FakeResponsesClient(script(final)), agent_max_total_tokens=60_000, agent_max_cost_usd=100)
    assert result.total_tokens == 60_001 and result.stopped_reason == "max_tokens"


async def test_exactly_at_the_cost_limit_is_within_it():
    # 0.0125 + 0.0175 (10 000 in, 500 out) = 0.03 exactly
    final = resp([message_item("Done.")], 3, input_tokens=10_000, output_tokens=500)
    result = await run(FakeResponsesClient(script(final)), agent_max_cost_usd=0.03)
    assert result.cost_usd == pytest.approx(0.03) and result.stopped_reason == "completed"


async def test_one_output_token_over_the_cost_limit_is_not():
    final = resp([message_item("Done.")], 3, input_tokens=10_000, output_tokens=501)
    result = await run(FakeResponsesClient(script(final)), agent_max_cost_usd=0.03)
    assert result.stopped_reason == "max_cost" and result.error_kind == "budget_exceeded"


async def test_reaching_the_limit_exactly_with_pending_tools_leaves_no_budget_so_no_tool_runs():
    at_limit = resp([search_call(BACKEND, "s")], 1, input_tokens=10_000, output_tokens=500)  # 0.0175
    fake = FakeResponsesClient([at_limit, resp([message_item("never")], 2)])
    result = await run(fake, agent_max_cost_usd=0.0175)
    assert result.stopped_reason == "max_cost" and result.error_kind is None  # exhausted, not exceeded
    assert result.trace.steps[0].actions[0].status == "skipped_budget" and len(fake.requests) == 1


async def test_unknown_consumption_on_the_final_response_fails_closed_keeping_the_calculation():
    from tests._agent_fakes import make_response

    final = make_response([message_item("Done.")], response_id="resp_3", input_tokens=None)
    result = await run(FakeResponsesClient([*script(final), resp([message_item("never")], 4)]))
    assert result.stopped_reason == "cost_unknown" and not result.loop_completed
    assert result.calculation is not None and result.iterations == 3
    assert result.cost_usd == pytest.approx(0.0125)  # nothing was invented for the unknown call


async def test_overrun_takes_precedence_over_a_refusal_but_the_refusal_stays_in_the_trace():
    over = resp([message_item(refusal="no")], 3, input_tokens=150_000, output_tokens=60_000)
    result = await run(FakeResponsesClient(script(over)), agent_max_cost_usd=100)
    assert result.stopped_reason == "max_tokens" and result.trace.steps[2].refusal is True


def test_token_estimate_is_documented_as_a_conservative_heuristic_not_a_tokenizer():
    import json

    import tiktoken

    from app.foundation.prompts.agent_loop import load_agent_instructions
    from app.generation.agentic.estimation_agent import estimate_tokens
    from app.generation.agentic.tool_dispatcher import ToolDispatcher

    text = load_agent_instructions("v2").text + json.dumps(ToolDispatcher.definitions())
    exact = len(tiktoken.get_encoding("cl100k_base").encode(text))  # the only tokenizer in the project; not GPT-5's
    assert estimate_tokens(text) >= exact  # chars/3 overestimates English prompts and JSON: the safe direction
