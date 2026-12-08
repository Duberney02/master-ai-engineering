"""Session 13 · preflight: explicit `store=False` on the wire and the economic ceilings (offline).

The SDK client is a fake that records the exact payload; nothing reaches a provider.
"""

import json
from datetime import date
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from openai import AsyncOpenAI as RealAsyncOpenAI
from structlog.testing import capture_logs

from app.config import ModelPrice
from app.domain.adaptive_estimation import AdaptiveEstimationError
from app.domain.graph import GraphDeps, LangGraphEstimationEngine, build_graph
from app.foundation.llm import lifecycle
from app.foundation.llm.service import generate_from_messages, without_provider_storage
from app.foundation.llm.wrapper import Completion
from tests._adaptive import COMPLEX_CLASSIFICATION, ClassifierGenerator
from tests._agent_scope import Searcher
from tests._fakes import openai_response, openai_settings, patch_settings
from tests._graph import ALL_REFS, TRANSCRIPT, GraphHarness, SelectionGenerator
from tests._grounded import ScriptedGenerator

pytestmark = [
    pytest.mark.filterwarnings("ignore:No logs or spans will be created"),
    pytest.mark.filterwarnings("ignore:Failed to introspect calling code"),  # Logfire not configured in these tests
]
MESSAGES = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
PRICE = ModelPrice(input=0.25, output=2.0)


@pytest.mark.asyncio
async def test_s13r_selection_does_not_retry_within_the_sdk(mocker):
    requests = []
    cfg = GraphHarness(model_prices={"gpt-4o-mini": PRICE}, llm_retries=1).cfg
    patch_settings(mocker, cfg)
    selector = SelectionGenerator()

    async def handler(request):
        payload = json.loads(request.content)
        requests.append(payload)
        if len(requests) == 1:
            return httpx.Response(500, json={"error": {"message": "fixture", "type": "server_error"}})
        answer = await selector(payload["messages"])
        return httpx.Response(
            200,
            json={
                "id": "synthetic",
                "model": "gpt-4o-mini",
                "object": "chat.completion",
                "created": 0,
                "choices": [{"index": 0, "message": {"role": "assistant", "content": answer.text}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 80, "total_tokens": 180},
            },
        )

    def client(**kwargs):
        return RealAsyncOpenAI(**kwargs, http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))

    mocker.patch("app.foundation.llm.service.AsyncOpenAI", side_effect=client)
    h = GraphHarness(selector=generate_from_messages, model_prices={"gpt-4o-mini": PRICE}, llm_retries=1)
    with pytest.raises(AdaptiveEstimationError):
        await h.conductor.run(TRANSCRIPT, project=False)
    assert len(requests) == 1
    assert requests[0]["model"] == "gpt-4o-mini" and requests[0]["store"] is False
    assert requests[0]["max_completion_tokens"] == 4000


@pytest.mark.asyncio
async def test_s13r_retired_snapshot_is_refused_before_selection(monkeypatch):
    h = GraphHarness(model_prices={"gpt-4o-mini": PRICE})
    monkeypatch.setattr(lifecycle, "utc_today", lambda: date(2027, 1, 14))
    with pytest.raises(AdaptiveEstimationError) as error:
        await h.conductor.run(TRANSCRIPT, project=False)
    assert error.value.kind == "graph_selection_target_unusable"
    assert not h.selector.calls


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
    base = {"searcher": Searcher(ALL_REFS)}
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


def test_bound_basis_counts_ascii_accents_cjk_and_emoji_by_utf8_bytes():
    from app.domain.graph.selection_budget import BoundBasis

    basis = BoundBasis("openai", "gpt-4o-mini")
    values = ["ASCII", "áé", "漢字", "🙂"]
    counts = [
        basis.input_tokens([{"role": "system", "content": value}, {"role": "user", "content": "payload"}])
        for value in values
    ]
    fixed = basis.request_framing + 2 * basis.message_framing + len("system") + len("user") + len("payload")
    assert counts == [fixed + len(value.encode("utf-8")) for value in values]
    assert counts[-1] > len(values[-1])  # Unicode code-point count would understate the UTF-8 byte bound.


@pytest.mark.asyncio
async def test_unknown_price_fails_closed_before_the_call():
    h = GraphHarness(model_prices={})
    assert await _kind(h) == "graph_budget_unknown_price" and h.selector.calls == []


@pytest.mark.asyncio
async def test_measured_cost_is_checked_after_the_call():
    h = _with(GraphHarness(selector=SelectionGenerator(input_tokens=5_000_000)), max_cost_usd=1.0)
    assert await _kind(h) == "graph_budget_limit_exceeded" and len(h.selector.calls) == 1


@pytest.mark.asyncio
async def test_unknown_consumption_is_refused():
    h = _with(GraphHarness(selector=SelectionGenerator(cost=None)))
    assert await _kind(h) == "graph_budget_unknown_consumption"


