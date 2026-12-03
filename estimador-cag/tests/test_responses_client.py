"""Responses API client (Session 12, group 3). Offline: fakes check contracts, not model quality or availability."""

import asyncio
import json

import httpx
import openai
import pytest
from fastapi import HTTPException

from app.config import Settings
from app.foundation.llm.responses import (
    ResponsesClient,
    ResponsesRequestError,
    build_request,
    function_call_output,
    function_tool,
    json_schema_format,
)
from app.foundation.llm.wrapper import ProviderFailure
from tests._agent_fakes import (
    FakeResponsesClient,
    HangingResponsesClient,
    function_call_item,
    make_response,
    message_item,
    reasoning_item,
)

PRICES = {"gpt-5": {"input": 1.25, "cached_input": 0.125, "output": 10.0}}
SEARCH_TOOL = function_tool(
    "search_budgets",
    "Search historical budgets.",
    {
        "type": "object",
        "properties": {"query": {"type": "string"}},
        "required": ["query"],
        "additionalProperties": False,
    },
)


def _settings(**kw) -> Settings:
    kw.setdefault("model_prices", PRICES)
    return Settings(llm_provider="openai", openai_api_key="sk-test", _env_file=None, **kw)


def _client(fake) -> ResponsesClient:
    return ResponsesClient(_settings(), client=fake)


# --- request building -----------------------------------------------------------------------------------------


def test_build_request_with_tools_chaining_and_explicit_reasoning():
    request = build_request(
        model="gpt-5",
        input=[function_call_output("call_1", '{"ok": true}')],
        instructions="Estimate.",
        tools=[SEARCH_TOOL],
        previous_response_id="resp_0",
        store=True,
        reasoning_effort="high",
        reasoning_summary="auto",
        max_output_tokens=16_000,
    )
    assert request["model"] == "gpt-5" and request["previous_response_id"] == "resp_0" and request["store"] is True
    assert request["reasoning"] == {"effort": "high", "summary": "auto"}
    assert request["parallel_tool_calls"] is False
    assert request["tools"][0]["strict"] is True and request["tools"][0]["type"] == "function"
    assert request["max_output_tokens"] == 16_000
    assert request["input"] == [{"type": "function_call_output", "call_id": "call_1", "output": '{"ok": true}'}]
    assert request["instructions"] == "Estimate."


def test_store_defaults_to_false_and_optional_fields_are_omitted():
    request = build_request(model="gpt-5", input="hello")
    assert request["store"] is False
    assert not {
        "previous_response_id",
        "tools",
        "parallel_tool_calls",
        "max_output_tokens",
        "text",
        "instructions",
    } & set(request)
    assert request["reasoning"] == {"effort": "medium", "summary": "auto"}


def test_summary_can_be_left_out_explicitly():
    assert build_request(model="gpt-5", input="x", reasoning_summary=None)["reasoning"] == {"effort": "medium"}


def test_previous_response_id_requires_store():
    with pytest.raises(ResponsesRequestError, match="store=True"):
        build_request(model="gpt-5", input="x", previous_response_id="resp_0", store=False)


@pytest.mark.parametrize("override", [{"model": ""}, {"max_output_tokens": 0}])
def test_invalid_requests_are_rejected(override):
    with pytest.raises(ResponsesRequestError):
        build_request(**{"model": "gpt-5", "input": "x", **override})


def test_structured_output_format_is_strict_json_schema():
    schema = {
        "type": "object",
        "properties": {"a": {"type": "string"}},
        "required": ["a"],
        "additionalProperties": False,
    }
    request = build_request(model="gpt-5", input="x", text_format=json_schema_format("answer", schema))
    assert request["text"] == {"format": {"type": "json_schema", "name": "answer", "schema": schema, "strict": True}}


async def test_rejected_request_never_reaches_the_provider():
    fake = FakeResponsesClient()
    with pytest.raises(ResponsesRequestError):
        await _client(fake).create(model="gpt-5", input="x", previous_response_id="resp_0")
    assert fake.requests == []


# --- extraction -----------------------------------------------------------------------------------------------


