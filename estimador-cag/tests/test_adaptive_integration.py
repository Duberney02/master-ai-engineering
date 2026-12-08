"""Adaptive conductor wired into the three existing flows (Session 12, group 8).

`from-transcript` (native `Estimate`), `EstimationPipeline.run` (REST and SSE of `/api/v1/estimate`) and
`SessionEstimationService` (`/api/v1/sessions/{id}/estimate`). Offline, with fakes only: nothing here shows semantic
quality, and the Go/React end-to-end regression belongs to group 9. The Go contract check below MIRRORS the validation
rules of `contracts.go`; it is not an execution of the Go tests.
"""

import asyncio
import json
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from structlog.testing import capture_logs

from app.dependencies import get_adaptive_conductor, get_history, get_pipeline
from app.domain.adaptive_estimation import AdaptiveEstimationError, make_adaptive_result_key
from app.domain.graph import engine as graph_engine
from app.domain.pipeline import EstimationPipeline
from app.domain.schemas import EstimationRequest
from app.domain.schemas.adaptive_cache import GenerationUsage
from app.domain.schemas.project_estimation import DetailLevel, OutputFormat, ProjectType
from app.domain.session_estimation import SessionEstimationService
from app.foundation.llm.wrapper import Completion
from app.generation.cag.exact import CachedEstimation, make_result_key
from app.generation.conversation.sessions import ConversationHistory, Session
from app.main import app
from tests._acb import ScriptedGenerator as CagGenerator
from tests._acb import estimation
from tests._adaptive import (
    NO_SCOPE_TRANSCRIPT,
    PARTIAL_REFS,
    SIMPLE_CLASSIFICATION,
    TRANSCRIPT,
    ClassifierGenerator,
    Harness,
    NeverGenerator,
    agent_harness,
    classification,
    rag_harness,
    settings,
)
from tests._agent_scope import ANALYTICS, BACKEND, MOBILE, SAP
from tests._graph import GraphHarness, SelectionGenerator
from tests._grounded import BRIEF, ESTIMATE_KEY, api_client, build_estimator, estimate_payload
from tests._sse import parse_sse

PROMPT_VERSION = "v3"


class FakeGuardrails:
    def __init__(self):
        self.calls = 0
        self.order: list[str] = []

    async def check(self, request):
        self.calls += 1
        self.order.append("guardrails")


class FakeExact:
    def __init__(self):
        self.store: dict = {}
        self.sets: list[str] = []
        self.order: list[str] = []

    async def get(self, key):
        self.order.append("exact")
        return self.store.get(key)

    async def set(self, key, value):
        self.sets.append(key)
        self.store[key] = value


class FakeSemantic:
    def __init__(self):
        self.entries: dict[str, CachedEstimation] = {}
        self.lookups: list[str | None] = []

    async def lookup(self, request, prompt_version, model=None):
        self.lookups.append(model)
        return self.entries.get(model)

    async def store(self, request, prompt_version, entry):
        self.entries[entry.model] = entry


class CagLLM:
    """The historical (CAG) path of the pipeline: `generate(system, user)`."""

    def __init__(self):
        self.calls = 0

    async def __call__(self, system, user):
        self.calls += 1
        return Completion(
            text=json.dumps(estimation()), model="cag-model", provider="openai", input_tokens=10, output_tokens=5
        )


def request(**kw) -> EstimationRequest:
    base = {
        "description": TRANSCRIPT,
        "project_type": ProjectType.WEB_SAAS,
        "detail_level": DetailLevel.MEDIUM,
        "output_format": OutputFormat.PHASES_TABLE,
    }
    return EstimationRequest(**{**base, **kw})


def pipeline(h: Harness | None, **kw):
    guardrails, exact, semantic, cag = FakeGuardrails(), FakeExact(), FakeSemantic(), CagLLM()
    cfg = h.cfg if h is not None else settings(adaptive_estimation_enabled=False)
    pipe = EstimationPipeline(
        cfg,
        guardrails=guardrails,
        exact_cache=exact,
        semantic_cache=semantic,
        generate=cag,
        adaptive=h.conductor if h else None,
        **kw,
    )
    return pipe, guardrails, exact, semantic, cag


# --- flag off: identical historical behaviour -------------------------------------------------------------------------------


async def test_with_the_flag_off_no_classifier_and_no_agent_run_and_the_cag_path_is_used():
    pipe, guardrails, exact, semantic, cag = pipeline(None)
    outcome = await pipe.run(request(), PROMPT_VERSION)
    assert cag.calls == 1 and outcome.model == "cag-model" and outcome.cache_source == "none"
    assert exact.sets and exact.sets[0].startswith("estimation:v2:")  # the historical key space


def test_the_dependency_returns_no_conductor_when_the_flag_is_off(monkeypatch):
    from app import dependencies

    monkeypatch.setattr(dependencies, "get_settings", lambda: settings(adaptive_estimation_enabled=False))
    assert get_adaptive_conductor() is None
    assert dependencies.get_pipeline()._adaptive is None
    assert dependencies.get_session_estimation_service()._adaptive is None


# --- ineligible requests keep the historical path ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({"detail_level": DetailLevel.DETAILED}, "non_default_detail_level"),
        ({"output_format": OutputFormat.NARRATIVE}, "non_default_output_format"),
        (
            {"reference_projects": [{"name": "Past", "description": "A delivered project", "actual_hours": 100}]},
            "reference_projects",
        ),
        ({"description": "Short description of a small portal for orders."}, "input_too_short"),
    ],
)
async def test_ineligible_requests_follow_the_cag_path_without_classifying(kwargs, reason):
    h = agent_harness()
    pipe, _, exact, _, cag = pipeline(h)
    with capture_logs() as logs:
        outcome = await pipe.run(request(**kwargs), PROMPT_VERSION)
    assert cag.calls == 1 and outcome.model == "cag-model"
    assert h.classifier.calls == [] and h.agent_sessions == 0 and h.rag_llm_calls == 0
    events = [e for e in logs if e["event"] == "estimate_strategy_completed"]
    assert len(events) == 1 and events[0]["strategy"] == "legacy_cag" and events[0]["eligibility_reason"] == reason
    assert exact.sets[0].startswith("estimation:v2:") and TRANSCRIPT not in str(logs)  # legacy key, no content logged


# --- pipeline: eligible requests, cache namespace, hits -----------------------------------------------------------------------


async def test_an_eligible_request_runs_the_adaptive_path_and_stores_it_in_its_own_cache_space():
    h = agent_harness()
    pipe, guardrails, exact, semantic, cag = pipeline(h)
    outcome = await pipe.run(request(), PROMPT_VERSION)
    assert cag.calls == 0 and outcome.cached is False and outcome.cache_source == "none"
    assert outcome.model == "gpt-5" and outcome.result.confidence_pct == 65 and not outcome.result.out_of_scope
    assert outcome.input_tokens == 400 + 3000 and outcome.output_tokens == 150 + 1500  # all stages, no double count
    assert outcome.estimated_cost_usd == pytest.approx(0.001 + 0.01875)
    assert len(exact.sets) == 1 and exact.sets[0].startswith("estimation:adaptive-v1:")
    assert semantic.entries == {} and semantic.lookups == []  # the semantic layer is never used on this path
    stored = exact.store[exact.sets[0]]
    assert stored["strategy"] == "agent" and stored["executed_model"] == "gpt-5"


async def test_an_exact_hit_runs_no_classification_and_no_agent_and_is_not_presented_as_a_new_run():
    h = agent_harness()
    pipe, guardrails, exact, _, _ = pipeline(h)
    first = await pipe.run(request(), PROMPT_VERSION)
    with capture_logs() as logs:
        second = await pipe.run(request(), PROMPT_VERSION)
    assert len(h.classifier.calls) == 1 and h.agent_sessions == 1  # nothing ran the second time
    assert second.cached is True and second.cache_source == "exact" and second.result == first.result
    assert second.model == "gpt-5" and second.input_tokens == 0  # the executing model, and no consumption claimed
    assert guardrails.calls == 2  # the guardrails are never skipped by a cache hit
    hits = [e for e in logs if e["event"] == "estimate_strategy_completed"]
    assert len(hits) == 1 and hits[0]["cache_hit"] is True and hits[0]["cache_layer"] == "exact"
    assert hits[0]["strategy"] == "agent"


async def test_the_semantic_cache_is_never_consulted_nor_written_on_the_adaptive_path():
    h = agent_harness()
    pipe, _, exact, semantic, _ = pipeline(h)
    planted = CachedEstimation(result=json_result(), model="any", provider="openai", strategy="agent")
    semantic.entries[h.cfg.effective_model()] = planted
    semantic.entries["any"] = planted
    await pipe.run(request(), PROMPT_VERSION)
    assert semantic.lookups == [] and set(semantic.entries) == {h.cfg.effective_model(), "any"}  # nothing read or added
    exact.store.clear()  # only the semantic layer could still hold something similar: it must not be served
    again = await pipe.run(request(), PROMPT_VERSION)
    assert again.cache_source == "none" and len(h.classifier.calls) == 2  # classified again, never a semantic hit


def _variants():
    base = TRANSCRIPT
    return {
        "identical": (base, True),
        "whitespace_only": (base.replace(", ", ",  "), False),  # equivalent to a person, a different request key
        "one_more_component": (base + " We also need a customer loyalty module with points and rewards.", False),
        "one_component_less": (base.replace(" and an analytics dashboard for the management team", ""), False),
        "changed_integration": (base.replace("SAP ERP", "Oracle ERP"), False),
    }


def _second_pipeline(other: Harness, exact, semantic):
    return EstimationPipeline(
        other.cfg,
        guardrails=FakeGuardrails(),
        exact_cache=exact,
        semantic_cache=semantic,
        generate=CagLLM(),
        adaptive=other.conductor,
    )


@pytest.mark.parametrize("name", list(_variants()))
async def test_only_the_identical_request_is_a_hit_a_similar_scope_never_is(name):
    text, expect_hit = _variants()[name]
    pipe, _, exact, semantic, _ = pipeline(agent_harness())
    await pipe.run(request(), PROMPT_VERSION)
    other = agent_harness()  # a fresh classifier script: a miss must reach it
    outcome = await _second_pipeline(other, exact, semantic).run(request(description=text), PROMPT_VERSION)
    assert (outcome.cache_source == "exact") is expect_hit
    assert len(other.classifier.calls) == (0 if expect_hit else 1) and semantic.lookups == []