@pytest.mark.asyncio
async def test_retries_are_counted_in_the_token_ceiling(monkeypatch):
    from app.domain.graph.selection_budget import BoundBasis

    base = GraphHarness()
    assert (await base.conductor.run(TRANSCRIPT, project=False)).agent["graph_status"] == "validated"
    basis = BoundBasis("openai", "gpt-4o-mini")
    original_input = basis.input_tokens(base.selector.calls[0])
    max_tokens = 2 * original_input + basis.correction_tokens + 8000
    observed_inputs = []
    compute = BoundBasis.input_tokens

    def record(self, messages):
        observed_inputs.append(messages)
        return compute(self, messages)

    monkeypatch.setattr(BoundBasis, "input_tokens", record)
    h = _with(GraphHarness(selector=SelectionGenerator(input_tokens=max_tokens - 200, invalid_first=True)),
              max_total_tokens=max_tokens)
    assert await _kind(h) == "graph_budget_limit_exceeded" and len(h.selector.calls) == 1
    assert [len(messages) for messages in observed_inputs] == [2, 4]
    assert observed_inputs[1][2] == {"role": "assistant", "content": "not json"}
    assert "devuelve únicamente el objeto JSON completo" in observed_inputs[1][3]["content"]


@pytest.mark.asyncio
async def test_agent_budget_is_not_the_campaign_budget_and_usage_is_reported_by_stage():
    h = GraphHarness()
    outcome = await h.conductor.run(TRANSCRIPT, project=False)
    stages = {s.stage: s for s in outcome.usage_by_stage}
    # The graph ceiling bounds the selection stage; classification, embeddings and judge are reported apart (the
    # total of the campaign is the sum of the stages and is controlled by the operator's cap, not by this ceiling).
    assert {"classification", "selection", "retrieval"} <= set(stages)
    assert stages["retrieval"].measured is False and stages["retrieval"].cost_usd is None  # embeddings: not measured
    assert outcome.cost_usd == pytest.approx(0.001235)  # Clasificación y selección a la tarifa del fixture.
    assert ClassifierGenerator is not None


# --- Bloque 4 (S13 remediation): snapshot, BoundBasis, correctivo, saldo y transporte SDK --------------------------------
# Todo en la frontera del SDK real (cliente OpenAI con `httpx.MockTransport`) o del adaptador; reloj fijado.

TODAY = date(2026, 12, 8)
RETIRED = date(2027, 1, 14)


@pytest.fixture
def clock(monkeypatch):
    monkeypatch.setattr(lifecycle, "utc_today", lambda: TODAY)
    return monkeypatch


def _overrides(monkeypatch, *script: dict) -> list[int]:
    """Overrides del almacén runtime; la n-ésima lectura devuelve el n-ésimo valor (el último se repite)."""
    from app.foundation.llm.runtime_config import RuntimeModelConfig

    reads: list[int] = []

    async def read(self):
        reads.append(1)
        return dict(script[min(len(reads), len(script)) - 1])

    monkeypatch.setattr(RuntimeModelConfig, "overrides", read)
    return reads


def _answer(messages) -> str:
    offered = json.loads(messages[1]["content"].split("<components>\n", 1)[1].rsplit("\n</components>", 1)[0])
    chosen = {c["name"]: [r["id"] for r in c["candidate_references"]] for c in offered}
    return json.dumps({"components": [{"name": n, "source_ids": ids} for n, ids in chosen.items()], "summary": "ok"})


def _chat(text: str, *, model="gpt-4o-mini", usage=(100, 80)) -> httpx.Response:
    body = {
        "id": "synthetic", "model": model, "object": "chat.completion", "created": 0,
        "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
    }
    if usage is not None:
        body["usage"] = {"prompt_tokens": usage[0], "completion_tokens": usage[1], "total_tokens": sum(usage)}
    return httpx.Response(200, json=body)


def _sdk(mocker, respond) -> list[dict]:
    """Cliente OpenAI real con transporte simulado: registra el payload exacto de cada petición enviada."""
    requests: list[dict] = []

    async def handler(request):
        payload = json.loads(request.content)
        requests.append(payload)
        return await respond(payload, len(requests))

    def client(**kwargs):
        return RealAsyncOpenAI(**kwargs, http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))

    mocker.patch("app.foundation.llm.service.AsyncOpenAI", side_effect=client)
    return requests


async def _valid(payload, n):
    return _chat(_answer(payload["messages"]))


def _sdk_harness(mocker, *, deps=None, **kw) -> GraphHarness:
    h = GraphHarness(selector=generate_from_messages, **kw)
    patch_settings(mocker, h.cfg)
    if deps:
        _with(h, **deps)
    return h


