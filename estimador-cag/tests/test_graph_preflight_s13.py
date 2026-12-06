"""Session 13 · preflight: explicit `store=False` on the wire and the economic ceilings (offline).

The SDK client is a fake that records the exact payload; nothing reaches a provider.
"""

import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.config import ModelPrice
from app.domain.adaptive_estimation import AdaptiveEstimationError
from app.domain.graph import GraphDeps, LangGraphEstimationEngine, build_graph
from app.foundation.llm.service import generate_from_messages, without_provider_storage
from app.foundation.llm.wrapper import Completion
from tests._adaptive import COMPLEX_CLASSIFICATION, ClassifierGenerator
from tests._agent_scope import Searcher
from tests._fakes import openai_response, openai_settings, patch_settings
from tests._graph import ALL_REFS, TRANSCRIPT, GraphHarness, SelectionGenerator

pytestmark = [
    pytest.mark.filterwarnings("ignore:No logs or spans will be created"),
    pytest.mark.filterwarnings("ignore:Failed to introspect calling code"),  # Logfire not configured in these tests
]
MESSAGES = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
PRICE = ModelPrice(input=0.25, output=2.0)


def _client(mocker, text="ok"):
    create = AsyncMock(return_value=openai_response(text))
    client = MagicMock()
    client.chat.completions.create = create
    mocker.patch("app.foundation.llm.service.AsyncOpenAI", return_value=client)
    return create


# --- store=False on the effective SDK payload ------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_store_false_is_sent_explicitly_to_the_sdk(mocker):
    patch_settings(mocker, openai_settings())
    create = _client(mocker)
    await generate_from_messages(MESSAGES, store=False)
    assert create.await_args.kwargs["store"] is False  # present, not merely absent


@pytest.mark.asyncio
async def test_other_flows_keep_their_payload_unchanged(mocker):
    patch_settings(mocker, openai_settings())
    create = _client(mocker)
    await generate_from_messages(MESSAGES)
    assert "store" not in create.await_args.kwargs  # historical behaviour of every other caller


@pytest.mark.asyncio
async def test_wrapper_forces_store_false_through_the_real_generator(mocker):
    patch_settings(mocker, openai_settings())
    create = _client(mocker)
    generate = without_provider_storage(generate_from_messages)
    await generate(MESSAGES, None, max_tokens=50)
    assert create.await_args.kwargs["store"] is False and create.await_args.kwargs["max_completion_tokens"] == 50


@pytest.mark.asyncio
async def test_anthropic_ignores_the_flag(mocker):
    from tests._fakes import anthropic_response, anthropic_settings

    patch_settings(mocker, anthropic_settings())
    client = MagicMock()
    client.messages.create = AsyncMock(return_value=anthropic_response("ok"))
    mocker.patch("app.foundation.llm.service.AsyncAnthropic", return_value=client)
    await generate_from_messages(MESSAGES, store=False)
    assert "store" not in client.messages.create.await_args.kwargs


@pytest.mark.asyncio
async def test_every_openai_call_of_the_graph_run_is_store_false():
    h = GraphHarness(hallucination_gate_enabled=True)
    await h.conductor.run(TRANSCRIPT, project=False)
    assert h.selector.options and all(o.get("store") is False for o in h.selector.options)
    judge_calls = [o for o in h.generate_options if o is not h.selector.options[0]]
    assert judge_calls and all(o.get("store") is False for o in h.generate_options)


@pytest.mark.asyncio
async def test_classification_is_store_false_when_the_campaign_is_enabled(mocker):
    from app import dependencies

    cfg = GraphHarness().cfg
    seen: list[dict] = []

    async def recorder(messages, accept=None, **options):
        seen.append(options)
        return Completion(
            text=json.dumps(COMPLEX_CLASSIFICATION),
            model="cls-model",
            provider="openai",
            input_tokens=1,
            output_tokens=1,
            request_cost_usd=0.0,
        )

    mocker.patch("app.dependencies.get_settings", return_value=cfg)
    mocker.patch("app.dependencies.generate_from_messages", recorder)
    await dependencies.get_complexity_router().classify(TRANSCRIPT)
    assert seen and all(o.get("store") is False for o in seen)
    seen.clear()
    mocker.patch(
        "app.dependencies.get_settings", return_value=cfg.model_copy(update={"langgraph_orchestration_enabled": False})
    )
    await dependencies.get_complexity_router().classify(TRANSCRIPT)
    assert seen and all("store" not in o for o in seen)  # switch off: payload identical to Session 12


