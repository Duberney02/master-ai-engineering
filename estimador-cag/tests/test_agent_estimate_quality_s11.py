"""Compatibility of the agent's estimate with the S11 quality controls (Session 12, group 6.3 and 6.4).

The checks are the EXISTING ones (`fabricated_source_ids`, `check_coherence`, `build_citation_report`, `run_gate`); no
threshold is touched. The mathematical fact that a median is at most a sum is NOT the proof: the real gate code runs
over assembled estimates. A scripted judge only proves control flow, never semantic quality.
"""

import pytest

from app.config import Settings
from app.domain.agent_estimate import AssembledEstimate, assemble_estimate, review_assembled
from app.generation.rag.quality.hallucination import chunk_hours, numeric_anchor
from tests._agent_scope import BACKEND, manifest_of, ref, run_agent, standard_script
from tests._grounded import ScriptedGenerator

ONE = manifest_of(BACKEND)
TOLERANCES = [0.5, 0.15]  # the default of S11 and a stricter one
HOUR_SETS = [
    [100],
    [780],
    [10.5],
    [1],
    [100, 100],
    [10, 500],
    [940, 1150],
    [40, 50, 900],
    [7.3, 123.4, 55.5],
    [15, 15, 15, 15],
    [3, 4000, 9, 70],
    [7.3, 123.4, 55.5, 999.9, 12.7],
    [15, 15, 15, 15, 15],
    [1, 2, 3, 4, 5],
]


async def assembled(hours: list[float], manifest=ONE) -> AssembledEstimate:
    refs = {BACKEND: [ref(i + 1, h, f"Reference {i + 1}") for i, h in enumerate(hours)]}
    run = await run_agent(standard_script(refs, manifest), refs, manifest)
    return assemble_estimate(run, manifest)


def judge_reply(*supported: bool) -> dict:
    return {
        "lines": [{"index": i, "supported": ok, "reason": "" if ok else "no match"} for i, ok in enumerate(supported)]
    }


@pytest.mark.parametrize("tolerance", TOLERANCES)
@pytest.mark.parametrize("hours", HOUR_SETS, ids=lambda h: f"n{len(h)}-{h[0]}")
async def test_assembled_estimates_pass_the_real_gate_without_degraded_lines(hours, tolerance):
    result = await assembled(hours)
    report = await review_assembled(result, tolerance=tolerance)
    assert report.accepted, report.reasons
    assert report.gate_report is not None and report.gate_report.totals.degraded == 0
    assert report.gate_report.totals.grounded == 1 and report.estimate.confidence == result.estimate.confidence
    # the anchor really is the cited chunks' hours in 8-hour days, so the claimed days stay under it
    task = result.estimate.modules[0].tasks[0]
    chunks = {c.id: c for c in result.reference_chunks}
    anchor = numeric_anchor(task, chunks)
    assert anchor == pytest.approx(sum(hours) / 8) and task.engineer_days <= anchor * (1 + tolerance)


async def test_chunks_given_to_the_gate_carry_the_canonical_hours():
    result = await assembled([940, 1150])
    assert [chunk_hours(c) for c in result.reference_chunks] == [940.0, 1150.0]


# --- the test can fail: sensitivity -----------------------------------------------------------------------------------------


def with_contingency(result: AssembledEstimate, factor: float) -> AssembledEstimate:
    """The same estimate but with an excessive contingency in the claimed days of every grounded line."""
    modules = []
    for module in result.estimate.modules:
        tasks = [
            task.model_copy(update={"engineer_days": round(task.engineer_days / 1.15 * factor, 1)})
            for task in module.tasks
        ]
        modules.append(module.model_copy(update={"tasks": tasks}))
    total = round(sum(t.engineer_days for m in modules for t in m.tasks), 1)
    estimate = result.estimate.model_copy(update={"modules": modules, "total_engineer_days": total})
    return AssembledEstimate(
        estimate,
        result.status,
        result.components,
        result.calculation,
        result.scope,
        result.reference_chunks,
        result.narrative_discrepancies,
    )


