"""Privacy boundary of the adaptive conductor (Session 12, Phase 9). Offline: no credentials, no provider.

The server-side stateful authorization is global to the process; it is approved only for an isolated evaluation stack with
authorized academic or synthetic data. These checks show that the default operational configuration is off and carries
no authorization, and that nothing at request level can turn it on.
"""

import re
from pathlib import Path

import pytest

from app import dependencies
from app.config import Settings

ENV_EXAMPLE = Path(__file__).resolve().parent.parent / ".env.example"


def active_lines() -> dict[str, str]:
    values = {}
    for line in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines():
        match = re.match(r"^([A-Z][A-Z0-9_]*)=(.*)$", line)
        if match:
            values[match.group(1)] = match.group(2)
    return values


def test_the_shipped_example_configuration_has_the_conductor_off_and_no_server_authorization():
    active = active_lines()
    assert active["ADAPTIVE_ESTIMATION_ENABLED"] == "false"
    assert not [k for k in active if k.startswith("ADAPTIVE_STATEFUL")]  # only commented examples
    assert not [k for k in active if k in {"AGENT_MODEL", "COMPLEXITY_CLASSIFIER_MODEL"}]
    text = ENV_EXAMPLE.read_text(encoding="utf-8")
    assert "# ADAPTIVE_STATEFUL_DATA_CONTEXT=" in text and "solo datos académicos o sintéticos" in text.casefold()


def test_the_default_settings_are_off_and_hold_no_authorization(monkeypatch):
    for name in list(__import__("os").environ):
        if name.startswith(("ADAPTIVE_", "AGENT_", "COMPLEXITY_", "PROJECTION_")):
            monkeypatch.delenv(name, raising=False)
    settings = Settings(llm_provider="openai", openai_api_key="sk-test", _env_file=None)
    assert settings.adaptive_estimation_enabled is False
    assert settings.adaptive_stateful_data_context is None
    assert settings.adaptive_stateful_authorization_reference is None


def test_with_the_default_configuration_no_conductor_exists_for_any_flow(monkeypatch):
    settings = Settings(llm_provider="openai", openai_api_key="sk-test", _env_file=None)
    monkeypatch.setattr(dependencies, "get_settings", lambda: settings)
    assert dependencies.get_adaptive_conductor() is None
    assert dependencies.get_pipeline()._adaptive is None
    assert dependencies.get_session_estimation_service()._adaptive is None


def test_enabling_the_conductor_does_not_create_an_authorization():
    """The flag only deploys: authorization needs its own pair of server settings (see the config validator)."""
    settings = Settings(
        llm_provider="openai",
        openai_api_key="sk-test",
        _env_file=None,
        adaptive_estimation_enabled=True,
        complexity_classifier_model="m",
        agent_model="a",
        projection_hourly_rate_eur=60,
        projection_fte=1,
        projection_hours_per_week_per_fte=40,
    )
    assert settings.adaptive_stateful_data_context is None
    assert dependencies.get_adaptive_conductor.__doc__ and "SOLO" in dependencies.get_adaptive_conductor.__doc__


@pytest.mark.parametrize("field", ["adaptive_stateful_data_context", "adaptive_stateful_authorization_reference"])
def test_no_public_request_schema_can_carry_an_authorization_or_a_strategy(field):
    from app.main import app

    schema = app.openapi()
    text = repr(schema)
    for forbidden in (field, "StatefulAuthorization", "store_responses", "force_agent", "force_rag"):
        assert forbidden not in text
