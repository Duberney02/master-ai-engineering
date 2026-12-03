"""Settings and prices of the adaptive estimation (Session 12, group 2)."""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.config import ModelPrice, Settings
from app.foundation.llm.responses import ResponsesUsage, response_cost_usd
from app.foundation.llm.wrapper import Completion, estimate_cost

ENABLED = {
    "adaptive_estimation_enabled": True,
    "complexity_classifier_model": "gpt-5-mini",
    "agent_model": "gpt-5",
    "projection_hourly_rate_eur": 60,
    "projection_fte": 1,
    "projection_hours_per_week_per_fte": 40,
}


def _settings(**kw) -> Settings:
    return Settings(llm_provider="openai", openai_api_key="sk-test", _env_file=None, **kw)


def test_adaptive_estimation_is_off_by_default_without_any_other_parameter():
    settings = _settings()
    assert settings.adaptive_estimation_enabled is False
    assert settings.complexity_classifier_model is None and settings.agent_model is None
    assert settings.projection_hourly_rate_eur is None
    assert settings.projection_fte is None and settings.projection_hours_per_week_per_fte is None


def test_effective_agent_defaults():
    s = _settings()
    assert (s.agent_reasoning_effort, s.agent_max_iterations, s.agent_max_tool_calls) == ("medium", 15, 15)
    assert (s.agent_max_output_tokens_per_call, s.agent_max_total_tokens) == (16_000, 200_000)
    assert (s.agent_call_timeout_seconds, s.agent_max_seconds, s.agent_max_cost_usd) == (120, 480, 1.0)
    assert (s.agent_search_top_k, s.agent_search_distance_threshold) == (5, 0.6)


def test_enabled_with_complete_configuration_is_valid():
    s = _settings(**ENABLED)
    assert s.adaptive_estimation_enabled and s.agent_model == "gpt-5"
    assert s.complexity_classifier_model == "gpt-5-mini"  # independent of the agent model


@pytest.mark.parametrize("missing", [k for k in ENABLED if k != "adaptive_estimation_enabled"])
def test_enabled_requires_each_model_and_projection_parameter(missing):
    values = {k: v for k, v in ENABLED.items() if k != missing}
    with pytest.raises(ValidationError, match=missing.upper()):
        _settings(**values)


def test_models_are_never_substituted_by_the_primary_model():
    s = _settings(llm_model="gpt-4o", adaptive_estimation_enabled=False)
    assert s.agent_model is None and s.complexity_classifier_model is None
    with pytest.raises(ValidationError, match="AGENT_MODEL"):
        _settings(**{**ENABLED, "agent_model": None}, llm_model="gpt-4o")


def test_disabled_configuration_does_not_require_adaptive_parameters():
    # Historical configuration (no adaptive variables) stays valid.
    _settings(llm_model="gpt-4o-mini", model_prices={"gpt-4o-mini": {"input": 0.15, "output": 0.6}})


@pytest.mark.parametrize(
    "override",
    [
        {"agent_max_iterations": 0},
        {"agent_max_iterations": 31},
        {"agent_max_tool_calls": 0},
        {"agent_max_tool_calls": 31},
        {"agent_max_seconds": 541},
        {"agent_call_timeout_seconds": 480},
        {"agent_call_timeout_seconds": 500},
        {"agent_call_timeout_seconds": 0},
        {"agent_max_cost_usd": 0},
        {"agent_max_cost_usd": float("nan")},
        {"agent_max_output_tokens_per_call": 10},
        {"agent_max_total_tokens": 10},
        {"agent_reasoning_effort": "none"},
        {"agent_search_top_k": 0},
        {"agent_search_distance_threshold": 3},
    ],
)
def test_invalid_limits_fail_validation(override):
    with pytest.raises(ValidationError):
        _settings(**override)


@pytest.mark.parametrize(
    "override",
    [
        {"projection_hourly_rate_eur": 0},
        {"projection_fte": -1},
        {"projection_hours_per_week_per_fte": 0},
        {"projection_hours_per_week_per_fte": 169},
        {"projection_hourly_rate_eur": float("inf")},
        {"agent_model": ""},
    ],
)
def test_invalid_projection_parameters_and_models_fail_validation(override):
    with pytest.raises(ValidationError):
        _settings(**{**ENABLED, **override})


def test_no_attribute_selects_the_strategy():
    forbidden = {"strategy", "estimation_strategy", "adaptive_strategy", "force_rag", "force_agent", "router_strategy"}
    assert not forbidden & set(Settings.model_fields)
    assert not [name for name in Settings.model_fields if "strategy" in name]


def test_environment_variables_configure_the_conductor(monkeypatch):
    for name, value in {
        "ADAPTIVE_ESTIMATION_ENABLED": "true",
        "COMPLEXITY_CLASSIFIER_MODEL": "gpt-5-mini",
        "AGENT_MODEL": "gpt-5",
        "PROJECTION_HOURLY_RATE_EUR": "60",
        "PROJECTION_FTE": "1",
        "PROJECTION_HOURS_PER_WEEK_PER_FTE": "40",
        "AGENT_MAX_COST_USD": "0.5",
    }.items():
        monkeypatch.setenv(name, value)
    s = Settings(_env_file=None)
    assert s.adaptive_estimation_enabled and s.agent_max_cost_usd == 0.5 and s.projection_fte == 1