@pytest.mark.parametrize(
    "change",
    [
        {"projection_hourly_rate_eur": 75},
        {"complexity_classifier_model": "other-classifier"},
        {"generation_model": "another-generation-model"},
        {"hallucination_gate_enabled": True},
        {"adaptive_stateful_data_context": "synthetic", "adaptive_stateful_authorization_reference": "another-ref"},
    ],
    ids=lambda c: next(iter(c)),
)
async def test_a_changed_configuration_or_authorization_context_never_hits_an_older_entry(change):
    pipe, _, exact, semantic, _ = pipeline(agent_harness())
    await pipe.run(request(), PROMPT_VERSION)
    other = agent_harness(**change)
    outcome = await _second_pipeline(other, exact, semantic).run(request(), PROMPT_VERSION)
    assert outcome.cache_source == "none" and len(other.classifier.calls) == 1


async def test_the_adaptive_and_the_historical_key_spaces_never_collide():
    h = agent_harness()
    req = request()
    namespace = await h.conductor.namespace()
    adaptive_key = make_adaptive_result_key(req, PROMPT_VERSION, namespace)
    legacy_key = make_result_key(req, PROMPT_VERSION, "openai", h.cfg.effective_model())
    assert adaptive_key != legacy_key and not adaptive_key.startswith("estimation:v2:")
    # a historical (CAG) entry under the historical key is not served as adaptive
    pipe, _, exact, semantic, cag = pipeline(h)
    legacy_entry = CachedEstimation(result=json_result(), model="cag-model", provider="openai")
    exact.store[legacy_key] = legacy_entry.model_dump(mode="json")
    semantic.entries[h.cfg.effective_model()] = legacy_entry
    outcome = await pipe.run(req, PROMPT_VERSION)
    assert semantic.lookups == []
    assert outcome.cache_source == "none" and outcome.model == "gpt-5" and len(h.classifier.calls) == 1
    # and an adaptive entry is not served to the historical path
    legacy_pipe, _, legacy_exact, _, legacy_cag = pipeline(None)
    legacy_exact.store.update({k: v for k, v in exact.store.items() if k.startswith("estimation:adaptive-v1:")})
    again = await legacy_pipe.run(req, PROMPT_VERSION)
    assert again.cache_source == "none" and legacy_cag.calls == 1


def json_result():
    from app.domain.schemas import EstimationResult

    return EstimationResult.model_validate(estimation())


@pytest.mark.parametrize(
    "change",
    [
        {"complexity_classifier_model": "other-classifier"},
        {
            "agent_model": "gpt-5-mini",
            "model_prices": {"gpt-5": {"input": 1, "output": 2}, "gpt-5-mini": {"input": 1, "output": 2}},
        },
        {"projection_hourly_rate_eur": 70},
        {"projection_fte": 2},
        {"projection_hours_per_week_per_fte": 35},
        {"agent_search_top_k": 7},
        {"agent_search_distance_threshold": 0.4},
        {"agent_reasoning_effort": "high"},
        {"generation_model": "another-generation-model"},
        {"reformulation_model": "another-reformulation-model"},
        {"hallucination_judge_model": "another-judge"},
        {"hallucination_gate_enabled": True},
        {"hallucination_numeric_tolerance": 0.2},
        {"retrieval_top_k": 4},
        {"adaptive_stateful_data_context": "academic", "adaptive_stateful_authorization_reference": "other"},
    ],
    ids=lambda c: next(iter(c)),
)
async def test_any_change_of_the_adaptive_configuration_changes_the_cache_namespace(change):
    base = await agent_harness().conductor.namespace()
    changed = await agent_harness(**change).conductor.namespace()
    assert base != changed and await agent_harness().conductor.namespace() == base  # stable for the same configuration


async def test_the_namespace_includes_prompt_versions_and_the_routing_policy(monkeypatch):
    from app.domain import adaptive_estimation as module

    base = await agent_harness().conductor.namespace()
    monkeypatch.setattr(module, "RULE_VERSION", "hypothesis-v2")
    assert await agent_harness().conductor.namespace() != base
    monkeypatch.undo()
    h = agent_harness()
    monkeypatch.setattr(type(h.conductor._router), "prompt_identity", property(lambda self: ("m", "v2", "sha")))
    assert await h.conductor.namespace() != base


async def test_failed_cancelled_abstained_and_partial_results_are_never_stored_as_successes():
    # failure
    failing = agent_harness(authorization=None)
    pipe, _, exact, semantic, _ = pipeline(failing)
    with pytest.raises(AdaptiveEstimationError):
        await pipe.run(request(), PROMPT_VERSION)
    assert exact.sets == [] and semantic.entries == {}
    # no scope (abstention)
    none = Harness(ClassifierGenerator(classification(None)))
    pipe, _, exact, semantic, _ = pipeline(none)
    out = await pipe.run(request(description=NO_SCOPE_TRANSCRIPT), PROMPT_VERSION)
    assert out.result.out_of_scope and exact.sets == [] and semantic.entries == {}
    # partial (incomplete -> abstention)
    partial = agent_harness(refs=PARTIAL_REFS)
    pipe, _, exact, semantic, _ = pipeline(partial)
    out = await pipe.run(request(), PROMPT_VERSION)
    assert out.result.out_of_scope and exact.sets == [] and semantic.entries == {}
    # cancelled
    cancelled = Harness(NeverGenerator())
    pipe, _, exact, semantic, _ = pipeline(cancelled)
    task = asyncio.create_task(pipe.run(request(), PROMPT_VERSION))
    await asyncio.sleep(0.1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert exact.sets == [] and semantic.entries == {}


_VALID_SELECTION = {BACKEND: [1], SAP: [10], MOBILE: [20], ANALYTICS: [3]}
_REVIEWABLE = {
    "narrative": ({"summary": "La cifra inventada es 9999 horas."}, {}),
    "unknown_component": ({"by_component": {**_VALID_SELECTION, "Componente ajeno": [999]}}, {}),
    "duplicate_alias_with_missing_id": (
        {"by_component": {**_VALID_SELECTION, f" {BACKEND.lower()} ": [2, 999]}}, {}
    ),
    "missing_id": ({"by_component": {**_VALID_SELECTION, BACKEND: [1, 999]}}, {}),
    "repeated_id": ({"by_component": {**_VALID_SELECTION, BACKEND: [1, 1]}}, {}),
    "foreign_id": ({"by_component": {**_VALID_SELECTION, BACKEND: [1, 20]}}, {}),
    "degraded_gate": ({"by_component": _VALID_SELECTION}, {"hallucination_numeric_tolerance": 0.05}),
}


@pytest.mark.parametrize("case", list(_REVIEWABLE))
async def test_s13r_reviewable_graph_result_is_not_reused(case):
    selector_kw, settings_kw = _REVIEWABLE[case]
    h = GraphHarness(selector=SelectionGenerator(**selector_kw), **settings_kw)
    pipe, _, exact, _, _ = pipeline(h)
    legacy = AsyncMock(side_effect=AssertionError("La entrada debe seguir el recorrido adaptativo"))
    await pipe.run(request(), PROMPT_VERSION)
    await pipe.run(request(), PROMPT_VERSION)
    assert exact.sets == []
    assert len(h.selector.calls) == 2
    await h.conductor.from_transcript(TRANSCRIPT, "reviewable", legacy=legacy)
    await h.conductor.from_transcript(TRANSCRIPT, "reviewable", legacy=legacy)
    assert len(h.selector.calls) == 4
    assert not h.idempotency._memory


@pytest.mark.parametrize("strategy", ["agent", "rag"])
async def test_s13r_namespace_excludes_old_exact_and_idempotent_results(monkeypatch, strategy):
    h = GraphHarness()
    if strategy == "rag":
        h = rag_harness(cfg=h.cfg, rag_outcomes=[BRIEF, estimate_payload()] * 4)
    pipe, _, exact, _, _ = pipeline(h)
    legacy = AsyncMock(side_effect=AssertionError("La entrada debe seguir el recorrido adaptativo"))
    with monkeypatch.context() as previous:
        previous.setattr(graph_engine, "ENGINE_VERSION", "s13-v1")
        await pipe.run(request(), PROMPT_VERSION)
        await h.conductor.from_transcript(TRANSCRIPT, "replay", legacy=legacy)
    assert len(exact.store) == len(h.idempotency._memory) == 1
    old_exact, old_replays = dict(exact.store), dict(h.idempotency._memory)
    calls = len(h.classifier.calls)
    assert not (await pipe.run(request(), PROMPT_VERSION)).cached
    await h.conductor.from_transcript(TRANSCRIPT, "replay", legacy=legacy)
    assert len(h.classifier.calls) == calls + 2
    assert (await pipe.run(request(), PROMPT_VERSION)).cached
    await h.conductor.from_transcript(TRANSCRIPT, "replay", legacy=legacy)
    assert len(h.classifier.calls) == calls + 2
    assert all(exact.store[key] == value for key, value in old_exact.items())
    assert all(h.idempotency._memory[key] == value for key, value in old_replays.items())
    assert len(exact.store) == len(h.idempotency._memory) == 2
    # Las entradas nuevas (s13-v2) llevan la procedencia de la estrategia que las produjo.
    (new_exact,) = (value for key, value in exact.store.items() if key not in old_exact)
    (new_replay,) = (raw for key, (raw, _) in h.idempotency._memory.items() if key not in old_replays)
    assert new_exact["provenance"]["strategy"] == strategy
    assert json.loads(new_replay)["provenance"]["strategy"] == strategy
    assert graph_engine.ENGINE_VERSION == "s13-v2"


async def test_s13r_engine_version_does_not_change_keys_with_the_engine_off(monkeypatch):
    off = agent_harness()
    assert off.cfg.langgraph_orchestration_enabled is False
    current = await off.conductor.namespace()
    monkeypatch.setattr(graph_engine, "ENGINE_VERSION", "s13-v1")
    assert await off.conductor.namespace() == current
    pipe, _, exact, _, _ = pipeline(off)
    await pipe.run(request(), PROMPT_VERSION)
    assert exact.sets == [make_adaptive_result_key(request(), PROMPT_VERSION, current)]


async def test_guardrails_run_before_the_cache_and_before_any_classification():
    h = agent_harness()
    pipe, guardrails, exact, _, _ = pipeline(h)

    async def rejecting(_request):
        raise AdaptiveEstimationError("must not be reached")

    from fastapi import HTTPException

    async def blocked(_request):
        raise HTTPException(status_code=400, detail={"reason": "prompt_injection"})

    guardrails.check = blocked
    with pytest.raises(HTTPException) as info:
        await pipe.run(request(), PROMPT_VERSION)
    assert info.value.status_code == 400 and h.classifier.calls == [] and exact.order == []


async def test_a_failed_adaptive_run_is_never_retried_on_the_cag_path():
    h = agent_harness(authorization=None)
    pipe, _, exact, _, cag = pipeline(h)
    with pytest.raises(AdaptiveEstimationError):
        await pipe.run(request(), PROMPT_VERSION)
    assert cag.calls == 0  # the failure is not converted into an eligibility exclusion


# --- REST, SSE, persistence ----------------------------------------------------------------------------------------------------


GO_PHASE = {"name", "duration_weeks", "cost_eur"}


def go_accepts_estimate_response(body: dict) -> bool:
    """Mirror of `estimateResponse` in `estimator-web-go/internal/estimatorai/contracts.go` (not the Go code itself)."""
    result = body.get("result")
    if not isinstance(result, dict) or not isinstance(body.get("prompt_version"), str):
        return False
    if not (1 <= len(result["summary"]) <= 2000 and 0 <= result["confidence_pct"] <= 100):
        return False
    if not isinstance(result["out_of_scope"], bool) or not 0 < result["total_duration_weeks"] <= 2600:
        return False
    if not 0 <= result["total_cost_eur"] <= 100_000_000 or not 1 <= len(result["phases"]) <= 30:
        return False
    for phase in result["phases"]:
        if not GO_PHASE <= set(phase) or not 1 <= len(phase["name"]) <= 120:
            return False
        if not 0 < phase["duration_weeks"] <= 520 or not 0 <= phase["cost_eur"] <= 100_000_000:
            return False
        if len(phase.get("description", "")) > 1000:
            return False
    return body.get("cache_source", "none") in ("none", "exact", "semantic")


@pytest.fixture
def rest(mocker):
    def build(h, **kw):
        pipe, guardrails, exact, semantic, cag = pipeline(h, **kw)
        history = mocker.Mock(save=AsyncMock(return_value=7))
        mocker.patch.dict(app.dependency_overrides, {get_pipeline: lambda: pipe, get_history: lambda: history})
        return TestClient(app), history, pipe

    yield build
    app.dependency_overrides.clear()


PAYLOAD = {
    "description": TRANSCRIPT,
    "project_type": "web_saas",
    "detail_level": "medium",
    "output_format": "phases_table",
}


@pytest.mark.parametrize("agent", [True, False], ids=["agent", "rag"])
def test_rest_keeps_the_contract_for_both_strategies_and_persists_through_history_save(rest, agent):
    h = agent_harness() if agent else rag_harness()
    client, history, _ = rest(h)
    response = client.post("/api/v1/estimate", json=PAYLOAD)
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"result", "prompt_version", "cached", "cache_source", "estimation_id", "metrics"}
    assert body["estimation_id"] == 7 and body["cached"] is False
    assert go_accepts_estimate_response(body)
    history.save.assert_awaited_once()
    saved_outcome = history.save.await_args.args[1]
    assert saved_outcome.model == ("gpt-5" if agent else h.cfg.generation_model or h.cfg.effective_model())
    assert body["metrics"]["model"] == saved_outcome.model  # the metrics describe the executed strategy