def _selection_requests(requests):
    return [r for r in requests if "select which retrieved historical references" in r["messages"][0]["content"]]


# 4.1 · snapshot: precedencia y resolución única -------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_s13r_primary_override_without_generation_model_is_the_selection_target(mocker, clock):
    _overrides(clock, {"primary_model": "gpt-4o-mini"})
    requests = _sdk(mocker, _valid)
    h = _sdk_harness(mocker, llm_model="gpt-4.1")  # estático sin tarifa ni base: solo el override es utilizable
    outcome = await h.conductor.run(TRANSCRIPT, project=False)
    assert outcome.agent["graph_status"] == "validated"
    assert [r["model"] for r in _selection_requests(requests)] == ["gpt-4o-mini"]
    assert outcome.model == "gpt-4o-mini" and outcome.provenance.requested.model == "gpt-4o-mini"


@pytest.mark.asyncio
async def test_s13r_override_changed_between_the_two_attempts_does_not_change_the_target(mocker, clock):
    reads = _overrides(clock, {"primary_model": "gpt-4o-mini"}, {"primary_model": "gpt-4o"})

    async def invalid_first(payload, n):
        return _chat("not json") if n == 1 else _chat(_answer(payload["messages"]))

    requests = _sdk(mocker, invalid_first)
    h = _sdk_harness(mocker, llm_model="gpt-4.1", model_prices={"gpt-4o-mini": PRICE, "gpt-4o": PRICE})
    outcome = await h.conductor.run(TRANSCRIPT, project=False)
    selection = _selection_requests(requests)
    assert len(selection) == 2 and {r["model"] for r in selection} == {"gpt-4o-mini"}
    assert outcome.agent["graph_status"] == "validated" and len(reads) == 1  # una resolución por solicitud


@pytest.mark.asyncio
async def test_s13r_generation_model_takes_precedence_and_agent_model_has_no_effect(mocker, clock):
    _overrides(clock, {"primary_model": "gpt-4o"})
    requests = _sdk(mocker, _valid)
    h = _sdk_harness(mocker, generation_model="gpt-4o-mini", agent_model="gpt-5")
    other = GraphHarness(generation_model="gpt-4o-mini", agent_model="gpt-6-luna")
    await h.conductor.run(TRANSCRIPT, project=False)
    assert [r["model"] for r in _selection_requests(requests)] == ["gpt-4o-mini"]
    from app.domain.graph.selection_budget import SelectionTarget

    # AGENT_MODEL no interviene en el destino de la selección (sí en la identidad histórica del agente manual).
    assert SelectionTarget.resolve(h.cfg).identity() == SelectionTarget.resolve(other.cfg).identity()


@pytest.mark.asyncio
async def test_s13r_identity_is_coherent_across_namespace_preflight_payload_provenance_and_logs(mocker, clock):
    from app.domain.adaptive_estimation import strategy_terminal
    from app.domain.graph.selection_budget import SelectionTarget

    _overrides(clock, {"primary_model": "gpt-4o-mini"})
    requests = _sdk(mocker, _valid)
    h = _sdk_harness(mocker, llm_model="gpt-4.1")
    validated: list[str] = []
    original = SelectionTarget.validate

    def spy(self):
        validated.append(self.model)
        return original(self)

    mocker.patch.object(SelectionTarget, "validate", spy)
    namespaces: list[str] = []
    real_namespace = h.conductor.namespace

    async def namespace():
        namespaces.append(await real_namespace())
        return namespaces[-1]

    mocker.patch.object(h.conductor, "namespace", namespace)
    from app.foundation.llm.runtime_config import request_settings

    with capture_logs() as logs, strategy_terminal(True):
        async with request_settings(h.cfg):
            await namespace()
            outcome = await h.conductor.run(TRANSCRIPT, project=False)
    resolved = SelectionTarget.resolve(h.cfg.model_copy(update={"llm_model": "gpt-4o-mini"}))
    assert validated == ["gpt-4o-mini"]
    assert [r["model"] for r in _selection_requests(requests)] == ["gpt-4o-mini"]
    assert outcome.provenance.requested.model == outcome.provenance.effective.model == "gpt-4o-mini"
    assert outcome.provenance.reported_model == "gpt-4o-mini"
    terminal = [e for e in logs if e["event"] == "estimate_strategy_completed"]
    assert len(terminal) == 1 and terminal[0]["usage_by_stage"]["selection"]["model"] == "gpt-4o-mini"
    _overrides(clock, {})
    static = GraphHarness(llm_model="gpt-4.1")
    assert namespaces[0] != await static.conductor.namespace()  # el namespace lleva el destino resuelto
    assert resolved.identity()["model"] == "gpt-4o-mini"


