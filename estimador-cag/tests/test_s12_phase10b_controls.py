"""Offline controls of phase 10B: the structured-output probe (10.1) and the 10.7 router campaign. Fakes only."""

import json
from types import SimpleNamespace

import pytest

from app.foundation.llm.campaign import BudgetExceeded, CampaignRefused
from app.generation.agentic.complexity_router import ComplexityClassificationError
from tests._agent_fakes import FakeResponsesClient, make_response, message_item
from tests.test_s12_campaign import entry, ledger, load_script, run, settings

GOOD = json.dumps({"component": "Backend API", "estimable": True})


def probe_ledger(tmp_path, charge=0.00958):
    led = ledger(tmp_path, budgets={"10.1": 0.10}, total=0.65)
    led.record(entry("10.1", charge))
    return led


def probe_response(text=GOOD, **kw):
    return make_response([message_item(text)], model="gpt-5-mini-2025-08-07", **kw)


def run_probe(tmp_path, script, led=None):
    module = load_script()
    fake = FakeResponsesClient(script)
    out = run(module.activity_structured_probe(fake, settings(), led or probe_ledger(tmp_path)))
    return out, fake


def test_the_structured_probe_makes_one_strict_call_and_confirms_only_a_complete_valid_answer(tmp_path):
    out, fake = run_probe(tmp_path, [probe_response()])
    assert len(fake.requests) == 1 and out["calls_made"] == 1
    request = fake.requests[0]
    assert request["store"] is False and "temperature" not in request
    assert request["text"]["format"]["type"] == "json_schema" and request["text"]["format"]["strict"] is True
    assert request["max_output_tokens"] == 1500 and request["model"] == "gpt-5-mini"
    assert out["verdict"]["structured_outputs_confirmed"] is True
    assert "nothing is inferred for gpt-5" in out["verdict"]["scope"]
    assert out["snapshot"] == "gpt-5-mini-2025-08-07" and out["worst_case_usd"] <= 0.05


@pytest.mark.parametrize(
    "response",
    [
        make_response([message_item(refusal="no")], model="gpt-5-mini"),
        make_response(
            [message_item(GOOD)], model="gpt-5-mini", status="incomplete", incomplete_reason="max_output_tokens"
        ),
        make_response([message_item("not json")], model="gpt-5-mini"),
        make_response([message_item('{"component": "x"}')], model="gpt-5-mini"),
        make_response([message_item('{"component": "x", "estimable": true, "extra": 1}')], model="gpt-5-mini"),
    ],
)
def test_a_refusal_truncation_or_schema_mismatch_does_not_confirm_support(tmp_path, response):
    out, fake = run_probe(tmp_path, [response])
    assert len(fake.requests) == 1
    assert out["verdict"]["structured_outputs_confirmed"] is False


def test_a_provider_error_is_one_call_without_retry_and_not_a_confirmation(tmp_path):
    out, fake = run_probe(tmp_path, [RuntimeError("boom"), probe_response()])
    assert len(fake.requests) == 1 and out["error"] and out["verdict"]["structured_outputs_confirmed"] is False


def test_the_probe_never_calls_when_the_10_1_balance_cannot_cover_its_worst_case(tmp_path):
    module = load_script()
    fake = FakeResponsesClient([probe_response()])
    with pytest.raises(BudgetExceeded):
        run(module.activity_structured_probe(fake, settings(), probe_ledger(tmp_path, charge=0.099)))
    assert fake.requests == []


def preflight_router(model="gpt-5-mini"):
    return SimpleNamespace(
        prompt_identity=(model, "v1", "sha"),
        request_messages=lambda t: [{"role": "system", "content": "s" * 3000}, {"role": "user", "content": t}],
    )


def router_settings(**kw):
    values = {"llm_retries": 0, "llm_send_temperature": False, "complexity_classifier_model": "gpt-5-mini"}
    return settings(**(values | kw))


def test_the_router_preflight_sizes_84_calls_inside_the_budget(tmp_path):
    module = load_script()
    from app.generation.agentic.router_evaluation import load_dataset

    led = ledger(tmp_path, budgets={"10.7": 1.5}, total=1.5)
    out = module.router_preflight(preflight_router(), load_dataset(), router_settings(), led, 3)
    assert (out["initial_calls"], out["max_correction_calls"], out["max_calls"]) == (42, 42, 84)
    assert out["sufficient"] and 0 < out["theoretical_maximum_usd"] <= 1.5 and out["sdk_retries"] == 0


@pytest.mark.parametrize(
    ("overrides", "needle"),
    [
        ({"llm_retries": 1}, "LLM_RETRIES"),
        ({"llm_send_temperature": True}, "temperature"),
        ({"complexity_classifier_model": "gpt-5"}, "gpt-5-mini"),
        (
            {
                "fallback_provider": "anthropic",
                "fallback_model": "claude-haiku-5-5",
                "anthropic_api_key": "sk-ant-Fake0123456789",
            },
            "fallback",
        ),
    ],
)
def test_the_router_preflight_refuses_unsafe_configurations_before_any_call(tmp_path, overrides, needle):
    module = load_script()
    from app.generation.agentic.router_evaluation import load_dataset

    led = ledger(tmp_path, budgets={"10.7": 1.5}, total=1.5)
    with pytest.raises(CampaignRefused, match=needle):
        module.router_preflight(preflight_router(), load_dataset(), router_settings(**overrides), led, 3)


