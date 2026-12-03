"""Per-run reference ledger (Session 12, group 4)."""

import asyncio
import json
import math

import pytest

from app.generation.agentic.reference_ledger import ReferenceHit, ReferenceLedger


def hit(source_id, hours, *, budget_id="B-1", label=None, **kw):
    return ReferenceHit(source_id=source_id, hours=hours, budget_id=budget_id, component_label=label, **kw)


def codes(issues):
    return {i.code for i in issues}


def ledger_with(**by_component):
    ledger = ReferenceLedger()
    for call, (component, hits) in enumerate(by_component.items(), start=1):
        ledger.register(component, call, hits)
    return ledger


def test_valid_references_verify_without_issues():
    ledger = ledger_with(backend=[hit(1, 940), hit(2, 1150, budget_id="B-2")])
    assert ledger.verify_component("backend", [940, 1150.0], [1, 2]) == []
    assert ledger.get(1).hours == 940.0 and ledger.get(1).budget_id == "B-1"


def test_registration_preserves_identity_and_provenance():
    ledger = ReferenceLedger()
    ledger.register(
        "backend",
        3,
        [hit(7, 120, document_id=70, sector="finance", project_year=2023, distance=0.31, relevance_score=0.8)],
    )
    entry = ledger.get(7)
    assert (entry.document_id, entry.sector, entry.project_year, entry.distance) == (70, "finance", 2023, 0.31)
    assert entry.relevance_score == 0.8 and entry.first_call == 3 and ledger.origins(7) == {"backend"}


@pytest.mark.parametrize("hours", [None, 0, -5, math.nan, math.inf, True, "12"])
def test_references_without_usable_hours_are_not_registered(hours):
    ledger = ReferenceLedger()
    summary = ledger.register("backend", 1, [hit(1, hours)])
    assert summary.excluded_without_usable_hours == 1 and summary.registered == 0 and 1 not in ledger
    assert "unknown_source" in codes(ledger.verify_component("backend", [10], [1]))


def test_invented_id_is_rejected():
    ledger = ledger_with(backend=[hit(1, 100)])
    assert codes(ledger.verify_component("backend", [100], [999])) == {"unknown_source"}


def test_altered_hours_are_rejected_and_float_noise_is_tolerated():
    ledger = ledger_with(backend=[hit(1, 940)])
    assert codes(ledger.verify_component("backend", [999], [1])) == {"amount_not_verified"}
    assert ledger.verify_component("backend", [940.0000000001], [1]) == []


def test_reference_from_another_run_is_unknown():
    run_a = ledger_with(backend=[hit(1, 100)])
    run_b = ledger_with(backend=[hit(2, 200)])
    assert codes(run_b.verify_component("backend", [100], [1])) == {"unknown_source"}
    assert run_a.verify_component("backend", [100], [1]) == []


def test_reference_retrieved_for_another_component_is_rejected():
    ledger = ledger_with(backend=[hit(1, 100)], analytics=[hit(2, 50)])
    assert codes(ledger.verify_component("analytics", [100], [1])) == {"not_associated_with_component"}


def test_exploratory_search_without_component_makes_nothing_citable():
    ledger = ReferenceLedger()
    ledger.register(None, 1, [hit(1, 100)])
    assert 1 in ledger and codes(ledger.verify_component("backend", [100], [1])) == {"not_associated_with_component"}


def test_component_name_matching_ignores_case_and_spacing():
    ledger = ledger_with(**{"Backend  API": [hit(1, 100)]})
    assert ledger.verify_component("backend api", [100], [1]) == []


def test_arrays_of_different_length_are_rejected():
    ledger = ledger_with(backend=[hit(1, 100), hit(2, 200)])
    assert codes(ledger.verify_component("backend", [100, 200], [1])) == {"length_mismatch"}


@pytest.mark.parametrize("amount", [-1, 0, math.nan, math.inf, True, "100", None])
def test_invalid_amounts_are_rejected(amount):
    ledger = ledger_with(backend=[hit(1, 100)])
    assert codes(ledger.verify_component("backend", [amount], [1])) == {"invalid_amount"}


@pytest.mark.parametrize("source_id", [True, 1.5, "1", None])
def test_invalid_source_ids_are_rejected(source_id):
    ledger = ledger_with(backend=[hit(1, 100)])
    assert codes(ledger.verify_component("backend", [100], [source_id])) == {"invalid_source_id"}