def test_a_failure_is_a_sanitized_502_and_nothing_is_saved(rest):
    client, history, _ = rest(agent_harness(authorization=None))
    response = client.post("/api/v1/estimate", json=PAYLOAD)
    assert response.status_code == 502 and response.json() == {"detail": "Adaptive estimation failed"}
    assert "stateful" not in response.text and TRANSCRIPT not in response.text
    history.save.assert_not_awaited()


def test_sse_keeps_result_metadata_done_and_the_sanitized_error_event(rest):
    client, history, _ = rest(agent_harness())
    response = client.post("/api/v1/estimate/stream", json=PAYLOAD)
    events = list(parse_sse(response.text.splitlines()))
    assert [name for name, _ in events] == ["result", "metadata", "done"]
    assert go_accepts_estimate_response({"result": events[0][1], "prompt_version": PROMPT_VERSION})
    assert events[1][1]["model"] == "gpt-5" and events[1][1]["estimation_id"] == 7
    failing_client, failing_history, _ = rest(agent_harness(authorization=None))
    events = list(parse_sse(failing_client.post("/api/v1/estimate/stream", json=PAYLOAD).text.splitlines()))
    assert events == [("error", {"status_code": 502, "message": "Adaptive estimation failed"})]
    failing_history.save.assert_not_awaited()


async def test_a_disconnect_during_classification_cancels_the_run_and_saves_nothing():
    from fastapi import HTTPException

    from app.api.disconnect import complete_while_connected

    never = NeverGenerator()
    pipe, *_ = pipeline(Harness(never))
    save = AsyncMock()
    disconnect = asyncio.Event()

    class FakeRequest:
        async def receive(self):
            await disconnect.wait()
            return {"type": "http.disconnect"}

    async def complete():
        outcome = await pipe.run(request(), PROMPT_VERSION)
        await save(outcome)

    task = asyncio.create_task(complete_while_connected(FakeRequest(), complete()))
    await asyncio.sleep(0.1)
    assert never.calls == 1
    disconnect.set()
    with pytest.raises(HTTPException) as info:
        await task
    assert info.value.status_code == 499
    save.assert_not_awaited()


# --- from-transcript (native `Estimate`) ---------------------------------------------------------------------------------------


@pytest.fixture
def native(monkeypatch):
    def build(h):
        client = api_client(monkeypatch, build_estimator())
        app.dependency_overrides[get_adaptive_conductor] = lambda: h.conductor if h else None
        return client

    yield build
    app.dependency_overrides.clear()


HEADERS = {"X-API-Key": ESTIMATE_KEY}


def test_from_transcript_keeps_the_estimate_contract_without_a_projection(native):
    h = agent_harness()
    response = native(h).post("/v1/estimate/from-transcript", json={"transcript": TRANSCRIPT}, headers=HEADERS)
    assert response.status_code == 200
    body = response.json()
    assert {"modules", "confidence", "reasoning", "total_engineer_days"} <= set(body)
    assert "phases" not in body and "total_cost_eur" not in body  # the native contract is never projected
    assert body["confidence"] == "medium" and [m["name"] for m in body["modules"]][0] == "Business backend"


def test_from_transcript_failure_is_the_existing_generic_502_and_there_is_no_rag_fallback(native):
    h = agent_harness(authorization=None)
    response = native(h).post("/v1/estimate/from-transcript", json={"transcript": TRANSCRIPT}, headers=HEADERS)
    assert response.status_code == 502 and response.json() == {"detail": "No se pudo generar la estimación."}
    assert h.rag_llm_calls == 0 and h.retriever.calls == []


def test_from_transcript_without_scope_is_an_insufficient_estimate(native):
    h = Harness(ClassifierGenerator(classification(None)))
    response = native(h).post("/v1/estimate/from-transcript", json={"transcript": NO_SCOPE_TRANSCRIPT}, headers=HEADERS)
    assert response.status_code == 200 and response.json()["confidence"] == "insufficient"
    assert response.json()["modules"] == [] and response.json()["total_engineer_days"] is None


def test_from_transcript_with_the_flag_off_is_the_historical_endpoint(native):
    client = native(None)
    response = client.post("/v1/estimate/from-transcript", json={"transcript": TRANSCRIPT}, headers=HEADERS)
    assert response.status_code in (200, 502)  # served by the unchanged estimator, never by the conductor


async def test_idempotency_replays_without_a_new_classification_in_its_own_namespace():
    h = agent_harness()
    first = await h.conductor.from_transcript(TRANSCRIPT, "key-1", legacy=_never)
    second = await h.conductor.from_transcript(TRANSCRIPT, "key-1", legacy=_never)
    assert first == second and len(h.classifier.calls) == 1 and h.agent_sessions == 1
    keys = list(h.idempotency._memory)
    assert keys and all(k.startswith("adaptive:") and k.endswith(":key-1") for k in keys)
    other = agent_harness(complexity_classifier_model="other-classifier")
    other.idempotency._memory.update(h.idempotency._memory)
    await other.conductor.from_transcript(TRANSCRIPT, "key-1", legacy=_never)
    assert len(other.classifier.calls) == 1  # another configuration does not reuse the stored estimate


async def test_cache_origin_can_be_discarded_while_a_current_agent_destination_remains_usable(monkeypatch):
    """A retired origin is a cache miss when today's selected destination is still valid."""
    from app.config import ModelPrice
    from app.domain.graph.selection_budget import SelectionTarget
    from app.domain.schemas.adaptive_cache import AdaptiveProvenance, GenerationDestination
    from app.foundation.llm import lifecycle

    h = agent_harness(
        generation_model="gpt-4o-mini",
        model_prices={
            "gpt-5": {"input": 1.25, "cached_input": 0.125, "output": 10.0},
            "gpt-4o-mini": ModelPrice(input=0.15, output=0.60),
        },
    )
    target = SelectionTarget.resolve(h.conductor._settings)
    requested = h.conductor._selection_destination(target)
    origin = AdaptiveProvenance(
        strategy="agent",
        requested=requested,
        effective=GenerationDestination(provider="openai", model="retired-origin", options={"store": False}),
        reported_model="retired-origin",
        usage=GenerationUsage(status="unknown", input_tokens=None, output_tokens=None, request_cost_usd=None),
    )
    monkeypatch.setattr(lifecycle, "problem", lambda provider, model, modality, options=(): model == "retired-origin")
    assert await h.conductor.usable_result("agent", origin.model_dump(mode="json")) is False


async def test_replay_with_unusable_current_destination_is_rejected_before_any_work(monkeypatch):
    from app.domain.adaptive_estimation import AdaptiveEstimationError
    from app.foundation.llm import lifecycle

    h = agent_harness()
    monkeypatch.setattr(lifecycle, "problem", lambda provider, model, modality, options=(): True)
    with pytest.raises(AdaptiveEstimationError) as error:
        await h.conductor.usable_result("agent", {}, replay=True)
    assert error.value.kind.startswith("graph_")
    assert h.classifier.calls == [] and h.agent_sessions == 0 and h.agent_runs == []