def test_the_manual_agent_keeps_its_own_documented_store_true():
    import inspect

    from app.generation.agentic import estimation_agent

    assert "store=True" in inspect.getsource(estimation_agent)  # unchanged, authorized separately


# --- economic ceilings: before and after the billable call ---------------------------------------------------------------


def _with(h: GraphHarness, **deps) -> GraphHarness:
    base = {"searcher": Searcher(ALL_REFS), "selection_model": "m", "selection_price": PRICE}
    h.conductor._graph_engine = LangGraphEstimationEngine(build_graph(h.saver, GraphDeps(**{**base, **deps})))
    return h


async def _kind(h: GraphHarness) -> str:
    with pytest.raises(AdaptiveEstimationError) as err:
        await h.conductor.run(TRANSCRIPT, project=False)
    return err.value.kind


@pytest.mark.asyncio
async def test_worst_case_is_checked_before_the_call_and_no_call_is_made():
    h = _with(GraphHarness(), max_cost_usd=0.001)  # worst case of the selection (~0.018) exceeds it
    assert await _kind(h) == "graph_budget_limit_exceeded"
    assert h.selector.calls == []
    h = _with(GraphHarness(), max_total_tokens=5000)  # two attempts at the output ceiling exceed it
    assert await _kind(h) == "graph_budget_limit_exceeded" and h.selector.calls == []


@pytest.mark.asyncio
async def test_unknown_price_fails_closed_before_the_call():
    h = _with(GraphHarness(), selection_price=None)
    assert await _kind(h) == "graph_budget_unknown_price" and h.selector.calls == []


@pytest.mark.asyncio
async def test_measured_cost_is_checked_after_the_call():
    h = _with(GraphHarness(selector=SelectionGenerator(cost=5.0)), max_cost_usd=1.0)
    assert await _kind(h) == "graph_budget_limit_exceeded" and len(h.selector.calls) == 1


@pytest.mark.asyncio
async def test_unknown_consumption_is_refused():
    h = _with(GraphHarness(selector=SelectionGenerator(cost=None)))
    assert await _kind(h) == "graph_budget_unknown_consumption"


@pytest.mark.asyncio
async def test_retries_are_counted_in_the_token_ceiling():
    # One attempt alone (6 080 tokens) fits the 10 000 ceiling; the invalid first answer plus the retry (12 160) does not.
    h = _with(GraphHarness(selector=SelectionGenerator(input_tokens=6000, invalid_first=True)), max_total_tokens=10_000)
    assert await _kind(h) == "graph_budget_limit_exceeded" and len(h.selector.calls) == 2
    ok = _with(GraphHarness(selector=SelectionGenerator(input_tokens=6000)), max_total_tokens=10_000)
    assert (await ok.conductor.run(TRANSCRIPT, project=False)).agent["graph_status"] == "validated"


@pytest.mark.asyncio
async def test_agent_budget_is_not_the_campaign_budget_and_usage_is_reported_by_stage():
    h = GraphHarness()
    outcome = await h.conductor.run(TRANSCRIPT, project=False)
    stages = {s.stage: s for s in outcome.usage_by_stage}
    # The graph ceiling bounds the selection stage; classification, embeddings and judge are reported apart (the
    # total of the campaign is the sum of the stages and is controlled by the operator's cap, not by this ceiling).
    assert {"classification", "selection", "retrieval"} <= set(stages)
    assert stages["retrieval"].measured is False and stages["retrieval"].cost_usd is None  # embeddings: not measured
    assert outcome.cost_usd is not None and outcome.cost_usd == pytest.approx(0.002)  # 0.001 + 0.001 measured
    assert ClassifierGenerator is not None
