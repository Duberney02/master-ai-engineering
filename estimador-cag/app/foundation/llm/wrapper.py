"""Políticas comunes; los adaptadores SDK se inyectan y permanecen asíncronos."""

import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import aclosing
from contextvars import ContextVar
from dataclasses import dataclass

import structlog
from fastapi import HTTPException
from pydantic import BaseModel, Field, ValidationError

from app.config import Settings
from app.foundation.llm import lifecycle
from app.foundation.llm.cache import EstimationCache, digest
from app.foundation.llm.pricing import resolve_price, token_cost_usd
from app.foundation.llm.runtime_config import provider_for_model

logger = structlog.get_logger(__name__)
COMPLETION_NAMESPACE = "estimation:completion:v2:"
SUCCESS_REASONS = {"stop", "end_turn", "stop_sequence"}


OPENAI_TEMPERATURE = 0.3


def openai_request_options(settings: Settings) -> dict:
    """Parámetros de muestreo/razonamiento que se envían a OpenAI (Chat Completions), normal y streaming.

    Por defecto solo `temperature=0.3` (comportamiento histórico). `LLM_SEND_TEMPERATURE=false` la omite y
    `LLM_REASONING_EFFORT` añade `reasoning_effort` cuando está definido. Solo OpenAI usa estos parámetros.
    """
    options: dict = {}
    if settings.llm_send_temperature:
        options["temperature"] = OPENAI_TEMPERATURE
    if settings.llm_reasoning_effort:
        options["reasoning_effort"] = settings.llm_reasoning_effort
    return options


# Límite de tokens de salida de Anthropic cuando la solicitud no indica uno.
ANTHROPIC_DEFAULT_MAX_TOKENS = 4096


def anthropic_request_options(max_tokens, thinking_budget) -> dict:
    """Límites de salida y pensamiento que envía el adaptador a Anthropic (omitido: valor por defecto)."""
    limit = max_tokens or ANTHROPIC_DEFAULT_MAX_TOKENS
    if thinking_budget is None:
        return {"max_tokens": limit}
    return {
        "max_tokens": max(limit, thinking_budget + 1024),
        "thinking": {"type": "enabled", "budget_tokens": thinking_budget},
    }


def openai_output_options(max_tokens, store) -> dict:
    """Límite de salida y `store` que el adaptador envía a OpenAI: solo si son explícitos (omitido ≠ `False`)."""
    options: dict = {}
    if max_tokens is not None:
        options["max_completion_tokens"] = max_tokens
    if store is not None:
        options["store"] = store
    return options


def generation_extras(settings: Settings, model: str | None = None) -> dict:
    """Parte de la identidad de generación que NO es la histórica: opciones de OpenAI no por defecto (si algún destino
    es OpenAI) y el fallback configurado. Vacío con la configuración histórica sin fallback: la clave no cambia.
    El proveedor del primario sale del MISMO destino que resuelve el wrapper (`provider_for_model`)."""
    extras: dict = {}
    primary = provider_for_model(model or settings.effective_model(), settings.llm_provider)
    if "openai" in (primary, settings.fallback_provider):
        if not settings.llm_send_temperature:
            extras["temperature"] = None
        if settings.llm_reasoning_effort:
            extras["reasoning_effort"] = settings.llm_reasoning_effort
    if settings.fallback_provider:
        extras["fallback"] = [settings.fallback_provider, settings.fallback_model]
    return extras


def generation_identity(settings: Settings, model: str) -> str:
    """Valor del filtro `model` de la caché semántica: el modelo solo si la identidad es la histórica."""
    extras = generation_extras(settings, model)
    return model if not extras else f"{model}#{digest(extras)[:12]}"


class ProviderFailure(HTTPException):
    def __init__(self, status_code: int, detail: str, *, retryable: bool = False):
        super().__init__(status_code=status_code, detail=detail)
        self.retryable = retryable


class Completion(BaseModel):
    text: str = ""
    model: str = ""
    provider: str = ""
    finish_reason: str = "unknown"
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    usage_available: bool = True
    latency_ms: int = 0
    cache_hit: bool = False
    estimated_cost_usd: float | None = None
    request_cost_usd: float | None = None
    # Parámetros que el adaptador envió de verdad al SDK en el intento que respondió (modelo, muestreo, límites de
    # salida, pensamiento…; sin el contenido). Fuera del volcado general; la caché de completions los guarda junto al
    # modelo reportado para que un acierto local conserve el destino solicitado (H3).
    sent_payload: dict = Field(default_factory=dict, exclude=True)


@dataclass(frozen=True)
class CompletionCachePolicy:
    scope: str
    allow_write: Callable[[], bool]


completion_cache_policy: ContextVar[CompletionCachePolicy | None] = ContextVar("completion_cache_policy", default=None)


def total_cost(values: list[float | None]) -> float | None:
    return None if any(v is None for v in values) else round(sum(values), 9)


