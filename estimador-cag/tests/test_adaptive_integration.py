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
from app.domain.pipeline import EstimationPipeline
from app.domain.schemas import EstimationRequest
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
from tests._grounded import ESTIMATE_KEY, api_client, build_estimator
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