@pytest.mark.asyncio
async def test_s13r_retired_or_unpriced_target_is_refused_after_routing_to_the_engine(mocker, monkeypatch):
    requests = _sdk(mocker, _valid)
    monkeypatch.setattr(lifecycle, "utc_today", lambda: RETIRED)
    h = _sdk_harness(mocker)
    assert await _kind(h) == "graph_selection_target_unusable"
    assert len(h.classifier.calls) == 1 and _selection_requests(requests) == []
    monkeypatch.setattr(lifecycle, "utc_today", lambda: TODAY)
    h = _sdk_harness(mocker, model_prices={})
    assert await _kind(h) == "graph_budget_unknown_price"
    assert len(h.classifier.calls) == 1 and _selection_requests(requests) == []


# 4.2 · BoundBasis sobre los mensajes reales del SDK ---------------------------------------------------------------------


def _formula(messages) -> int:
    return 3 + sum(3 + len(m["role"].encode()) + len(m["content"].encode()) for m in messages)


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["ASCII only", "acentuación ñandú", "漢字かな交じり", "emoji 🙂🚀"])
async def test_s13r_bound_basis_matches_the_formula_on_the_messages_sent_to_the_sdk(mocker, clock, text):
    from app.domain.graph.selection_budget import BoundBasis

    seen: list[tuple[list, int]] = []
    compute = BoundBasis.input_tokens

    def spy(self, messages):
        value = compute(self, messages)
        seen.append(([dict(m) for m in messages], value))
        return value

    mocker.patch.object(BoundBasis, "input_tokens", spy)
    requests = _sdk(mocker, _valid)
    h = _sdk_harness(mocker)
    await h.conductor.run(f"{TRANSCRIPT}\n{text}", project=False)
    sent = _selection_requests(requests)
    assert len(sent) == 1 and len(seen) == 1
    measured, value = seen[0]
    assert [{"role": m["role"], "content": m["content"]} for m in sent[0]["messages"]] == measured
    assert [m["role"] for m in measured] == ["system", "user"]
    assert value == _formula(sent[0]["messages"])
    assert sent[0]["max_completion_tokens"] == 4000 and sent[0]["store"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("margin, sent", [(-1, 0), (0, 1)], ids=["one_below", "exact"])
async def test_s13r_ceiling_at_the_t5_worst_case_decides_before_sending(mocker, clock, margin, sent):
    """K = B1+B2max+2L exacto admite el primer envío; un token menos lo rechaza sin petición (T5, C02)."""
    calibration: list[int] = []

    async def measure(payload, n):
        calibration.append(_formula(payload["messages"]))
        return _chat(_answer(payload["messages"]))

    _sdk(mocker, measure)
    await _sdk_harness(mocker).conductor.run(TRANSCRIPT + "\nnaïve 漢字 🙂", project=False)
    worst = 2 * calibration[0] + 48019 + 2 * 4000
    requests = _sdk(mocker, _valid)
    h = _sdk_harness(mocker, deps={"max_total_tokens": worst + margin, "max_cost_usd": 100.0})
    try:
        await h.conductor.run(TRANSCRIPT + "\nnaïve 漢字 🙂", project=False)
    except AdaptiveEstimationError as error:
        assert error.kind == "graph_budget_limit_exceeded" and margin < 0
    assert len(_selection_requests(requests)) == sent


def test_s13r_bound_basis_empty_and_maximum_correction_and_rejects_beyond():
    from app.domain.graph.selection_budget import BoundBasis, SelectionRejected

    basis = BoundBasis("openai", "gpt-4o-mini")
    empty = [{"role": "system", "content": ""}, {"role": "user", "content": ""}]
    assert basis.input_tokens(empty) == 3 + 2 * 3 + len("system") + len("user")
    widest = "🙂" * 6000  # 6.000 caracteres de 4 bytes: el peor caso que presupuesta B2max
    full = [*empty, {"role": "assistant", "content": widest}, {"role": "user", "content": widest}]
    assert basis.input_tokens(full) - basis.input_tokens(empty) == basis.correction_tokens == 48019
    for beyond in ("x" * 6001, "🙂" * 6001):
        with pytest.raises(SelectionRejected):
            basis.input_tokens([*empty, {"role": "assistant", "content": beyond}, {"role": "user", "content": "u"}])
    with pytest.raises(SelectionRejected):
        basis.input_tokens([*empty, {"role": "tool", "content": "x"}, {"role": "user", "content": "u"}])
    with pytest.raises(SelectionRejected):
        basis.input_tokens([{"role": "system", "content": "s", "name": "n"}, {"role": "user", "content": "u"}])


def test_s13r_bound_basis_only_for_the_exact_documented_destination(clock):
    from app.domain.graph.selection_budget import SelectionRejected, SelectionTarget

    cfg = GraphHarness(model_prices={"gpt-4o-mini": PRICE, "gpt-4o": PRICE, "gpt-4o-mini-2024-07-18": PRICE}).cfg
    assert SelectionTarget.resolve(cfg.model_copy(update={"generation_model": "gpt-4o-mini"})).basis is not None
    for other in ("gpt-4o", "gpt-4o-mini-2024-07-18", "claude-sonnet-4-6"):
        target = SelectionTarget.resolve(cfg.model_copy(update={"generation_model": other}))
        assert target.basis is None
        with pytest.raises(SelectionRejected):
            target.validate()


def test_s13r_tariff_is_per_million_tokens():
    from app.foundation.llm.pricing import token_cost_usd

    price = ModelPrice(input=0.15, output=0.60)
    assert token_cost_usd(price, 1_000_000, 0) == pytest.approx(0.15)
    assert token_cost_usd(price, 0, 1_000_000) == pytest.approx(0.60)
    assert token_cost_usd(price, 1234, 567) == pytest.approx((1234 * 0.15 + 567 * 0.60) / 1_000_000)


@pytest.mark.asyncio
async def test_s13r_corrective_payload_is_complete_and_bounded_on_the_wire(mocker, clock):
    from app.domain.validation import ResultValidationError
    from app.foundation.llm import structured

    real_parse = structured._parse
    calls: list[int] = []

    def parse(text, schema):
        calls.append(1)
        if text.startswith("not json"):
            raise ResultValidationError("detalle " * 5000)  # detalle mayor que el límite del correctivo
        return real_parse(text, schema)

    mocker.patch.object(structured, "_parse", side_effect=parse)

    async def invalid_first(payload, n):
        return _chat("not json " + "x" * 9000) if n == 1 else _chat(_answer(payload["messages"]))

    requests = _sdk(mocker, invalid_first)
    h = _sdk_harness(mocker)
    await h.conductor.run(TRANSCRIPT, project=False)
    sent = _selection_requests(requests)
    second = sent[1]["messages"]
    assert [m["role"] for m in second] == ["system", "user", "assistant", "user"]
    assert len(second[2]["content"]) == 6000 and len(second[3]["content"]) == 6000  # truncados al límite
    assert second[3]["content"].startswith("Tu respuesta anterior no es válida: detalle")
    assert second[3]["content"].endswith("Corrígela y devuelve únicamente el objeto JSON completo.")
    assert second[:2] == sent[0]["messages"] and sent[1]["max_completion_tokens"] == 4000


# 4.2 · saldo, exceso observado y estados del intento ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_s13r_observed_input_above_the_estimate_blocks_the_corrective_attempt_on_the_wire(mocker, clock):
    """RG de saldo: K admite B1+B2max+2L; U1 cumple K-(B2+L) < U1 <= K. Cero peticiones del segundo intento."""
    from app.domain.graph.selection_budget import BoundBasis

    basis = BoundBasis("openai", "gpt-4o-mini")
    calibration: list[int] = []

    async def measure(payload, n):
        calibration.append(_formula(payload["messages"]))
        return _chat(_answer(payload["messages"]))

    _sdk(mocker, measure)
    await _sdk_harness(mocker).conductor.run(TRANSCRIPT, project=False)
    # K admite B1+B2max+2L con un margen de 1.000 tokens frente a la variación de B1 entre ejecuciones.
    limit = 2 * calibration[0] + basis.correction_tokens + 2 * 4000 + 1000
    used_input = limit - 4100  # U1 = K - 4020 tras sumar la salida
    built: list[list[dict]] = []
    compute = BoundBasis.input_tokens

    def spy(self, messages):
        built.append([dict(m) for m in messages])
        return compute(self, messages)

    mocker.patch.object(BoundBasis, "input_tokens", spy)

    async def respond(payload, n):
        return _chat("not json", usage=(used_input, 80))

    requests = _sdk(mocker, respond)
    h = _sdk_harness(mocker, deps={"max_total_tokens": limit, "max_cost_usd": 100.0})
    with pytest.raises(AdaptiveEstimationError) as error:
        await h.conductor.run(TRANSCRIPT, project=False)
    assert error.value.kind == "graph_budget_limit_exceeded"
    assert len(_selection_requests(requests)) == 1  # el correctivo no se envía
    assert [len(m) for m in built] == [2, 4] and built[1][2] == {"role": "assistant", "content": "not json"}
    b1, b2 = _formula(built[0]), _formula(built[1])
    assert 2 * b1 + basis.correction_tokens + 2 * 4000 <= limit  # el primer envío era admisible
    used = used_input + 80
    assert limit - (b2 + 4000) < used <= limit  # la desigualdad de T5 se cumple con el dato inyectado
    assert b1 < used_input  # el uso de entrada observado supera a la estimación B1
    stage = {s.stage: s for s in error.value.usage_by_stage}["selection"]
    assert stage.input_tokens == used_input and stage.output_tokens == 80 and stage.calls == 1


@pytest.fixture
def completion_store(mocker):
    from app.foundation.llm.cache import EstimationCache

    store: dict = {}

    async def get(self, key):
        return store.get(key)

    async def put(self, key, value):
        store[key] = value

    mocker.patch.object(EstimationCache, "get", get)
    mocker.patch.object(EstimationCache, "set", put)
    return store


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("limits", "legacy"),
    [
        ({"max_cost_usd": 1.0, "max_total_tokens": 6_000_000}, False),
        ({"max_cost_usd": 2.0, "max_total_tokens": 100_000}, False),
        ({"max_cost_usd": 1.0, "max_total_tokens": 6_000_000}, True),
    ],
    ids=["cost", "tokens", "legacy"],
)
async def test_s13r_final_usage_above_the_ceiling_is_refused_and_keeps_the_observed_usage(
    mocker, clock, completion_store, limits, legacy
):
    from app.foundation.llm.wrapper import LLMWrapper

    async def heavy(payload, n):
        return _chat(_answer(payload["messages"]), usage=(5_000_000, 80))

    requests = _sdk(mocker, heavy)
    h = _sdk_harness(mocker, deps=limits)

    async def assert_refused():
        with pytest.raises(AdaptiveEstimationError) as error:
            await h.conductor.run(TRANSCRIPT, project=False)
        assert error.value.kind == "graph_budget_limit_exceeded"
        stage = {s.stage: s for s in error.value.usage_by_stage}["selection"]
        assert (stage.calls, stage.input_tokens, stage.output_tokens) == (1, 5_000_000, 80)
        assert stage.cost_usd == pytest.approx((5_000_000 * 0.25 + 80 * 2.0) / 1e6)
        assert stage.selection_detail["local_hits"] == 0
        assert h.idempotency._memory == {}

    await assert_refused()
    (first,) = _selection_requests(requests)
    after_first = completion_store.copy()
    seed = {}
    if legacy:
        messages = first["messages"]
        legacy_key = LLMWrapper(h.cfg).key(
            messages[0]["content"], messages[1:], "gpt-4o-mini", 4000, None, False, store=False
        )
        seed[legacy_key] = Completion(
            text=_answer(messages), model="gpt-4o-mini", provider="openai", finish_reason="stop",
            input_tokens=5_000_000, output_tokens=80,
        ).model_dump()
        completion_store.update(seed)

    await assert_refused()
    assert _selection_requests(requests) == [first, first]
    assert after_first == {}
    assert completion_store == seed