def estimate_cost(settings: Settings, result: Completion) -> float | None:
    # Same resolver as the Responses API. Chat usage carries no cached-token count, so every input token is billed at
    # the full input price: never below the real cost, and nothing is counted twice.
    price = resolve_price(settings, result.model)
    if price is None or not result.usage_available:
        return None
    return token_cost_usd(price, result.input_tokens, result.output_tokens)


def target_chain(settings: Settings, model: str, allow_fallback: bool):
    """Destinos (proveedor, modelo) que puede alcanzar una llamada: el primario y, si procede, el fallback."""
    # El proveedor lo indica el modelo (un crítico de Anthropic puede convivir con un primario de OpenAI).
    yield provider_for_model(model, settings.llm_provider), model
    if allow_fallback and settings.fallback_provider:
        yield settings.fallback_provider, settings.fallback_model


def ensure_explicit_effort(settings: Settings, model: str, allow_fallback: bool) -> None:
    """`reasoning_effort` EXPLÍCITO por llamada (Session 13 – Refined, A01-R2 H03): falla cerrado ANTES de la caché y
    del SDK si algún destino de la cadena no lo recibiría o lo rechaza.

    * Solo el adaptador de OpenAI envía `reasoning_effort`: un destino Anthropic (primario o fallback) lo descartaría en
      silencio y serviría otra configuración, así que se bloquea.
    * Cada destino OpenAI de la cadena, también el fallback, pasa la comprobación F10 con las opciones que recibiría su
      SDK. Sin esto, un fallback incompatible solo se detectaba tras leer la caché y despachar el primario.

    No sustituye ningún modelo ni desactiva el fallback: la llamada se rechaza con `ModelUnavailable` saneado. La
    configuración global (`LLM_REASONING_EFFORT` sin esfuerzo por llamada) no pasa por aquí y conserva su contrato.
    """
    for provider, target in target_chain(settings, model, allow_fallback):
        if provider != "openai":
            logger.warning("model_unavailable", provider=provider, model=target, use="explicit_reasoning_effort")
            raise lifecycle.ModelUnavailable(
                f"El destino '{target}' no admite reasoning_effort explícito. Cambia la configuración de modelos."
            )
        lifecycle.ensure_usable(provider, target, "text", openai_request_options(settings))