async def test_exact_hit_with_unusable_current_destination_is_rejected_without_running_or_falling_back(monkeypatch):
    from app.config import ModelPrice
    from app.domain.graph.selection_budget import SelectionTarget
    from app.domain.schemas.adaptive_cache import AdaptiveProvenance
    from app.foundation.llm import lifecycle

    h = agent_harness(
        langgraph_orchestration_enabled=True,
        database_url="postgresql+asyncpg://user:pass@localhost/db",
        adaptive_stateful_data_context="synthetic",
        adaptive_stateful_authorization_reference="synthetic-owner-authorization",
        generation_model="gpt-4o-mini",
        model_prices={
            "gpt-5": {"input": 1.25, "cached_input": 0.125, "output": 10.0},
            "gpt-4o-mini": ModelPrice(input=0.15, output=0.60),
        },
    )
    pipe, _, exact, semantic, cag = pipeline(h)
    target = SelectionTarget.resolve(h.cfg)
    destination = h.conductor._selection_destination(target)
    origin = AdaptiveProvenance(
        strategy="agent", requested=destination, effective=destination, reported_model=destination.model,
        usage=GenerationUsage(status="unknown", input_tokens=None, output_tokens=None, request_cost_usd=None),
    )
    namespace = await h.conductor.namespace()
    key = make_adaptive_result_key(request(), PROMPT_VERSION, namespace)
    await exact.set(key, CachedEstimation(
        result=json_result(), model=f"adaptive:{namespace[:16]}", provider="openai", strategy="agent",
        executed_model=destination.model, provenance=origin,
    ).cache_payload())
    writes_before = len(exact.sets)
    monkeypatch.setattr(lifecycle, "problem", lambda provider, model, modality, options=(): True)

    with pytest.raises(AdaptiveEstimationError):
        await pipe.run(request(), PROMPT_VERSION)
    assert exact.order == ["exact"] and len(exact.sets) == writes_before
    assert semantic.lookups == [] and h.classifier.calls == [] and h.agent_sessions == 0 and cag.calls == 0


async def test_rag_cache_validity_does_not_depend_on_an_unused_langgraph_selection_target(monkeypatch):
    from app.domain.schemas.adaptive_cache import AdaptiveProvenance, GenerationDestination
    from app.foundation.llm import lifecycle

    h = agent_harness()
    destination = GenerationDestination(provider="openai", model="rag-current", options={})
    origin = AdaptiveProvenance(
        strategy="rag", requested=destination, effective=destination, reported_model="rag-current",
        usage=GenerationUsage(status="unknown", input_tokens=None, output_tokens=None, request_cost_usd=None),
    )
    monkeypatch.setattr(h.conductor, "_rag_targets", lambda settings: [destination])
    monkeypatch.setattr(lifecycle, "problem", lambda provider, model, modality, options=(): model != "rag-current")
    assert await h.conductor.usable_result("rag", origin.model_dump(mode="json")) is True


async def test_interpretable_replay_with_incomplete_provenance_is_rejected_without_rewrite():
    from app.config import ModelPrice
    from app.generation.rag.schemas import Estimate

    h = agent_harness(
        langgraph_orchestration_enabled=True,
        database_url="postgresql+asyncpg://user:pass@localhost/db",
        adaptive_stateful_data_context="synthetic",
        adaptive_stateful_authorization_reference="synthetic-owner-authorization",
        generation_model="gpt-4o-mini",
        model_prices={
            "gpt-5": {"input": 1.25, "cached_input": 0.125, "output": 10.0},
            "gpt-4o-mini": ModelPrice(input=0.15, output=0.60),
        },
    )
    namespace = await h.conductor.namespace()
    key = f"adaptive:{namespace[:24]}:incomplete"
    await h.idempotency.set_adaptive(
        key, Estimate(confidence="medium", reasoning="synthetic"), {"strategy": "agent"}
    )
    before = h.idempotency._memory[key]
    with pytest.raises(AdaptiveEstimationError) as error:
        await h.conductor.from_transcript(TRANSCRIPT, "incomplete", legacy=_never)
    assert error.value.kind == "adaptive_replay_unusable"
    assert h.classifier.calls == [] and h.agent_sessions == 0 and h.agent_runs == []
    assert h.idempotency._memory[key] == before


async def test_corrupt_idempotency_entry_is_treated_as_absence_and_recomputed():
    h = agent_harness()
    namespace = await h.conductor.namespace()
    key = f"adaptive:{namespace[:24]}:corrupt"
    await h.idempotency._set_raw(key, "{not-json")
    result = await h.conductor.from_transcript(TRANSCRIPT, "corrupt", legacy=_never)
    assert result.confidence == "medium"
    assert len(h.classifier.calls) == 1 and h.agent_sessions == 1


async def test_a_historical_idempotent_estimate_is_not_served_as_adaptive():
    from app.generation.rag.estimator import insufficient_estimate

    h = agent_harness()
    await h.idempotency.set("key-1", insufficient_estimate("legacy result"))  # what the historical path stores
    out = await h.conductor.from_transcript(TRANSCRIPT, "key-1", legacy=_never)
    assert out.confidence != "insufficient" and len(h.classifier.calls) == 1


async def test_failed_and_partial_estimates_are_not_stored_under_the_idempotency_key():
    failing = agent_harness(authorization=None)
    with pytest.raises(AdaptiveEstimationError):
        await failing.conductor.from_transcript(TRANSCRIPT, "k", legacy=_never)
    assert failing.idempotency._memory == {}
    partial = agent_harness(refs=PARTIAL_REFS)
    out = await partial.conductor.from_transcript(TRANSCRIPT, "k", legacy=_never)
    assert out.confidence in ("low", "insufficient") and partial.idempotency._memory == {}


async def test_an_ineligible_transcript_uses_the_historical_callable_and_is_logged():
    h = agent_harness()
    called = []

    async def legacy():
        called.append(1)
        return "legacy"

    with capture_logs() as logs:
        assert await h.conductor.from_transcript("too short", "k", legacy=legacy) == "legacy"
    assert called == [1] and h.classifier.calls == []
    assert [e["eligibility_reason"] for e in logs if e["event"] == "estimate_strategy_completed"] == ["input_too_short"]


async def _never():
    raise AssertionError("the historical path must not run")


# --- sessions: first turn, later turns, continuity, metrics -------------------------------------------------------------------


def session_service(h: Harness | None, cag: CagGenerator | None = None):
    cag = cag or CagGenerator()
    cfg = h.cfg if h else settings(adaptive_estimation_enabled=False)
    service = SessionEstimationService(
        cfg, guardrails=FakeGuardrails(), generate=cag, adaptive=h.conductor if h else None
    )
    return service, cag


def new_session() -> Session:
    return Session(session_id="s-1", history=ConversationHistory(6))


async def test_the_first_eligible_turn_is_adaptive_and_is_committed_with_the_existing_mechanism():
    h = agent_harness()
    service, cag = session_service(h)
    session = new_session()
    result = await service.estimate(session, request(), "v4", None)
    assert len(cag.estimator_calls) == 0 and len(h.classifier.calls) == 1  # no CAG estimation call for this turn
    assert result.outcome.model == "gpt-5" and result.outcome.result.confidence_pct == 65
    assert result.turn_count == 1 and len(session.history) == 1 and session.turns_total == 1
    user, assistant = session.history.turns[0]
    stored = json.loads(assistant)
    assert stored["confidence_pct"] == 65 and "Referencias:" in stored["summary"]  # references travel in the history
    assert "out_of_scope" not in stored  # the same shape a CAG turn stores
    assert result.audience.value == "default" and result.metadata is not None  # metadata and audience unchanged


async def test_a_later_turn_uses_the_conversational_path_with_the_first_result_in_the_history():
    h = agent_harness()
    service, cag = session_service(h)
    session = new_session()
    await service.estimate(session, request(), "v4", None)
    first_summary = json.loads(session.history.turns[0][1])["summary"]
    second = request(description=TRANSCRIPT + " Now also add push notifications for the couriers, please.")
    with capture_logs() as logs:
        await service.estimate(session, second, "v4", None)
    assert len(h.classifier.calls) == 1 and h.agent_sessions == 1  # no classification and no agent in turn 2
    assert len(cag.estimator_calls) == 1
    messages, _ = cag.estimator_calls[0]
    sent = json.dumps(messages, ensure_ascii=False)
    assert TRANSCRIPT in sent  # the earlier scope (first user message)
    assert first_summary[:80] in sent and "Referencias:" in sent  # the earlier references and projection assumptions
    assert any(e.get("eligibility_reason") == "later_turn" for e in logs)
    # structural only: whether the model uses that information correctly is NOT verified here


async def test_actor_critic_boss_drafts_keep_the_cag_path_even_on_the_first_turn():
    h = agent_harness()
    service, cag = session_service(h)
    from app.domain.audience import Audience, AudienceResolution

    resolution = AudienceResolution(Audience.DEFAULT, "no_match")
    draft = await service.draft(new_session(), request(), "v4", resolution)  # no `allow_adaptive`, as ACB calls it
    assert len(cag.estimator_calls) == 1 and h.classifier.calls == []
    assert draft.completions[-1].model != "gpt-5"


async def test_a_turn_with_feedback_or_a_non_default_tier_is_not_adaptive():
    from app.domain.audience import Audience, AudienceResolution
    from app.domain.session_estimation import Feedback

    h = agent_harness()
    service, cag = session_service(h)
    feedback = Feedback(previous_text="{}", message="fix it")
    await service.draft(
        new_session(), request(), "v4", AudienceResolution(Audience.DEFAULT, "no_match"), feedback, allow_adaptive=True
    )
    await service.draft(
        new_session(), request(), "v4", AudienceResolution(Audience.EXECUTIVE, "explicit"), allow_adaptive=True
    )
    assert h.classifier.calls == [] and len(cag.estimator_calls) == 2


async def test_a_failed_adaptive_turn_leaves_the_session_untouched():
    h = agent_harness(authorization=None)
    service, cag = session_service(h)
    session = new_session()
    with pytest.raises(AdaptiveEstimationError):
        await service.estimate(session, request(), "v4", None)
    assert len(session.history) == 0 and session.turns_total == 0 and cag.estimator_calls == []