def test_the_router_preflight_refuses_when_the_maximum_does_not_fit_and_never_shrinks_the_design(tmp_path):
    module = load_script()
    from app.generation.agentic.router_evaluation import load_dataset

    led = ledger(tmp_path, budgets={"10.7": 0.40}, total=0.40)
    with pytest.raises(CampaignRefused, match="exceeds the budget"):
        module.router_preflight(preflight_router(), load_dataset(), router_settings(), led, 3)


def failing_router(plan, log=None):
    """`plan` maps a call number to (kind, status_code, detail); other calls succeed through the labelled generator."""
    from tests.test_router_dataset import LabelledGenerator, classify_with

    real = classify_with(LabelledGenerator())
    state = {"n": 0}

    class Router:
        async def classify(self, text):
            state["n"] += 1
            if state["n"] in plan:
                kind, status, detail = plan[state["n"]]
                if log is not None:
                    case_id, repetition = log.current
                    log.calls.append(
                        {
                            "case_id": case_id,
                            "repetition_id": repetition,
                            "error": "HTTPException",
                            "status_code": status,
                            "detail": detail,
                        }
                    )
                raise ComplexityClassificationError(kind)
            return await real(text)

    return Router(), state


def run_router(tmp_path, plan):
    module = load_script()
    from tests.test_router_dataset import DATASET

    led = ledger(tmp_path, budgets={"10.7": 1.5}, total=1.5)
    log = module.ClassificationLog()
    router, state = failing_router(plan, log)
    return run(module.activity_router(router, DATASET, led, log=log)), state


def test_an_isolated_infrastructure_failure_is_kept_counted_and_does_not_stop_the_campaign(tmp_path):
    out, state = run_router(tmp_path, {3: ("timeout", 504, "LLM request timed out")})
    assert out["complete"] is True and state["n"] == 42 and out["stop"] is None
    failed = [r for r in out["records"] if r["status"] == "error"]
    assert len(failed) == 1 and failed[0]["failure_class"] == "timeout" and failed[0]["strategy_correct"] is False


def test_two_consecutive_infrastructure_failures_stop_the_campaign_as_incomplete_without_a_verdict(tmp_path):
    out, state = run_router(tmp_path, {3: ("timeout", 504, "x"), 4: ("provider_error", 502, "LLM provider error")})
    assert out["stop"]["reason"] == "infrastructure_failure" and state["n"] == 4
    assert out["complete"] is False and out["verdict"].startswith("INCOMPLETE")
    assert out["classifications_completed"] == 4 and "aggregate" not in out


def test_a_success_between_infrastructure_failures_resets_the_consecutive_count(tmp_path):
    out, _ = run_router(tmp_path, {3: ("timeout", 504, "x"), 5: ("timeout", 504, "x")})
    assert out["complete"] is True and out["stop"] is None


def test_semantic_and_structural_failures_never_trigger_the_infrastructure_stop(tmp_path):
    plan = {n: ("invalid_output", None, None) for n in range(1, 8)}
    out, state = run_router(tmp_path, plan)
    assert out["complete"] is True and state["n"] == 42 and out["stop"] is None
    assert {r["failure_class"] for r in out["records"] if r["status"] == "error"} == {"invalid_output"}


def test_an_authentication_or_rejected_model_error_stops_immediately(tmp_path):
    out, state = run_router(tmp_path, {1: ("provider_error", 502, "LLM authentication failed")})
    assert state["n"] == 1 and out["stop"]["reason"] == "fatal_provider_error"
    assert out["stop"]["failure_class"] == "authentication" and out["verdict"].startswith("INCOMPLETE")
    out, state = run_router(tmp_path / "b", {2: ("provider_error", 400, "LLM provider rejected the request")})
    assert state["n"] == 2 and out["stop"]["failure_class"] == "request_rejected"


def test_a_rate_limit_counts_as_infrastructure_but_is_not_fatal(tmp_path):
    module = load_script()
    call = {"error": "ProviderFailure", "status_code": 429, "detail": "LLM provider rate limit reached"}
    assert module.classify_failure("provider_error", [call]) == "rate_limit"
    assert module.classify_failure("invalid_output", [call]) == "invalid_output"


def test_a_budget_stop_is_recorded_and_the_campaign_is_incomplete(tmp_path):
    module = load_script()
    from tests.test_router_dataset import DATASET

    class Router:
        async def classify(self, text):
            raise BudgetExceeded("worst case exceeds the remaining budget")

    led = ledger(tmp_path, budgets={"10.7": 1.5}, total=1.5)
    out = run(module.activity_router(Router(), DATASET, led))
    assert out["stop"]["reason"] == "budget" and out["complete"] is False and out["verdict"].startswith("INCOMPLETE")