async def test_function_call_reasoning_summary_and_usage_are_extracted():
    response = make_response(
        [
            reasoning_item("rs_1", ["Plan: search backend first."]),
            function_call_item("search_budgets", '{"query": "backend"}', call_id="call_9"),
        ],
        response_id="resp_7",
        input_tokens=10_000,
        output_tokens=1_000,
        cached_tokens=2_000,
        reasoning_tokens=600,
    )
    fake = FakeResponsesClient([response])
    result = await _client(fake).create(model="gpt-5", input="go", tools=[SEARCH_TOOL], store=True)
    assert result.response_id == "resp_7" and result.completed and result.model == "gpt-5"
    assert [(c.call_id, c.name, c.arguments) for c in result.function_calls] == [
        ("call_9", "search_budgets", '{"query": "backend"}')
    ]
    assert json.loads(result.function_calls[0].arguments) == {"query": "backend"}
    assert result.reasoning_summaries == ("Plan: search backend first.",) and result.reasoning_summary_available
    assert (result.usage.input_tokens, result.usage.output_tokens) == (10_000, 1_000)
    assert (result.usage.cached_tokens, result.usage.reasoning_tokens) == (2_000, 600)
    assert result.usage.total_tokens == 11_000  # reasoning and cached tokens are not added again
    assert result.cost_usd == pytest.approx(0.02025)
    assert result.store is True and result.text == ""
    assert [item["type"] for item in result.output_items] == ["reasoning", "function_call"]


async def test_final_text_is_extracted_without_function_calls():
    fake = FakeResponsesClient([make_response([message_item('{"summary": "done"}')])])
    result = await _client(fake).create(model="gpt-5", input="go")
    assert result.text == '{"summary": "done"}' and result.function_calls == ()


async def test_absent_summary_is_not_fabricated():
    fake = FakeResponsesClient([make_response([reasoning_item("rs_1", []), message_item("ok")])])
    result = await _client(fake).create(model="gpt-5", input="go")
    assert result.reasoning_summaries == () and result.reasoning_summary_available is False


async def test_without_reasoning_items_there_is_no_summary_either():
    fake = FakeResponsesClient([make_response([message_item("ok")])])
    result = await _client(fake).create(model="gpt-5", input="go")
    assert result.reasoning_summaries == ()


async def test_refusal_is_reported_without_text():
    fake = FakeResponsesClient([make_response([message_item(refusal="I cannot help with that.")])])
    result = await _client(fake).create(model="gpt-5", input="go")
    assert result.refusal == "I cannot help with that." and result.text == ""


async def test_incomplete_response_reports_the_reason():
    response = make_response(
        [reasoning_item("rs_1", [])], status="incomplete", incomplete_reason="max_output_tokens", output_tokens=16_000
    )
    result = await _client(FakeResponsesClient([response])).create(model="gpt-5", input="go", max_output_tokens=16_000)
    assert result.status == "incomplete" and result.incomplete_reason == "max_output_tokens"
    assert not result.completed and result.usage.output_tokens == 16_000  # an incomplete call is still billed


async def test_failed_response_is_a_sanitized_error():
    fake = FakeResponsesClient([make_response([], status="failed")])
    with pytest.raises(ProviderFailure) as info:
        await _client(fake).create(model="gpt-5", input="go")
    assert info.value.status_code == 502 and info.value.detail == "LLM provider error"


async def test_missing_usage_gives_unknown_cost_not_zero():
    fake = FakeResponsesClient([make_response([message_item("ok")], input_tokens=None)])
    result = await _client(fake).create(model="gpt-5", input="go")
    assert result.usage.available is False and result.cost_usd is None


async def test_cost_is_unknown_for_a_model_without_price_and_snapshots_use_the_returned_model():
    unpriced = make_response([message_item("ok")], model="gpt-5-mini")
    assert (await _client(FakeResponsesClient([unpriced])).create(model="gpt-5-mini", input="x")).cost_usd is None
    snapshot = make_response([message_item("ok")], model="gpt-5-2025-08-07", input_tokens=1000, output_tokens=0)
    settings = _settings(model_prices={**PRICES, "gpt-5-2025-08-07": {"input": 2.0, "output": 10.0}})
    result = await ResponsesClient(settings, client=FakeResponsesClient([snapshot])).create(model="gpt-5", input="x")
    assert result.model == "gpt-5-2025-08-07" and result.cost_usd == pytest.approx(0.002)


# --- chaining --------------------------------------------------------------------------------------------------


async def test_chained_calls_send_previous_response_id_and_only_new_items():
    first = make_response([function_call_item("search_budgets", "{}", call_id="call_1")], response_id="resp_1")
    second = make_response([message_item("done")], response_id="resp_2")
    fake = FakeResponsesClient([first, second])
    client = _client(fake)
    one = await client.create(model="gpt-5", input="transcript", tools=[SEARCH_TOOL], store=True)
    await client.create(
        model="gpt-5",
        input=[function_call_output(one.function_calls[0].call_id, "[]")],
        tools=[SEARCH_TOOL],
        previous_response_id=one.response_id,
        store=True,
    )
    assert "previous_response_id" not in fake.requests[0]
    assert fake.requests[1]["previous_response_id"] == "resp_1"
    assert fake.requests[1]["input"] == [{"type": "function_call_output", "call_id": "call_1", "output": "[]"}]


# --- errors, timeout, cancellation -----------------------------------------------------------------------------


