"""Estimate assembly over a finished agent run (Session 12, group 6.1).

Offline: scripted provider and retrieval, explicit TEST manifests. They prove engineering behavior (scope protection,
canonical recalculation, refusal of untrustworthy runs); they do not prove that a real model decomposes a real
transcript completely or that a cited reference is semantically relevant.
"""

import dataclasses

import pytest

from app.domain.agent_estimate import EstimateAssemblyError, assemble_estimate
from app.generation.agentic.component_manifest import ComponentManifest
from app.generation.rag.validation import check_coherence
from tests._agent_fakes import message_item
from tests._agent_scope import (
    ANALYTICS,
    BACKEND,
    BACKEND_REFS,
    FULL,
    MOBILE,
    REFS_PARTIAL,
    SAP,
    calc_call,
    manifest_of,
    ref,
    resp,
    run_agent,
    search_call,
    standard_script,
)

TWO = manifest_of(BACKEND, ANALYTICS)


async def assembled(manifest=FULL, refs=REFS_PARTIAL, narrative="Done."):
    return assemble_estimate(await run_agent(standard_script(refs, manifest, narrative), refs, manifest), manifest)


def line(result, name):
    return next(t for m in result.estimate.modules for t in m.tasks if t.name == name)


# --- complete / partial / insufficient ------------------------------------------------------------------------------------


async def test_complete_scope_assembles_a_valid_estimate_with_canonical_figures():
    result = await assembled(TWO)
    est = result.estimate
    assert result.status == "complete" and result.scope.consistent
    backend, analytics = line(result, BACKEND), line(result, ANALYTICS)
    # median(940, 1150) x 1.15 = 1201.75 h -> 150.21875 d -> 150.2 (floored); 60 x 1.15 = 69 h -> 8.625 d -> 8.6
    assert (backend.engineer_days, analytics.engineer_days) == (150.2, 8.6) and est.total_engineer_days == 158.8
    assert backend.grounded and {s.chunk_id for s in backend.sources} == {1, 2}
    assert [m.name for m in est.modules] == [BACKEND, ANALYTICS] and len(est.modules[0].tasks) == 1
    assert est.confidence == "low"  # one component has a single reference: capped by design
    assert check_coherence(est) and est.insufficient_context_explanation is None
    assert [c.estimated_hours for c in result.components] == [1201.8, 69.0]


async def test_citations_are_literal_fragments_of_real_retrieved_chunks():
    result = await assembled(TWO)
    chunks = {c.id: c for c in result.reference_chunks}
    assert set(chunks) == {1, 2, 3}
    for module in result.estimate.modules:
        for source in module.tasks[0].sources:
            assert source.evidence in chunks[source.chunk_id].content and "Estimated hours" in source.evidence
            assert source.document_id == chunks[source.chunk_id].document_id
    assert {s.source_id for s in result.estimate.sources} == {1, 2, 3}


async def test_all_components_with_two_or_more_references_reach_medium_never_high():
    refs = {BACKEND: BACKEND_REFS, ANALYTICS: [ref(3, 60, "Dashboard"), ref(4, 80, "Reports")]}
    assert (await assembled(TWO, refs)).estimate.confidence == "medium"


async def test_partial_estimate_keeps_every_component_with_unknown_hours_not_zero():
    result = await assembled()
    est = result.estimate
    assert result.status == "partial" and [m.name for m in est.modules] == list(FULL.names)
    for name in (SAP, MOBILE):
        task = line(result, name)
        assert task.grounded is False and task.engineer_days is None and task.sources == []
    assert est.total_engineer_days == 158.8  # known subtotal of the two budgeted components
    assert "KNOWN SUBTOTAL" in est.reasoning and SAP in est.reasoning and est.confidence == "low"
    assert any("effort is unknown" in a.rationale for a in est.assumptions)
    assert {c.name for c in result.components if c.unbudgeted} == {SAP, MOBILE}
    assert all(c.estimated_hours is None for c in result.components if c.unbudgeted)


async def test_nothing_budgeted_is_the_canonical_insufficient_estimate():
    result = await assembled(FULL, {})
    est = result.estimate
    assert result.status == "insufficient" and est.confidence == "insufficient"
    assert est.modules == [] and est.total_engineer_days is None and check_coherence(est)
    assert "unknown" in est.insufficient_context_explanation and BACKEND in est.insufficient_context_explanation
    assert result.reference_chunks == ()


# --- scope protection ------------------------------------------------------------------------------------------------------


async def test_a_component_the_model_left_out_is_kept_as_unbudgeted():
    # The model calculates only 2 of the 4 planned components.
    script = [
        resp([search_call(BACKEND, "s0"), search_call(ANALYTICS, "s1")], 1),
        resp([calc_call("c", (BACKEND, [940, 1150], [1, 2]), (ANALYTICS, [60], [3]))], 2),
        resp([message_item("Done.")], 3),
    ]
    run = await run_agent(script, REFS_PARTIAL, FULL)
    result = assemble_estimate(run, FULL)
    assert result.scope.omitted == ("sap", "mobile") and result.status == "partial"
    assert line(result, SAP).grounded is False and line(result, MOBILE).engineer_days is None
    assert [m.name for m in result.estimate.modules] == list(FULL.names)