async def test_session_cancellation_commits_nothing():
    h = Harness(NeverGenerator())
    service, cag = session_service(h)
    session = new_session()
    task = asyncio.create_task(service.estimate(session, request(), "v4", None))
    await asyncio.sleep(0.1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(session.history) == 0 and session.turns_total == 0


async def test_a_session_without_scope_commits_the_existing_abstention_as_the_turn():
    h = Harness(ClassifierGenerator(classification(None)))
    service, _ = session_service(h)
    session = new_session()
    result = await service.estimate(session, request(description=NO_SCOPE_TRANSCRIPT), "v4", None)
    assert result.outcome.result.out_of_scope and result.outcome.result.total_cost_eur == 0
    assert result.turn_count == 1


async def test_the_session_endpoint_keeps_its_response_schema():
    import httpx

    from app.dependencies import get_session_estimation_service, reset_session_store
    from app.domain.schemas import EstimationResult  # noqa: F401

    reset_session_store()
    h = agent_harness()
    service, _ = session_service(h)
    app.dependency_overrides[get_session_estimation_service] = lambda: service
    app.dependency_overrides[get_history] = lambda: type("H", (), {"save": AsyncMock(return_value=9)})()
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            created = await client.post("/api/v1/sessions")
            session_id = created.json()["session_id"]
            response = await client.post(
                f"/api/v1/sessions/{session_id}/estimate",
                data={"transcript": TRANSCRIPT, "project_type": "web_saas"},
            )
    finally:
        app.dependency_overrides.clear()
        reset_session_store()
    assert response.status_code == 200
    body = response.json()
    assert {"result", "metrics", "session_id", "project_metadata", "turn_count", "max_turns", "audience"} <= set(body)
    assert body["estimation_id"] == 9 and body["turn_count"] == 1 and body["metrics"]["model"] == "gpt-5"
    assert go_accepts_estimate_response(body)


# --- consumption by stage in the persisted metrics --------------------------------------------------------------------------------


async def test_session_metrics_count_every_stage_once_with_the_executing_model_last():
    h = agent_harness()
    service, _ = session_service(h)
    session = new_session()
    result = await service.estimate(session, request(), "v4", None)
    outcome = result.outcome
    assert outcome.model == "gpt-5"  # the model of the last (executing) stage
    assert outcome.input_tokens >= 400 + 3000 and outcome.output_tokens >= 150 + 1500


# --- the budget starts at the entry: guardrails, cache and the session lock count; metadata cannot overrun it -----------------


async def test_the_time_spent_in_the_guardrails_is_taken_from_the_request_budget():
    import time as _time

    h = Harness(
        ClassifierGenerator(SIMPLE_CLASSIFICATION, delay=0.35),
        rag_outcomes=[],
        adaptive_request_deadline_seconds=0.6,
        agent_call_timeout_seconds=0.1,
        agent_max_seconds=0.2,
    )
    pipe, guardrails, *_ = pipeline(h)

    async def slow_guardrails(_request):
        await asyncio.sleep(0.4)

    guardrails.check = slow_guardrails
    started = _time.monotonic()
    with pytest.raises(AdaptiveEstimationError) as info:
        await pipe.run(request(), PROMPT_VERSION)
    assert (
        info.value.kind == "timeout" and _time.monotonic() - started < 1.0
    )  # 0.4 + 0.35 would have fitted a fresh 0.6 s


async def test_the_wait_for_the_session_lock_is_inside_the_budget():
    import time as _time

    h = Harness(
        ClassifierGenerator(SIMPLE_CLASSIFICATION, delay=0.3),
        rag_outcomes=[],
        adaptive_request_deadline_seconds=0.6,
        agent_call_timeout_seconds=0.1,
        agent_max_seconds=0.2,
    )
    service, _ = session_service(h)
    session = new_session()
    started = _time.monotonic()
    async with session.lock:
        task = asyncio.create_task(service.estimate(session, request(), "v4", None))
        await asyncio.sleep(0.45)  # another turn holds the lock
    with pytest.raises(AdaptiveEstimationError) as info:
        await task
    assert info.value.kind == "timeout" and _time.monotonic() - started < 1.0
    assert len(session.history) == 0


async def test_the_metadata_call_after_an_adaptive_turn_cannot_overrun_the_request_budget():
    import time as _time

    from tests._agent_scope import manifest_of  # noqa: F401

    class SlowMetadata(CagGenerator):
        async def __call__(self, messages, accept=None, **options):
            if "extractor de datos" in messages[0]["content"]:
                await asyncio.sleep(30)
            return await super().__call__(messages, accept, **options)

    h = agent_harness(adaptive_request_deadline_seconds=1.0, agent_max_seconds=0.5, agent_call_timeout_seconds=0.4)
    service, cag = session_service(h, SlowMetadata())
    session = new_session()
    started = _time.monotonic()
    result = await service.estimate(session, request(), "v4", None)
    assert _time.monotonic() - started < 3  # the 30 s metadata call was cut at the request deadline
    assert result.turn_count == 1 and len(session.history) == 1  # the turn is kept with the previous metadata


# --- residual deadline coverage (Phase 10A): moderation, lock and compression -------------------------------------------------


class SlowCompression:
    """Stands in for `CompressionPolicy`: counts calls and can block, to prove the deadline bounds compression."""

    def __init__(self, delay: float = 0.0):
        self.delay = delay
        self.calls = 0
        self.cancelled = False

    async def apply(self, history):
        from app.generation.conversation.compression import CompressionReport

        self.calls += 1
        try:
            await asyncio.sleep(self.delay)
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        return CompressionReport(retired=1)


def _service_with(h, compression):
    return SessionEstimationService(
        h.cfg, guardrails=FakeGuardrails(), generate=CagGenerator(), adaptive=h.conductor, compression=compression
    )


async def test_moderation_counts_inside_the_budget_and_a_streamed_request_reuses_the_deadline_it_started():
    import time as _time

    h = Harness(
        ClassifierGenerator(SIMPLE_CLASSIFICATION, delay=0.35),
        rag_outcomes=[],
        adaptive_request_deadline_seconds=0.6,
        agent_call_timeout_seconds=0.1,
        agent_max_seconds=0.2,
    )
    pipe, guardrails, *_ = pipeline(h)

    async def moderation(_request):
        await asyncio.sleep(0.4)

    guardrails.check = moderation
    started = _time.monotonic()
    await pipe.check_input(request(), PROMPT_VERSION)  # what the SSE endpoint does before opening the stream
    with pytest.raises(AdaptiveEstimationError) as info:
        await pipe.run(request(), PROMPT_VERSION, input_checked=True)  # 0.4 spent: only 0.2 s are left, not a fresh 0.6
    assert info.value.kind == "timeout" and _time.monotonic() - started < 0.95
    assert pipe._entry_deadline is None  # the deadline is consumed by that run, never leaked to the next one


async def test_a_moderation_call_that_outlives_the_budget_is_a_controlled_timeout_and_nothing_follows():
    h = agent_harness(adaptive_request_deadline_seconds=0.3, agent_call_timeout_seconds=0.1, agent_max_seconds=0.2)
    pipe, guardrails, exact, semantic, cag = pipeline(h)

    async def moderation(_request):
        await asyncio.sleep(30)

    guardrails.check = moderation
    with pytest.raises(AdaptiveEstimationError) as info:
        await pipe.check_input(request(), PROMPT_VERSION)
    assert info.value.kind == "timeout" and info.value.detail == "Adaptive estimation failed"
    assert h.classifier.calls == [] and h.agent_sessions == 0 and cag.calls == 0 and exact.sets == []


async def test_cancellation_during_moderation_makes_no_further_call_and_writes_nothing():
    h = agent_harness()
    pipe, guardrails, exact, *_ = pipeline(h)
    started = asyncio.Event()

    async def moderation(_request):
        started.set()
        await asyncio.Event().wait()

    guardrails.check = moderation
    task = asyncio.create_task(pipe.run(request(), PROMPT_VERSION))
    await asyncio.wait_for(started.wait(), 3)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert h.classifier.calls == [] and h.agent_sessions == 0 and exact.sets == []


async def test_a_legacy_pipeline_keeps_the_unbounded_guardrails():
    pipe, guardrails, *_ = pipeline(None)
    slow = []

    async def moderation(_request):
        await asyncio.sleep(0.05)
        slow.append(1)

    guardrails.check = moderation
    await pipe.check_input(request(), PROMPT_VERSION)
    assert slow == [1] and pipe._entry_deadline is None  # no adaptive conductor: no deadline machinery at all


async def test_the_wait_for_a_busy_session_is_bounded_and_no_work_starts_after_it_expires():
    import time as _time

    h = agent_harness(adaptive_request_deadline_seconds=0.4, agent_call_timeout_seconds=0.1, agent_max_seconds=0.2)
    service, cag = session_service(h)
    session = new_session()
    started = _time.monotonic()
    async with session.lock:  # another turn holds the session for much longer than the budget
        with pytest.raises(AdaptiveEstimationError) as info:
            await service.estimate(session, request(), "v4", None)
        assert _time.monotonic() - started < 1.2
    assert info.value.kind == "timeout"
    assert h.classifier.calls == [] and h.agent_sessions == 0 and cag.estimator_calls == []
    assert not session.lock.locked() and len(session.history) == 0


async def test_compression_after_an_adaptive_turn_cannot_outlive_the_request_deadline():
    import time as _time

    h = agent_harness(adaptive_request_deadline_seconds=1.0, agent_max_seconds=0.5, agent_call_timeout_seconds=0.4)
    compression = SlowCompression(delay=30)
    service = _service_with(h, compression)
    session = new_session()
    started = _time.monotonic()
    result = await service.estimate(session, request(), "v4", None)
    assert _time.monotonic() - started < 3  # the 30 s compression was cut at the request deadline
    assert compression.calls == 1 and result.turn_count == 1 and len(session.history) == 1
    assert compression.cancelled  # the work was released, not left running


async def test_compression_is_skipped_when_the_budget_is_already_spent_and_nothing_restarts_it():
    h = agent_harness()
    compression = SlowCompression()
    service = _service_with(h, compression)
    session = new_session()
    past = asyncio.get_running_loop().time() - 1
    with capture_logs() as logs:
        report = await service._bounded_compression(session, past)
    assert compression.calls == 0 and report.retired == 0
    assert any(e["event"] == "compression_skipped_deadline" for e in logs)
    # with no deadline (the historical path) the policy runs exactly as before
    report = await service._bounded_compression(session, None)
    assert compression.calls == 1 and report.retired == 1


async def test_cancellation_during_compression_stops_it_and_triggers_no_later_call():
    h = agent_harness()
    compression = SlowCompression(delay=30)
    service = _service_with(h, compression)
    session = new_session()
    task = asyncio.create_task(service.estimate(session, request(), "v4", None))
    for _ in range(200):
        if compression.calls:
            break
        await asyncio.sleep(0.02)
    assert compression.calls == 1
    classifier_calls, agent_sessions = len(h.classifier.calls), h.agent_sessions
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0.05)
    assert compression.cancelled and not session.lock.locked()
    assert len(h.classifier.calls) == classifier_calls and h.agent_sessions == agent_sessions  # nothing restarted


