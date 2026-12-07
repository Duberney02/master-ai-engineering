"""Ciclo de vida de modelos (F10): registro, validación del destino efectivo, caché e identidad. Todo offline.

Fecha UTC fija en cada prueba (`on`): ninguna depende del reloj. SDK, Redis y chunkers son fakes."""

import asyncio
import json
from datetime import date
from unittest.mock import AsyncMock, MagicMock

import fakeredis
import pytest
import structlog
import structlog.testing
from fakeredis import FakeAsyncRedis
from fastapi import HTTPException
from fastapi.testclient import TestClient
from openai import APITimeoutError

from app.api.config import available_models
from app.config import Settings
from app.dependencies import get_chunker_builder, get_embedder
from app.domain.pipeline import EstimationPipeline
from app.foundation.llm import lifecycle
from app.foundation.llm.cache import make_key
from app.foundation.llm.lifecycle import ModelEntry, ModelUnavailable
from app.foundation.llm.responses import ResponsesClient
from app.foundation.llm.runtime_config import effective_settings
from app.foundation.llm.service import GenerationOptions, StreamMetrics, generate_estimation, generate_estimation_stream
from app.foundation.llm.wrapper import Completion, LLMWrapper, generation_extras
from app.generation.cag.exact import CachedEstimation, make_result_key
from app.generation.rag.chunking.registry import StrategyUnavailableError, build_chunkers
from app.main import app
from tests._agent_fakes import FakeResponsesClient, make_response, message_item
from tests._fakes import (
    LONG_TRANSCRIPTION,
    anthropic_response,
    openai_response,
    openai_settings,
    patch_anthropic,
    patch_openai,
    patch_settings,
)
from tests.test_pipeline import REQUEST, FakeExact, FakeGenerate, FakeGuardrails, FakeSemantic, Recorder

BEFORE = date(2026, 12, 10)  # un día antes de la retirada de GPT-5
RETIRE_GPT5 = date(2026, 12, 11)
AFTER = date(2026, 12, 12)


@pytest.fixture
def on(monkeypatch):
    def set_date(day: date) -> None:
        monkeypatch.setattr(lifecycle, "utc_today", lambda: day)

    return set_date


class MemoryCache:
    def __init__(self):
        self.values, self.reads = {}, 0

    async def get(self, key):
        self.reads += 1
        return self.values.get(key)

    async def set(self, key, value):
        self.values[key] = value


@pytest.fixture
def memory(mocker):
    cache = MemoryCache()
    mocker.patch("app.foundation.llm.wrapper.EstimationCache", return_value=cache)
    return cache


# --- 2.1 registro ---------------------------------------------------------------------------------------------


def test_retirement_boundary_includes_the_effective_date_for_alias_and_snapshot(on):
    for model in ("gpt-5-mini", "gpt-5-mini-2025-08-07", "gpt-5", "gpt-5-2025-08-07"):
        on(BEFORE)
        assert lifecycle.status("openai", model) == "deprecated"
        on(RETIRE_GPT5)
        assert lifecycle.status("openai", model) == "retired"
        on(AFTER)
        assert lifecycle.is_retired("openai", model)


def test_same_prefix_other_id_keeps_its_own_state_and_unknown_ids_keep_the_existing_path(on):
    on(AFTER)
    assert lifecycle.status("openai", "gpt-5-mini-2099-01-01") == "unknown"
    assert lifecycle.status("openai", "gpt-6-sol") == "unknown"
    assert lifecycle.status("openai", "gpt-6-luna-x") == "unknown"  # sin herencia por prefijo del ID registrado
    assert lifecycle.status("anthropic", "gpt-5") == "unknown"  # el proveedor forma parte de la identidad
    assert lifecycle.problem("openai", "gpt-6-sol", "text", {"temperature": 0.3}) is None
    assert lifecycle.status("openai", None) == "unknown"


def test_registry_entries_carry_source_verification_date_and_alias_relation():
    snapshot = lifecycle.lookup("openai", "gpt-5-mini-2025-08-07")
    assert snapshot.kind == "snapshot" and snapshot.alias_of == "gpt-5-mini"
    assert lifecycle.lookup("openai", "gpt-5-mini").kind == "alias"
    for entry in lifecycle.REGISTRY.values():
        assert entry.source and entry.verified_on
        # Sin retirada anunciada solo pueden figurar los candidatos con usos verificados (gpt-6-luna).
        assert entry.retires_on or entry.verified_uses, entry.model
        if entry.kind == "snapshot":
            assert (entry.provider, entry.alias_of) in lifecycle.REGISTRY
    # Retirada ya cumplida el 2026-12-07 (Claude) y las futuras anunciadas.
    assert lifecycle.lookup("anthropic", "claude-sonnet-4-5").retires_on == date(2026, 11, 30)
    assert lifecycle.lookup("openai", "gpt-4o-mini").retires_on == date(2027, 1, 14)


def test_deprecated_model_is_selectable_and_logs_a_sanitized_notice_with_the_date(on):
    on(BEFORE)
    assert lifecycle.problem("openai", "gpt-5-mini", "text") is None
    with structlog.testing.capture_logs() as logs:
        lifecycle.log_deprecations(
            {"primary_model": ("openai", "gpt-5-mini"), "critic_model": ("openai", "gpt-6-luna")}
        )
    assert [(e["key"], e["model"]) for e in logs if e["event"] == "model_deprecation_notice"] == [
        ("primary_model", "gpt-5-mini")
    ]
    assert "2026-12-11" in logs[0]["notice"]


def test_known_incompatibility_by_endpoint_and_parameter_only_blocks_that_use(monkeypatch):
    monkeypatch.setitem(
        lifecycle.REGISTRY,
        ("openai", "gpt-x"),
        ModelEntry(
            "openai",
            "gpt-x",
            "alias",
            "fake",
            date(2026, 1, 1),
            unsupported_uses=frozenset({"structured_output"}),
            rejected_params=frozenset({"temperature"}),
        ),  # fmt: skip
    )
    assert lifecycle.problem("openai", "gpt-x", "text") is None
    assert "structured_output" in lifecycle.problem("openai", "gpt-x", "structured_output")
    assert "temperature" in lifecycle.problem("openai", "gpt-x", "text", ["temperature"])


# --- 2.2 configuración ----------------------------------------------------------------------------------------

URL = "redis://fake:6379/0"
KEYS = {"openai_api_key": "sk-test", "anthropic_api_key": "sk-ant", "redis_url": URL}


def settings_with(**kw) -> Settings:
    return Settings(llm_provider="openai", _env_file=None, **{**KEYS, **kw})


@pytest.fixture
def config_client(mocker):
    from app.dependencies import get_runtime_config
    from app.foundation.llm.runtime_config import RuntimeModelConfig

    server = fakeredis.FakeServer()
    mocker.patch(
        "app.foundation.llm.runtime_config.Redis.from_url",
        side_effect=lambda url, **kw: FakeAsyncRedis(server=server, decode_responses=kw.get("decode_responses", False)),
    )
    box = {}

    def use(**kw):
        box["settings"] = settings_with(**kw)
        app.dependency_overrides[get_runtime_config] = lambda: RuntimeModelConfig(box["settings"])

    use()
    with TestClient(app) as client:
        client.use = use
        yield client
    app.dependency_overrides.clear()


def test_catalog_hides_retired_ids_but_the_snapshot_keeps_the_stored_value(config_client, on):
    on(AFTER)
    config_client.use(
        available_models="gpt-4o-mini,gpt-5-mini,claude-sonnet-4-5,claude-haiku-4-5", llm_model="gpt-5-mini"
    )
    body = config_client.get("/api/v1/config/models").json()
    assert body["available_models"] == ["gpt-4o-mini", "claude-haiku-4-5"]
    assert body["models"]["primary_model"]["effective"] == "gpt-5-mini"
    assert body["models"]["contextual_chunker_model"]["effective"] == "claude-sonnet-4-5"


def test_put_rejects_a_new_retired_selection_atomically_and_without_provider_calls(config_client, on, mocker):
    on(AFTER)
    config_client.use(available_models="gpt-4o-mini,gpt-5-mini,claude-haiku-4-5")
    network = mocker.patch("app.foundation.llm.service.AsyncOpenAI")
    response = config_client.put(
        "/api/v1/config/models", json={"models": {"critic_model": "claude-haiku-4-5", "primary_model": "gpt-5-mini"}}
    )
    assert response.status_code == 422 and "retirado" in response.json()["detail"]
    after = config_client.get("/api/v1/config/models").json()["models"]
    assert not after["critic_model"]["overridden"] and not after["primary_model"]["overridden"]
    network.assert_not_called()


def test_put_accepts_a_deprecated_model_before_its_retirement_and_logs_the_notice(config_client, on):
    on(BEFORE)
    config_client.use(available_models="gpt-4o-mini,gpt-4o")
    with structlog.testing.capture_logs() as logs:
        response = config_client.put("/api/v1/config/models", json={"models": {"primary_model": "gpt-4o"}})
    assert response.status_code == 200
    assert any(e["event"] == "model_deprecation_notice" and e["model"] == "gpt-4o" for e in logs)


def test_put_rejects_a_known_incompatibility_for_the_knob_use(config_client, monkeypatch):
    monkeypatch.setitem(
        lifecycle.REGISTRY,
        ("openai", "gpt-x"),
        ModelEntry(
            "openai", "gpt-x", "alias", "fake", date(2026, 1, 1), unsupported_uses=frozenset({"structured_output"})
        ),
    )
    config_client.use(available_models="gpt-4o-mini,gpt-x")
    assert (
        config_client.put(
            "/api/v1/config/models", json={"models": {"propositional_chunker_model": "gpt-x"}}
        ).status_code
        == 422
    )
    assert config_client.put("/api/v1/config/models", json={"models": {"critic_model": "gpt-x"}}).status_code == 200


def test_reset_stays_valid_when_the_default_is_retired_and_history_is_readable(config_client, on):
    on(AFTER)
    config_client.use(available_models="gpt-4o-mini,gpt-5-mini", llm_model="gpt-5-mini")
    assert config_client.put("/api/v1/config/models", json={"models": {"primary_model": None}}).status_code == 200
    body = config_client.get("/api/v1/config/models").json()["models"]["primary_model"]
    assert body == {"effective": "gpt-5-mini", "default": "gpt-5-mini", "overridden": False}


# --- 3.1 resolución y ejecución -------------------------------------------------------------------------------