@pytest.mark.asyncio
async def test_s13r_without_basis_or_price_there_is_no_selection_nor_external_count_and_rag_is_served(mocker, clock):
    requests = _sdk(mocker, _valid)
    counted = mocker.patch("anthropic.resources.messages.AsyncMessages.count_tokens", create=True)
    h = _sdk_harness(mocker, generation_model="gpt-4o", model_prices={"gpt-4o-mini": PRICE, "gpt-4o": PRICE})
    assert await _kind(h) == "graph_budget_unknown_bound"
    assert _selection_requests(requests) == [] and not counted.called
    from tests._adaptive import SIMPLE_CLASSIFICATION
    from tests._grounded import BRIEF, estimate_payload

    rag = GraphHarness(classifier=ClassifierGenerator(SIMPLE_CLASSIFICATION), generation_model="gpt-4o")
    rag.rag_generator = ScriptedGenerator(BRIEF, estimate_payload())
    outcome = await rag.conductor.run(TRANSCRIPT, project=False)
    assert outcome.strategy == "rag" and rag.selector.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("usage", [(120, 7), None], ids=["with_usage", "without_usage"])
async def test_s13r_empty_response_keeps_or_marks_unknown_its_consumption(mocker, clock, usage):
    async def empty(payload, n):
        return _chat("", usage=usage)

    requests = _sdk(mocker, empty)
    h = _sdk_harness(mocker)
    with pytest.raises(AdaptiveEstimationError) as error:
        await h.conductor.run(TRANSCRIPT, project=False)
    assert len(_selection_requests(requests)) == 1
    stage = {s.stage: s for s in error.value.usage_by_stage}["selection"]
    assert stage.calls == 1
    if usage:
        assert (stage.input_tokens, stage.output_tokens) == usage and stage.measured
        assert stage.cost_usd == pytest.approx((120 * 0.25 + 7 * 2.0) / 1e6)
    else:
        assert stage.selection_detail["unknown_calls"] == 1 and stage.cost_usd is None and not stage.measured