async def test_an_excessive_contingency_does_degrade_a_single_reference_line_and_lowers_the_confidence():
    base = await assembled([100])
    medium = AssembledEstimate(
        base.estimate.model_copy(update={"confidence": "medium"}),
        base.status,
        base.components,
        base.calculation,
        base.scope,
        base.reference_chunks,
        (),
    )
    ok = await review_assembled(medium, tolerance=0.5)
    assert ok.gate_report.totals.degraded == 0 and ok.estimate.confidence == "medium"
    # contingency 0.6 -> 160 h = 20 d against an anchor of 12.5 d: 20 > 12.5 x 1.5
    degraded = await review_assembled(with_contingency(medium, 1.6), tolerance=0.5)
    assert degraded.gate_report.totals.degraded == 1 and degraded.estimate.confidence == "low"
    assert degraded.accepted  # like the RAG pipeline: the confidence is lowered, the estimate is not discarded


async def test_known_limitation_the_numeric_anchor_cannot_see_an_excessive_contingency_with_several_references():
    # The anchor is the SUM of the cited hours, so with n >= 2 even a 60% contingency on the median stays below it.
    # Compatibility therefore does not rely on the gate to police the contingency: the policy is enforced by the
    # deterministic calculator and the canonical recalculation (see test_agent_estimate.py).
    base = await assembled([100, 100, 100])
    report = await review_assembled(with_contingency(base, 1.6), tolerance=0.5)
    assert report.gate_report.totals.degraded == 0


async def test_a_substituted_larger_reference_is_detected_by_the_anchor():
    result = await assembled([100])
    big = result.reference_chunks[0].model_copy(update={"estimated_hours": 5000.0, "content": "Estimated hours: 5000"})
    inflated = with_contingency(result, 1.15)
    # the line was computed from 100 h; the evidence the gate sees now says 5000 h -> still fine (claim below anchor)
    ok = AssembledEstimate(
        inflated.estimate, "complete", inflated.components, inflated.calculation, inflated.scope, (big,), ()
    )
    assert (await review_assembled(ok, tolerance=0.5)).gate_report.totals.degraded == 0
    small = result.reference_chunks[0].model_copy(update={"estimated_hours": 10.0, "content": "Estimated hours: 10"})
    swapped = AssembledEstimate(
        inflated.estimate, "complete", inflated.components, inflated.calculation, inflated.scope, (small,), ()
    )
    assert (await review_assembled(swapped, tolerance=0.5)).gate_report.totals.degraded == 1


# --- citations and controlled acceptance / rejection ---------------------------------------------------------------------------


async def test_valid_citations_are_grounded_and_reported_per_line():
    report = await review_assembled(await assembled([940, 1150]), tolerance=0.5)
    assert report.citation_report.totals.grounded == 1 and report.citation_report.totals.dangling == 0
    assert report.abstention is False


async def test_a_dangling_citation_is_rejected():
    result = await assembled([940, 1150])
    task = result.estimate.modules[0].tasks[0]
    bad = task.model_copy(update={"sources": [*task.sources, task.sources[0].model_copy(update={"chunk_id": 424242})]})
    estimate = result.estimate.model_copy(
        update={"modules": [result.estimate.modules[0].model_copy(update={"tasks": [bad]})]}
    )
    tampered = AssembledEstimate(
        estimate, result.status, result.components, result.calculation, result.scope, result.reference_chunks, ()
    )
    report = await review_assembled(tampered, tolerance=0.5)
    assert not report.accepted and any("outside the evidence" in r for r in report.reasons)
    assert report.citation_report.totals.dangling == 1


