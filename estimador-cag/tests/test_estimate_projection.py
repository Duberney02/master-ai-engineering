"""Projection of an assembled estimate into EstimationResult (Session 12, group 6.2). Offline, deterministic."""

import pytest

from app.config import Settings
from app.domain.agent_estimate import assemble_estimate
from app.domain.estimate_projection import (
    ProjectionConfigurationError,
    ProjectionParameters,
    project,
)
from app.domain.schemas import EstimationResult
from app.domain.validation import business_rule_errors, validate_result
from tests._agent_scope import (
    ANALYTICS,
    BACKEND,
    BACKEND_REFS,
    FULL,
    REFS_PARTIAL,
    manifest_of,
    ref,
    run_agent,
    standard_script,
)

TWO = manifest_of(BACKEND, ANALYTICS)
ACADEMIC = ProjectionParameters.from_settings(
    Settings(
        llm_provider="openai",
        openai_api_key="sk-test",
        _env_file=None,
        projection_hourly_rate_eur=60,
        projection_fte=1,
        projection_hours_per_week_per_fte=40,
    )
)


async def assembled(manifest=TWO, refs=REFS_PARTIAL):
    return assemble_estimate(await run_agent(standard_script(refs, manifest), refs, manifest), manifest)


async def test_cost_and_nominal_duration_from_the_calculated_hours():
    result = project(await assembled(), ACADEMIC)
    backend, analytics = result.phases
    # 1201.8 h x 60 = 72 108.00 EUR; 1201.8 / 40 = 30.045 -> 30.0 weeks. 69 h x 60 = 4 140.00; 69 / 40 = 1.725 -> 1.7
    assert (backend.name, backend.cost_eur, backend.duration_weeks) == (BACKEND, 72108.0, 30.0)
    assert (analytics.name, analytics.cost_eur, analytics.duration_weeks) == (ANALYTICS, 4140.0, 1.7)
    assert result.total_cost_eur == 76248.0 and result.total_duration_weeks == 31.7
    assert not result.out_of_scope and result.confidence_pct == 40  # low: one single-reference component


async def test_the_fifteen_percent_contingency_is_applied_once_and_never_again():
    assembled_estimate = await assembled()
    result = project(assembled_estimate, ACADEMIC)
    for phase, component in zip(result.phases, assembled_estimate.components, strict=True):
        assert phase.cost_eur == pytest.approx(component.estimated_hours * 60)  # no extra x1.15
    assert result.phases[1].cost_eur == 4140.0 and result.phases[1].cost_eur != round(4140 * 1.15, 2)


async def test_effort_cost_and_duration_are_three_distinct_magnitudes():
    a = await assembled()
    result = project(a, ACADEMIC)
    days = {c.name: c.engineer_days for c in a.components}
    hours = {c.name: c.estimated_hours for c in a.components}
    assert days[BACKEND] == 150.2 and hours[BACKEND] == 1201.8  # effort, in days and in hours
    assert result.phases[0].cost_eur != hours[BACKEND] and result.phases[0].duration_weeks != days[BACKEND]


async def test_parameters_come_from_the_configuration_and_change_the_result():
    a = await assembled()
    other = ProjectionParameters.from_settings(
        Settings(
            llm_provider="openai",
            openai_api_key="sk-test",
            _env_file=None,
            projection_hourly_rate_eur=80,
            projection_fte=2,
            projection_hours_per_week_per_fte=35,
        )
    )
    result = project(a, other)
    assert result.phases[0].cost_eur == 96144.0  # 1201.8 x 80
    assert result.phases[0].duration_weeks == 17.2  # 1201.8 / 70 = 17.168...
    assert "80 EUR/h, 2 FTE y 35 h/semana" in result.summary


@pytest.mark.parametrize(
    "missing", ["projection_hourly_rate_eur", "projection_fte", "projection_hours_per_week_per_fte"]
)
def test_missing_parameters_are_a_configuration_error_without_hidden_defaults(missing):
    values = {"projection_hourly_rate_eur": 60, "projection_fte": 1, "projection_hours_per_week_per_fte": 40}
    values[missing] = None
    settings = Settings(llm_provider="openai", openai_api_key="sk-test", _env_file=None, **values)
    with pytest.raises(ProjectionConfigurationError, match=missing.upper()):
        ProjectionParameters.from_settings(settings)