@pytest.mark.asyncio
async def test_s13r_invalid_output_twice_is_measured(mocker, clock):
    async def invalid(payload, n):
        return _chat("not json", usage=(200, 30))

    requests = _sdk(mocker, invalid)
    h = _sdk_harness(mocker)
    with pytest.raises(AdaptiveEstimationError) as error:
        await h.conductor.run(TRANSCRIPT, project=False)
    assert error.value.kind == "graph_selection_invalid_output" and len(_selection_requests(requests)) == 2
    stage = {s.stage: s for s in error.value.usage_by_stage}["selection"]
    assert (stage.calls, stage.input_tokens, stage.output_tokens) == (2, 400, 60)
    assert stage.cost_usd == pytest.approx((400 * 0.25 + 60 * 2.0) / 1e6)


@pytest.mark.asyncio
async def test_s13r_transport_error_is_sent_and_unknown(mocker, clock):
    async def broken(payload, n):
        raise httpx.ConnectError("synthetic")

    requests = _sdk(mocker, broken)
    h = _sdk_harness(mocker)
    with pytest.raises(AdaptiveEstimationError) as error:
        await h.conductor.run(TRANSCRIPT, project=False)
    assert len(_selection_requests(requests)) == 1  # sin reintentos del SDK
    stage = {s.stage: s for s in error.value.usage_by_stage}["selection"]
    assert stage.calls == 1 and stage.selection_detail["unknown_calls"] == 1 and stage.cost_usd is None


