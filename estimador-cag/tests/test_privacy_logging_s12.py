"""Privacy of the Session 12 logs (task 9.4). Every test first PROVES that the expected event was captured, then checks that
it carries no credentials, transcript, component names, tool arguments, raw provider bodies or retrieved content.

`structlog.testing.capture_logs` is used (see `tests/_logcheck.py`): a `capsys` check can be vacuous depending on order.
"""

import json

import pytest
from fastapi import HTTPException

from app.generation.agentic.tool_dispatcher import ToolDispatcher
from tests._adaptive import (
    COMPLEX_CLASSIFICATION,
    TRANSCRIPT,
    ClassifierGenerator,
    Harness,
    agent_harness,
    rag_harness,
)
from tests._agent_fakes import FakeReferenceSearcher, function_call_item
from tests._agent_scope import BACKEND
from tests._grounded import failing_retriever
from tests._logcheck import assert_no_leak, capture_logs, require_event

PROVIDER_BODY = "RAW-PROVIDER-BODY-do-not-log"
API_KEY = "sk-test"  # the key the offline settings carry
REFERENCE_TEXT = "Component: Auth service"  # content of a retrieved chunk
SECRETS = (
    TRANSCRIPT,
    API_KEY,
    PROVIDER_BODY,
    BACKEND,
    "Mobile application",
    REFERENCE_TEXT,
    "owner-authorization-test",
)


async def test_a_successful_agent_run_logs_counts_and_ids_but_no_content():
    h = agent_harness()
    with capture_logs() as logs:
        await h.conductor.run(TRANSCRIPT, project=True)
    done = require_event(logs, "estimate_strategy_completed")
    require_event(logs, "complexity_classification_completed")
    require_event(logs, "agent_run_finished")
    assert done["strategy"] == "agent" and done["usage_by_stage"]
    assert_no_leak(logs, TRANSCRIPT, API_KEY, BACKEND, "Mobile application", REFERENCE_TEXT, "owner-authorization-test")


async def test_a_successful_rag_run_logs_no_content():
    h = rag_harness()
    with capture_logs() as logs:
        await h.conductor.run(TRANSCRIPT, project=True)
    require_event(logs, "estimate_strategy_completed")
    assert_no_leak(logs, TRANSCRIPT, API_KEY, "Pagos")  # `Pagos` is the module name of the scripted estimate


async def test_a_provider_failure_in_the_classifier_logs_the_kind_but_not_the_body():
    h = Harness(ClassifierGenerator(HTTPException(status_code=502, detail=PROVIDER_BODY)))
    with capture_logs() as logs, pytest.raises(HTTPException) as info:
        await h.conductor.run(TRANSCRIPT, project=False)
    failed = require_event(logs, "complexity_classification_failed")
    assert failed["kind"] == "provider_error"
    require_event(logs, "estimate_strategy_failed")
    assert_no_leak(logs, *SECRETS)
    assert PROVIDER_BODY not in str(info.value.detail) and info.value.detail == "Complexity classification failed"


async def test_a_missing_authorization_failure_logs_no_reference_to_the_authorization_value_or_the_text():
    h = agent_harness(authorization=None)
    with capture_logs() as logs, pytest.raises(HTTPException) as info:
        await h.conductor.run(TRANSCRIPT, project=False)
    failed = require_event(logs, "estimate_strategy_failed")
    assert failed["kind"] == "stateful_authorization_missing"
    assert_no_leak(logs, *SECRETS)
    assert info.value.detail == "Adaptive estimation failed" and "stateful" not in info.value.detail


async def test_a_retrieval_failure_never_reaches_a_public_error_nor_the_log_body():
    h = rag_harness(retriever=failing_retriever())
    with capture_logs() as logs, pytest.raises(HTTPException) as info:
        await h.conductor.run(TRANSCRIPT, project=False)
    failed = require_event(logs, "estimate_strategy_failed")
    assert failed["kind"] == "rag_failed"
    assert_no_leak(logs, TRANSCRIPT, "sk-provider-secret-detail")
    assert "sk-provider-secret-detail" not in str(info.value.detail)


async def test_the_dispatcher_logs_the_tool_and_error_type_but_not_arguments_or_the_exception_text():
    secret_query = "TOP-SECRET-QUERY-TEXT"
    d = ToolDispatcher(FakeReferenceSearcher([RuntimeError("SECRET-EXCEPTION-TEXT")]))
    call = function_call_item(
        "search_budgets",
        json.dumps(
            {"query": secret_query, "component_name": None, "component_type": None, "date_range": None, "sectors": None}
        ),
    )

    class Call:
        call_id, name, arguments = "call_1", call["name"], call["arguments"]

    with capture_logs() as logs:
        outcome = await d.dispatch(Call())
    event = require_event(logs, "agent_tool_failed")
    assert event["tool"] == "search_budgets" and event["error_type"] == "RuntimeError"
    assert_no_leak(logs, secret_query, "SECRET-EXCEPTION-TEXT")
    # the observation returned to the model is generic too
    assert outcome.error_kind == "internal" and "SECRET" not in outcome.output and secret_query not in outcome.output


async def test_a_cache_hit_and_a_legacy_request_log_no_content():
    from tests.test_adaptive_integration import PROMPT_VERSION, pipeline, request

    h = agent_harness()
    pipe, *_ = pipeline(h)
    await pipe.run(request(), PROMPT_VERSION)
    with capture_logs() as logs:
        await pipe.run(request(), PROMPT_VERSION)
        await pipe.run(
            request(description="Too short for the adaptive path, but long enough to be a request."), PROMPT_VERSION
        )
    events = [e for e in logs if e["event"] == "estimate_strategy_completed"]
    assert {e.get("cache_layer") for e in events if e.get("cache_hit")} == {"exact"}
    assert any(e.get("strategy") == "legacy_cag" for e in events)
    assert_no_leak(logs, TRANSCRIPT, API_KEY, "Too short for the adaptive path")


def test_the_helpers_fail_on_an_empty_capture_so_that_a_check_can_never_be_vacuous():
    with pytest.raises(AssertionError, match="vacuous"):
        require_event([], "estimate_strategy_completed")
    with pytest.raises(AssertionError, match="sensitive"):
        assert_no_leak([{"event": "x", "body": "SECRET"}], "SECRET")


async def test_the_classifier_prompt_and_the_transcript_are_not_in_the_classifier_failure_log():
    bad = ClassifierGenerator("not json", "still not json")
    h = Harness(bad)
    with capture_logs() as logs, pytest.raises(HTTPException):
        await h.conductor.run(TRANSCRIPT, project=False)
    failed = require_event(logs, "complexity_classification_failed")
    assert failed["kind"] == "invalid_output" and failed["attempts"] == 2
    assert_no_leak(logs, TRANSCRIPT, "still not json")
    assert COMPLEX_CLASSIFICATION["rationale"] not in repr(logs)
