"""Directed review of the units chain: canonical hours -> days -> cost -> nominal duration (Session 12, group 7).

Rounding the days DOWN must not hide an estimate that really breaks the gate, and must not break it either. This shows:
the exact policy never exceeds the numeric anchor; the naive alternative (round half up from rounded hours) DOES exceed it
at the strict tolerance; a real excess of contingency is still detected after flooring. No threshold is touched.
"""

from decimal import ROUND_HALF_UP, Decimal

import pytest

from app.config import Settings
from app.domain.agent_estimate import assemble_estimate, review_assembled
from app.domain.estimate_projection import ProjectionParameters, project
from app.generation.rag.quality.hallucination import gate_line
from app.generation.rag.schemas import TaskItem
from tests._agent_scope import BACKEND, manifest_of, ref, run_agent, standard_script
from tests.test_agent_estimate_quality_s11 import assembled, with_contingency

PARAMS = ProjectionParameters.from_settings(
    Settings(
        llm_provider="openai",
        openai_api_key="sk-test",
        _env_file=None,
        projection_hourly_rate_eur=60,
        projection_fte=1,
        projection_hours_per_week_per_fte=40,
    )
)
GRID = [0.5, 1, 2.5, 3, 7, 7.3, 10, 10.5, 12.7, 15, 33.3, 40, 55.5, 99.9, 100, 123.4, 780, 940, 1000, 1150.5, 4321.9]


@pytest.mark.parametrize("tolerance", [0.5, 0.15])
@pytest.mark.parametrize("hours", GRID)
async def test_single_reference_claims_never_exceed_the_anchor_and_lose_less_than_one_rounding_step(hours, tolerance):
    result = await assembled([hours])
    claimed = result.components[0].engineer_days
    anchor = hours / 8
    exact_days = float(Decimal(str(hours)) * Decimal("1.15") / 8)
    assert claimed <= exact_days + 1e-9 and exact_days - claimed < 0.1 + 1e-9  # floored to one decimal, nothing more
    assert claimed <= anchor * (1 + tolerance) + 1e-9
    assert (await review_assembled(result, tolerance=tolerance)).gate_report.totals.degraded == 0


def test_the_naive_alternative_does_break_the_strict_gate_which_is_why_the_policy_floors():
    hours = 100.0
    estimated_hours = Decimal("115.0")  # median x 1.15, one decimal
    naive_days = float((estimated_hours / 8).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))  # 14.4
    task = TaskItem(name="x", engineer_days=naive_days, grounded=True, sources=[{"chunk_id": 1, "evidence": "e"}])
    assert naive_days == 14.4 and 14.4 > (hours / 8) * 1.15  # 14.375: the strict anchor
    assert gate_line("m", task, hours / 8, tolerance=0.15).status == "degraded"


async def test_flooring_does_not_hide_a_real_contingency_violation_at_the_strict_tolerance():
    base = await assembled([100])
    for factor in (1.2, 1.6):  # contingency 20 % and 60 % instead of the policy's 15 %
        report = await review_assembled(with_contingency(base, factor), tolerance=0.15)
        assert report.gate_report.totals.degraded == 1, factor


async def test_hours_days_cost_and_duration_stay_mutually_consistent():
    manifest = manifest_of(BACKEND, "Analytics dashboard")
    refs = {BACKEND: [ref(1, 940, "A"), ref(2, 1150, "B")], "Analytics dashboard": [ref(3, 60, "C"), ref(4, 81.3, "D")]}
    result = assemble_estimate(await run_agent(standard_script(refs, manifest), refs, manifest), manifest)
    projected = project(result, PARAMS)
    hours = [c.estimated_hours for c in result.components]
    days = [c.engineer_days for c in result.components]
    for h, d in zip(hours, days, strict=True):
        assert 0 <= h / 8 - d < 0.1 + 0.00625 + 1e-9  # days = floor(exact/8); hours carry at most +0.05 of rounding
    assert sum(p.cost_eur for p in projected.phases) == pytest.approx(sum(hours) * 60, abs=0.01 * len(hours))
    assert projected.total_cost_eur == pytest.approx(sum(p.cost_eur for p in projected.phases))
    assert projected.total_duration_weeks == pytest.approx(sum(p.duration_weeks for p in projected.phases))
    assert result.estimate.total_engineer_days == round(sum(days), 1)


async def test_the_projection_respects_a_confidence_lowered_by_the_gate_and_never_restores_the_original():
    """Unit-level guard for the later integration task: the override carries the gate's decision into the result."""
    result = await assembled([100, 100, 100])
    original = project(result, PARAMS)
    lowered = project(result, PARAMS, estimate=result.estimate.model_copy(update={"confidence": "low"}))
    assert original.confidence_pct == 65 and lowered.confidence_pct == 40
    assert lowered.phases == original.phases  # the figures come from the calculation; only the confidence is overridden