@pytest.mark.asyncio
async def test_s13r_local_hit_is_not_sent_and_adds_no_cost(mocker, clock, completion_store):
    requests = _sdk(mocker, _valid)
    await _sdk_harness(mocker).conductor.run(TRANSCRIPT, project=False)
    assert len(_selection_requests(requests)) == 1 and completion_store
    outcome = await _sdk_harness(mocker).conductor.run(TRANSCRIPT, project=False)
    assert len(_selection_requests(requests)) == 1  # acierto local: no enviado
    stage = {s.stage: s for s in outcome.usage_by_stage}["selection"]
    assert stage.calls == 0 and stage.selection_detail["local_hits"] == 1
    assert stage.selection_detail["historical_tokens"] == 180 and stage.input_tokens == 0
    assert stage.selection_detail["known_subtotal_usd"] is None


@pytest.mark.asyncio
async def test_s13r_cancellation_after_usage_keeps_the_observed_subtotal_in_the_production_logger(
    mocker, clock, capsys
):
    import asyncio
    import logging

    import structlog

    from app.domain.adaptive_estimation import strategy_terminal
    from app.foundation.llm.cache import EstimationCache
    from app.logging_config import configure_logging

    root = logging.getLogger()
    handlers, level, config = root.handlers[:], root.level, structlog.get_config().copy()
    entered = asyncio.Event()

    async def get(self, key):
        return None

    async def blocked_set(self, key, value):
        entered.set()
        await asyncio.Event().wait()

    mocker.patch.object(EstimationCache, "get", get)
    mocker.patch.object(EstimationCache, "set", blocked_set)
    _sdk(mocker, _valid)
    h = _sdk_harness(mocker, redis_url="redis://unused:6379/0")
    try:
        configure_logging("production", "INFO")
        capsys.readouterr()

        async def owner():
            with strategy_terminal(True):
                await h.conductor.run(TRANSCRIPT, project=False)

        task = asyncio.create_task(owner())
        await asyncio.wait_for(entered.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        events = [json.loads(line) for line in capsys.readouterr().err.splitlines() if line.startswith("{")]
    finally:
        for handler in root.handlers[:]:
            if handler not in handlers:
                handler.close()
        root.handlers, _ = handlers, root.setLevel(level)
        structlog.configure(**config)
    terminal = [e for e in events if e["event"].startswith("estimate_strategy_")]
    assert [e["event"] for e in terminal] == ["estimate_strategy_cancelled"]
    selection = terminal[0]["usage_by_stage"]["selection"]
    assert selection["input_tokens"] == 100 and selection["output_tokens"] == 80 and selection["calls"] == 1
    assert selection["known_subtotal_usd"] == pytest.approx((100 * 0.25 + 80 * 2.0) / 1e6)
    assert "retrieval" in terminal[0]["usage_by_stage"] and terminal[0]["usage_by_stage"]["retrieval"]["calls"] >= 1
    assert TRANSCRIPT[:40] not in json.dumps(events)  # ningún contenido del transcript en la salida


# 4.3 · sin reintentos ni fallback en la selección; los demás recorridos conservan su política ----------------------------


@pytest.mark.asyncio
async def test_s13r_transient_error_is_one_request_without_retry_nor_fallback(mocker, clock):
    async def transient(payload, n):
        return httpx.Response(503, json={"error": {"message": "fixture", "type": "server_error"}})

    requests = _sdk(mocker, transient)
    h = _sdk_harness(mocker, llm_retries=2, fallback_provider="openai", fallback_model="gpt-4o")
    with pytest.raises(AdaptiveEstimationError):
        await h.conductor.run(TRANSCRIPT, project=False)
    assert [r["model"] for r in _selection_requests(requests)] == ["gpt-4o-mini"]


@pytest.mark.asyncio
async def test_s13r_other_calls_keep_retries_and_fallback(mocker):
    async def transient_then_ok(payload, n):
        if payload["model"] == "gpt-4o-mini":
            return httpx.Response(503, json={"error": {"message": "fixture", "type": "server_error"}})
        return _chat("ok", model=payload["model"])

    cfg = openai_settings(llm_retries=1, fallback_provider="openai", fallback_model="gpt-4o")
    patch_settings(mocker, cfg)
    mocker.patch("openai._base_client.AsyncAPIClient._calculate_retry_timeout", return_value=0)
    requests = _sdk(mocker, transient_then_ok)
    result = await generate_from_messages(MESSAGES)
    assert [r["model"] for r in requests] == ["gpt-4o-mini", "gpt-4o-mini", "gpt-4o"]  # 1 reintento + fallback
    assert result.text == "ok"


@pytest.mark.asyncio
async def test_s13r_sdk_retries_reach_both_adapters_per_call(mocker):
    from tests._fakes import anthropic_response, anthropic_settings

    patch_settings(mocker, openai_settings(llm_retries=2))
    openai_client = mocker.patch("app.foundation.llm.service.AsyncOpenAI")
    openai_client.return_value.chat.completions.create = AsyncMock(return_value=openai_response("ok"))
    await generate_from_messages(MESSAGES, sdk_retries=0, allow_fallback=False)
    await generate_from_messages([*MESSAGES[:1], {"role": "user", "content": "otra"}])
    assert [c.kwargs["max_retries"] for c in openai_client.call_args_list] == [0, 2]
    patch_settings(mocker, anthropic_settings(llm_retries=2))
    anthropic_client = mocker.patch("app.foundation.llm.service.AsyncAnthropic")
    anthropic_client.return_value.messages.create = AsyncMock(return_value=anthropic_response("ok"))
    await generate_from_messages(MESSAGES, sdk_retries=0)
    await generate_from_messages([*MESSAGES[:1], {"role": "user", "content": "otra"}])
    assert [c.kwargs["max_retries"] for c in anthropic_client.call_args_list] == [0, 2]


@pytest.mark.asyncio
async def test_s13r_anthropic_adapter_observes_dispatch_and_usage_with_an_isolated_fake(mocker):
    from app.foundation.llm.attempt import AttemptObserver, current_attempt
    from tests._fakes import anthropic_response, anthropic_settings

    patch_settings(mocker, anthropic_settings())
    client = mocker.patch("app.foundation.llm.service.AsyncAnthropic")
    response = anthropic_response("ok")
    client.return_value.messages.create = AsyncMock(return_value=response)
    observer = AttemptObserver()
    token = current_attempt.set(observer)
    try:
        await generate_from_messages(MESSAGES, sdk_retries=0, allow_fallback=False)
    finally:
        current_attempt.reset(token)
    assert observer.dispatched and observer.provider == "anthropic"
    assert observer.input_tokens == response.usage.input_tokens and observer.output_tokens == response.usage.output_tokens
    # La selección de producción con Anthropic sigue cerrada: sin base, ninguna llamada.
    from app.domain.graph.selection_budget import SelectionTarget

    cfg = GraphHarness(model_prices={"claude-sonnet-4-6": PRICE}).cfg.model_copy(update={
        "llm_provider": "anthropic", "anthropic_api_key": "sk-ant-test", "generation_model": "claude-sonnet-4-6",
    })
    assert SelectionTarget.resolve(cfg).basis is None



@pytest.mark.asyncio
async def test_s13r_correction_limit_defaults_to_the_historical_full_correction_for_router_and_critic(mocker):
    """GG: sin `correction_limit` el correctivo conserva el detalle completo; router y crítico no lo activan."""
    import inspect

    from pydantic import BaseModel

    from app.domain.validation import ResultValidationError, correction_message
    from app.foundation.llm import structured
    from app.generation.agentic import complexity_router, critic

    class Out(BaseModel):
        value: int

    detail = "detalle " * 2000
    seen: list[list[dict]] = []

    async def generate(messages, accept=None, **options):
        seen.append(messages)
        text = "bad" if len(seen) == 1 else '{"value": 1}'
        return Completion(text=text, model="m", provider="openai", input_tokens=1, output_tokens=1)

    real_parse = structured._parse

    def parse(text, schema):
        if text == "bad":
            raise ResultValidationError(detail)
        return real_parse(text, schema)

    mocker.patch.object(structured, "_parse", side_effect=parse)
    await structured.generate_structured(generate, MESSAGES, Out)
    assert seen[1][3]["content"] == correction_message(detail) and len(seen[1][3]["content"]) > 6000
    for module in (complexity_router, critic):
        assert "correction_limit" not in inspect.getsource(module)