async def test_legacy_override_of_a_retired_model_fails_before_cache_and_provider(mocker, memory, on):
    on(AFTER)
    settings = openai_settings(llm_model="gpt-5-mini")
    patch_settings(mocker, settings)
    call = patch_openai(mocker, openai_response("nunca"))
    with pytest.raises(ModelUnavailable) as exc:
        await generate_estimation(LONG_TRANSCRIPTION)
    assert exc.value.status_code == 503 and "gpt-5-mini" in exc.value.detail
    assert memory.reads == 0 and call.await_count == 0 and memory.values == {}


async def test_cached_response_of_a_retired_target_is_not_served_but_valid_ones_are(mocker, memory, on):
    settings = openai_settings(llm_model="gpt-5-mini", llm_send_temperature=False)
    patch_settings(mocker, settings)
    on(BEFORE)
    call = patch_openai(mocker, openai_response("Respuesta", model="gpt-5-mini"))
    await generate_estimation(LONG_TRANSCRIPTION)
    assert call.await_count == 1 and len(memory.values) == 1
    again = await generate_estimation(LONG_TRANSCRIPTION)  # antes de la retirada: acierto de caché
    assert again.cache_hit and call.await_count == 1
    on(AFTER)
    with pytest.raises(ModelUnavailable):
        await generate_estimation(LONG_TRANSCRIPTION)
    assert call.await_count == 1


async def test_retired_explicit_id_is_rejected_without_substituting_another(mocker, memory, on):
    on(AFTER)
    patch_settings(
        mocker, openai_settings(fallback_provider="anthropic", fallback_model="claude-haiku-4-5", anthropic_api_key="k")
    )
    openai = patch_openai(mocker, openai_response("x"))
    anthropic = patch_anthropic(mocker, anthropic_response("x"))
    with pytest.raises(ModelUnavailable):
        await generate_estimation(LONG_TRANSCRIPTION, GenerationOptions(model="gpt-5"))
    assert openai.await_count == 0 and anthropic.await_count == 0


async def test_admissible_fallback_is_validated_before_invoking_it(mocker, memory, on):
    on(AFTER)
    settings = openai_settings(
        fallback_provider="anthropic", fallback_model="claude-sonnet-4-5", anthropic_api_key="sk-ant"
    )
    patch_settings(mocker, settings)
    openai = patch_openai(mocker, APITimeoutError(request=MagicMock()), APITimeoutError(request=MagicMock()))
    anthropic = patch_anthropic(mocker, anthropic_response("x"))
    with pytest.raises(ModelUnavailable) as exc:
        await generate_estimation(LONG_TRANSCRIPTION)
    assert "claude-sonnet-4-5" in exc.value.detail
    assert openai.await_count >= 1 and anthropic.await_count == 0


async def test_valid_fallback_is_still_used_after_a_transient_failure(mocker, memory, on):
    on(AFTER)
    settings = openai_settings(
        fallback_provider="anthropic", fallback_model="claude-haiku-4-5", anthropic_api_key="sk-ant"
    )
    patch_settings(mocker, settings)
    patch_openai(mocker, APITimeoutError(request=MagicMock()), APITimeoutError(request=MagicMock()))
    anthropic = patch_anthropic(mocker, anthropic_response("Respaldo", model="claude-haiku-4-5"))
    result = await generate_estimation(LONG_TRANSCRIPTION)
    assert result.provider == "anthropic" and anthropic.await_count == 1


async def test_cached_hit_from_a_retired_fallback_is_discarded_and_the_primary_runs(mocker, memory, on):
    on(AFTER)
    settings = openai_settings(
        fallback_provider="anthropic", fallback_model="claude-sonnet-4-5", anthropic_api_key="sk-ant"
    )
    patch_settings(mocker, settings)
    wrapper = LLMWrapper(settings)
    key = wrapper.key("s", "u", "gpt-4o-mini", None, None, True)
    memory.values[key] = Completion(
        text="vieja", model="claude-sonnet-4-5", provider="anthropic", finish_reason="end_turn", input_tokens=1,
        output_tokens=1, usage_available=True,
    ).model_dump()  # fmt: skip
    call = AsyncMock(
        return_value=Completion(
            text="nueva", model="gpt-4o-mini", provider="openai", finish_reason="stop", input_tokens=1, output_tokens=1
        )
    )
    result = await wrapper.complete("s", "u", "gpt-4o-mini", None, None, True, call)
    assert result.text == "nueva" and not result.cache_hit and call.await_count == 1


async def test_streaming_rejects_a_retired_target_before_any_chunk(mocker, memory, on):
    on(AFTER)
    patch_settings(mocker, openai_settings(llm_model="gpt-5-mini"))
    chunks = []
    with pytest.raises(ModelUnavailable):
        async for chunk in generate_estimation_stream(LONG_TRANSCRIPTION, StreamMetrics()):
            chunks.append(chunk)
    assert chunks == []


async def test_override_change_applies_to_the_next_request_and_one_request_resolves_once(mocker, on):
    on(BEFORE)
    server = fakeredis.FakeServer()
    mocker.patch(
        "app.foundation.llm.runtime_config.Redis.from_url",
        side_effect=lambda url, **kw: FakeAsyncRedis(server=server, decode_responses=True),
    )
    from app.foundation.llm.runtime_config import RuntimeModelConfig

    base = settings_with(available_models="gpt-4o-mini,gpt-4o")
    config = RuntimeModelConfig(base)
    first = await effective_settings(base)
    await config.set_many({"primary_model": "gpt-4o"})
    second = await effective_settings(base)
    assert (first.effective_model(), second.effective_model()) == ("gpt-4o-mini", "gpt-4o")
    # Dentro de una solicitud, la copia resuelta no cambia aunque Redis cambie después.
    await config.set_many({"primary_model": "gpt-4o-mini"})
    assert second.effective_model() == "gpt-4o"


# --- pipeline CAG: cachés exacta y semántica ------------------------------------------------------------------


def _pipeline(rec, *texts, exact=None, semantic=None, **settings):
    generate = FakeGenerate(rec, *texts)
    exact = exact or FakeExact(rec)
    pipeline = EstimationPipeline(
        openai_settings(**settings), guardrails=FakeGuardrails(rec), exact_cache=exact,
        semantic_cache=semantic or FakeSemantic(rec), generate=generate,
    )  # fmt: skip
    return pipeline, exact, generate


def _entry(model="m", provider="openai", executed="", identity="gpt-4o-mini"):
    from tests.test_pipeline import ENTRY

    return CachedEstimation(
        result=ENTRY.result, model=model, provider=provider, executed_model=executed, identity=identity
    )


async def test_pipeline_rejects_a_retired_primary_even_with_exact_and_semantic_hits(on):
    on(AFTER)
    rec = Recorder()
    pipeline, *_ = _pipeline(
        rec,
        exact=FakeExact(rec, _entry().model_dump(mode="json")),
        semantic=FakeSemantic(rec, _entry()),
        llm_model="gpt-5-mini",
    )
    with pytest.raises(HTTPException) as exc:
        await pipeline.run(REQUEST, "v3")
    assert exc.value.status_code == 503 and rec.events == ["guardrails"]


async def test_pipeline_discards_hits_whose_origin_is_a_retired_fallback_and_keeps_the_primary_path(on):
    on(AFTER)
    rec = Recorder()
    stale = _entry(model="claude-sonnet-4-5", provider="anthropic")
    from tests.test_pipeline import GOOD

    pipeline, exact, generate = _pipeline(
        rec, GOOD, exact=FakeExact(rec, stale.model_dump(mode="json")), semantic=FakeSemantic(rec, stale)
    )
    outcome = await pipeline.run(REQUEST, "v3")
    assert outcome.cached is False and len(generate.calls) == 1
    assert rec.events == ["guardrails", "exact_get", "semantic_lookup", "generate", "exact_set", "semantic_store"]


async def test_pipeline_still_serves_hits_of_valid_targets(on):
    on(AFTER)
    rec = Recorder()
    pipeline, *_ = _pipeline(rec, exact=FakeExact(rec, _entry(model="gpt-4o-mini").model_dump(mode="json")))
    assert (await pipeline.run(REQUEST, "v3")).cache_source == "exact"


# --- 3.3 identidad de caché y parámetros ----------------------------------------------------------------------


def test_result_keys_are_unchanged_for_default_options_and_completions_live_in_their_own_namespace():
    import hashlib

    expected = "estimation:v2:" + hashlib.sha256(
        json.dumps(
            {"request": REQUEST.model_dump(mode="json"), "prompt_version": "v3", "provider": "openai", "model": "gpt-4o-mini"},
            sort_keys=True, ensure_ascii=False, separators=(",", ":"),
        ).encode()
    ).hexdigest()  # fmt: skip
    assert (
        make_result_key(REQUEST, "v3", "openai", "gpt-4o-mini", {}) == expected
    )  # la caché CAG de resultados no cambia
    assert make_result_key(REQUEST, "v3", "openai", "gpt-4o-mini") == expected
    key = LLMWrapper(openai_settings()).key("s", "u", "gpt-4o-mini", None, None, True)
    assert key.startswith("estimation:completion:v2:") and not key.startswith("estimation:v1:")


def test_equivalent_configurations_share_keys_and_incompatible_options_do_not():
    from app.foundation.llm.wrapper import generation_extras

    a, b = openai_settings(), openai_settings(llm_send_temperature=True)
    assert generation_extras(a) == generation_extras(b) == {}
    effort = openai_settings(llm_reasoning_effort="low")
    no_temp = openai_settings(llm_send_temperature=False)
    keys = {make_result_key(REQUEST, "v3", "openai", "gpt-4o-mini", generation_extras(s)) for s in (a, effort, no_temp)}
    assert len(keys) == 3
    assert LLMWrapper(a).key("s", "u", "gpt-4o-mini", None, None, True) != LLMWrapper(effort).key(
        "s", "u", "gpt-4o-mini", None, None, True
    )


async def test_unaccepted_responses_are_not_cached(mocker, memory, on):
    on(BEFORE)
    patch_settings(mocker, openai_settings())
    patch_openai(mocker, openai_response("x"))
    wrapper_result = await generate_estimation(LONG_TRANSCRIPTION)
    assert wrapper_result.model == "gpt-4o-mini" and len(memory.values) == 1  # aceptada antes de cachear


# --- 3.2 chunkers: Structured Outputs, Messages con caché de prompt, Responses --------------------------------