async def test_summary_documents_the_effective_assumptions_and_limits():
    result = project(await assembled(), ACADEMIC)
    summary = result.summary
    assert "60 EUR/h, 1 FTE y 40 h/semana" in summary and "no tarifas comerciales" in summary
    assert "nominal" in summary and "no un calendario" in summary and "15 %" in summary and "una sola vez" in summary
    assert "Esfuerzo total: 1270.8 h" in summary and "Referencias: 1, 2, 3" in summary
    assert len(summary) <= 2000


async def test_rounding_is_half_up_and_a_phase_never_lasts_zero_weeks():
    tiny = {BACKEND: [ref(1, 1, "Tiny task")]}  # 1 h x 1.15 = 1.2 h -> 0.03 weeks -> floored to 0.1
    result = project(await assembled(manifest_of(BACKEND), tiny), ACADEMIC)
    assert result.phases[0].duration_weeks == 0.1 and result.phases[0].cost_eur == 72.0
    half = {BACKEND: [ref(1, 100, "Half up")]}  # 115.0 h / 40 = 2.875 -> 2.9
    assert project(await assembled(manifest_of(BACKEND), half), ACADEMIC).phases[0].duration_weeks == 2.9


async def test_totals_are_the_sum_of_the_rounded_phases_and_satisfy_the_business_rules():
    result = project(await assembled(), ACADEMIC)
    assert business_rule_errors(result) == []
    assert sum(p.cost_eur for p in result.phases) == pytest.approx(result.total_cost_eur)
    assert sum(p.duration_weeks for p in result.phases) == pytest.approx(result.total_duration_weeks)
    assert validate_result(result) is result


async def test_result_conforms_to_the_public_schema_and_adds_no_public_field():
    result = project(await assembled(), ACADEMIC)
    dumped = result.model_dump()
    assert set(dumped) == {
        "summary",
        "confidence_pct",
        "phases",
        "total_duration_weeks",
        "total_cost_eur",
        "out_of_scope",
    }
    assert EstimationResult.model_validate(dumped).total_cost_eur == result.total_cost_eur


async def test_projection_is_reproducible():
    a = await assembled()
    assert project(a, ACADEMIC) == project(a, ACADEMIC)


async def test_confidence_can_be_overridden_by_the_estimate_the_gate_lowered():
    a = await assembled(TWO, {BACKEND: BACKEND_REFS, ANALYTICS: [ref(3, 60, "D"), ref(4, 80, "R")]})
    assert a.estimate.confidence == "medium" and project(a, ACADEMIC).confidence_pct == 65
    lowered = a.estimate.model_copy(update={"confidence": "low"})
    assert project(a, ACADEMIC, estimate=lowered).confidence_pct == 40


async def test_many_references_keep_the_summary_bounded():
    refs = {BACKEND: [ref(i, 100 + i, f"Reference component {i}") for i in range(1, 31)]}
    result = project(await assembled(manifest_of(BACKEND), refs), ACADEMIC)
    assert "(+10 more)" in result.summary and len(result.summary) <= 2000


# --- abstention for incomplete estimates ------------------------------------------------------------------------------------


async def test_a_partial_estimate_is_projected_as_the_existing_abstention_never_as_a_cost():
    result = project(await assembled(FULL), ACADEMIC)
    assert result.out_of_scope and result.confidence_pct < 30 and result.summary.startswith("Out of scope:")
    assert result.total_cost_eur == 0 and len(result.phases) == 1 and result.phases[0].cost_eur == 0
    # the known subtotal is labelled as such, and the unknown components are named as unknown, not zero
    assert "NO es el total del proyecto" in result.summary and "1270.8 h en 2 de 4" in result.summary
    assert "SAP integration" in result.summary and "Mobile application" in result.summary
    assert "desconocido (no es cero)" in result.summary
    assert business_rule_errors(result) == []


async def test_an_abstention_is_never_a_valid_zero_cost_estimate():
    result = project(await assembled(FULL), ACADEMIC)
    assert result.out_of_scope is True  # every consumer treats it as "no estimable", not as 0 EUR
    complete = project(await assembled(), ACADEMIC)
    assert complete.out_of_scope is False and complete.total_cost_eur > 0


async def test_nothing_budgeted_is_an_abstention_that_names_every_component():
    result = project(await assembled(FULL, {}), ACADEMIC)
    assert result.out_of_scope and "ningún componente" in result.summary and "Business backend" in result.summary
    assert result.total_cost_eur == 0 and "no es cero" in result.summary
