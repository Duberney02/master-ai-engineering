"""Compatibilidad con modelos que rechazan `temperature` (Sesión 11, gpt-6-luna).

El cliente `AsyncOpenAI` es el REAL, sobre un `httpx.MockTransport`: se inspecciona el cuerpo JSON final que saldría a la red,
sin llamar a ningún proveedor. `LLM_SEND_TEMPERATURE` (por defecto verdadero) y `LLM_REASONING_EFFORT` (por defecto sin
definir) son configuración explícita: no hay detección por nombre de modelo.
"""

import json

import httpx
import pytest
from fastapi import HTTPException
from openai import AsyncOpenAI as RealAsyncOpenAI
from pydantic import ValidationError

from app.config import Settings
from app.foundation.llm.service import StreamMetrics, generate_estimation, generate_estimation_stream
from app.foundation.llm.wrapper import LLMWrapper, openai_request_options
from tests._fakes import (
    LONG_TRANSCRIPTION,
    anthropic_final_message,
    anthropic_settings,
    openai_settings,
    patch_anthropic,
    patch_settings,
)

COMPLETION = {
    "id": "chatcmpl-test",
    "object": "chat.completion",
    "created": 1,
    "model": "gpt-4o-mini",
    "choices": [
        {"index": 0, "message": {"role": "assistant", "content": "## Estimación: ok"}, "finish_reason": "stop"}
    ],
    "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
}


def _sse(*events: dict) -> bytes:
    return ("".join(f"data: {json.dumps(e)}\n\n" for e in events) + "data: [DONE]\n\n").encode()


def _chunk(delta: dict, reason=None, usage=None, choices=True) -> dict:
    body = {"id": "c", "object": "chat.completion.chunk", "created": 1, "model": "gpt-4o-mini"}
    body["choices"] = [{"index": 0, "delta": delta, "finish_reason": reason}] if choices else []
    if usage:
        body["usage"] = usage
    return body