async def test_cancellation_during_compression_exposes_the_logical_turn_commit_consistently():
    """record_turn is the in-memory boundary; SQL history is written only after estimate returns to the route."""
    from app.generation.conversation.compression import CompressionReport

    entered = asyncio.Event()

    class DrainThenWait:
        async def apply(self, history):
            retired = history.drain_retired()
            entered.set()
            await asyncio.Event().wait()
            return CompressionReport(retired=len(retired))

    h = agent_harness()
    service = _service_with(h, DrainThenWait())
    session = new_session()
    session.history.max_turns = 1
    session.history.add_turn("old user", "old assistant")
    session.turns_total = 1
    original_metadata = session.metadata
    task = asyncio.create_task(service.estimate(session, request(), "v4", None))
    await asyncio.wait_for(entered.wait(), timeout=5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert session.turns_total == 2
    assert len(session.history) == 1
    user, assistant = session.history.turns[0]
    assert user != "old user" and json.loads(assistant)["confidence_pct"] == 70
    assert session.history.drain_retired() == []  # compression owned and drained the retired pair before cancellation
    assert session.history.summary == "" and session.history.anchors == []
    assert session.last_turn is None  # observation is emitted only after compression completes
    assert session.metadata is not original_metadata


async def test_session_route_does_not_start_sql_history_after_disconnect_during_post_commit_compression():
    from fastapi import HTTPException

    from app.api.sessions import estimate_in_session
    from app.generation.conversation.compression import CompressionReport
    from app.generation.conversation.sessions import SessionStore

    entered, disconnected = asyncio.Event(), asyncio.Event()

    class DrainThenWait:
        async def apply(self, history):
            history.drain_retired()
            entered.set()
            await asyncio.Event().wait()
            return CompressionReport()

    class Connection:
        async def receive(self):
            await disconnected.wait()
            return {"type": "http.disconnect"}

    h = agent_harness()
    service = _service_with(h, DrainThenWait())
    store = SessionStore()
    session = store.create()
    session.history.max_turns = 1
    session.history.add_turn("previous user", "previous assistant")
    session.turns_total = 1
    history = type("History", (), {"save": AsyncMock()})()
    current = request()
    task = asyncio.create_task(
        estimate_in_session(
            session.session_id,
            Connection(),
            transcript=current.description,
            attachments=[],
            project_type=current.project_type,
            detail_level=current.detail_level,
            output_format=current.output_format,
            reference_projects=None,
            prompt_version="v4",
            tier=None,
            store=store,
            service=service,
            history=history,
        )
    )
    await asyncio.wait_for(entered.wait(), timeout=5)
    disconnected.set()
    with pytest.raises(HTTPException) as error:
        await task
    assert error.value.status_code == 499
    assert session.turns_total == 2 and len(session.history) == 1
    assert session.history.turns[0][0] != "previous user" and session.last_turn is None
    history.save.assert_not_awaited()


async def test_checkpoint_failure_after_selection_keeps_usage_and_writes_no_business_caches(capsys):
    """AC17/G01 (H6): el mismo fallo de checkpoint posterior a la selección por la ruta REST con historial. Error saneado,
    ninguna escritura de negocio (caché exacta, semántica, idempotencia ni fila SQL) y un único terminal con el consumo
    observado en el logger de producción (JSON por stderr), no solo en la captura de structlog."""
    import logging

    import httpx
    import psycopg
    import structlog
    from langgraph.checkpoint.memory import InMemorySaver
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.pool import StaticPool

    from app.domain.history import EstimationHistory
    from app.logging_config import configure_logging

    class FailAfterSelection(InMemorySaver):
        failed_after_selection = False

        async def aput(self, config, checkpoint, metadata, new_versions):
            values = checkpoint.get("channel_values", {})
            if values.get("selection"):
                self.failed_after_selection = True
                raise psycopg.OperationalError("synthetic checkpoint write failure password=CANARIO-H6")
            return await super().aput(config, checkpoint, metadata, new_versions)

    h = GraphHarness(checkpointer=FailAfterSelection())
    pipe, _, exact, semantic, _ = pipeline(h)
    engine = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    history = EstimationHistory(h.cfg, engine=engine)
    await history._ensure_schema()  # tabla creada: «ninguna fila» es un estado SQL observable, no una tabla ausente
    saves = AsyncMock(wraps=history.save)
    history.save = saves
    root = logging.getLogger()
    handlers, level, config = root.handlers[:], root.level, structlog.get_config().copy()
    app.dependency_overrides.update({get_pipeline: lambda: pipe, get_history: lambda: history})
    try:
        configure_logging("production", "INFO")
        capsys.readouterr()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/api/v1/estimate", json=PAYLOAD)
        output = capsys.readouterr()
        events = [json.loads(line) for line in output.err.splitlines() if line.startswith("{")]
        async with engine.connect() as connection:
            rows = (await connection.execute(text("select count(*) from estimations"))).scalar_one()
    finally:
        app.dependency_overrides.clear()
        for handler in root.handlers[:]:
            if handler not in handlers:
                handler.close()
        root.handlers, _ = handlers, root.setLevel(level)
        structlog.configure(**config)
        await engine.dispose()

    assert response.status_code == 502 and response.json() == {"detail": "Adaptive estimation failed"}
    assert h.saver.failed_after_selection
    assert not exact.store and not exact.sets and not semantic.entries and not h.idempotency._memory
    saves.assert_not_awaited()
    assert rows == 0
    terminal = [event for event in events if event["event"].startswith("estimate_strategy_")]
    assert [event["event"] for event in terminal] == ["estimate_strategy_failed"], events
    selection = terminal[0]["usage_by_stage"]["selection"]
    assert selection["calls"] == 1 and selection["input_tokens"] > 0 and selection["output_tokens"] > 0
    leaked = response.text + output.out + output.err
    assert "synthetic checkpoint" not in leaked and "CANARIO-H6" not in leaked and TRANSCRIPT[:40] not in leaked


async def test_a_subclass_that_overrides_check_input_with_the_original_signature_keeps_working():
    """The integration fixture of the Go suite counts POSTs in an override with the historical signature: the deadline
    machinery must not change that contract (found by the Go<->Python integration harness in phase 10A)."""
    calls = []

    class Counting(EstimationPipeline):
        async def check_input(self, request, prompt_version):
            calls.append(prompt_version)
            await super().check_input(request, prompt_version)

    h = agent_harness()
    pipe = Counting(
        h.cfg,
        guardrails=FakeGuardrails(),
        exact_cache=FakeExact(),
        semantic_cache=FakeSemantic(),
        generate=CagLLM(),
        adaptive=h.conductor,
    )
    outcome = await pipe.run(request(), PROMPT_VERSION)
    assert calls == [PROMPT_VERSION] and outcome.model == "gpt-5"
    legacy = Counting(
        h.cfg, guardrails=FakeGuardrails(), exact_cache=FakeExact(), semantic_cache=FakeSemantic(), generate=CagLLM()
    )
    await legacy.run(request(), PROMPT_VERSION)
    assert calls == [PROMPT_VERSION, PROMPT_VERSION]


# --- Bloque 4 (S13 remediation) · snapshot y procedencia con el motor activo, reloj fijado y Redis simulado --------------

from datetime import date as _date  # noqa: E402

TODAY = _date(2026, 12, 8)
RETIRED = _date(2027, 1, 14)


@pytest.fixture
def clock(monkeypatch):
    from app.foundation.llm import lifecycle

    monkeypatch.setattr(lifecycle, "utc_today", lambda: TODAY)
    return monkeypatch


def _set_today(monkeypatch, day):
    from app.foundation.llm import lifecycle

    monkeypatch.setattr(lifecycle, "utc_today", lambda: day)


def _overrides(monkeypatch, *script):
    """Lecturas del almacén de overrides; la n-ésima devuelve el n-ésimo valor (el último se repite)."""
    from app.foundation.llm.runtime_config import RuntimeModelConfig

    reads: list[int] = []

    async def read(self):
        reads.append(1)
        return dict(script[min(len(reads), len(script)) - 1])

    monkeypatch.setattr(RuntimeModelConfig, "overrides", read)
    return reads


def _graph(**kw) -> GraphHarness:
    from app.config import ModelPrice

    prices = {"gpt-4o-mini": ModelPrice(input=0.15, output=0.60), "gpt-4o": ModelPrice(input=0.15, output=0.60)}
    return GraphHarness(**{"model_prices": prices, **kw})


async def _blocked(*args, **kwargs):
    await asyncio.Event().wait()


# 4.1 · una resolución de configuración por solicitud --------------------------------------------------------------------


async def test_s13r_pipeline_resolves_the_configuration_once_with_miss_and_with_hit(clock):
    reads = _overrides(clock, {})
    h = _graph()
    pipe, _, exact, _, _ = pipeline(h)
    first = await pipe.run(request(), PROMPT_VERSION)
    assert first.cache_source == "none" and len(reads) == 1
    second = await pipe.run(request(), PROMPT_VERSION)
    assert second.cache_source == "exact" and len(reads) == 2


async def test_s13r_from_transcript_resolves_the_configuration_once_with_miss_and_with_hit(clock):
    reads = _overrides(clock, {})
    h = _graph()
    await h.conductor.from_transcript(TRANSCRIPT, "k1", legacy=_never)
    assert len(reads) == 1 and len(h.classifier.calls) == 1
    await h.conductor.from_transcript(TRANSCRIPT, "k1", legacy=_never)
    assert len(reads) == 2 and len(h.classifier.calls) == 1  # replay: una sola resolución, sin clasificar


async def test_s13r_session_turn_resolves_the_configuration_once(clock):
    reads = _overrides(clock, {})
    h = _graph()
    service, _ = session_service(h)
    await service.estimate(new_session(), request(), "v4", None)
    assert len(reads) == 1


async def test_s13r_override_change_between_two_requests_applies_to_the_next_one(clock):
    _overrides(clock, {"primary_model": "gpt-4o-mini"}, {"primary_model": "gpt-4o"})
    h = _graph(llm_model="gpt-4.1")
    pipe, _, exact, _, _ = pipeline(h)
    first = await pipe.run(request(), PROMPT_VERSION)
    assert first.model == "gpt-4o-mini" and h.selector.options[-1].get("model") in (None, "gpt-4o-mini")
    with pytest.raises(AdaptiveEstimationError) as error:  # gpt-4o tiene tarifa, no base documentada
        await pipe.run(request(), PROMPT_VERSION)
    assert error.value.kind == "graph_budget_unknown_bound"
    assert len(set(exact.sets)) == 1  # namespaces distintos: la segunda no ve la entrada de la primera
    assert len(h.classifier.calls) == 2 and len(h.selector.calls) == 1


# 4.1 · Redis bloqueado dentro del plazo ---------------------------------------------------------------------------------


@pytest.mark.parametrize("seeded", [False, True], ids=["without_entry", "with_entry"])
@pytest.mark.parametrize("blocked", ["overrides", "namespace", "exact"])
async def test_s13r_blocked_redis_reads_in_the_pipeline_are_a_controlled_timeout(clock, blocked, seeded):
    from app.foundation.llm.runtime_config import RuntimeModelConfig
    from app.generation.rag.estimator import GroundedEstimator

    h = _graph(adaptive_request_deadline_seconds=0.5, agent_max_seconds=0.4, agent_call_timeout_seconds=0.2)
    pipe, _, exact, _, cag = pipeline(h)
    if seeded:
        await pipe.run(request(), PROMPT_VERSION)
    calls = len(h.classifier.calls)
    target = {"overrides": (RuntimeModelConfig, "overrides"), "namespace": (GroundedEstimator, "retrieval_toggles"),
              "exact": (exact, "get")}[blocked]
    clock.setattr(*target, _blocked)
    loop = asyncio.get_running_loop()
    started = loop.time()
    with pytest.raises(AdaptiveEstimationError) as error:
        await asyncio.wait_for(pipe.run(request(), PROMPT_VERSION), 3)
    assert error.value.kind == "timeout" and loop.time() - started < 1.5
    assert len(h.classifier.calls) == calls and cag.calls == 0


@pytest.mark.parametrize("seeded", [False, True], ids=["without_entry", "with_entry"])
@pytest.mark.parametrize("blocked", ["overrides", "namespace", "idempotency"])
async def test_s13r_blocked_redis_reads_in_from_transcript_are_a_controlled_timeout(clock, blocked, seeded):
    from app.foundation.llm.runtime_config import RuntimeModelConfig
    from app.generation.rag.estimator import GroundedEstimator

    h = _graph(adaptive_request_deadline_seconds=0.5, agent_max_seconds=0.4, agent_call_timeout_seconds=0.2)
    if seeded:
        await h.conductor.from_transcript(TRANSCRIPT, "k", legacy=_never)
    calls = len(h.classifier.calls)
    target = {"overrides": (RuntimeModelConfig, "overrides"), "namespace": (GroundedEstimator, "retrieval_toggles"),
              "idempotency": (h.idempotency, "get_adaptive")}[blocked]
    clock.setattr(*target, _blocked)
    loop = asyncio.get_running_loop()
    started = loop.time()
    with pytest.raises(AdaptiveEstimationError) as error:
        await asyncio.wait_for(h.conductor.from_transcript(TRANSCRIPT, "k", legacy=_never), 3)
    assert error.value.kind == "timeout" and loop.time() - started < 1.5
    assert len(h.classifier.calls) == calls


# 4.1 · replay y caché exacta con reloj fijado ---------------------------------------------------------------------------


async def test_s13r_replay_after_retirement_with_the_same_key_and_namespace_is_refused_without_effects(clock):
    from app.domain.adaptive_estimation import GENERIC_DETAIL

    h = _graph()
    await h.conductor.from_transcript(TRANSCRIPT, "same-key", legacy=_never)
    namespace, stored = await h.conductor.namespace(), dict(h.idempotency._memory)
    _set_today(clock, RETIRED)
    with pytest.raises(AdaptiveEstimationError) as error:
        await h.conductor.from_transcript(TRANSCRIPT, "same-key", legacy=_never)
    assert error.value.kind == "graph_selection_target_unusable" and error.value.detail == GENERIC_DETAIL
    assert await h.conductor.namespace() == namespace and h.idempotency._memory == stored  # sin reescritura
    assert len(h.classifier.calls) == 1 and len(h.selector.calls) == 1 and h.rag_generator.calls == []


def _origin(h, **changes):
    from app.domain.graph.selection_budget import SelectionTarget
    from app.domain.schemas.adaptive_cache import AdaptiveProvenance

    destination = h.conductor._selection_destination(SelectionTarget.resolve(h.cfg))
    base = {
        "strategy": "agent", "requested": destination, "effective": destination, "reported_model": destination.model,
        "usage": GenerationUsage(status="measured", input_tokens=300, output_tokens=80, request_cost_usd=0.001),
    }
    return AdaptiveProvenance(**{**base, **changes})


async def _seed_exact(h, exact, provenance, strategy="agent", model="gpt-4o-mini"):
    namespace = await h.conductor.namespace()
    key = make_adaptive_result_key(request(), PROMPT_VERSION, namespace)
    await exact.set(key, CachedEstimation(
        result=json_result(), model=f"adaptive:{namespace[:16]}", provider="openai", strategy=strategy,
        executed_model=model, provenance=provenance,
    ).cache_payload())
    return key, namespace


@pytest.mark.parametrize("case", ["retired_origin", "incompatible_origin", "incomplete_origin"])
async def test_s13r_unusable_origin_with_a_current_destination_falls_back_to_the_checked_flow(clock, case):
    from app.domain.schemas.adaptive_cache import GenerationDestination

    h = _graph()
    pipe, _, exact, _, cag = pipeline(h)
    provenance = {
        "retired_origin": lambda: _origin(h, reported_model="gpt-4o-2024-05-13"),
        "incompatible_origin": lambda: _origin(h, effective=GenerationDestination(
            provider="openai", model="gpt-4o-mini", options={"store": True})),
        "incomplete_origin": lambda: None,
    }[case]()
    key, namespace = await _seed_exact(h, exact, provenance)
    outcome = await pipe.run(request(), PROMPT_VERSION)
    assert outcome.cache_source == "none" and len(h.classifier.calls) == 1 and len(h.selector.calls) == 1
    assert cag.calls == 0 and await h.conductor.namespace() == namespace
    from app.domain.schemas.adaptive_cache import AdaptiveProvenance

    stored = AdaptiveProvenance.model_validate(CachedEstimation.parse(exact.store[key]).provenance)
    assert stored.requested.model == "gpt-4o-mini"
    assert stored == _origin(h, reported_model=stored.reported_model)


async def test_s13r_retired_current_langgraph_destination_refuses_the_exact_hit_by_clock(clock):
    h = _graph()
    pipe, _, exact, semantic, cag = pipeline(h)
    key, _ = await _seed_exact(h, exact, _origin(h))
    writes = len(exact.sets)
    _set_today(clock, RETIRED)
    with pytest.raises(AdaptiveEstimationError) as error:
        await pipe.run(request(), PROMPT_VERSION)
    assert error.value.kind == "graph_selection_target_unusable"
    assert len(exact.sets) == writes and h.classifier.calls == [] and h.selector.calls == []
    assert semantic.lookups == [] and cag.calls == 0


def _rag_origin(h, *, effective_index=1, reported=None):
    from app.domain.schemas.adaptive_cache import AdaptiveProvenance
    from app.foundation.llm.runtime_config import request_settings  # noqa: F401  (documenta el snapshot)

    destinations = h.conductor._rag_targets(h.cfg)
    effective = destinations[effective_index]
    return AdaptiveProvenance(
        strategy="rag", requested=destinations[0], effective=effective, reported_model=reported or effective.model,
        usage=GenerationUsage(status="unknown", input_tokens=None, output_tokens=None, request_cost_usd=None),
    )


@pytest.mark.parametrize("today, send_temperature, served", [
    (_date(2026, 12, 11), False, False),  # primario retirado; el fallback que respondió sigue vigente
    (TODAY, True, False),                 # primario vigente con una opción incompatible (temperatura en GPT-5)
    (TODAY, False, True),                 # primario vigente y compatible: el acierto RAG se sirve
], ids=["retired_primary", "incompatible_options", "usable"])
async def test_s13r_rag_exact_hit_depends_on_its_current_destination_and_options(clock, today, send_temperature, served):
    h = _graph(llm_model="gpt-5", fallback_provider="openai", fallback_model="gpt-4o-mini",
               llm_send_temperature=send_temperature)
    pipe, _, exact, _, cag = pipeline(h)
    key, _ = await _seed_exact(h, exact, _rag_origin(h), strategy="rag", model="gpt-4o-mini")
    writes = len(exact.sets)
    _set_today(clock, today)
    if served:
        outcome = await pipe.run(request(), PROMPT_VERSION)
        assert outcome.cache_source == "exact"
    else:
        with pytest.raises(AdaptiveEstimationError) as error:
            await pipe.run(request(), PROMPT_VERSION)
        assert error.value.kind == "rag_generation_target_unusable"
    assert len(exact.sets) == writes and h.classifier.calls == [] and h.selector.calls == [] and cag.calls == 0
    assert h.rag_generator.calls == []


@pytest.mark.parametrize("case", ["fallback_incompatible_options", "fallback_retired_snapshot", "foreign_fallback"])
async def test_s13r_seeded_rag_fallbacks_and_reported_snapshots_are_absence_without_changing_the_namespace(clock, case):
    from app.domain.schemas.adaptive_cache import GenerationDestination

    h = _graph(fallback_provider="openai", fallback_model="gpt-4o", llm_send_temperature=False)
    pipe, _, exact, _, cag = pipeline(h)
    origin = _rag_origin(h)
    origin = {
        "fallback_incompatible_options": lambda: origin.model_copy(update={"effective": GenerationDestination(
            provider="openai", model="gpt-4o", options={**origin.effective.options, "store": True})}),
        "fallback_retired_snapshot": lambda: origin.model_copy(update={"reported_model": "gpt-4o-2024-05-13"}),
        "foreign_fallback": lambda: origin.model_copy(update={"effective": GenerationDestination(
            provider="openai", model="gpt-4.1", options=origin.effective.options)}),
    }[case]()
    namespace_before = await h.conductor.namespace()
    key, namespace = await _seed_exact(h, exact, origin, strategy="rag", model=origin.effective.model)
    assert await h.conductor.usable_result("rag", origin.model_dump(mode="json")) is False
    assert await h.conductor.namespace() == namespace == namespace_before
    outcome = await pipe.run(request(), PROMPT_VERSION)  # ausencia: vuelve al flujo, sin servir el acierto
    assert outcome.cache_source == "none" and len(h.classifier.calls) == 1 and cag.calls == 0


async def test_s13r_valid_hits_are_served_and_rag_does_not_depend_on_an_unused_selection_target(clock):
    h = _graph(model_prices={})  # sin tarifa de la selección: el destino LangGraph no es utilizable
    pipe, _, exact, _, cag = pipeline(h)
    await _seed_exact(h, exact, _rag_origin(h, effective_index=0), strategy="rag")
    outcome = await pipe.run(request(), PROMPT_VERSION)
    assert outcome.cache_source == "exact" and h.classifier.calls == [] and cag.calls == 0
    agent = _graph()
    pipe, _, exact, _, _ = pipeline(agent)
    await _seed_exact(agent, exact, _origin(agent))
    assert (await pipe.run(request(), PROMPT_VERSION)).cache_source == "exact"


async def test_s13r_rag_request_is_not_refused_when_the_selection_target_is_unusable(clock):
    from tests._grounded import ScriptedGenerator

    h = _graph(model_prices={}, classifier=ClassifierGenerator(SIMPLE_CLASSIFICATION))
    h.rag_generator = ScriptedGenerator(BRIEF, estimate_payload())
    pipe, _, exact, _, cag = pipeline(h)
    outcome = await pipe.run(request(), PROMPT_VERSION)
    assert outcome.cache_source == "none" and cag.calls == 0 and h.selector.calls == []
    assert len(h.classifier.calls) == 1


@pytest.mark.parametrize("strategy", ["agent", "rag"])
async def test_s13r_r2_concurrent_retrieval_overrides_apply_to_the_next_request(clock, strategy):
    from app.domain.budget_search import BudgetReferenceSearcher
    from app.domain.graph import GraphDeps, LangGraphEstimationEngine, build_graph
    from app.foundation.llm.runtime_config import RuntimeRetrievalConfig
    from app.generation.rag.estimator import GroundedEstimator
    from tests._grounded import FakeRetriever, ScriptedGenerator, make_chunk

    h = _graph(classifier=ClassifierGenerator(SIMPLE_CLASSIFICATION) if strategy == "rag" else None)
    h.rag_generator = ScriptedGenerator(BRIEF, estimate_payload(), BRIEF, estimate_payload())
    retriever = FakeRetriever([make_chunk(i, collection="budget") for i in (1, 2, 3)])
    runtime = RuntimeRetrievalConfig(h.cfg)
    overrides = {"search_mode": "vector", "rerank": False, "hallucination_numeric_tolerance": 0.1,
                 "augmentation_enabled": False, "hallucination_gate_enabled": False}
    reads = []

    async def read(config):
        reads.append(dict(overrides))
        return reads[-1]

    clock.setattr(RuntimeRetrievalConfig, "overrides", read)
    h.conductor._rag_factory = lambda generate: GroundedEstimator(
        h.cfg, retriever, h.idempotency, generate=generate, runtime_retrieval=runtime
    )
    searcher = BudgetReferenceSearcher(h.cfg, retriever, runtime_retrieval=runtime)
    engine = LangGraphEstimationEngine(build_graph(h.saver, GraphDeps(searcher=searcher)))
    h.conductor._graph_engine = engine
    graph_run, assemble = engine.run, GroundedEstimator.assemble
    quality = []

    async def capture_quality(*args, **kwargs):
        quality.append(kwargs["quality"].tolerance)
        return await graph_run(*args, **kwargs)

    def capture_augmentation(estimator, *args, **kwargs):
        quality.append(kwargs["toggles"].augmentation_enabled)
        return assemble(estimator, *args, **kwargs)

    clock.setattr(engine, "run", capture_quality)
    clock.setattr(GroundedEstimator, "assemble", capture_augmentation)
    pipe, _, exact, _, _ = pipeline(h)
    keys = []
    entered, resume = asyncio.Event(), asyncio.Event()
    lookup = exact.get

    async def cache_lookup(key):
        keys.append(key)
        if len(keys) == 1:
            entered.set()
            await resume.wait()
        return await lookup(key)

    clock.setattr(exact, "get", cache_lookup)
    first = asyncio.create_task(pipe.run(request(), PROMPT_VERSION))
    try:
        await asyncio.wait_for(entered.wait(), timeout=3)
        overrides.update(search_mode="hybrid", rerank=True, hallucination_numeric_tolerance=0.3,
                         augmentation_enabled=True)
        await pipe.run(request(), PROMPT_VERSION)
    finally:
        resume.set()
        await first

    assert keys[0] != keys[1]
    searches = [(call["search_mode"], call["rerank"]) for call in retriever.calls]
    searches_per_request = 1 if strategy == "rag" else len(searches) // 2
    assert searches_per_request > 0
    assert searches == ([("hybrid", True)] * searches_per_request + [("vector", False)] * searches_per_request)
    assert quality == ([True, False] if strategy == "rag" else [0.3, 0.1])
    assert len(reads) == 2


@pytest.mark.parametrize("layer", ["exact", "idempotency"])
async def test_s13r_r2_provenance_without_usage_obeys_the_cache_table(clock, layer):
    from app.domain.adaptive_estimation import GENERIC_DETAIL

    h = _graph()
    pipe, _, exact, _, _ = pipeline(h)
    origin = _origin(h).model_dump(mode="json", exclude={"usage"})
    if layer == "exact":
        key, _ = await _seed_exact(h, exact, origin)
        assert (await pipe.run(request(), PROMPT_VERSION)).cache_source == "none"
        assert len(h.classifier.calls) == len(h.selector.calls) == 1
        assert exact.store[key]["provenance"]["usage"]["status"] == "measured"
    else:
        from app.generation.rag.schemas import Estimate

        key = f"adaptive:{(await h.conductor.namespace())[:24]}:r2"
        await h.idempotency.set_adaptive(key, Estimate(confidence="medium", reasoning="Sintético"), origin)
        before = dict(h.idempotency._memory)
        with pytest.raises(AdaptiveEstimationError) as error:
            await h.conductor.from_transcript(TRANSCRIPT, "r2", legacy=_never)
        assert error.value.kind == "adaptive_replay_unusable" and error.value.detail == GENERIC_DETAIL
        assert h.classifier.calls == h.selector.calls == []
        assert h.idempotency._memory == before


@pytest.mark.parametrize("strategy,status", [("agent", "measured"), ("rag", "measured"), ("rag", "unknown"),
                                             ("rag", "local_cache")])
async def test_s13r_r2_persists_final_generation_usage_in_both_stores(clock, strategy, status):
    from tests._grounded import ScriptedGenerator

    fallback = strategy == "rag" and status == "measured"
    settings = {"fallback_provider": "openai", "fallback_model": "gpt-4o"} if fallback else {}
    h = _graph(classifier=ClassifierGenerator(SIMPLE_CLASSIFICATION) if strategy == "rag" else None, **settings)
    scripted = ScriptedGenerator(BRIEF, estimate_payload(), BRIEF, estimate_payload())

    async def rag_generation(*args, **kwargs):
        completion = await scripted(*args, **kwargs)
        if len(scripted.calls) % 2 == 0:
            completion.input_tokens = 51
            completion.output_tokens = 19
            completion.usage_available = status != "unknown"
            completion.cache_hit = status == "local_cache"
            completion.request_cost_usd = 0.0 if completion.cache_hit else 0.001
            if fallback:
                effective = h.conductor._rag_targets(h.cfg)[1]
                completion.model = "gpt-4o-2024-08-06"
                completion.sent_payload = {"model": effective.model, **effective.options}
        return completion

    h.rag_generator = rag_generation
    pipe, _, exact, _, _ = pipeline(h)
    assert not (await pipe.run(request(), PROMPT_VERSION)).cached
    await h.conductor.from_transcript(TRANSCRIPT, "r2", legacy=_never)
    (entry,) = exact.store.values()
    ((raw, _),) = h.idempotency._memory.values()
    provenance = entry["provenance"]
    assert provenance == json.loads(raw)["provenance"]
    if fallback:
        assert provenance["requested"]["model"] == "gpt-4o-mini"
        assert provenance["effective"]["model"] == "gpt-4o"
        assert provenance["reported_model"] == "gpt-4o-2024-08-06"
    usage = provenance["usage"]
    assert usage["status"] == status
    assert (usage["input_tokens"], usage["output_tokens"]) == (
        (None, None) if status == "unknown" else (300, 80) if strategy == "agent" else (51, 19)
    )
    if status != "measured":
        assert usage["request_cost_usd"] == (None if status == "unknown" else 0.0)
    assert (await pipe.run(request(), PROMPT_VERSION)).cached
    await h.conductor.from_transcript(TRANSCRIPT, "r2", legacy=_never)
    assert len(h.classifier.calls) == 2


class _MemoryCompletionCache:
    """Almacén de completions del wrapper real, en memoria y con ida y vuelta JSON como Redis."""

    def __init__(self):
        self.store: dict[str, str] = {}

    async def get(self, key):
        raw = self.store.get(key)
        return json.loads(raw) if raw is not None else None

    async def set(self, key, value):
        self.store[key] = json.dumps(value)


@pytest.mark.parametrize("layer", ["exact", "idempotency"])
async def test_s13r_h3_local_completion_hit_keeps_requested_destination_and_reported_snapshot(clock, layer):
    """H3 (candidata 205): RAG a `gpt-4o` cuya respuesta reporta `gpt-4o-2024-08-06`. Al recuperar la completion de la
    caché local del wrapper real, la procedencia conserva el destino solicitado y el modelo reportado, con uso local."""
    from app.foundation.llm.wrapper import LLMWrapper

    h = _graph(classifier=ClassifierGenerator(SIMPLE_CLASSIFICATION), generation_model="gpt-4o")
    requested = h.conductor._rag_targets(h.cfg)[0]
    assert (requested.provider, requested.model) == ("openai", "gpt-4o")
    completions = _MemoryCompletionCache()
    wrapper = LLMWrapper(h.cfg, completions)
    outcomes = [BRIEF, estimate_payload()]
    sent = []

    async def rag_generation(messages, accept=None, **options):
        async def call(provider, target_model):  # adaptador simulado: envía el destino y el proveedor reporta el snapshot
            payload = {"model": target_model, **requested.options}
            sent.append(payload)
            text = json.dumps(outcomes[(len(sent) - 1) % 2])
            return Completion(text=text, model="gpt-4o-2024-08-06", provider=provider, finish_reason="stop",
                              input_tokens=51, output_tokens=19, sent_payload=payload)

        return await wrapper.complete(messages[0]["content"], messages[1:], "gpt-4o", 4000, None, True, call, accept)

    h.rag_generator = rag_generation
    pipe, _, exact, _, _ = pipeline(h)

    async def run(index):
        if layer == "exact":
            assert not (await pipe.run(request(), PROMPT_VERSION)).cached
            entries = list(exact.store.values())
            exact.store.clear()  # la siguiente ejecución vuelve a generar y solo la completion sale de la caché local
            return entries[0]["provenance"] if entries else None
        await h.conductor.from_transcript(TRANSCRIPT, f"h3-{index}", legacy=_never)
        stored = [json.loads(raw) for raw, _ in h.idempotency._memory.values()]
        found = [value["provenance"] for value in stored if value.get("provenance")]
        h.idempotency._memory.clear()
        return found[0] if found else None

    measured = await run(1)
    calls = len(sent)
    assert measured is not None and measured["usage"]["status"] == "measured"
    local = await run(2)
    assert len(sent) == calls  # la segunda generación no llegó al proveedor: acierto local del wrapper
    assert local is not None, "la procedencia se pierde con el acierto local de la completion"
    assert local["requested"] == measured["requested"] == requested.model_dump(mode="json")
    assert local["effective"] == measured["effective"] == requested.model_dump(mode="json")
    assert local["reported_model"] == measured["reported_model"] == "gpt-4o-2024-08-06"
    assert local["usage"] == {"status": "local_cache", "input_tokens": 51, "output_tokens": 19, "request_cost_usd": 0.0}
    for raw in completions.store.values():  # la caché local guarda el destino enviado junto al modelo reportado
        entry = json.loads(raw)
        assert entry["model"] == "gpt-4o-2024-08-06" and entry["sent_payload"]["model"] == "gpt-4o"