def test_paid_chunker_with_retired_model_is_unavailable_before_any_processing(on):
    on(AFTER)
    settings = openai_settings(anthropic_api_key="sk-ant")  # contextual_chunker_model = claude-sonnet-4-5
    with pytest.raises(StrategyUnavailableError) as exc:
        build_chunkers(["contextual_retrieval"], settings, embedder=MagicMock())
    assert "retirado" in exc.value.reason
    # Las estrategias gratuitas y las de modelos vigentes no se ven afectadas.
    assert len(build_chunkers(["fixed_size", "propositional"], settings, embedder=MagicMock())) == 2
    on(date(2027, 1, 14))
    with pytest.raises(StrategyUnavailableError):
        build_chunkers(["propositional"], settings, embedder=MagicMock())


def test_chunking_comparison_reports_unavailable_before_processing_data(on):
    on(AFTER)
    settings = openai_settings(anthropic_api_key="sk-ant")
    embedder = MagicMock()
    app.dependency_overrides[get_embedder] = lambda: embedder
    app.dependency_overrides[get_chunker_builder] = lambda: lambda names: build_chunkers(names, settings, embedder)
    try:
        from tests.test_embeddings_pipeline import _payload

        body = _payload(strategies=["contextual_retrieval"])
        response = TestClient(app).post("/embeddings/compare", json=body)
    finally:
        app.dependency_overrides.clear()
    assert response.status_code == 503 and "retirado" in response.json()["detail"]
    assert embedder.method_calls == []


def test_modality_incompatibility_blocks_only_structured_outputs_of_the_chunker(monkeypatch, on):
    on(BEFORE)
    monkeypatch.setitem(
        lifecycle.REGISTRY,
        ("openai", "gpt-x"),
        ModelEntry(
            "openai", "gpt-x", "alias", "fake", date(2026, 1, 1), unsupported_uses=frozenset({"structured_output"})
        ),
    )
    settings = openai_settings(propositional_chunker_model="gpt-x", anthropic_api_key="sk-ant")
    with pytest.raises(StrategyUnavailableError):
        build_chunkers(["propositional"], settings, embedder=MagicMock())
    assert lifecycle.problem("openai", "gpt-x", "text") is None


async def test_contextual_payload_carries_the_configured_model_and_ephemeral_cache_control():
    from types import SimpleNamespace

    from app.generation.rag.chunking.strategies.contextual_retrieval import ContextualRetrievalChunker

    create = AsyncMock(
        return_value=SimpleNamespace(
            content=[SimpleNamespace(text="Contexto")], usage=SimpleNamespace(input_tokens=1, output_tokens=1)
        )
    )
    client = MagicMock()
    client.messages.create = create
    chunker = ContextualRetrievalChunker(client, "claude-haiku-4-5", openai_settings())
    await chunker._situate("documento", "chunk")
    kwargs = create.await_args.kwargs
    assert kwargs["model"] == "claude-haiku-4-5" and kwargs["system"][0]["cache_control"] == {"type": "ephemeral"}


async def test_propositional_payload_uses_native_structured_outputs_with_the_configured_model():
    from types import SimpleNamespace

    from app.generation.rag.chunking.strategies.propositional import PropositionalChunker, _Propositions

    parse = AsyncMock(
        return_value=SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(parsed=_Propositions(propositions=["a"])))],
            usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1),
        )
    )
    client = MagicMock()
    client.beta.chat.completions.parse = parse
    await PropositionalChunker(client, "gpt-4o-mini", openai_settings())._decompose("texto")
    kwargs = parse.await_args.kwargs
    assert kwargs["model"] == "gpt-4o-mini" and kwargs["response_format"] is _Propositions


async def test_responses_with_tools_and_controls_is_validated_before_the_provider(on):
    fake = FakeResponsesClient([make_response([message_item("ok")])])
    client = ResponsesClient(Settings(llm_provider="openai", openai_api_key="sk-test", _env_file=None), client=fake)
    on(AFTER)
    with pytest.raises(ModelUnavailable):
        await client.create(model="gpt-5", input="x", reasoning_effort="low", max_output_tokens=100)
    assert fake.requests == []
    await client.create(model="gpt-6-luna", input="x", reasoning_effort="low", max_output_tokens=100)
    assert fake.requests[0]["store"] is False and fake.requests[0]["reasoning"]["effort"] == "low"
    assert fake.requests[0]["max_output_tokens"] == 100


# ======================================================================================================================
# Segunda ronda (auditoría de Codex): regresiones dirigidas. Cada prueba reproduce el defecto señalado.
# ======================================================================================================================

from datetime import datetime, timezone  # noqa: E402

from app.foundation.llm.responses import function_tool  # noqa: E402
from app.foundation.llm.runtime_config import HASH_KEY, RuntimeModelConfig, request_settings  # noqa: E402
from tests._fakes import anthropic_final_message, patch_anthropic_stream  # noqa: E402

PAYLOAD = {"transcription": LONG_TRANSCRIPTION}


REAL_UTC_TODAY = lifecycle.utc_today  # la función de producción, antes de que `conftest` fije la fecha