async def test_a_reference_in_the_ledger_is_not_used_unless_the_model_cited_it_for_the_component():
    refs = {BACKEND: [*BACKEND_REFS, ref(99, 5000, "Unrelated huge project")]}
    script = [
        resp([search_call(BACKEND, "s")], 1),
        resp([calc_call("c", (BACKEND, [940, 1150], [1, 2]))], 2),  # the model judged 99 inapplicable
        resp([message_item("Done.")], 3),
    ]
    run = await run_agent(script, refs, manifest_of(BACKEND))
    result = assemble_estimate(run, manifest_of(BACKEND))
    assert 99 in run.ledger and {s.source_id for s in result.estimate.sources} == {1, 2}
    assert line(result, BACKEND).engineer_days == 150.2


async def test_unknown_components_in_the_calculation_are_refused():
    run = await run_agent(standard_script(REFS_PARTIAL, TWO), REFS_PARTIAL, TWO)
    tampered = dataclasses.replace(
        run,
        calculation=_with(
            run,
            extra={
                "name": "Payments",
                "reference_count": 0,
                "unbudgeted": True,
                "median_hours": None,
                "estimated_hours": None,
                "source_ids": [],
            },
        ),
    )
    with pytest.raises(EstimateAssemblyError) as info:
        assemble_estimate(tampered, TWO)
    assert info.value.code == "scope_violation"


async def test_duplicated_components_in_the_calculation_are_refused():
    run = await run_agent(standard_script(REFS_PARTIAL, TWO), REFS_PARTIAL, TWO)
    duplicate = dict(run.calculation["components"][0])
    tampered = dataclasses.replace(run, calculation=_with(run, extra=duplicate))
    with pytest.raises(EstimateAssemblyError) as info:
        assemble_estimate(tampered, TWO)
    assert info.value.code == "scope_violation"


def _with(run, extra=None, **component_overrides):
    calc = {**run.calculation, "components": [dict(c) for c in run.calculation["components"]]}
    if extra is not None:
        calc["components"].append(extra)
    return calc


async def test_a_different_manifest_than_the_one_the_run_used_is_refused():
    run = await run_agent(standard_script(REFS_PARTIAL, TWO), REFS_PARTIAL, TWO)
    other = ComponentManifest.from_components(
        [dataclasses.replace(c, description="Changed scope.") for c in TWO.components]
    )
    with pytest.raises(EstimateAssemblyError) as info:
        assemble_estimate(run, other)
    assert info.value.code == "manifest_not_used"


async def test_a_run_without_a_manifest_cannot_be_assembled():
    run = await run_agent(standard_script(REFS_PARTIAL, TWO), REFS_PARTIAL, TWO, with_manifest=False)
    with pytest.raises(EstimateAssemblyError) as info:
        assemble_estimate(run, TWO)
    assert info.value.code == "manifest_not_used"


async def test_names_with_different_case_map_back_to_the_manifest_identity():
    script = [
        resp([search_call("business BACKEND", "s")], 1),
        resp([calc_call("c", ("BUSINESS backend", [940, 1150], [1, 2]))], 2),
        resp([message_item("Done.")], 3),
    ]
    refs = {"business BACKEND": BACKEND_REFS}
    run = await run_agent(script, refs, manifest_of(BACKEND))
    result = assemble_estimate(run, manifest_of(BACKEND))
    assert result.scope.renamed == (("BUSINESS backend", BACKEND),) and result.estimate.modules[0].name == BACKEND


# --- canonical recalculation ----------------------------------------------------------------------------------------------


async def test_model_amounts_never_enter_the_figures_only_ledger_hours_do():
    script = [
        resp([search_call(BACKEND, "s")], 1),
        resp([calc_call("c", (BACKEND, [940.0000000001, 1150], [1, 2]))], 2),  # noise within tolerance
        resp([message_item("Done.")], 3),
    ]
    run = await run_agent(script, REFS_PARTIAL, manifest_of(BACKEND))
    assert assemble_estimate(run, manifest_of(BACKEND)).components[0].estimated_hours == 1201.8


async def test_a_tampered_calculation_that_the_ledger_cannot_reproduce_is_refused():
    run = await run_agent(standard_script(REFS_PARTIAL, TWO), REFS_PARTIAL, TWO)
    calc = _with(run)
    calc["components"][0]["estimated_hours"] = 9999.9
    with pytest.raises(EstimateAssemblyError) as info:
        assemble_estimate(dataclasses.replace(run, calculation=calc), TWO)
    assert info.value.code == "calculation_mismatch"
    calc = _with(run)
    calc["total_hours"] = 1.0
    with pytest.raises(EstimateAssemblyError) as info:
        assemble_estimate(dataclasses.replace(run, calculation=calc), TWO)
    assert info.value.code == "calculation_mismatch"