STREAM = _sse(
    _chunk({"content": "Hola"}),
    _chunk({}, reason="stop"),
    _chunk({}, usage={"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}, choices=False),
)


def wire(mocker, response: httpx.Response | None = None) -> list[dict]:
    """Sustituye `AsyncOpenAI` por el cliente real con transporte simulado; devuelve los cuerpos enviados."""
    sent: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        sent.append(body)
        if response is not None:
            return response
        if body.get("stream"):
            return httpx.Response(200, content=STREAM, headers={"content-type": "text/event-stream"})
        return httpx.Response(200, json=COMPLETION)

    def factory(**kwargs):
        return RealAsyncOpenAI(**kwargs, http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))

    mocker.patch("app.foundation.llm.service.AsyncOpenAI", side_effect=factory)
    return sent


async def normal(mocker, **settings) -> dict:
    patch_settings(mocker, openai_settings(**settings))
    sent = wire(mocker)
    await generate_estimation(LONG_TRANSCRIPTION)
    assert len(sent) == 1  # una sola solicitud al transporte
    return sent[0]


async def streaming(mocker, **settings) -> dict:
    patch_settings(mocker, openai_settings(**settings))
    sent = wire(mocker)
    chunks = [c async for c in generate_estimation_stream(LONG_TRANSCRIPTION, StreamMetrics())]
    assert chunks == ["Hola"] and len(sent) == 1
    return sent[0]


# --- Configuración -------------------------------------------------------------------------------------------------


def test_the_defaults_keep_the_historical_behaviour():
    settings = openai_settings()

    assert settings.llm_send_temperature is True and settings.llm_reasoning_effort is None
    assert openai_request_options(settings) == {"temperature": 0.3}


def test_the_options_come_from_the_environment(monkeypatch):
    monkeypatch.setenv("LLM_SEND_TEMPERATURE", "false")
    monkeypatch.setenv("LLM_REASONING_EFFORT", " None ")

    settings = Settings(llm_provider="openai", openai_api_key="sk-test", _env_file=None)

    assert settings.llm_send_temperature is False and settings.llm_reasoning_effort == "none"
    assert openai_request_options(settings) == {"reasoning_effort": "none"}


def test_an_empty_reasoning_effort_means_not_defined(monkeypatch):
    monkeypatch.setenv("LLM_REASONING_EFFORT", "")

    assert openai_settings().llm_reasoning_effort is None


def test_an_unknown_reasoning_effort_is_rejected():
    with pytest.raises(ValidationError):
        openai_settings(llm_reasoning_effort="turbo")


# --- Cuerpo final de la solicitud OpenAI ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_default_requests_still_send_temperature_0_3_and_no_reasoning_effort(mocker):
    body = await normal(mocker)

    assert body["temperature"] == 0.3 and "reasoning_effort" not in body and body["model"] == "gpt-4o-mini"


@pytest.mark.asyncio
async def test_a_normal_request_omits_temperature_when_configured(mocker):
    body = await normal(mocker, llm_send_temperature=False)

    assert "temperature" not in body and "reasoning_effort" not in body
    assert body["messages"][0]["role"] == "system"  # el rol no cambia: no hay evidencia de incompatibilidad


@pytest.mark.asyncio
async def test_a_streaming_request_omits_temperature_when_configured(mocker):
    body = await streaming(mocker, llm_send_temperature=False)

    assert "temperature" not in body and "reasoning_effort" not in body
    assert body["stream"] is True and body["stream_options"] == {"include_usage": True}


@pytest.mark.asyncio
async def test_default_streaming_still_sends_temperature_0_3(mocker):
    body = await streaming(mocker)

    assert body["temperature"] == 0.3 and "reasoning_effort" not in body


@pytest.mark.asyncio
async def test_reasoning_effort_is_sent_in_normal_and_streaming_requests(mocker):
    normal_body = await normal(mocker, llm_send_temperature=False, llm_reasoning_effort="none")
    stream_body = await streaming(mocker, llm_send_temperature=False, llm_reasoning_effort="none")

    assert normal_body["reasoning_effort"] == "none" and stream_body["reasoning_effort"] == "none"
    assert "temperature" not in normal_body and "temperature" not in stream_body


@pytest.mark.asyncio
async def test_reasoning_effort_can_be_sent_together_with_the_default_temperature(mocker):
    body = await normal(mocker, llm_reasoning_effort="low")

    assert body["temperature"] == 0.3 and body["reasoning_effort"] == "low"


@pytest.mark.asyncio
async def test_the_output_token_limit_is_not_changed_by_the_compatibility_options(mocker):
    default = await normal(mocker)
    compat = await normal(mocker, llm_send_temperature=False, llm_reasoning_effort="none")

    assert {k: v for k, v in default.items() if k.startswith("max")} == {
        k: v for k, v in compat.items() if k.startswith("max")
    }


# --- Anthropic ------------------------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_anthropic_requests_ignore_the_openai_only_options(mocker):
    patch_settings(mocker, anthropic_settings(llm_send_temperature=False, llm_reasoning_effort="none"))
    create = patch_anthropic(mocker, anthropic_final_message("## Estimación: ok"))

    await generate_estimation(LONG_TRANSCRIPTION)

    kwargs = create.call_args.kwargs
    assert "temperature" not in kwargs and "reasoning_effort" not in kwargs
    assert {"model", "max_tokens", "system", "messages"} <= set(kwargs)


# --- Errores del proveedor sanitizados -----------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_provider_rejection_stays_sanitized(mocker):
    secret = "sk-proj-SECRETO-DEL-PROVEEDOR"
    error = {
        "error": {
            "message": f"Unsupported value: 'temperature' ({secret})",
            "type": "invalid_request_error",
            "param": "temperature",
            "code": "unsupported_value",
        }
    }
    patch_settings(mocker, openai_settings())
    wire(mocker, httpx.Response(400, json=error))

    with pytest.raises(HTTPException) as caught:
        await generate_estimation(LONG_TRANSCRIPTION)

    assert caught.value.status_code == 400
    assert secret not in caught.value.detail and "temperature" not in caught.value.detail


# --- Identidad de generación y clave de caché ----------------------------------------------------------------------


def _key(settings: Settings) -> str:
    return LLMWrapper(settings).key("sistema", "usuario", "gpt-4o-mini", 1000, None, False)


def test_the_default_cache_key_is_deterministic_and_lives_in_the_versioned_completion_namespace():
    from app.foundation.llm.cache import digest
    from app.foundation.llm.wrapper import COMPLETION_NAMESPACE

    expected = COMPLETION_NAMESPACE + digest(
        {
            "system": "sistema", "user": "usuario",
            "targets": [["openai", "gpt-4o-mini", {"temperature": 0.3, "max_completion_tokens": 1000}]],
        }
    )  # fmt: skip
    assert _key(openai_settings()) == expected and not expected.startswith("estimation:v1:")


def test_incompatible_generation_configurations_do_not_share_a_cache_key():
    keys = {
        _key(openai_settings()),
        _key(openai_settings(llm_send_temperature=False)),
        _key(openai_settings(llm_reasoning_effort="none")),
        _key(openai_settings(llm_send_temperature=False, llm_reasoning_effort="none")),
        _key(openai_settings(llm_send_temperature=False, llm_reasoning_effort="low")),
    }

    assert len(keys) == 5


def test_the_anthropic_cache_key_ignores_the_openai_only_options():
    # El destino es Claude de verdad (con `gpt-4o-mini` el destino resuelto sería OpenAI): las opciones de OpenAI no entran.
    def claude_key(settings: Settings) -> str:
        return LLMWrapper(settings).key("sistema", "usuario", "claude-haiku-4-5", 1000, None, False)

    assert claude_key(anthropic_settings()) == claude_key(
        anthropic_settings(llm_send_temperature=False, llm_reasoning_effort="none")
    )


def test_an_explicit_gpt_under_anthropic_configuration_is_keyed_by_the_openai_options_it_receives():
    # Destino OpenAI aunque el proveedor configurado sea Anthropic: las opciones que recibe SÍ distinguen la clave.
    assert _key(anthropic_settings()) != _key(anthropic_settings(llm_reasoning_effort="low"))
    assert _key(anthropic_settings()) != _key(anthropic_settings(llm_send_temperature=False))


def test_an_openai_fallback_behind_a_claude_primary_is_keyed_by_the_options_it_receives():
    fallback = {"openai_api_key": "sk-test", "fallback_provider": "openai", "fallback_model": "gpt-4o-mini"}

    def key(settings: Settings, allow_fallback: bool) -> str:
        return LLMWrapper(settings).key("s", "u", "claude-haiku-4-5", 1000, None, allow_fallback)

    assert key(anthropic_settings(**fallback), True) != key(
        anthropic_settings(**fallback, llm_reasoning_effort="low"), True
    )
    # Sin fallback (ID explícito) el destino es solo Claude: las opciones de OpenAI no intervienen.
    assert key(anthropic_settings(**fallback), False) == key(
        anthropic_settings(**fallback, llm_reasoning_effort="low"), False
    )