def test_duplicate_within_a_component_is_rejected():
    ledger = ledger_with(backend=[hit(1, 100)])
    assert codes(ledger.verify_component("backend", [100, 100], [1, 1])) == {"duplicate_source"}


def test_same_source_in_two_components_is_double_counting():
    ledger = ReferenceLedger()
    ledger.register("backend", 1, [hit(1, 100)])
    ledger.register("analytics", 2, [hit(1, 100)])  # retrieved by both searches: associated with both
    issues = ledger.verify_request([("backend", [100], [1]), ("analytics", [100], [1])])
    assert codes(issues) == {"double_counting"}


def test_each_component_alone_may_cite_a_source_retrieved_by_both():
    ledger = ReferenceLedger()
    ledger.register("backend", 1, [hit(1, 100)])
    ledger.register("analytics", 2, [hit(1, 100)])
    assert ledger.verify_request([("backend", [100], [1]), ("analytics", [], [])]) == []


def test_request_rejects_duplicate_and_blank_component_names():
    ledger = ledger_with(backend=[hit(1, 100)])
    assert "duplicate_component" in codes(ledger.verify_request([("Backend", [], []), (" backend ", [], [])]))
    assert "invalid_name" in codes(ledger.verify_request([("  ", [], [])]))


def test_chunks_of_the_same_historical_component_do_not_add_weight():
    ledger = ReferenceLedger()
    summary = ledger.register(
        "backend",
        1,
        [
            hit(1, 120, label="OAuth backend"),
            hit(2, 120, label="oauth  backend"),
            hit(3, 140, label="Ledger", budget_id="B-2"),
        ],
    )
    assert (summary.registered, summary.duplicate_historical_component) == (2, 1)
    assert 2 not in ledger and ledger.canonical_id(2) == 1
    # citing the duplicate is rejected with a pointer to the canonical id; the canonical one is fine
    issues = ledger.verify_component("backend", [120], [2])
    assert codes(issues) == {"duplicate_historical_component"} and "1" in issues[0].message
    assert ledger.verify_component("backend", [120, 140], [1, 3]) == []


def test_same_label_in_different_budgets_are_different_references():
    ledger = ReferenceLedger()
    summary = ledger.register(
        "backend", 1, [hit(1, 120, label="Auth", budget_id="B-1"), hit(2, 130, label="Auth", budget_id="B-2")]
    )
    assert summary.registered == 2 and summary.duplicate_historical_component == 0


def test_duplicate_found_by_another_component_search_grants_that_component_the_canonical_reference():
    ledger = ReferenceLedger()
    ledger.register("backend", 1, [hit(1, 120, label="Auth")])
    ledger.register("analytics", 2, [hit(2, 120, label="Auth")])
    assert ledger.origins(1) == {"backend", "analytics"}


def test_known_chunk_is_not_registered_twice():
    ledger = ReferenceLedger()
    ledger.register("backend", 1, [hit(1, 100)])
    summary = ledger.register("backend", 2, [hit(1, 100)])
    assert summary.already_known == 1 and len(ledger) == 1 and ledger.get(1).first_call == 1


def test_reference_in_the_ledger_is_not_a_relevance_claim():
    # A far, low-scored hit is registered and citable: the ledger proves retrieval in this run, never relevance.
    ledger = ReferenceLedger()
    ledger.register("sap", 1, [hit(1, 100, distance=1.9, relevance_score=-8.0)])
    assert ledger.verify_component("sap", [100], [1]) == []


def test_runs_are_isolated_even_when_interleaved():
    async def run(ledger, source_id, hours):
        ledger.register("backend", 1, [hit(source_id, hours)])
        await asyncio.sleep(0)
        return ledger.verify_component("backend", [hours], [source_id])

    async def main():
        a, b = ReferenceLedger(), ReferenceLedger()
        return await asyncio.gather(run(a, 1, 100), run(b, 1, 999)), a, b

    results, a, b = asyncio.run(main())
    assert results == [[], []] and a.get(1).hours == 100 and b.get(1).hours == 999


def test_ledger_has_no_shared_state_between_instances():
    one, two = ReferenceLedger(), ReferenceLedger()
    one.register("backend", 1, [hit(1, 100, label="X")])
    assert len(two) == 0 and two.canonical_id(1) is None


def test_verify_issues_do_not_leak_content():
    ledger = ledger_with(backend=[hit(1, 100, content="SECRET CLIENT TEXT")])
    messages = json.dumps([i.message for i in ledger.verify_component("backend", [5], [1])])
    assert "SECRET" not in messages