async def test_nonexistent_or_foreign_references_are_refused():
    run = await run_agent(standard_script(REFS_PARTIAL, TWO), REFS_PARTIAL, TWO)
    calc = _with(run)
    calc["components"][0]["source_ids"] = [1, 777]
    with pytest.raises(EstimateAssemblyError) as info:
        assemble_estimate(dataclasses.replace(run, calculation=calc), TWO)
    assert info.value.code == "unverified_references"
    calc = _with(run)
    calc["components"][1]["source_ids"] = [1]  # a backend reference cited by analytics
    with pytest.raises(EstimateAssemblyError) as info:
        assemble_estimate(dataclasses.replace(run, calculation=calc), TWO)
    assert info.value.code == "unverified_references"


# --- the run state can invalidate the last calculation ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("extra", "code"),
    [
        ("search", "calculation_stale_after_search"),
        ("failed_calc", "calculation_superseded_by_failed_attempt"),
    ],
)
async def test_a_calculation_contradicted_by_later_actions_is_not_accepted(extra, code):
    base = [
        resp([search_call(BACKEND, "s")], 1),
        resp([calc_call("c", (BACKEND, [940, 1150], [1, 2]))], 2),
    ]
    later = (
        resp([search_call(BACKEND, "s2", "a different backend query")], 3)
        if extra == "search"
        else resp([calc_call("c2", (BACKEND, [1], [999]))], 3)
    )
    run = await run_agent([*base, later, resp([message_item("Done.")], 4)], REFS_PARTIAL, manifest_of(BACKEND))
    assert run.loop_completed and run.calculation is not None  # the loop itself ended "normally"
    with pytest.raises(EstimateAssemblyError) as info:
        assemble_estimate(run, manifest_of(BACKEND))
    assert info.value.code == code


async def test_a_new_successful_calculation_after_a_later_search_is_accepted():
    script = [
        resp([search_call(BACKEND, "s")], 1),
        resp([calc_call("c", (BACKEND, [940], [1]))], 2),
        resp([search_call(BACKEND, "s2", "another backend query")], 3),
        resp([calc_call("c2", (BACKEND, [940, 1150], [1, 2]))], 4),
        resp([message_item("Done.")], 5),
    ]
    run = await run_agent(script, REFS_PARTIAL, manifest_of(BACKEND))
    assert assemble_estimate(run, manifest_of(BACKEND)).components[0].reference_count == 2


async def test_a_run_without_any_calculation_is_refused():
    run = await run_agent([resp([message_item("I guess 500 h")], 1)], {}, TWO)
    with pytest.raises(EstimateAssemblyError) as info:
        assemble_estimate(run, TWO)
    assert info.value.code == "run_not_successful"  # stopped as no_calculation


@pytest.mark.parametrize("limit", [{"agent_max_iterations": 2}, {"agent_max_tool_calls": 1}])
async def test_runs_stopped_by_limits_are_never_assembled(limit):
    run = await run_agent(standard_script(REFS_PARTIAL, TWO), REFS_PARTIAL, TWO, **limit)
    assert run.stopped_reason != "completed"
    with pytest.raises(EstimateAssemblyError) as info:
        assemble_estimate(run, TWO)
    assert info.value.code == "run_not_successful"


# --- the narrative is never a source of figures -----------------------------------------------------------------------------


async def test_narrative_figures_that_contradict_the_calculation_are_discarded_and_reported():
    result = await assembled(TWO, narrative="The project will take 9999.5 hours in total, about 1250 days.")
    assert set(result.narrative_discrepancies) == {"9999.5", "1250"}
    assert "9999" not in result.estimate.reasoning and "discarded" in result.estimate.reasoning
    assert result.estimate.total_engineer_days == 158.8  # the calculated figure prevails


async def test_narrative_with_matching_figures_is_kept_as_context_and_never_changes_the_numbers():
    ok = await assembled(TWO, narrative="Backend about 1201.8 hours, analytics 69 hours; 15% contingency.")
    other = await assembled(TWO, narrative="Totally different words.")
    assert ok.narrative_discrepancies == () and "1201.8" in ok.estimate.reasoning
    assert ok.estimate.modules == other.estimate.modules
    assert ok.estimate.total_engineer_days == other.estimate.total_engineer_days


async def test_a_component_reported_without_references_but_never_searched_is_not_a_definitive_abstention():
    # ANALYTICS is declared unbudgeted without any successful search of its own (e.g. only an invalid sector filter).
    script = [
        resp([search_call(BACKEND, "s0")], 1),
        resp([calc_call("c", (BACKEND, [940, 1150], [1, 2]), (ANALYTICS, [], []))], 2),
        resp([message_item("Done.")], 3),
    ]
    run = await run_agent(script, REFS_PARTIAL, TWO)
    assert ANALYTICS not in run.searched_components
    with pytest.raises(EstimateAssemblyError) as raised:
        assemble_estimate(run, TWO)
    assert raised.value.code == "unbudgeted_without_search"