async def test_evidence_that_is_not_a_literal_fragment_is_rejected():
    result = await assembled([940, 1150])
    task = result.estimate.modules[0].tasks[0]
    bad = task.model_copy(update={"sources": [task.sources[0].model_copy(update={"evidence": "invented quote"})]})
    estimate = result.estimate.model_copy(
        update={"modules": [result.estimate.modules[0].model_copy(update={"tasks": [bad]})]}
    )
    tampered = AssembledEstimate(
        estimate, result.status, result.components, result.calculation, result.scope, result.reference_chunks, ()
    )
    report = await review_assembled(tampered, tolerance=0.5)
    assert not report.accepted and any("literal fragment" in r for r in report.reasons)


async def test_insufficient_estimates_are_a_controlled_abstention_with_nothing_to_gate():
    result = await assembled([], manifest_of(BACKEND))
    report = await review_assembled(result, tolerance=0.5)
    assert report.accepted and report.abstention and report.gate_report is None
    assert report.estimate.confidence == "insufficient" and report.estimate.modules == []


async def test_partial_estimates_keep_unbudgeted_lines_as_insufficient_for_the_citation_report():
    manifest = manifest_of(BACKEND, "SAP integration")
    refs = {BACKEND: [ref(1, 940, "Auth"), ref(2, 1150, "Ledger")]}
    result = assemble_estimate(await run_agent(standard_script(refs, manifest), refs, manifest), manifest)
    report = await review_assembled(result, tolerance=0.5)
    assert (
        report.accepted
        and report.citation_report.totals.insufficient == 1
        and report.citation_report.totals.grounded == 1
    )
    assert report.gate_report.totals.insufficient == 1 and report.gate_report.totals.degraded == 0


# --- judge integration (control flow only) -----------------------------------------------------------------------------------------


async def test_a_fake_judge_that_backs_the_line_keeps_it_grounded_with_a_single_call():
    generator = ScriptedGenerator(judge_reply(True))
    report = await review_assembled(await assembled([100, 100, 100]), tolerance=0.5, generate=generator, use_judge=True)
    assert len(generator.calls) == 1 and report.gate_report.judge_used and report.gate_report.totals.degraded == 0
    assert report.estimate.confidence == "medium"


async def test_a_fake_judge_that_rejects_the_line_degrades_it_and_lowers_the_confidence():
    report = await review_assembled(
        await assembled([100, 100, 100]), tolerance=0.5, generate=ScriptedGenerator(judge_reply(False)), use_judge=True
    )
    assert report.gate_report.totals.degraded == 1 and report.estimate.confidence == "low"


async def test_a_failing_judge_falls_back_to_the_numeric_anchor_like_the_rag_pipeline():
    class Broken:
        async def __call__(self, *args, **kwargs):
            raise RuntimeError("judge down")

    report = await review_assembled(await assembled([100, 100]), tolerance=0.5, generate=Broken(), use_judge=True)
    assert report.gate_report is not None and report.gate_report.judge_used is False and report.accepted


# --- thresholds untouched ---------------------------------------------------------------------------------------------------------


def test_s11_thresholds_and_hours_per_day_are_unchanged():
    from app.generation.rag.quality.hallucination import HOURS_PER_DAY

    settings = Settings(llm_provider="openai", openai_api_key="sk-test", _env_file=None)
    assert HOURS_PER_DAY == 8.0 and settings.hallucination_numeric_tolerance == 0.5
    assert settings.hallucination_gate_enabled is False and settings.synthesis_contradiction_threshold == 0.35


async def test_a_high_confidence_estimate_is_lowered_to_low_when_the_gate_degrades_a_line():
    base = await assembled([100])
    high = AssembledEstimate(
        base.estimate.model_copy(update={"confidence": "high"}),
        base.status,
        base.components,
        base.calculation,
        base.scope,
        base.reference_chunks,
        (),
    )
    report = await review_assembled(with_contingency(high, 1.6), tolerance=0.5)
    assert report.gate_report.totals.degraded == 1 and report.estimate.confidence == "low"
