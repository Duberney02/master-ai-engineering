"""Políticas comunes; los adaptadores SDK se inyectan y permanecen asíncronos."""

import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import aclosing

import structlog
from fastapi import HTTPException
from pydantic import BaseModel, Field, ValidationError

from app.config import Settings
from app.foundation.llm.cache import EstimationCache, make_key
from app.foundation.llm.pricing import resolve_price, token_cost_usd
from app.foundation.llm.runtime_config import provider_for_model

logger = structlog.get_logger(__name__)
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


def total_cost(values: list[float | None]) -> float | None:
    return None if any(v is None for v in values) else round(sum(values), 9)


def estimate_cost(settings: Settings, result: Completion) -> float | None:
    # Same resolver as the Responses API. Chat usage carries no cached-token count, so every input token is billed at
    # the full input price: never below the real cost, and nothing is counted twice.
    price = resolve_price(settings, result.model)
    if price is None or not result.usage_available:
        return None
    return token_cost_usd(price, result.input_tokens, result.output_tokens)


class LLMWrapper:
    def __init__(self, settings: Settings, cache: EstimationCache | None = None):
        self.settings = settings
        self.cache = cache or EstimationCache(settings)

    def targets(self, model: str, allow_fallback: bool):
        # El proveedor lo indica el modelo (un crítico de Anthropic puede convivir con un primario de OpenAI).
        yield provider_for_model(model, self.settings.llm_provider), model
        if allow_fallback and self.settings.fallback_provider:
            yield self.settings.fallback_provider, self.settings.fallback_model

    def key(
        self,
        system: str,
        user: "str | list[dict[str, str]]",
        model: str,
        max_tokens: int | None,
        thinking_budget: int | None,
        allow_fallback: bool,
    ) -> str:
        options = openai_request_options(self.settings) if self.settings.llm_provider == "openai" else {}
        payload: dict = {
            "system": system,
            "user": user,
            "targets": list(self.targets(model, allow_fallback)),
            "max_tokens": max_tokens,
            "thinking_budget": thinking_budget,
            # 0,3 por defecto (clave histórica); None si se omite o si el proveedor no es OpenAI.
            "temperature": options.get("temperature"),
        }
        if "reasoning_effort" in options:  # solo si está configurado: la clave por defecto no cambia
            payload["reasoning_effort"] = options["reasoning_effort"]
        return make_key(**payload)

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
    ) -> Completion:
        result.latency_ms = int((time.monotonic() - started) * 1000)
        result.estimated_cost_usd = estimate_cost(self.settings, result)
        result.request_cost_usd = result.estimated_cost_usd
        # Validar antes de cachear: una respuesta que el llamador rechaza no se almacena, para que
        # un reintento con el mismo prompt vuelva a invocar al proveedor.
        if self._cacheable(result) and self._accepted(accept, result.text):
            await self.cache.set(key, result.model_dump())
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
    ) -> Completion:
        key = self.key(system, user, model, max_tokens, thinking_budget, allow_fallback)
        cached = await self._cached(key, accept)
        if cached is not None:
            return cached
        started = time.monotonic()
        targets = list(self.targets(model, allow_fallback))
        for index, (provider, target_model) in enumerate(targets):
            try:
                result = await call(provider, target_model)
                result.provider = provider
                return await self._finish(key, result, started, accept)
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
        key = self.key(system, user, model, max_tokens, thinking_budget, allow_fallback)
        cached = await self._cached(key)
        if cached is not None:
            result.__dict__.update(cached.__dict__)
            yield result.text
            return
        started = time.monotonic()
        targets = list(self.targets(model, allow_fallback))
        for index, (provider, target_model) in enumerate(targets):
            attempt = Completion(provider=provider, model=target_model, usage_available=False)
            chunks: list[str] = []
            try:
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