def _http_error(cls, status):
    request = httpx.Request("POST", "https://api.openai.com/v1/responses")
    return cls("secret provider body sk-live-123", response=httpx.Response(status, request=request), body=None)


@pytest.mark.parametrize(
    ("error", "status", "detail"),
    [
        (_http_error(openai.AuthenticationError, 401), 502, "LLM authentication failed"),
        (_http_error(openai.RateLimitError, 429), 429, "LLM provider rate limit reached"),
        (_http_error(openai.BadRequestError, 400), 400, "LLM provider rejected the request (check model and options)"),
        (_http_error(openai.InternalServerError, 500), 502, "LLM provider error"),
        (openai.APITimeoutError(request=httpx.Request("POST", "https://x")), 504, "LLM request timed out"),
        (openai.APIConnectionError(request=httpx.Request("POST", "https://x")), 502, "LLM provider error"),
        (RuntimeError("boom"), 502, "LLM provider error"),
    ],
)
async def test_sdk_errors_are_sanitized(error, status, detail):
    with pytest.raises(HTTPException) as info:
        await _client(FakeResponsesClient([error])).create(model="gpt-5", input="go")
    assert info.value.status_code == status and info.value.detail == detail
    assert "sk-live" not in str(info.value.detail) and "secret" not in str(info.value.detail)


async def test_retryable_flag_follows_the_existing_mapping():
    with pytest.raises(ProviderFailure) as info:
        await _client(FakeResponsesClient([_http_error(openai.RateLimitError, 429)])).create(model="gpt-5", input="go")
    assert info.value.retryable is True


async def test_total_deadline_gives_a_sanitized_504_and_is_sent_to_the_sdk():
    fake = HangingResponsesClient()
    with pytest.raises(ProviderFailure) as info:
        await _client(fake).create(model="gpt-5", input="go", timeout_seconds=0.05)
    assert info.value.status_code == 504 and info.value.retryable is True
    assert fake.requests[0]["timeout"] == 0.05


async def test_cancellation_propagates_and_stops_the_call():
    fake = HangingResponsesClient()
    task = asyncio.create_task(_client(fake).create(model="gpt-5", input="go"))
    await asyncio.wait_for(fake.started.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert fake.cancelled and len(fake.requests) == 1


async def test_owned_client_is_closed_and_injected_client_is_not():
    fake = FakeResponsesClient()
    await _client(fake).aclose()
    assert fake.closed is False  # injected: the caller owns it
    owned = ResponsesClient(_settings())
    closed = []

    async def _close():
        closed.append(True)

    owned._client.close = _close  # type: ignore[method-assign]
    async with owned:
        pass
    assert closed == [True]


def test_default_client_does_not_retry_billable_calls():
    assert ResponsesClient(_settings())._client.max_retries == 0


# --- fakes and existing client ---------------------------------------------------------------------------------


def test_fake_responses_are_real_sdk_models():
    from openai.types.responses import Response, ResponseFunctionToolCall, ResponseReasoningItem

    response = make_response([reasoning_item(), function_call_item("search_budgets", "{}")])
    assert isinstance(response, Response)
    assert isinstance(response.output[0], ResponseReasoningItem)
    assert isinstance(response.output[1], ResponseFunctionToolCall)


async def test_fake_without_script_fails_loudly():
    with pytest.raises(AssertionError, match="no scripted response"):
        await FakeResponsesClient().create(model="gpt-5")


async def test_content_is_not_logged():
    from tests._logcheck import assert_no_leak, capture_logs, require_event

    fake = FakeResponsesClient([make_response([message_item("ok")])])
    with capture_logs() as logs:
        await _client(fake).create(model="gpt-5", input="CONFIDENTIAL TRANSCRIPT TEXT")
    require_event(logs, "responses_call_completed")  # the capture is not empty: the absence below means something
    assert_no_leak(logs, "CONFIDENTIAL", "sk-test")


def test_privacy_check_negative_control_a_deliberate_leak_and_an_empty_capture_both_fail():
    import structlog

    from tests._logcheck import assert_no_leak, capture_logs, require_event

    with capture_logs() as logs:
        structlog.get_logger("negative-control").info("responses_call_completed", leaked="CONFIDENTIAL TRANSCRIPT TEXT")
    with pytest.raises(AssertionError, match="sensitive content"):
        assert_no_leak(logs, "CONFIDENTIAL")
    with capture_logs() as nothing:
        pass
    with pytest.raises(AssertionError, match="vacuous"):
        require_event(nothing, "responses_call_completed")


def test_chat_completions_client_is_untouched():
    import app.foundation.llm.service as service

    assert hasattr(service, "_call_openai") and hasattr(service, "_raise_provider_http_error")