class LLMWrapper:
    def __init__(self, settings: Settings, cache: EstimationCache | None = None):
        self.settings = settings
        self.cache = cache or EstimationCache(settings)

    def targets(self, model: str, allow_fallback: bool):
        yield from target_chain(self.settings, model, allow_fallback)

    def key(
        self,
        system: str,
        user: "str | list[dict[str, str]]",
        model: str,
        max_tokens: int | None,
        thinking_budget: int | None,
        allow_fallback: bool,
        store: bool | None = None,
        *,
        cache_scope: str | None = None,
    ) -> str:
        # Cada destino lleva las opciones que RECIBE su SDK, con independencia del proveedor configurado: un GPT bajo
        # `LLM_PROVIDER=anthropic` o un fallback de OpenAI tras un primario de Claude reciben temperatura y esfuerzo.
        # Opciones EFECTIVAS de cada destino: las mismas que recibe su SDK (muestreo, esfuerzo, `store`, límites).
        targets = [
            [
                provider,
                name,
                {**self._params(provider), **openai_output_options(max_tokens, store)}
                if provider == "openai"
                else anthropic_request_options(max_tokens, thinking_budget),
            ]
            for provider, name in self.targets(model, allow_fallback)
        ]
        # `thinking_budget` solo cuenta dentro de los destinos Anthropic que lo reciben (`anthropic_request_options`):
        # un destino OpenAI no lo envía y no debe separar claves de payloads equivalentes.
        payload: dict = {"system": system, "user": user, "targets": targets}
        if cache_scope is not None:
            payload["cache_scope"] = cache_scope
        # Namespace propio y versionado: la clave de la base (`estimation:v1:`) no distinguía las opciones del destino
        # real en varias configuraciones, así que sus entradas quedan inalcanzables (no se borran de Redis: caducan).
        return COMPLETION_NAMESPACE + digest(payload)

    def _params(self, provider: str) -> dict:
        return openai_request_options(self.settings) if provider == "openai" else {}

    def _ensure_target(self, provider: str, model: str) -> None:
        """Ciclo de vida del destino efectivo, tras resolverlo y antes de leer la caché o llamar al proveedor."""
        lifecycle.ensure_usable(provider, model, "text", self._params(provider))

    @staticmethod
    def _accepted(accept: Callable[[str], bool] | None, text: str) -> bool:
        """Criterio del llamador sobre el texto; una excepción del criterio cuenta como rechazo."""
        if accept is None:
            return True
        try:
            return bool(accept(text))
        except Exception:
            logger.warning("cache_accept_failed")
            return False

    async def _cached(self, key: str, accept: Callable[[str], bool] | None = None) -> Completion | None:
        raw = await self.cache.get(key)
        if raw is None:
            return None
        try:
            required = {
                "text",
                "model",
                "provider",
                "finish_reason",
                "input_tokens",
                "output_tokens",
                "usage_available",
            }
            if not required.issubset(raw):
                return None
            result = Completion.model_validate(raw, strict=True)
            if not self._cacheable(result):
                return None
            origin = lifecycle.problem(result.provider, result.model, "text", self._params(result.provider))
            if origin:
                # Respuesta de otro destino (p. ej. un fallback o snapshot) retirado o incompatible: no se sirve.
                logger.warning("cache_entry_origin_unusable", model=result.model, provider=result.provider)
                return None
            if not self._accepted(accept, result.text):
                logger.warning("cache_entry_not_accepted")
                return None
            result.cache_hit = True
            result.latency_ms = 0
            # Recalculate using the current configured tariff, never a stale cached price.
            result.estimated_cost_usd = estimate_cost(self.settings, result)
            result.request_cost_usd = 0.0
            logger.info("cache_hit", model=result.model, provider=result.provider, cache_hit=True)
            return result
        except (ValidationError, TypeError, ValueError):
            logger.warning("cache_payload_invalid")
            return None

    @staticmethod
    def _cacheable(result: Completion) -> bool:
        return bool(
            result.text.strip()
            and result.model
            and result.provider in {"openai", "anthropic"}
            and result.finish_reason in SUCCESS_REASONS
            and result.usage_available
        )

    async def _finish(
        self,
        key: str,
        result: Completion,
        started: float,
        accept: Callable[[str], bool] | None = None,
        cache_policy: CompletionCachePolicy | None = None,
    ) -> Completion:
        result.latency_ms = int((time.monotonic() - started) * 1000)
        result.estimated_cost_usd = estimate_cost(self.settings, result)
        result.request_cost_usd = result.estimated_cost_usd
        # Validar antes de cachear: una respuesta que el llamador rechaza no se almacena, para que
        # un reintento con el mismo prompt vuelva a invocar al proveedor.
        if (
            self._cacheable(result)
            and (cache_policy is None or cache_policy.allow_write())
            and self._accepted(accept, result.text)
        ):
            await self.cache.set(key, {**result.model_dump(), "sent_payload": result.sent_payload})
        logger.info(
            "llm_completed",
            provider=result.provider,
            model=result.model,
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
            cost_usd=result.request_cost_usd,
            latency_ms=result.latency_ms,
            finish_reason=result.finish_reason,
            cache_hit=False,
        )
        return result

    async def complete(
        self,
        system: str,
        user: "str | list[dict[str, str]]",
        model: str,
        max_tokens: int | None,
        thinking_budget: int | None,
        allow_fallback: bool,
        call: Callable[[str, str], Awaitable[Completion]],
        accept: Callable[[str], bool] | None = None,
        store: bool | None = None,
    ) -> Completion:
        targets = list(self.targets(model, allow_fallback))
        self._ensure_target(*targets[0])
        policy = completion_cache_policy.get()
        key = self.key(
            system, user, model, max_tokens, thinking_budget, allow_fallback, store,
            cache_scope=policy.scope if policy else None,
        )
        cached = await self._cached(key, accept)
        if cached is not None:
            return cached
        started = time.monotonic()
        for index, (provider, target_model) in enumerate(targets):
            try:
                if index:
                    self._ensure_target(provider, target_model)  # fallback alcanzado por un fallo transitorio
                result = await call(provider, target_model)
                result.provider = provider
                return await self._finish(key, result, started, accept, policy)
            except ProviderFailure as exc:
                if not exc.retryable or index == len(targets) - 1:
                    raise
                logger.warning("llm_fallback", provider=provider, model=target_model)
        raise RuntimeError("No provider configured")

    async def stream(
        self,
        system: str,
        user: str,
        model: str,
        max_tokens: int | None,
        thinking_budget: int | None,
        allow_fallback: bool,
        result: Completion,
        call: Callable[[str, str, Completion], AsyncIterator[str]],
    ) -> AsyncIterator[str]:
        targets = list(self.targets(model, allow_fallback))
        self._ensure_target(*targets[0])
        key = self.key(system, user, model, max_tokens, thinking_budget, allow_fallback)
        cached = await self._cached(key)
        if cached is not None:
            result.__dict__.update(cached.__dict__)
            yield result.text
            return
        started = time.monotonic()
        for index, (provider, target_model) in enumerate(targets):
            attempt = Completion(provider=provider, model=target_model, usage_available=False)
            chunks: list[str] = []
            try:
                if index:
                    self._ensure_target(provider, target_model)  # fallback alcanzado por un fallo transitorio
                async with aclosing(call(provider, target_model, attempt)) as source:
                    async for chunk in source:
                        chunks.append(chunk)
                        yield chunk
                attempt.text = "".join(chunks)
                if not attempt.text.strip():
                    raise ProviderFailure(502, "LLM returned an empty response")
                await self._finish(key, attempt, started)
                result.__dict__.update(attempt.__dict__)
                return
            except ProviderFailure as exc:
                if chunks or not exc.retryable or index == len(targets) - 1:
                    raise
                logger.warning("llm_fallback", provider=provider, model=target_model)