# --- prices ---------------------------------------------------------------------------------------------------


def test_model_price_stays_backward_compatible():
    price = ModelPrice.model_validate({"input": 0.15, "output": 0.6})
    assert price.cached_input is None
    settings = _settings(model_prices={"gpt-4o-mini": {"input": 0.15, "output": 0.6}})
    completion = Completion(model="gpt-4o-mini", input_tokens=1000, output_tokens=500)
    assert estimate_cost(settings, completion) == pytest.approx((1000 * 0.15 + 500 * 0.6) / 1e6)


def test_negative_or_non_finite_cached_input_is_rejected():
    for value in (-0.1, float("nan"), float("inf")):
        with pytest.raises(ValidationError):
            ModelPrice(input=1, output=1, cached_input=value)


def test_cost_with_cached_input_matches_the_official_scenario():
    price = ModelPrice(input=1.25, cached_input=0.125, output=10.0)
    usage = ResponsesUsage(input_tokens=10_000, cached_tokens=2_000, output_tokens=1_000)
    assert response_cost_usd(price, usage) == pytest.approx(0.02025)


def test_cached_tokens_are_billed_at_input_price_without_cached_input():
    price = ModelPrice(input=1.25, output=10.0)
    usage = ResponsesUsage(input_tokens=10_000, cached_tokens=2_000, output_tokens=1_000)
    assert response_cost_usd(price, usage) == pytest.approx((10_000 * 1.25 + 1_000 * 10.0) / 1e6)


def test_reasoning_tokens_are_not_charged_twice():
    price = ModelPrice(input=1.25, cached_input=0.125, output=10.0)
    plain = ResponsesUsage(input_tokens=1000, output_tokens=4000)
    with_reasoning = ResponsesUsage(input_tokens=1000, output_tokens=4000, reasoning_tokens=3000)
    assert response_cost_usd(price, plain) == response_cost_usd(price, with_reasoning)
    assert with_reasoning.total_tokens == 5000  # output already includes reasoning


def test_unknown_price_or_usage_is_unknown_cost_not_zero():
    usage = ResponsesUsage(input_tokens=1, output_tokens=1)
    assert response_cost_usd(None, usage) is None
    assert response_cost_usd(ModelPrice(input=1, output=1), ResponsesUsage(available=False)) is None


def test_cached_tokens_are_capped_by_input_tokens():
    price = ModelPrice(input=1.0, cached_input=0.1, output=1.0)
    usage = ResponsesUsage(input_tokens=100, cached_tokens=500, output_tokens=0)
    assert response_cost_usd(price, usage) == pytest.approx(100 * 0.1 / 1e6)


def test_env_example_prices_and_adaptive_flag():
    root = Path(__file__).resolve().parent.parent
    lines = (root / ".env.example").read_text(encoding="utf-8").splitlines()
    prices = json.loads(next(line for line in lines if line.startswith("MODEL_PRICES=")).split("=", 1)[1])
    assert prices["gpt-5"] == {"input": 1.25, "cached_input": 0.125, "output": 10.0}
    assert prices["gpt-5-mini"] == {"input": 0.25, "cached_input": 0.025, "output": 2.0}
    assert "ADAPTIVE_ESTIMATION_ENABLED=false" in lines
    for name in ("COMPLEXITY_CLASSIFIER_MODEL", "AGENT_MODEL", "PROJECTION_HOURLY_RATE_EUR", "PROJECTION_FTE"):
        assert not any(line.startswith(f"{name}=") for line in lines), "must stay commented out in the example"
    assert not any("sk-" in line for line in lines if "KEY" in line.upper() and not line.lstrip().startswith("#"))
    # The example loads as valid Settings with the flag off.
    _settings(model_prices=prices)


def _property_names(node, found: set[str]) -> set[str]:
    if isinstance(node, dict):
        found.update(node.get("properties", {}))
        for value in node.values():
            _property_names(value, found)
    elif isinstance(node, list):
        for value in node:
            _property_names(value, found)
    return found


def test_public_openapi_exposes_no_strategy_selector():
    from app.main import app

    spec = app.openapi()
    assert "adaptive" not in " ".join(spec["paths"])
    # `strategy` already exists in the Chunking Lab schemas (chunking strategies); the estimation contracts must not
    # gain any field that picks RAG or the agent.
    selectors = {"force_rag", "force_agent", "use_rag", "use_agent", "estimation_strategy", "adaptive_strategy"}
    estimation_schemas = {
        name: schema
        for name, schema in spec["components"]["schemas"].items()
        if any(word in name for word in ("Estimat", "Session", "Transcript"))
    }
    assert estimation_schemas, "the estimation schemas must be present"
    for name, schema in estimation_schemas.items():
        properties = set(schema.get("properties", {}))
        assert not properties & selectors, name
        assert "strategy" not in properties, name