def test_the_classification_log_keeps_every_call_of_a_classification_including_the_invalid_one_and_its_correction():
    module = load_script()
    log = module.ClassificationLog()
    answers = iter(["not json", "{}"])

    async def generate(messages, *a, **k):
        return SimpleNamespace(
            model="gpt-5-mini",
            input_tokens=10,
            output_tokens=5,
            usage_available=True,
            cache_hit=False,
            request_cost_usd=0.001,
            finish_reason="stop",
            text=next(answers),
        )

    wrapped = log.wrap(generate)
    log.current = ("c01", 2)
    run(wrapped([{"role": "system"}, {"role": "user"}]))
    run(wrapped([{"role": "system"}, {"role": "user"}, {"role": "assistant"}, {"role": "user"}]))
    assert [(c["attempt_in_classification"], c["is_correction"], c["text"]) for c in log.calls] == [
        (1, False, "not json"),
        (2, True, "{}"),
    ]
    assert {(c["case_id"], c["repetition_id"]) for c in log.calls} == {("c01", 2)}


def test_the_structured_probe_must_resume_and_only_the_approved_reconciled_ledger(tmp_path):
    module = load_script()
    args = SimpleNamespace(probe="structured", carry_ledger=None)
    assert module.resumption_required("10.1", args) is True
    assert module.resumption_required("10.1", SimpleNamespace(probe="availability")) is False
    obsolete = tmp_path / "stage-10A-ledger.after-10.2.json"
    obsolete.write_text(json.dumps({"reference": "x", "activities": {}}), encoding="utf-8")
    approved = SimpleNamespace(
        activity="10.1",
        authorization=SimpleNamespace(reference="x", total_cap_usd=0.65, activity_budgets_usd={}),
        evidence_dir=tmp_path / "e",
    )
    with pytest.raises(CampaignRefused, match="approved reconciled"):
        module.build_ledger(approved, SimpleNamespace(probe="structured", carry_ledger=str(obsolete)))


# --- final academic run (10.3, stage ACADEMIC) --------------------------------------------------------------------


def academic_settings(**kw):
    values = {
        "llm_retries": 0,
        "llm_send_temperature": False,
        "complexity_classifier_model": "gpt-5-mini",
        "agent_model": "gpt-5",
        "agent_reasoning_effort": "medium",
        "agent_max_cost_usd": 0.40,
    }
    return settings(**(values | kw))


def test_the_academic_preflight_accepts_only_the_approved_configuration(tmp_path):
    module = load_script()
    led = ledger(tmp_path, budgets={"10.3": 0.5}, total=0.5)
    ok = module.academic_preflight(academic_settings(), {}, "transcript", led)
    assert ok["single_run"] and ok["agent_model"] == "gpt-5" and ok["balance_usd"] == 0.5
    for overrides, needle in (
        ({"agent_model": "gpt-5-mini"}, "gpt-5"),
        ({"agent_reasoning_effort": "high"}, "medium"),
        ({"llm_retries": 1}, "LLM_RETRIES"),
        ({"llm_send_temperature": True}, "TEMPERATURE"),
        ({"agent_max_cost_usd": 0.5}, "AGENT_MAX_COST_USD"),
        ({"complexity_classifier_model": "gpt-5"}, "gpt-5-mini"),
    ):
        with pytest.raises(CampaignRefused, match=needle):
            module.academic_preflight(academic_settings(**overrides), {}, "t", led)


def test_the_academic_activity_runs_the_agent_exactly_once_and_reports_what_happened(tmp_path):
    module = load_script()
    calls = {"router": 0, "agent": 0}

    class Trace:
        steps = []

    class Router:
        async def classify(self, text):
            calls["router"] += 1
            return SimpleNamespace(manifest=None)

    class Collab:
        router = Router()
        transcript = "t"

        async def run_agent(self, text, routed):
            calls["agent"] += 1
            return SimpleNamespace(
                stopped_reason="max_iterations",
                error_kind=None,
                trace=Trace,
                iterations=15,
                tool_calls=3,
                cost_usd=0.1,
                duration_ms=5,
                model="gpt-5",
                input_tokens=1,
                output_tokens=1,
            )

    led = ledger(tmp_path, budgets={"10.3": 0.5}, total=0.5)
    out = run(module.activity_academic_run(Collab(), led))
    assert calls == {"router": 1, "agent": 1} and out["runs_executed"] == 1
    assert out["stopped_reason"] == "max_iterations" and out["technical_sufficiency"]["sufficient"] is False


def test_the_academic_activity_reports_a_budget_stop_without_repeating(tmp_path):
    module = load_script()

    class Router:
        async def classify(self, text):
            raise BudgetExceeded("worst case exceeds the remaining budget")

    class Collab:
        router = Router()
        transcript = "t"

    out = run(module.activity_academic_run(Collab(), ledger(tmp_path, budgets={"10.3": 0.5}, total=0.5)))
    assert out["runs_executed"] == 0 and out["stopped"].startswith("budget")