@pytest.fixture
def freeze_utc(monkeypatch):
    """Controla el RELOJ UTC de producción (`datetime.now(timezone.utc)`): restaura `utc_today` (que `conftest` fija)."""
    monkeypatch.setattr(lifecycle, "utc_today", REAL_UTC_TODAY)

    def freeze(year, month, day, hour=12):
        class Frozen(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(year, month, day, hour, tzinfo=timezone.utc).astimezone(tz)

        monkeypatch.setattr(lifecycle, "datetime", Frozen)

    return freeze


@pytest.fixture
def seeded_redis(mocker):
    """Redis simulado con el que lee `runtime_config` y un sembrador SÍNCRONO de overrides persistidos."""
    server = fakeredis.FakeServer()
    mocker.patch(
        "app.foundation.llm.runtime_config.Redis.from_url",
        side_effect=lambda url, **kw: FakeAsyncRedis(server=server, decode_responses=kw.get("decode_responses", False)),
    )
    sync = fakeredis.FakeStrictRedis(server=server, decode_responses=True)

    class Seed:
        def set(self, knob, value):
            sync.hset(HASH_KEY, knob, value)

        def get(self, knob):
            return sync.hget(HASH_KEY, knob)

    return Seed()


def _settings(**kw) -> Settings:
    return Settings(
        llm_provider="openai", openai_api_key="sk-test", anthropic_api_key="sk-ant", redis_url=URL, _env_file=None, **kw
    )


# --- Hallazgo 6: override persistido + reloj UTC + rechazo ANTES de la caché y del SDK (REST y SSE) -----------------


def test_persisted_retired_override_is_rejected_over_rest_and_sse_before_cache_and_sdk(
    mocker, memory, seeded_redis, freeze_utc
):
    freeze_utc(2026, 12, 11, hour=0)  # el día efectivo de la retirada, a medianoche UTC
    patch_settings(mocker, _settings(llm_send_temperature=False))  # solo la retirada puede causar el rechazo
    sdk = patch_openai(mocker, openai_response("nunca"))
    seeded_redis.set("primary_model", "gpt-5-mini")
    # Una respuesta antigua del mismo destino en la caché de completions no debe servirse.
    memory.values["cualquiera"] = {"text": "antigua"}
    client = TestClient(app)

    rest = client.post("/api/v1/transcription/estimate", json=PAYLOAD)
    sse = client.post("/api/v1/transcription/estimate/stream", json=PAYLOAD)

    assert rest.status_code == 503 and "retirado" in rest.json()["detail"] and "gpt-5-mini" in rest.json()["detail"]
    assert "sk-" not in rest.text
    assert "event: error" in sse.text and '"status_code": 503' in sse.text and "retirado" in sse.text
    assert "event: token" not in sse.text
    assert memory.reads == 0 and sdk.await_count == 0
    assert seeded_redis.get("primary_model") == "gpt-5-mini"  # el override no se altera


def test_the_utc_boundary_is_inclusive_and_the_previous_day_is_still_usable(mocker, memory, seeded_redis, freeze_utc):
    patch_settings(mocker, _settings(llm_send_temperature=False))
    sdk = patch_openai(mocker, openai_response("Hecho", model="gpt-5-mini"))
    seeded_redis.set("primary_model", "gpt-5-mini")
    client = TestClient(app)

    freeze_utc(2026, 12, 10, hour=23)
    assert client.post("/api/v1/transcription/estimate", json=PAYLOAD).status_code == 200
    freeze_utc(2026, 12, 11, hour=0)
    assert (
        client.post("/api/v1/transcription/estimate", json={"transcription": LONG_TRANSCRIPTION + "!"}).status_code
        == 503
    )
    assert sdk.await_count == 1


# --- Hallazgo 4: restricciones oficiales con IDs reales y payloads efectivos ---------------------------------------


async def test_gpt5_with_the_default_temperature_is_rejected_locally_and_works_without_it(mocker, memory, on):
    on(BEFORE)
    patch_settings(mocker, openai_settings(llm_model="gpt-5-mini"))
    sdk = patch_openai(mocker, openai_response("Hecho", model="gpt-5-mini"))
    with pytest.raises(ModelUnavailable) as exc:
        await generate_estimation(LONG_TRANSCRIPTION)
    assert "temperature" in exc.value.detail and "LLM_SEND_TEMPERATURE=false" in exc.value.detail
    assert sdk.await_count == 0 and memory.reads == 0

    patch_settings(mocker, openai_settings(llm_model="gpt-5-mini", llm_send_temperature=False))
    assert (await generate_estimation(LONG_TRANSCRIPTION)).model == "gpt-5-mini"
    assert "temperature" not in sdk.await_args.kwargs and sdk.await_args.kwargs["model"] == "gpt-5-mini"


def test_put_validates_the_options_each_knob_really_sends(config_client, on):
    on(BEFORE)
    config_client.use(available_models="gpt-4o-mini,gpt-5-mini,claude-haiku-4-5")
    # Chat Completions con la temperatura por defecto: GPT-5 la rechaza.
    chat = config_client.put("/api/v1/config/models", json={"models": {"primary_model": "gpt-5-mini"}})
    assert chat.status_code == 422 and "temperature" in chat.json()["detail"]
    # El chunker proposicional envía Structured Outputs SIN temperatura: el mismo ID es válido para ese payload.
    chunker = config_client.put("/api/v1/config/models", json={"models": {"propositional_chunker_model": "gpt-5-mini"}})
    assert chunker.status_code == 200
    config_client.use(available_models="gpt-4o-mini,gpt-5-mini", llm_send_temperature=False)
    assert (
        config_client.put("/api/v1/config/models", json={"models": {"primary_model": "gpt-5-mini"}}).status_code == 200
    )


async def test_gpt6_luna_with_the_default_temperature_is_rejected_before_cache_and_sdk_and_works_without_it(
    mocker, memory, on
):
    on(BEFORE)
    patch_settings(mocker, openai_settings(llm_model="gpt-6-luna"))
    sdk = patch_openai(mocker, openai_response("Hecho", model="gpt-6-luna"))
    with pytest.raises(ModelUnavailable) as exc:
        await generate_estimation(LONG_TRANSCRIPTION)
    assert "temperature" in exc.value.detail and "LLM_SEND_TEMPERATURE=false" in exc.value.detail
    assert sdk.await_count == 0 and memory.reads == 0

    patch_settings(
        mocker, openai_settings(llm_model="gpt-6-luna", llm_send_temperature=False, llm_reasoning_effort="none")
    )
    assert (await generate_estimation(LONG_TRANSCRIPTION)).model == "gpt-6-luna"
    kwargs = sdk.await_args.kwargs
    assert "temperature" not in kwargs and kwargs["model"] == "gpt-6-luna" and kwargs["reasoning_effort"] == "none"


def test_gpt6_luna_selection_is_validated_per_knob_and_the_propositional_chunker_stays_eligible(config_client, on):
    on(BEFORE)
    config_client.use(available_models="gpt-4o-mini,gpt-6-luna")
    for knob in ("primary_model", "critic_model"):
        response = config_client.put("/api/v1/config/models", json={"models": {knob: "gpt-6-luna"}})
        assert response.status_code == 422 and "temperature" in response.json()["detail"], knob
    chunker = config_client.put("/api/v1/config/models", json={"models": {"propositional_chunker_model": "gpt-6-luna"}})
    assert chunker.status_code == 200
    config_client.use(available_models="gpt-4o-mini,gpt-6-luna", llm_send_temperature=False)
    for knob in ("primary_model", "critic_model"):
        assert config_client.put("/api/v1/config/models", json={"models": {knob: "gpt-6-luna"}}).status_code == 200


def test_gpt6_luna_is_registered_by_exact_id_without_retirement_and_keeps_compatible_paths(on):
    on(BEFORE)
    entry = lifecycle.lookup("openai", "gpt-6-luna")
    assert entry.kind == "alias" and entry.retires_on is None and entry.rejected_params == {"temperature"}
    assert (
        lifecycle.status("openai", "gpt-6-luna") == "active"
        and lifecycle.deprecation_notice("openai", "gpt-6-luna") is None
    )
    assert lifecycle.problem("openai", "gpt-6-luna", "text", {"temperature": 0.3})
    assert lifecycle.problem("openai", "gpt-6-luna", "text", {"reasoning_effort": "none"}) is None
    assert lifecycle.problem("openai", "gpt-6-luna", "structured_output") is None
    assert lifecycle.problem("anthropic", "gpt-6-luna", "text", {"temperature": 0.3}) is None
    settings = openai_settings(propositional_chunker_model="gpt-6-luna")  # LLM_SEND_TEMPERATURE por defecto
    assert len(build_chunkers(["propositional"], settings, embedder=MagicMock())) == 1
    assert "gpt-6-luna" in available_models(openai_settings(available_models="gpt-4o-mini,gpt-6-luna"))


def test_the_registry_covers_the_officially_documented_gpt5_restriction_and_the_old_gpt4o_snapshot(on):
    on(BEFORE)
    for model in ("gpt-5", "gpt-5-mini", "gpt-5-2025-08-07", "gpt-5-mini-2025-08-07"):
        assert lifecycle.lookup("openai", model).rejected_params == {"temperature"}
        assert lifecycle.problem("openai", model, "text", {"temperature": 0.3})
        assert lifecycle.problem("openai", model, "text", {}) is None
    assert lifecycle.problem("openai", "gpt-4o-mini", "text", {"temperature": 0.3}) is None
    assert lifecycle.lookup("openai", "gpt-4o-2024-05-13").retires_on == date(2026, 10, 23)
    on(date(2026, 10, 23))
    assert lifecycle.is_retired("openai", "gpt-4o-2024-05-13") and not lifecycle.is_retired("openai", "gpt-4o")


async def test_responses_payload_with_strict_tools_is_validated_against_its_own_parameters(on):
    schema = {
        "type": "object",
        "properties": {"q": {"type": "string"}},
        "required": ["q"],
        "additionalProperties": False,
    }
    tool = function_tool("search_budgets", "Busca.", schema)
    fake = FakeResponsesClient([make_response([message_item("ok")])])
    client = ResponsesClient(Settings(llm_provider="openai", openai_api_key="sk-test", _env_file=None), client=fake)
    on(BEFORE)
    await client.create(model="gpt-5-mini", input="x", tools=[tool], reasoning_effort="low", max_output_tokens=500)
    request = fake.requests[0]
    assert request["model"] == "gpt-5-mini" and request["store"] is False and "temperature" not in request
    assert (
        request["tools"] == [tool] and request["tools"][0]["strict"] is True and request["parallel_tool_calls"] is False
    )
    assert request["reasoning"]["effort"] == "low" and request["max_output_tokens"] == 500


async def test_responses_rejects_a_known_rejected_parameter_before_the_sdk(monkeypatch, on):
    monkeypatch.setitem(
        lifecycle.REGISTRY,
        ("openai", "gpt-x"),
        ModelEntry(
            "openai", "gpt-x", "alias", "fake", date(2026, 1, 1), rejected_params=frozenset({"max_output_tokens"})
        ),
    )
    fake = FakeResponsesClient([make_response([message_item("ok")])])
    client = ResponsesClient(Settings(llm_provider="openai", openai_api_key="sk-test", _env_file=None), client=fake)
    with pytest.raises(ModelUnavailable) as exc:
        await client.create(model="gpt-x", input="x", max_output_tokens=10)
    assert "max_output_tokens" in exc.value.detail and fake.requests == []


# --- Hallazgo 2: colisiones de caché (fallback, opciones y acierto semántico) -------------------------------------------


def test_exact_and_semantic_identity_distinguish_fallback_and_options_and_keep_the_historical_one():
    from app.foundation.llm.wrapper import generation_identity

    base = openai_settings()
    assert generation_extras(base) == {} and generation_identity(base, "gpt-4o-mini") == "gpt-4o-mini"
    fallback = openai_settings(fallback_provider="anthropic", fallback_model="claude-haiku-4-5", anthropic_api_key="k")
    other_fallback = openai_settings(
        fallback_provider="anthropic", fallback_model="claude-opus-4-1", anthropic_api_key="k"
    )
    effort = openai_settings(llm_reasoning_effort="low")
    identities = {generation_identity(s, "gpt-4o-mini") for s in (base, fallback, other_fallback, effort)}
    assert len(identities) == 4
    keys = {
        make_result_key(REQUEST, "v3", "openai", "gpt-4o-mini", generation_extras(s))
        for s in (base, fallback, other_fallback, effort)
    }
    assert len(keys) == 4


async def test_semantic_lookup_and_store_use_the_same_effective_identity_and_options_do_not_collide(on):
    on(BEFORE)
    from app.foundation.llm.wrapper import generation_identity

    class Spy(FakeSemantic):
        def __init__(self, rec, hit=None):
            super().__init__(rec, hit)
            self.lookups, self.stores = [], []

        async def lookup(self, request, prompt_version, model=None):
            self.lookups.append(model)
            return await super().lookup(request, prompt_version, model)

        async def store(self, request, prompt_version, entry, model=None):
            self.stores.append(model)
            await super().store(request, prompt_version, entry)

    from tests.test_pipeline import GOOD

    for extra in ({}, {"llm_reasoning_effort": "low"}):
        rec = Recorder()
        spy = Spy(rec)
        pipeline, *_ = _pipeline(rec, GOOD, semantic=spy, **extra)
        await pipeline.run(REQUEST, "v3")
        expected = generation_identity(openai_settings(**extra), "gpt-4o-mini")
        assert spy.lookups == [expected]
        # Identidad histórica: se guarda con el modelo de la entrada (`None`); con extras, con la misma identidad del lookup.
        assert spy.stores == ([None] if not extra else [expected])


async def test_semantic_hit_produced_with_incompatible_options_is_discarded(on):
    """El origen de un acierto (modelo que lo generó) se revalida con las opciones vigentes, no solo contra la retirada."""
    on(BEFORE)
    from tests.test_pipeline import GOOD

    rec = Recorder()
    stale = _entry(model="gpt-5-mini", provider="openai")  # GPT-5 con temperatura 0,3 vigente: incompatible
    pipeline, exact, generate = _pipeline(rec, GOOD, semantic=FakeSemantic(rec, stale))
    outcome = await pipeline.run(REQUEST, "v3")
    assert outcome.cached is False and len(generate.calls) == 1
    from app.foundation.llm.wrapper import generation_identity

    quiet_identity = generation_identity(openai_settings(llm_send_temperature=False), "gpt-4o-mini")
    usable = _entry(model="gpt-5-mini", provider="openai", identity=quiet_identity)
    quiet = _pipeline(Recorder(), GOOD, semantic=FakeSemantic(rec, usable), llm_send_temperature=False)
    assert (await quiet[0].run(REQUEST, "v3")).cache_source == "semantic"  # sin temperatura, el origen es utilizable


async def test_completion_cache_does_not_reuse_a_fallback_answer_after_the_openai_options_change(mocker, memory, on):
    """Primario Claude + fallback OpenAI: la respuesta del fallback se guarda con la identidad de sus opciones."""
    on(BEFORE)
    base = {
        "openai_api_key": "sk",
        "fallback_provider": "openai",
        "fallback_model": "gpt-4o-mini",
    }
    from tests._fakes import anthropic_settings

    calls = []

    async def call(provider, target_model):
        calls.append(provider)
        if provider == "anthropic":
            from app.foundation.llm.wrapper import ProviderFailure

            raise ProviderFailure(503, "caído", retryable=True)
        return Completion(
            text="del fallback",
            model="gpt-4o-mini",
            provider="openai",
            finish_reason="stop",
            input_tokens=1,
            output_tokens=1,
        )

    first = LLMWrapper(anthropic_settings(**base))
    assert (await first.complete("s", "u", "claude-haiku-4-5", None, None, True, call)).text == "del fallback"
    again = await first.complete("s", "u", "claude-haiku-4-5", None, None, True, call)
    assert again.cache_hit  # misma identidad: se reutiliza
    changed = LLMWrapper(anthropic_settings(**base, llm_reasoning_effort="low"))
    result = await changed.complete("s", "u", "claude-haiku-4-5", None, None, True, call)
    assert not result.cache_hit  # otras opciones de OpenAI: ya NO colisiona con la respuesta anterior
    assert calls == ["anthropic", "openai", "anthropic", "openai"]


# --- Hallazgo 3: estabilidad durante la solicitud y coherencia REST/SSE ------------------------------------------------


def test_thinking_budget_is_judged_with_the_same_effective_model_over_rest_and_sse(mocker, memory, seeded_redis):
    """Primario OpenAI de base con override efectivo Anthropic: REST aceptaba el presupuesto y SSE devolvía 422."""
    patch_settings(mocker, _settings())
    seeded_redis.set("primary_model", "claude-haiku-4-5")
    patch_anthropic(mocker, anthropic_response("Texto"))
    client = TestClient(app)
    body = {**PAYLOAD, "thinking_budget": 2000}

    rest = client.post("/api/v1/transcription/estimate", json=body)
    assert rest.status_code == 200 and rest.json()["model"] == "claude-haiku-4-5"

    patch_anthropic_stream(mocker, ["Hola"], anthropic_final_message("Hola"))
    sse = client.post("/api/v1/transcription/estimate/stream", json={**body, "transcription": LONG_TRANSCRIPTION + "!"})
    assert sse.status_code == 200 and "event: token" in sse.text and "event: error" not in sse.text


async def test_two_phase_request_keeps_one_model_in_the_sdk_payloads_and_the_next_request_sees_the_change(
    mocker, memory, seeded_redis
):
    settings = _settings()
    patch_settings(mocker, settings)
    seeded_redis.set("primary_model", "gpt-4o-mini")
    seen: list[str] = []

    async def sdk(**kwargs):
        seen.append(kwargs["model"])
        seeded_redis.set("primary_model", "gpt-4o")  # Redis cambia ENTRE las dos fases de la solicitud
        return openai_response(f"fase {len(seen)}", model=kwargs["model"])

    mocker.patch("app.foundation.llm.service.AsyncOpenAI").return_value.chat.completions.create = AsyncMock(
        side_effect=sdk
    )
    await generate_estimation(LONG_TRANSCRIPTION, GenerationOptions(preprocessing="two_phase"))
    assert seen == ["gpt-4o-mini", "gpt-4o-mini"]
    await generate_estimation(LONG_TRANSCRIPTION, GenerationOptions(preprocessing="two_phase", max_tokens=900))
    assert seen[2:] == ["gpt-4o", "gpt-4o"]  # la solicitud siguiente aplica el cambio


async def test_conversation_turn_keeps_one_configuration_across_validation_retries_and_tasks(seeded_redis):
    """Cada reintento volvía a resolver Redis: el borrador y su reintento podían usar modelos distintos."""
    from app.domain.session_estimation import SessionEstimationService
    from app.foundation.llm.runtime_config import effective_settings
    from app.generation.conversation.sessions import ConversationHistory, Session
    from tests._acb import estimation

    cfg = _settings(moderation_enabled=False, validation_max_attempts=3)
    seeded_redis.set("primary_model", "gpt-4o-mini")
    seen: list[tuple[dict, str]] = []

    async def generate(messages, accept=None, **options):
        seen.append((options, (await effective_settings(cfg)).effective_model()))
        seeded_redis.set("primary_model", "gpt-4o")  # cambia entre intentos
        text = "no es una estimación" if len(seen) == 1 else json.dumps(estimation())
        return Completion(
            text=text, model="gpt-4o-mini", provider="openai", finish_reason="stop", input_tokens=1, output_tokens=1
        )

    service = SessionEstimationService(cfg, generate=generate)
    session = Session(session_id="s-1", history=ConversationHistory(6))
    draft_request = REQUEST.model_copy()
    async with request_settings(cfg):
        resolution = service.resolve_audience(session, draft_request, None)
        await service.draft(session, draft_request, "v4", resolution)
    assert [model for _, model in seen[:2]] == ["gpt-4o-mini", "gpt-4o-mini"]
    async with request_settings(cfg):  # otra solicitud: ahora sí ve el cambio persistido
        assert (await effective_settings(cfg)).effective_model() == "gpt-4o"


async def test_rag_run_pins_its_configuration_for_reformulation_and_generation(seeded_redis, mocker):
    from app.foundation.llm.runtime_config import effective_settings
    from app.generation.rag.estimator import GroundedEstimator

    cfg = _settings()
    seeded_redis.set("primary_model", "gpt-4o-mini")
    seen = []

    async def fake_run(self, transcript, *, use_judge=True):
        seen.append((await effective_settings(cfg)).effective_model())
        seeded_redis.set("primary_model", "gpt-4o")  # entre la reformulación y la generación
        seen.append((await effective_settings(cfg)).effective_model())
        return "ok"

    mocker.patch.object(GroundedEstimator, "_run_pinned", fake_run)
    estimator = GroundedEstimator.__new__(GroundedEstimator)
    estimator.settings = cfg
    assert await estimator._run("x") == "ok" and seen == ["gpt-4o-mini", "gpt-4o-mini"]
    assert await estimator._run("x") == "ok" and seen[2] == "gpt-4o"


async def test_pinned_resolution_is_scoped_to_the_request_and_nested_blocks_reuse_it(seeded_redis):
    from app.foundation.llm.runtime_config import effective_settings, task_model

    cfg = _settings()
    seeded_redis.set("primary_model", "gpt-4o-mini")
    seeded_redis.set("critic_model", "gpt-4o")
    async with request_settings(cfg) as outer:
        seeded_redis.set("critic_model", "claude-haiku-4-5")
        async with request_settings(cfg) as inner:
            assert inner is outer and await task_model(cfg, "critic_model") == "gpt-4o"
        assert await effective_settings(cfg) is outer
    assert await task_model(cfg, "critic_model") == "claude-haiku-4-5"  # fuera de la solicitud se vuelve a leer
    assert RuntimeModelConfig  # el almacén sigue siendo la fuente de verdad


# ======================================================================================================================
# Tercera ronda (segunda auditoría de Codex): defectos residuales.
# ======================================================================================================================


# --- Caché histórica ambigua y proveedor efectivo coherente ---------------------------------------------------------


async def test_historical_entries_without_a_verifiable_identity_are_not_reused_in_either_cache(on):
    """Una entrada anterior a la identidad pudo generarse con otro fallback u otras opciones: no se reutiliza."""
    on(BEFORE)
    from tests.test_pipeline import GOOD

    unstamped = _entry(model="gpt-4o-mini", identity="")
    rec = Recorder()
    pipeline, exact, generate = _pipeline(
        rec, GOOD, exact=FakeExact(rec, unstamped.model_dump(mode="json")), semantic=FakeSemantic(rec, unstamped)
    )
    outcome = await pipeline.run(REQUEST, "v3")
    assert outcome.cached is False and len(generate.calls) == 1
    assert CachedEstimation.model_validate(exact.sets[0][1]).identity == "gpt-4o-mini"  # lo nuevo ya lleva identidad


async def test_an_entry_stamped_by_another_configuration_is_not_served(on):
    on(BEFORE)
    from app.foundation.llm.wrapper import generation_identity
    from tests.test_pipeline import GOOD

    other = generation_identity(
        openai_settings(fallback_provider="anthropic", fallback_model="claude-haiku-4-5", anthropic_api_key="k"),
        "gpt-4o-mini",
    )
    rec = Recorder()
    stale = _entry(model="gpt-4o-mini", identity=other)
    pipeline, _, generate = _pipeline(
        rec, GOOD, exact=FakeExact(rec, stale.model_dump(mode="json")), semantic=FakeSemantic(rec, stale)
    )
    assert (await pipeline.run(REQUEST, "v3")).cached is False and len(generate.calls) == 1


async def test_provider_comes_from_the_same_target_the_wrapper_executes(on):
    """`LLM_PROVIDER=anthropic` con `LLM_MODEL=gpt-4o` y ambas claves: el wrapper ejecuta OpenAI y CAG debe identificarlo igual."""
    on(BEFORE)
    from app.foundation.llm.runtime_config import provider_for_model
    from tests._fakes import anthropic_settings
    from tests.test_pipeline import GOOD

    cfg = anthropic_settings(llm_model="gpt-4o", openai_api_key="sk-test", moderation_enabled=False)
    assert (
        next(LLMWrapper(cfg).targets("gpt-4o", True))[0] == provider_for_model("gpt-4o", cfg.llm_provider) == "openai"
    )
    rec = Recorder()
    exact, semantic, generate = FakeExact(rec), FakeSemantic(rec), FakeGenerate(rec, GOOD)
    pipeline = EstimationPipeline(
        cfg, guardrails=FakeGuardrails(rec), exact_cache=exact, semantic_cache=semantic, generate=generate
    )
    await pipeline.run(REQUEST, "v3")
    assert exact.sets[0][0] == make_result_key(REQUEST, "v3", "openai", "gpt-4o", generation_extras(cfg, "gpt-4o"))
    assert exact.sets[0][0] != make_result_key(REQUEST, "v3", "anthropic", "gpt-4o", generation_extras(cfg, "gpt-4o"))
    # El proveedor efectivo también decide las opciones: el GPT bajo Anthropic recibe las de OpenAI, y GPT-5 las rechaza.
    gpt5 = anthropic_settings(llm_model="gpt-5-mini", openai_api_key="sk-test", moderation_enabled=False)
    pipeline5 = EstimationPipeline(
        gpt5, guardrails=FakeGuardrails(rec), exact_cache=exact, semantic_cache=semantic, generate=generate
    )
    with pytest.raises(HTTPException) as exc:
        await pipeline5.run(REQUEST, "v3")
    assert exc.value.status_code == 503 and "temperature" in exc.value.detail


# --- Valores incompatibles en el payload efectivo ---------------------------------------------------------------------


def test_registry_rejects_the_documented_incompatible_effort_values_of_gpt5_only():
    on_before = date(2026, 12, 10)
    for model in ("gpt-5", "gpt-5-mini", "gpt-5-2025-08-07", "gpt-5-mini-2025-08-07"):
        for effort in ("none", "xhigh", "max"):
            assert lifecycle.problem("openai", model, "text", {"reasoning_effort": effort}, today=on_before)
        for effort in ("minimal", "low", "medium", "high"):
            assert lifecycle.problem("openai", model, "text", {"reasoning_effort": effort}, today=on_before) is None
    assert lifecycle.problem("openai", "gpt-4o-mini", "text", {"reasoning_effort": "none"}, today=on_before) is None


async def test_gpt5_with_effort_none_is_rejected_before_cache_and_sdk_and_accepted_with_a_valid_value(
    mocker, memory, on
):
    on(BEFORE)
    patch_settings(mocker, openai_settings(llm_model="gpt-5", llm_send_temperature=False, llm_reasoning_effort="none"))
    sdk = patch_openai(mocker, openai_response("ok", model="gpt-5"))
    with pytest.raises(ModelUnavailable) as exc:
        await generate_estimation(LONG_TRANSCRIPTION)
    assert "reasoning_effort='none'" in exc.value.detail and sdk.await_count == 0 and memory.reads == 0
    patch_settings(mocker, openai_settings(llm_model="gpt-5", llm_send_temperature=False, llm_reasoning_effort="low"))
    await generate_estimation(LONG_TRANSCRIPTION)
    assert sdk.await_args.kwargs["reasoning_effort"] == "low" and "temperature" not in sdk.await_args.kwargs


def test_put_rejects_an_incompatible_effort_value_for_the_knob_payload(config_client, on):
    on(BEFORE)
    config_client.use(available_models="gpt-4o-mini,gpt-5", llm_send_temperature=False, llm_reasoning_effort="none")
    rejected = config_client.put("/api/v1/config/models", json={"models": {"primary_model": "gpt-5"}})
    assert rejected.status_code == 422 and "reasoning_effort" in rejected.json()["detail"]
    config_client.use(available_models="gpt-4o-mini,gpt-5", llm_send_temperature=False, llm_reasoning_effort="low")
    assert config_client.put("/api/v1/config/models", json={"models": {"primary_model": "gpt-5"}}).status_code == 200


async def test_responses_rejects_effort_none_for_gpt5_before_the_sdk(on):
    on(BEFORE)
    fake = FakeResponsesClient([make_response([message_item("ok")]), make_response([message_item("ok")])])
    client = ResponsesClient(Settings(llm_provider="openai", openai_api_key="sk-test", _env_file=None), client=fake)
    with pytest.raises(ModelUnavailable) as exc:
        await client.create(model="gpt-5", input="x", reasoning_effort="none")
    assert "reasoning_effort='none'" in exc.value.detail and fake.requests == []
    await client.create(model="gpt-5", input="x", reasoning_effort="minimal")
    assert fake.requests[0]["reasoning"]["effort"] == "minimal"


# --- Concurrencia, cancelación y plazo del ContextVar -------------------------------------------------------------------


async def test_overlapping_turns_keep_their_own_configuration_and_a_cancelled_one_releases_the_pin(seeded_redis):
    """Dos turnos por el punto de entrada normal, con Redis cambiando entre ellos y uno cancelado dentro del contexto."""
    from app.domain.session_estimation import SessionEstimationService
    from app.foundation.llm.runtime_config import effective_settings
    from app.generation.conversation.sessions import ConversationHistory, Session
    from tests._acb import estimation

    cfg = _settings(moderation_enabled=False)
    seeded_redis.set("primary_model", "gpt-4o-mini")
    inside, release_first, seen = asyncio.Event(), asyncio.Event(), {}

    async def generate(messages, accept=None, **options):
        who = "first" if "first" not in seen else "second"
        seen[who] = (await effective_settings(cfg)).effective_model()
        if who == "first":
            inside.set()
            await release_first.wait()  # el primer turno queda DENTRO del contexto fijado hasta que se libere/cancele
        return Completion(
            text=json.dumps(estimation()),
            model="m",
            provider="openai",
            finish_reason="stop",
            input_tokens=1,
            output_tokens=1,
        )

    service = SessionEstimationService(cfg, generate=generate)
    sessions = [Session(session_id=f"s-{i}", history=ConversationHistory(6)) for i in (1, 2, 3)]
    first = asyncio.create_task(service.estimate(sessions[0], REQUEST, "v4"))
    await inside.wait()
    seeded_redis.set("primary_model", "gpt-4o")  # Redis cambia mientras el primer turno sigue en vuelo
    await service.estimate(sessions[1], REQUEST, "v4")  # el segundo turno solapado se completa
    assert seen == {"first": "gpt-4o-mini", "second": "gpt-4o"}  # cada turno conserva SU configuración
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    # La cancelación liberó el pin: fuera de un turno y en el siguiente se lee Redis de nuevo.
    assert (await effective_settings(cfg)).effective_model() == "gpt-4o"
    seen.clear()
    seen["first"] = None  # fuerza que el siguiente turno se registre como «second»
    await service.estimate(sessions[2], REQUEST, "v4")
    assert seen["second"] == "gpt-4o"
    assert not sessions[0].history.turns  # el turno cancelado no dejó estado parcial


async def test_the_adaptive_deadline_is_taken_before_the_redis_read_and_bounds_it(mocker):
    """`estimate()` tomaba el plazo DESPUÉS de resolver la configuración: esa lectura se sumaba al plazo total."""
    import time

    from app.domain.adaptive_estimation import AdaptiveEstimationError
    from app.domain.session_estimation import SessionEstimationService
    from app.generation.conversation.sessions import ConversationHistory, Session

    events: list[str] = []

    class StubAdaptive:
        def start_deadline(self):
            events.append("deadline")
            return time.monotonic() + 5

    cfg = _settings(moderation_enabled=False)
    session = Session(session_id="s-1", history=ConversationHistory(6))

    class Stop(Exception):
        pass

    async def resolve(settings):
        events.append("resolve")
        return settings

    mocker.patch("app.domain.session_estimation.effective_settings", side_effect=resolve)
    service = SessionEstimationService(cfg, generate=AsyncMock(), adaptive=StubAdaptive())
    mocker.patch.object(service, "check_input", side_effect=Stop)
    with pytest.raises(Stop):
        await service.estimate(session, REQUEST, "v4")
    assert events == ["deadline", "resolve"]

    class Expired(StubAdaptive):
        def start_deadline(self):
            return time.monotonic() - 1  # plazo ya vencido

    async def slow(settings):
        await asyncio.sleep(2)
        return settings

    mocker.patch("app.domain.session_estimation.effective_settings", side_effect=slow)
    expired = SessionEstimationService(cfg, generate=AsyncMock(), adaptive=Expired())
    started = time.monotonic()
    with pytest.raises(AdaptiveEstimationError):
        await expired.estimate(session, REQUEST, "v4")
    assert time.monotonic() - started < 1  # la lectura quedó acotada por el plazo absoluto


# --- Cuarta ronda: la clave de completions de la base a24f1c9 no debe servirse ------------------------------------------

BASE_A24F1C9_KEY = "estimation:v1:5f9d4ca5ed494c26eba027ba0ae2a492276cd550ed2bea90f7f576849e95a804"


async def test_completion_cache_does_not_serve_the_ambiguous_a24f1c9_entry_of_a_claude_primary_with_openai_fallback(
    memory, on
):
    """La base guardaba `temperature=None` en la clave aunque el SDK del fallback OpenAI enviaba 0,3. La versión anterior
    de este cambio recalculaba ESA misma clave con `LLM_SEND_TEMPERATURE=false` y podía servir la respuesta antigua."""
    on(BEFORE)
    from tests._fakes import anthropic_settings

    base_payload = {
        "system": "s", "user": "u", "targets": [("anthropic", "claude-haiku-4-5"), ("openai", "gpt-4o-mini")],
        "max_tokens": None, "thinking_budget": None, "temperature": None,
    }  # fmt: skip
    assert make_key(**base_payload) == BASE_A24F1C9_KEY  # la clave EXACTA que calculaba la base para esta configuración
    old = Completion(
        text="respuesta antigua",
        model="gpt-4o-mini",
        provider="openai",
        finish_reason="stop",
        input_tokens=1,
        output_tokens=1,
    )
    memory.values[BASE_A24F1C9_KEY] = old.model_dump()
    cfg = anthropic_settings(
        openai_api_key="sk", fallback_provider="openai", fallback_model="gpt-4o-mini", llm_send_temperature=False
    )
    wrapper = LLMWrapper(cfg)
    assert wrapper.key("s", "u", "claude-haiku-4-5", None, None, True) != BASE_A24F1C9_KEY
    fresh = Completion(
        text="nueva", model="gpt-4o-mini", provider="openai", finish_reason="stop", input_tokens=1, output_tokens=1
    )
    call = AsyncMock(return_value=fresh)
    result = await wrapper.complete("s", "u", "claude-haiku-4-5", None, None, True, call)
    assert result.text == "nueva" and not result.cache_hit and call.await_count == 1


# ======================================================================================================================
# Quinta ronda (cuarta auditoría): el namespace de completions se versiona por completo y distingue SIEMPRE los destinos
# y parámetros efectivos, con independencia del proveedor configurado.
# ======================================================================================================================

import itertools  # noqa: E402

from app.foundation.llm.cache import make_key as _make_key  # noqa: E402
from app.foundation.llm.runtime_config import provider_for_model as _provider_for  # noqa: E402


def _cfg(**kw) -> Settings:
    return Settings(
        llm_provider=kw.pop("llm_provider", "openai"),
        openai_api_key="sk-test",
        anthropic_api_key="sk-ant",
        _env_file=None,
        **kw,
    )


def _matrix_settings(provider, fallback, send_temperature, effort):
    kw = {"openai_api_key": "sk-test", "anthropic_api_key": "sk-ant"}
    if fallback:
        kw.update(fallback_provider=fallback[0], fallback_model=fallback[1])
    return Settings(
        llm_provider=provider, llm_send_temperature=send_temperature, llm_reasoning_effort=effort, _env_file=None, **kw
    )


def _oracle_identity(settings, model, allow_fallback):
    """Oráculo independiente: destinos que pueden ejecutarse y las opciones que recibe CADA uno."""
    targets = [(_provider_for(model, settings.llm_provider), model)]
    if allow_fallback and settings.fallback_provider:
        targets.append((settings.fallback_provider, settings.fallback_model))
    identity = []
    for provider, name in targets:
        options = {}
        if provider == "openai":
            if settings.llm_send_temperature:
                options["temperature"] = 0.3
            if settings.llm_reasoning_effort:
                options["reasoning_effort"] = settings.llm_reasoning_effort
        identity.append((provider, name, tuple(sorted(options.items()))))
    return tuple(identity)


def _old_a24f1c9_key(settings, system, user, model, max_tokens, thinking, allow_fallback):
    """La clave exacta que calculaba la base a24f1c9 (opciones de OpenAI solo si el proveedor CONFIGURADO es OpenAI)."""
    from app.foundation.llm.wrapper import openai_request_options

    options = openai_request_options(settings) if settings.llm_provider == "openai" else {}
    targets = [(_provider_for(model, settings.llm_provider), model)]
    if allow_fallback and settings.fallback_provider:
        targets.append((settings.fallback_provider, settings.fallback_model))
    payload = {
        "system": system, "user": user, "targets": targets, "max_tokens": max_tokens, "thinking_budget": thinking,
        "temperature": options.get("temperature"),
    }  # fmt: skip
    if "reasoning_effort" in options:
        payload["reasoning_effort"] = options["reasoning_effort"]
    return _make_key(**payload)


_MATRIX = list(
    itertools.product(
        ("openai", "anthropic"),  # proveedor configurado (ambas claves presentes)
        (None, ("openai", "gpt-4o-mini"), ("anthropic", "claude-haiku-4-5")),  # fallback
        (True, False),  # temperatura presente / omitida
        (None, "low"),  # esfuerzo
        ("gpt-4o-mini", "claude-haiku-4-5"),  # destino efectivo del primario
        (True, False),  # fallback permitido (heredado) / ID explícito
    )
)


def test_completion_key_equality_matches_effective_targets_and_options_for_every_configuration():
    seen: dict[str, tuple] = {}
    for provider, fallback, temperature, effort, model, allow in _MATRIX:
        settings = _matrix_settings(provider, fallback, temperature, effort)
        key = LLMWrapper(settings).key("s", "u", model, 100, None, allow)
        identity = _oracle_identity(settings, model, allow)
        assert seen.setdefault(key, identity) == identity, (provider, fallback, temperature, effort, model, allow)
        assert not key.startswith("estimation:v1:")  # namespace nuevo: ninguna clave coincide con el espacio histórico
    assert len(set(seen.values())) == len(seen)  # identidades distintas ⇒ claves distintas


async def test_no_historical_completion_entry_is_served_in_any_configuration(memory, on):
    """Una entrada guardada bajo la clave de la base a24f1c9 (cualquier configuración) nunca se sirve."""
    on(BEFORE)
    historical_keys: set[str] = set()
    for provider, fallback, temperature, effort, model, allow in _MATRIX:
        settings = _matrix_settings(provider, fallback, temperature, effort)
        old = _old_a24f1c9_key(settings, "s", "u", model, 100, None, allow)
        historical_keys.add(old)
        memory.values.clear()  # cada configuración parte de una caché que SOLO contiene su entrada histórica
        stale = Completion(
            text="antigua", model=model, provider=_provider_for(model, provider), finish_reason="stop",
            input_tokens=1, output_tokens=1,
        )  # fmt: skip
        memory.values[old] = stale.model_dump()
        fresh = Completion(
            text="nueva", model=model, provider=_provider_for(model, provider), finish_reason="stop",
            input_tokens=1, output_tokens=1,
        )  # fmt: skip
        try:
            result = await LLMWrapper(settings).complete(
                "s", "u", model, 100, None, allow, AsyncMock(return_value=fresh)
            )
        except ModelUnavailable:
            continue  # combinación no utilizable hoy: se rechaza antes de la caché (comportamiento correcto)
        assert result.text == "nueva" and not result.cache_hit, (provider, fallback, temperature, effort, model, allow)
    assert historical_keys and all(k.startswith("estimation:v1:") for k in historical_keys)  # nada se borra de Redis


# --- Manifiesto frente a los payloads capturados por los SDK falsos ---------------------------------------------------


async def _observed_run(mocker, settings, *, openai_outcomes=(), anthropic_outcomes=(), model=None, max_tokens=321):
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
    import eval_ragas_s11 as collect

    from app.foundation.llm.service import generate_from_messages

    patch_settings(mocker, settings)
    mocker.patch("app.foundation.llm.wrapper.EstimationCache", return_value=MemoryCache())
    openai_create = patch_openai(mocker, *openai_outcomes)
    anthropic_create = patch_anthropic(mocker, *anthropic_outcomes)
    observed = collect.ObservedModels()
    generate = observed.wrap(generate_from_messages)
    messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
    options = {"model": model} if model else {}
    completion = await generate(messages, max_tokens=max_tokens, **options)
    return observed.summary(), openai_create, anthropic_create, completion, collect


def _sent(create):
    kwargs = dict(create.await_args.kwargs)
    kwargs.pop("messages", None)
    kwargs.pop("system", None)
    return kwargs


async def test_manifest_records_the_payload_the_openai_adapter_really_sent(mocker, on):
    on(BEFORE)
    settings = _cfg(llm_reasoning_effort="low")
    summary, openai_create, _, _, _ = await _observed_run(
        mocker, settings, openai_outcomes=[openai_response("ok")], max_tokens=321
    )
    assert len(summary) == 1 and summary[0]["requested"] == "gpt-4o-mini" and summary[0]["provider"] == "openai"
    sent = _sent(openai_create)
    assert summary[0]["options"] == {k: v for k, v in sent.items() if k != "model"}
    assert summary[0]["options"] == {"temperature": 0.3, "reasoning_effort": "low", "max_completion_tokens": 321}


async def test_manifest_records_the_anthropic_payload_and_not_an_unused_openai_fallback(mocker, on):
    """Primario Claude responde: el fallback OpenAI configurado NO se ejecutó y no debe figurar ni condicionar el resumen."""
    on(BEFORE)
    settings = _cfg(llm_model="claude-haiku-4-5", fallback_provider="openai", fallback_model="gpt-4o-mini")
    summary, openai_create, anthropic_create, _, collect = await _observed_run(
        mocker, settings, anthropic_outcomes=[anthropic_response("ok")], model="claude-haiku-4-5"
    )
    assert openai_create.await_count == 0
    assert [(e["provider"], e["requested"]) for e in summary] == [("anthropic", "claude-haiku-4-5")]
    assert summary[0]["options"] == {"max_tokens": 321}
    assert summary[0]["options"] == {k: v for k, v in _sent(anthropic_create).items() if k != "model"}
    manifest = collect.evaluation_manifest(settings, samples=1, judge_model="x", corpus=None, observed_models=summary)
    assert manifest["llm"]["temperature_sent"] is False  # el fallback no se ejecutó: nada que declarar sobre él


async def test_manifest_records_the_fallback_payload_when_the_fallback_runs_and_the_omitted_temperature(mocker, on):
    on(BEFORE)
    from anthropic import APITimeoutError as AnthropicTimeout

    for send_temperature in (True, False):
        settings = _cfg(llm_model="claude-haiku-4-5", fallback_provider="openai", fallback_model="gpt-4o-mini",
            llm_send_temperature=send_temperature,
        )  # fmt: skip
        summary, openai_create, _, _, _ = await _observed_run(
            mocker, settings,
            openai_outcomes=[openai_response("del fallback", model="gpt-4o-mini-2024-07-18")],
            anthropic_outcomes=[AnthropicTimeout(request=MagicMock()), AnthropicTimeout(request=MagicMock())],
            model="claude-haiku-4-5",
        )  # fmt: skip
        assert [(e["provider"], e["requested"], e["reported"]) for e in summary] == [
            ("openai", "gpt-4o-mini", "gpt-4o-mini-2024-07-18")
        ]
        expected = {"max_completion_tokens": 321, **({"temperature": 0.3} if send_temperature else {})}
        assert summary[0]["options"] == expected == {k: v for k, v in _sent(openai_create).items() if k != "model"}


async def test_manifest_follows_a_redis_override_and_never_the_base_primary(mocker, seeded_redis, on):
    """Override persistido: el primario efectivo es OpenAI aunque el de base sea Claude; el SDK de Claude no se toca."""
    on(BEFORE)
    seeded_redis.set("primary_model", "gpt-4o")
    settings = _settings(llm_model="claude-haiku-4-5", fallback_provider="openai", fallback_model="gpt-4o-mini")
    summary, openai_create, anthropic_create, completion, _ = await _observed_run(
        mocker, settings, openai_outcomes=[openai_response("ok", model="gpt-4o-2024-08-06")]
    )
    assert anthropic_create.await_count == 0
    assert [(e["provider"], e["requested"], e["reported"]) for e in summary] == [
        ("openai", "gpt-4o", "gpt-4o-2024-08-06")
    ]
    assert summary[0]["options"] == {"temperature": 0.3, "max_completion_tokens": 321}
    assert summary[0]["options"] == {k: v for k, v in _sent(openai_create).items() if k != "model"}


# ======================================================================================================================
# Sexta ronda (quinta auditoría): `store`, límites de salida efectivos y resumen del manifiesto derivado de lo observado.
# ======================================================================================================================


async def _run_complete(mocker, settings, model, *, max_tokens, thinking, store):
    """Ejecuta el camino real (`_complete`) con SDK falsos y devuelve (clave de caché escrita, payload recibido por el SDK)."""
    from app.foundation.llm.service import _complete

    cache = MemoryCache()
    mocker.patch("app.foundation.llm.wrapper.EstimationCache", return_value=cache)
    openai = mocker.patch("app.foundation.llm.service.AsyncOpenAI").return_value
    openai.chat.completions.create = AsyncMock(return_value=openai_response("ok", model=model))
    anthropic = mocker.patch("app.foundation.llm.service.AsyncAnthropic").return_value
    anthropic.messages.create = AsyncMock(return_value=anthropic_response("ok", model=model))
    await _complete(settings, "s", "u", model, max_tokens, thinking, allow_fallback=False, store=store)
    create = openai.chat.completions.create if model.startswith("gpt") else anthropic.messages.create
    payload = {k: v for k, v in create.await_args.kwargs.items() if k not in ("messages", "system")}
    (key,) = cache.values
    return key, payload


def _sdk_matrix():
    for provider in ("openai", "anthropic"):  # proveedor configurado: no debe influir en la identidad
        for temperature, effort, max_tokens, store in itertools.product(
            (True, False), (None, "low"), (None, 100), (None, False, True)
        ):
            yield provider, "gpt-4o-mini", temperature, effort, max_tokens, None, store
        for max_tokens, thinking in itertools.product((None, 100, 4096), (None, 2000)):
            yield provider, "claude-haiku-4-5", True, None, max_tokens, thinking, None


async def test_completion_key_equality_matches_the_payload_the_sdk_really_received(mocker, on):
    """Misma clave ⟺ mismo payload (modelo, muestreo, esfuerzo, `store` y límites de salida efectivos) en el camino real."""
    on(BEFORE)
    key_to_payload: dict[str, dict] = {}
    payload_to_key: dict[str, str] = {}
    for provider, model, temperature, effort, max_tokens, thinking, store in _sdk_matrix():
        settings = Settings(
            llm_provider=provider, openai_api_key="sk", anthropic_api_key="sk-ant", llm_send_temperature=temperature,
            llm_reasoning_effort=effort, _env_file=None,
        )  # fmt: skip
        key, payload = await _run_complete(
            mocker, settings, model, max_tokens=max_tokens, thinking=thinking, store=store
        )
        frozen = json.dumps(payload, sort_keys=True)
        context = (provider, model, temperature, effort, max_tokens, thinking, store)
        assert key_to_payload.setdefault(key, payload) == payload, context  # clave igual ⇒ payload igual
        assert payload_to_key.setdefault(frozen, key) == key, context  # payload igual ⇒ clave igual
    assert len(key_to_payload) == len(payload_to_key) > 10


def test_store_omitted_and_explicit_and_output_limits_are_part_of_the_completion_identity():
    wrapper = LLMWrapper(openai_settings())
    keys = {wrapper.key("s", "u", "gpt-4o-mini", None, None, False, store=store) for store in (None, False, True)}
    assert len(keys) == 3  # omitido, `store=False` y `store=True` son tres payloads distintos
    assert wrapper.key("s", "u", "gpt-4o-mini", None, None, False) != wrapper.key(
        "s", "u", "gpt-4o-mini", 100, None, False
    )
    from tests._fakes import anthropic_settings

    claude = LLMWrapper(anthropic_settings())
    # Anthropic: el límite omitido equivale al valor por defecto efectivo (4096), y `store` no se envía.
    assert claude.key("s", "u", "claude-haiku-4-5", None, None, False) == claude.key(
        "s", "u", "claude-haiku-4-5", 4096, None, False
    )
    assert claude.key("s", "u", "claude-haiku-4-5", None, None, False) == claude.key(
        "s", "u", "claude-haiku-4-5", None, None, False, store=False
    )


# --- `llm.temperature_sent` derivado de los intentos observados -------------------------------------------------------


async def test_manifest_temperature_summary_follows_a_redis_override_and_an_executed_fallback(mocker, seeded_redis, on):
    on(BEFORE)
    # 1) El primario de base es OpenAI, pero un override de Redis lo sustituye por Claude: ningún intento lleva temperatura.
    seeded_redis.set("primary_model", "claude-haiku-4-5")
    settings = _settings(llm_model="gpt-4o-mini")
    summary, _, anthropic_create, _, collect = await _observed_run(
        mocker, settings, anthropic_outcomes=[anthropic_response("ok")]
    )
    assert anthropic_create.await_count == 1 and [e["provider"] for e in summary] == ["anthropic"]
    llm = collect.evaluation_manifest(settings, samples=1, judge_model="x", corpus=None, observed_models=summary)["llm"]
    assert llm["temperature_sent"] is False and llm["source"] == "observed"
    # 2) Primario Claude de base con fallback OpenAI que SÍ responde: se declara la temperatura del intento observado.
    from anthropic import APITimeoutError as AnthropicTimeout

    seeded_redis.set("primary_model", "claude-haiku-4-5")
    fb = _settings(llm_model="claude-haiku-4-5", fallback_provider="openai", fallback_model="gpt-4o-mini")
    summary, *_ = await _observed_run(
        mocker, fb, openai_outcomes=[openai_response("ok", model="gpt-4o-mini")],
        anthropic_outcomes=[AnthropicTimeout(request=MagicMock()), AnthropicTimeout(request=MagicMock())],
    )  # fmt: skip
    llm = collect.evaluation_manifest(fb, samples=1, judge_model="x", corpus=None, observed_models=summary)["llm"]
    assert llm["temperature_sent"] is True and llm["temperature"] == 0.3 and llm["source"] == "observed"
    # 3) Sin intentos observados (solo aciertos de caché o ninguno): se identifica expresamente como configuración.
    llm = collect.evaluation_manifest(fb, samples=1, judge_model="x", corpus=None, observed_models=[])["llm"]
    assert llm["source"] == "configuration" and llm["temperature_sent"] is False


# ======================================================================================================================
# Séptima ronda (sexta auditoría): `thinking_budget` solo forma parte de la identidad donde un destino aplicable lo recibe.
# ======================================================================================================================

_CLAUDE_FALLBACK = ("anthropic", "claude-haiku-4-5")
# (caso, modelo de base con `LLM_PROVIDER=anthropic`, fallback, modelo explícito). `gpt-4o` y no `gpt-4o-mini` como base:
# este último es el valor por defecto de OpenAI y `effective_model()` lo sustituye por Claude bajo Anthropic.
_THINKING_ROUTES = [
    ("C01/C02 GPT explícito", "claude-haiku-4-5", None, "gpt-4o-mini"),
    ("C03 OpenAI sin fallback", "gpt-4o", None, None),
    ("C04/C05 Anthropic", "claude-haiku-4-5", None, None),
    ("C04/C05 Claude explícito", "gpt-4o", None, "claude-haiku-4-5"),
    ("C06 OpenAI con fallback Anthropic", "gpt-4o", _CLAUDE_FALLBACK, None),
    ("C07 GPT explícito con fallback no ejecutable", "claude-haiku-4-5", _CLAUDE_FALLBACK, "gpt-4o-mini"),
]
_THINKING_VALUES = (None, 2000, 3000)  # omitido y dos presupuestos admitidos por la ruta (1024–15000)


def _thinking_settings(base_model, fallback):
    provider, model = fallback or (None, None)
    return Settings(
        llm_provider="anthropic", llm_model=base_model, openai_api_key="sk", anthropic_api_key="sk-ant",
        fallback_provider=provider, fallback_model=model, _env_file=None,
    )  # fmt: skip


async def _route_key(mocker, settings, options):
    """Camino real de la ruta (`generate_estimation`, con la validación de `_resolve_model`) y SDK falsos.

    Devuelve (clave de completions escrita, payloads que RECIBIÓ cada SDK en orden, sin el contenido). Si el fallback es
    ejecutable bajo las reglas vigentes (selección heredada y fallback configurado), el primario falla con un error
    transitorio para que el SDK del fallback también registre lo que recibe; un fallback no ejecutable nunca se invoca."""
    from anthropic import APITimeoutError as AnthropicTimeout

    cache = MemoryCache()
    mocker.patch("app.foundation.llm.wrapper.EstimationCache", return_value=cache)
    calls: list[tuple[str, dict]] = []
    fallback_runs = options.model is None and settings.fallback_provider is not None

    def sdk(name, respond, timeout):
        async def create(**kwargs):
            calls.append((name, {k: v for k, v in kwargs.items() if k not in ("messages", "system")}))
            if fallback_runs and len(calls) == 1:
                raise timeout(request=MagicMock())
            return respond(kwargs["model"])

        return create

    openai = mocker.patch("app.foundation.llm.service.AsyncOpenAI").return_value
    openai.chat.completions.create = sdk("openai", lambda m: openai_response("ok", model=m), APITimeoutError)
    anthropic = mocker.patch("app.foundation.llm.service.AsyncAnthropic").return_value
    anthropic.messages.create = sdk("anthropic", lambda m: anthropic_response("ok", model=m), AnthropicTimeout)
    await generate_estimation(LONG_TRANSCRIPTION, options, settings)
    (key,) = cache.values
    return key, calls


async def _thinking_matrix(mocker):
    observed = {}
    for label, base, fallback, explicit in _THINKING_ROUTES:
        for thinking in _THINKING_VALUES:
            for max_tokens in (None, 5000):
                options = GenerationOptions(model=explicit, thinking_budget=thinking, max_tokens=max_tokens)
                key, calls = await _route_key(mocker, _thinking_settings(base, fallback), options)
                observed[(label, thinking, max_tokens)] = key, json.dumps(calls, sort_keys=True), calls
    return observed


async def test_completion_identity_follows_the_options_the_applicable_targets_really_receive(mocker, on):
    """Misma clave ⟺ mismos payloads recibidos por los SDK de los destinos aplicables (oráculo: kwargs capturados).

    Con el código previo a esta ronda falla: un `thinking_budget` que el SDK de OpenAI no recibe separaba las claves."""
    on(BEFORE)
    observed = await _thinking_matrix(mocker)
    key_to_calls: dict[str, str] = {}
    calls_to_key: dict[str, str] = {}
    for context, (key, frozen, _) in observed.items():
        assert key.startswith("estimation:completion:v2:"), context
        assert key_to_calls.setdefault(key, frozen) == frozen, context  # clave igual ⇒ payloads iguales (sin colisión)
        assert calls_to_key.setdefault(frozen, key) == key, context  # payloads iguales ⇒ clave igual (sin separación)
    assert len(key_to_calls) == len(calls_to_key) > 10


async def test_thinking_budget_separates_keys_only_where_an_anthropic_target_receives_it(mocker, on):
    on(BEFORE)
    observed = await _thinking_matrix(mocker)

    def keys(label, max_tokens=None):
        return [observed[(label, thinking, max_tokens)][0] for thinking in _THINKING_VALUES]

    def sdks(label):
        return {name for thinking in _THINKING_VALUES for name, _ in observed[(label, thinking, None)][2]}

    # C01/C02/C03/C07: el único destino aplicable es OpenAI, que nunca recibe `thinking`: una sola identidad.
    for label in ("C01/C02 GPT explícito", "C03 OpenAI sin fallback", "C07 GPT explícito con fallback no ejecutable"):
        assert sdks(label) == {"openai"}, label  # el fallback de Claude de C07 nunca se invoca
        assert len(set(keys(label))) == 1, label
    # C08: destinos OpenAI equivalentes (explícito, heredado o con fallback no ejecutable) comparten identidad.
    assert keys("C01/C02 GPT explícito") == keys("C07 GPT explícito con fallback no ejecutable")
    # C04/C05: Anthropic recibe `thinking` (omitido frente a enviado y dos presupuestos): tres identidades.
    for label in ("C04/C05 Anthropic", "C04/C05 Claude explícito"):
        assert len(set(keys(label))) == 3 and len(set(keys(label, 5000))) == 3, label
        budgets = [
            (observed[(label, t, None)][2][0][1].get("thinking") or {}).get("budget_tokens") for t in _THINKING_VALUES
        ]
        assert budgets == [None, 2000, 3000], label
    # C06: el fallback de Claude es ejecutable y recibe `thinking`: su cambio separa las claves.
    assert sdks("C06 OpenAI con fallback Anthropic") == {"openai", "anthropic"}
    assert len(set(keys("C06 OpenAI con fallback Anthropic"))) == 3
    # C10: los límites de salida efectivos siguen distinguiendo la identidad en ambos proveedores.
    assert keys("C03 OpenAI sin fallback") != keys("C03 OpenAI sin fallback", 5000)
    assert keys("C04/C05 Anthropic")[0] != keys("C04/C05 Anthropic", 5000)[0]
