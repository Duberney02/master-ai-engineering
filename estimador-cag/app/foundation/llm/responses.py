"""Reusable client for the OpenAI Responses API (Session 12).

Scope: one billable call per `ResponsesClient.create`. It builds the request, extracts what the API returned (text,
function calls, reasoning summaries, usage, refusals, incomplete reasons), prices the call and maps SDK failures to the
sanitized errors the rest of the service already uses. It does NOT contain the agent loop (that belongs to
`generation/agentic`) and it is not a multi-provider abstraction: it only speaks OpenAI.

Privacy: `store` defaults to False. `previous_response_id` needs the provider to retain the previous response, so it
is rejected unless `store=True`; retaining data at the provider is limited to authorized academic or synthetic data.
Transcript content is never logged here.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

import structlog
from openai import AsyncOpenAI

from app.config import ModelPrice, Settings
from app.foundation.llm import lifecycle
from app.foundation.llm.pricing import resolve_price, token_cost_usd
from app.foundation.llm.service import _OPENAI_ERRORS, _close, _raise_provider_http_error
from app.foundation.llm.wrapper import ProviderFailure

logger = structlog.get_logger(__name__)

ReasoningEffort = Literal["minimal", "low", "medium", "high"]
ReasoningSummary = Literal["auto", "concise", "detailed"]


class ResponsesRequestError(ValueError):
    """The request is inconsistent and was rejected before calling the provider."""


@dataclass(frozen=True)
class FunctionCall:
    """A native function call requested by the model."""

    call_id: str
    name: str
    arguments: str


@dataclass(frozen=True)
class ResponsesUsage:
    """Token usage of one response.

    `output_tokens` already includes `reasoning_tokens` and `input_tokens` already includes `cached_tokens`: both are
    informational subsets and must never be added a second time.
    """

    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    reasoning_tokens: int = 0
    available: bool = True

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


@dataclass(frozen=True)
class ResponsesResult:
    response_id: str
    model: str
    status: str
    text: str
    function_calls: tuple[FunctionCall, ...]
    reasoning_summaries: tuple[str, ...]
    usage: ResponsesUsage
    cost_usd: float | None
    incomplete_reason: str | None
    refusal: str | None
    store: bool
    latency_ms: int
    # Output items as plain dicts, in order, so a caller can inspect what the provider returned.
    output_items: tuple[dict, ...] = field(default=(), repr=False)

    @property
    def reasoning_summary_available(self) -> bool:
        return bool(self.reasoning_summaries)

    @property
    def completed(self) -> bool:
        return self.status == "completed"


def function_tool(name: str, description: str, parameters: dict) -> dict:
    """Native strict function tool; the schema must already follow strict mode (flat, closed, all required)."""
    return {"type": "function", "name": name, "description": description, "parameters": parameters, "strict": True}


def json_schema_format(name: str, schema: dict) -> dict:
    """`text` parameter for Structured Outputs with a strict JSON schema."""
    return {"format": {"type": "json_schema", "name": name, "schema": schema, "strict": True}}


def function_call_output(call_id: str, output: str) -> dict:
    """Input item that returns a tool result to the model with the same `call_id`."""
    return {"type": "function_call_output", "call_id": call_id, "output": output}


def build_request(
    *,
    model: str,
    input: str | Sequence[dict],
    instructions: str | None = None,
    tools: Sequence[dict] | None = None,
    parallel_tool_calls: bool = False,
    previous_response_id: str | None = None,
    store: bool = False,
    reasoning_effort: ReasoningEffort = "medium",
    reasoning_summary: ReasoningSummary | None = "auto",
    max_output_tokens: int | None = None,
    text_format: dict | None = None,
    include: Sequence[str] | None = None,
) -> dict:
    """Pure builder of the keyword arguments for `responses.create` (no timeout: the client owns it).

    `include` is additive: omitted (the default) the payload is exactly the historical one. Session 13 – Refined asks
    for `reasoning.encrypted_content` with `store=False` to carry the context of a continuation locally.
    """
    if not model:
        raise ResponsesRequestError("model is required")
    if previous_response_id and not store:
        raise ResponsesRequestError("previous_response_id requires store=True")
    if max_output_tokens is not None and max_output_tokens < 1:
        raise ResponsesRequestError("max_output_tokens must be positive")
    reasoning: dict[str, Any] = {"effort": reasoning_effort}
    if reasoning_summary:
        reasoning["summary"] = reasoning_summary
    request: dict[str, Any] = {
        "model": model,
        "input": input if isinstance(input, str) else list(input),
        "reasoning": reasoning,
        "store": store,
    }
    if instructions:
        request["instructions"] = instructions
    if tools:
        request["tools"] = list(tools)
        request["parallel_tool_calls"] = parallel_tool_calls
    if previous_response_id:
        request["previous_response_id"] = previous_response_id
    if max_output_tokens is not None:
        request["max_output_tokens"] = max_output_tokens
    if text_format is not None:
        request["text"] = text_format
    if include:
        request["include"] = list(include)
    return request


def _price_for(settings: Settings, model: str | None, requested_model: str | None = None) -> ModelPrice | None:
    """Price of the model the provider REPORTED; the requested name is used only when none was reported. An unlisted
    snapshot is never priced as its alias (see `foundation.llm.pricing`)."""
    return resolve_price(settings, model or requested_model)


def response_cost_usd(price: ModelPrice | None, usage: ResponsesUsage) -> float | None:
    """`(input - cached)*p_in + cached*p_cached + output*p_out`, per million tokens.

    Reasoning tokens are already inside `output_tokens` and are not charged again. Without `cached_input`, cached
    tokens are billed at the input price (no discount assumed). Unknown price or usage gives None, never 0.
    """
    if price is None or not usage.available:
        return None
    return token_cost_usd(price, usage.input_tokens, usage.output_tokens, usage.cached_tokens)


def _get(obj: Any, name: str, default: Any = None) -> Any:
    return obj.get(name, default) if isinstance(obj, dict) else getattr(obj, name, default)


def _int(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _extract_usage(response: Any) -> ResponsesUsage:
    usage = _get(response, "usage")
    if usage is None:
        return ResponsesUsage(available=False)
    return ResponsesUsage(
        input_tokens=_int(_get(usage, "input_tokens")),
        output_tokens=_int(_get(usage, "output_tokens")),
        cached_tokens=_int(_get(_get(usage, "input_tokens_details"), "cached_tokens")),
        reasoning_tokens=_int(_get(_get(usage, "output_tokens_details"), "reasoning_tokens")),
    )


def _dump(item: Any) -> dict:
    dump = getattr(item, "model_dump", None)
    return dump(mode="json", exclude_none=True) if dump else dict(item)


def parse_response(response: Any, *, settings: Settings, requested_model: str, store: bool, latency_ms: int):
    """Extract a `ResponsesResult` from an SDK response (or a structurally identical object).

    Reasoning summaries are returned only when the API sent them; nothing is invented.
    """
    status = _get(response, "status") or "completed"
    if status == "failed":
        logger.error("responses_call_failed", model=requested_model, status=status)
        raise ProviderFailure(502, "LLM provider error")
    texts: list[str] = []
    calls: list[FunctionCall] = []
    summaries: list[str] = []
    refusals: list[str] = []
    for item in _get(response, "output") or []:
        kind = _get(item, "type")
        if kind == "function_call":
            calls.append(
                FunctionCall(
                    call_id=str(_get(item, "call_id", "")),
                    name=str(_get(item, "name", "")),
                    arguments=str(_get(item, "arguments", "") or ""),
                )
            )
        elif kind == "reasoning":
            for part in _get(item, "summary") or []:
                part_text = _get(part, "text")
                if isinstance(part_text, str) and part_text.strip():
                    summaries.append(part_text)
        elif kind == "message":
            for part in _get(item, "content") or []:
                part_kind = _get(part, "type")
                if part_kind == "output_text" and isinstance(_get(part, "text"), str):
                    texts.append(_get(part, "text"))
                elif part_kind == "refusal" and isinstance(_get(part, "refusal"), str):
                    refusals.append(_get(part, "refusal"))
    usage = _extract_usage(response)
    model = _get(response, "model") or requested_model
    incomplete = _get(_get(response, "incomplete_details"), "reason") if status == "incomplete" else None
    return ResponsesResult(
        response_id=str(_get(response, "id", "")),
        model=model,
        status=status,
        text="".join(texts).strip(),
        function_calls=tuple(calls),
        reasoning_summaries=tuple(summaries),
        usage=usage,
        cost_usd=response_cost_usd(_price_for(settings, model, requested_model), usage),
        incomplete_reason=(incomplete or "unknown") if status == "incomplete" else None,
        refusal=" ".join(refusals) or None,
        store=store,
        latency_ms=latency_ms,
        output_items=tuple(_dump(item) for item in _get(response, "output") or []),
    )


class ResponsesClient:
    """One asynchronous OpenAI client shared by the calls of a run.

    `max_retries` defaults to 0: the agent's call, token and cost limits assume that each `create` is one billable
    call, and an SDK retry could bill a request twice. A caller that wants retries decides it explicitly.
    A client injected by the caller (tests) is not closed here.

    `supports_local_continuation`: this adapter forwards `include` and the full list of input items unchanged, so a
    caller can continue a run with `store=False` and without `previous_response_id` (Session 13 – Refined). An adapter
    without this attribute set to True is treated as incompatible and receives no call in that mode. It describes the
    ADAPTER only: each destination model also needs positive support in the F10 registry (`lifecycle.supports`).
    """

    supports_local_continuation = True

    def __init__(self, settings: Settings, *, client: Any | None = None, max_retries: int = 0):
        self._settings = settings
        self._owns_client = client is None
        if client is None:
            client = AsyncOpenAI(api_key=settings.openai_api_key, timeout=settings.llm_timeout, max_retries=max_retries)
        self._client = client

    async def __aenter__(self) -> ResponsesClient:
        return self

    async def __aexit__(self, *exc_info) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._owns_client:
            await _close(self._client)

    async def create(self, *, timeout_seconds: float | None = None, **request: Any) -> ResponsesResult:
        """Build the request (see `build_request`), call the API once and return the parsed result.

        `timeout_seconds` is a TOTAL deadline for the call (enforced with `asyncio.timeout`, because the SDK timeout
        is per phase) and is also sent as the SDK request timeout; exceeding it gives a sanitized 504.
        Cancellation propagates untouched (`asyncio.CancelledError`).
        """
        payload = build_request(**request)
        # Modelo retirado o incompatible con Responses: error saneado antes de llamar al proveedor.
        params = {**payload, "reasoning_effort": (payload.get("reasoning") or {}).get("effort")}
        lifecycle.ensure_usable("openai", payload["model"], "responses", params)
        if timeout_seconds is not None:
            # Also the SDK per-request timeout: a long reasoning call must not hit the shorter client default.
            payload["timeout"] = timeout_seconds
        started = time.monotonic()
        try:
            async with asyncio.timeout(timeout_seconds):
                response = await self._client.responses.create(**payload)
        except TimeoutError:
            logger.error("llm_timeout", provider="OpenAI", endpoint="responses")
            raise ProviderFailure(504, "LLM request timed out", retryable=True) from None
        except asyncio.CancelledError:
            logger.info("responses_call_cancelled", model=payload["model"])
            raise
        except Exception as exc:
            _raise_provider_http_error("OpenAI", exc, _OPENAI_ERRORS)
        latency_ms = int((time.monotonic() - started) * 1000)
        result = parse_response(
            response,
            settings=self._settings,
            requested_model=payload["model"],
            store=payload["store"],
            latency_ms=latency_ms,
        )
        logger.info(
            "responses_call_completed",
            model=result.model,
            status=result.status,
            incomplete_reason=result.incomplete_reason,
            input_tokens=result.usage.input_tokens,
            output_tokens=result.usage.output_tokens,
            cached_tokens=result.usage.cached_tokens,
            reasoning_tokens=result.usage.reasoning_tokens,
            cost_usd=result.cost_usd,
            function_calls=len(result.function_calls),
            reasoning_summary_available=result.reasoning_summary_available,
            store=result.store,
            latency_ms=latency_ms,
        )
        return result
