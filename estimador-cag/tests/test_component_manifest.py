"""Component manifest, scope validation and the dispatcher scope guard (Session 12, group 6)."""

import json

import pytest

from app.foundation.llm.responses import FunctionCall
from app.generation.agentic.agent_trace import calculation_status
from app.generation.agentic.component_manifest import (
    MAX_COMPONENTS,
    ComponentManifest,
    ManifestComponent,
    ManifestError,
    validate_scope,
)
from app.generation.agentic.tool_dispatcher import ToolDispatcher
from tests._agent_fakes import message_item
from tests._agent_scope import (
    ANALYTICS,
    BACKEND,
    FULL,
    MOBILE,
    REFS_PARTIAL,
    SAP,
    Searcher,
    calc_call,
    manifest_of,
    ref,
    resp,
    run_agent,
    search_call,
    standard_script,
)


def mc(id, name="A component", description="Its scope."):
    return ManifestComponent(id, name, description)


# --- the contract --------------------------------------------------------------------------------------------------


def test_valid_manifest_keeps_stable_ids_names_and_descriptions():
    assert FULL.names == (BACKEND, SAP, MOBILE, ANALYTICS)
    assert [c.id for c in FULL.components] == ["business", "sap", "mobile", "analytics"]
    assert FULL.resolve("  business   BACKEND ").id == "business"  # case and spacing do not change the identity
    assert FULL.resolve("Payments") is None
    assert "<components>" in FULL.to_prompt_block() and "Scope of the sap integration." in FULL.to_prompt_block()


@pytest.mark.parametrize(
    "components",
    [
        [],
        [mc("a", "One"), mc("a", "Two")],  # duplicate id
        [mc("a", "Same name"), mc("b", "same   NAME")],  # duplicate normalized name
        [mc("Bad Id", "One")],
        [mc("", "One")],
        [mc("a" * 41, "One")],
        [mc("a", " padded ")],
        [mc("a", "")],
        [mc("a", "x" * 121)],
        [mc("a", "One", "")],
        [mc("a", "One", " padded ")],
        [mc("a", "One", "x" * 501)],
        [mc(f"c{i}", f"Component {i}") for i in range(MAX_COMPONENTS + 1)],
    ],
)
def test_invalid_manifests_are_rejected(components):
    with pytest.raises(ManifestError):
        ComponentManifest.from_components(components)


def test_manifest_is_immutable():
    with pytest.raises(AttributeError):
        FULL.components = ()  # type: ignore[misc]


# --- scope validation ----------------------------------------------------------------------------------------------


def calc(*items):
    return {"components": [{"name": n, "unbudgeted": u, "source_ids": s} for n, u, s in items]}


def test_complete_scope_is_consistent_and_maps_everything():
    report = validate_scope(
        FULL,
        calc((BACKEND, False, [1]), (SAP, True, []), (MOBILE, True, []), (ANALYTICS, False, [3])),
        [BACKEND, ANALYTICS, SAP, MOBILE],
    )
    assert report.consistent and report.omitted == () and report.unknown == () and report.duplicated == ()
    assert report.planned == ("business", "sap", "mobile", "analytics")
    assert report.unbudgeted == ("sap", "mobile") and report.searched_not_calculated == ()


def test_omitted_components_are_reported_in_manifest_order():
    report = validate_scope(FULL, calc((BACKEND, False, [1])), [BACKEND])
    assert report.omitted == ("sap", "mobile", "analytics") and report.consistent


def test_unknown_and_duplicated_components_break_consistency():
    report = validate_scope(FULL, calc((BACKEND, False, [1]), ("Payments", False, [2]), (BACKEND, False, [1])), [])
    assert report.unknown == ("Payments",) and report.duplicated == ("business backend",) and not report.consistent


def test_identity_changes_that_only_alter_case_or_spacing_are_reported_as_renamed():
    report = validate_scope(FULL, calc(("business   backend", False, [1])), [])
    assert report.renamed == (("business   backend", BACKEND),) and report.calculated == ("business",)


def test_search_and_calculation_correspondence():
    report = validate_scope(FULL, calc((BACKEND, False, [1]), (ANALYTICS, False, [3])), [BACKEND, SAP])
    assert report.searched == ("business", "sap")
    assert report.searched_not_calculated == ("sap",)  # searched but missing from the calculation
    assert report.calculated_without_search == ("analytics",)  # cited references without any search for it


def test_unbudgeted_components_are_not_flagged_as_calculated_without_search():
    report = validate_scope(FULL, calc((SAP, True, [])), [])
    assert report.calculated_without_search == () and report.unbudgeted == ("sap",)


def test_no_calculation_means_everything_is_omitted():
    report = validate_scope(FULL, None, [])
    assert report.omitted == report.planned and report.consistent


# --- dispatcher scope guard ----------------------------------------------------------------------------------------


def call(name, args, call_id="c1"):
    return FunctionCall(call_id=call_id, name=name, arguments=json.dumps(args))


SEARCH = {
    "query": "payments backend",
    "component_name": BACKEND,
    "component_type": None,
    "date_range": None,
    "sectors": None,
}


async def test_dispatcher_rejects_unplanned_component_names_in_searches_and_calculations():
    d = ToolDispatcher(Searcher({BACKEND: [ref(1, 100, "A")]}), manifest=FULL)
    bad_search = await d.dispatch(call("search_budgets", {**SEARCH, "component_name": "Payments"}))
    assert not bad_search.ok and bad_search.error_kind == "unknown_component"
    assert bad_search.result["error"]["planned_components"] == list(FULL.names) and d.ledger.entries() == []
    bad_calc = await d.dispatch(
        call("calculate_estimate", {"components": [{"name": "Payments", "reference_amounts": [], "source_ids": []}]})
    )
    assert bad_calc.error_kind == "unknown_component" and "Payments" not in bad_calc.output


async def test_dispatcher_accepts_planned_names_regardless_of_case_and_records_searches():
    d = ToolDispatcher(Searcher({"BUSINESS backend": [ref(1, 100, "A")]}), manifest=FULL)
    ok = await d.dispatch(call("search_budgets", {**SEARCH, "component_name": "BUSINESS backend"}))
    assert ok.ok and d.searched_components == ["BUSINESS backend"]
    calc_ok = await d.dispatch(
        call(
            "calculate_estimate",
            {"components": [{"name": "business BACKEND", "reference_amounts": [100], "source_ids": [1]}]},
        )
    )
    assert calc_ok.ok  # the ledger origin and the manifest agree on the identity


async def test_exploratory_search_without_a_component_is_still_allowed_with_a_manifest():
    d = ToolDispatcher(Searcher({}), manifest=FULL)
    assert (await d.dispatch(call("search_budgets", {**SEARCH, "component_name": None}))).ok


async def test_dispatcher_without_a_manifest_behaves_as_before():
    d = ToolDispatcher(Searcher({"Anything": [ref(1, 100, "A")]}))
    assert (await d.dispatch(call("search_budgets", {**SEARCH, "component_name": "Anything"}))).ok


# --- the agent run with a manifest ------------------------------------------------------------------------------------


async def test_the_run_gets_the_scope_in_its_prompt_and_reports_what_was_searched():
    run = await run_agent(standard_script(REFS_PARTIAL, FULL), REFS_PARTIAL)
    assert run.loop_completed and run.manifest == FULL
    assert run.trace.prompt_version == "v2"
    assert set(run.searched_components) == set(FULL.names)


async def test_manifest_block_precedes_the_transcript_and_the_plan_is_not_taken_from_the_calculation():
    from app.foundation.llm.responses import ResponsesClient
    from app.generation.agentic.estimation_agent import EstimationAgent
    from tests._agent_fakes import FakeResponsesClient
    from tests._agent_scope import AUTH, TRANSCRIPT, settings

    fake = FakeResponsesClient([resp([message_item("x")], 1)])
    cfg = settings()
    await EstimationAgent(cfg, ResponsesClient(cfg, client=fake), Searcher({})).run(
        TRANSCRIPT, authorization=AUTH, manifest=FULL
    )
    content = fake.requests[0]["input"][0]["content"]
    assert content.index("<components>") < content.index("<transcript>")
    assert "Use EXACTLY the planned component names" in fake.requests[0]["instructions"]


async def test_planned_component_with_unknown_name_is_rejected_by_the_tool_and_can_be_fixed():
    script = [
        resp([search_call("Payments", "s0")], 1),
        resp([search_call(BACKEND, "s1")], 2),
        resp([calc_call("c", (BACKEND, [940, 1150], [1, 2]))], 3),
        resp([message_item("done")], 4),
    ]
    run = await run_agent(script, REFS_PARTIAL, manifest_of(BACKEND))
    statuses = [a.status for s in run.trace.steps for a in s.actions]
    assert statuses == ["unknown_component", "ok", "ok"] and run.loop_completed


# --- calculation status (what later actions do to the last calculation) ----------------------------------------------------


async def test_calculation_status_follows_the_actions_that_really_ran():
    base = [
        resp([search_call(BACKEND, "s")], 1),
        resp([calc_call("c", (BACKEND, [940, 1150], [1, 2]))], 2),
    ]
    one = manifest_of(BACKEND)
    current = await run_agent([*base, resp([message_item("x")], 3)], REFS_PARTIAL, one)
    stale = await run_agent(
        [*base, resp([search_call(BACKEND, "s2", "another backend query")], 3), resp([message_item("x")], 4)],
        REFS_PARTIAL,
        one,
    )
    failed = await run_agent(
        [*base, resp([calc_call("c2", (BACKEND, [1], [999]))], 3), resp([message_item("x")], 4)], REFS_PARTIAL, one
    )
    recovered = await run_agent(
        [
            *base,
            resp([search_call(BACKEND, "s2", "another backend query")], 3),
            resp([calc_call("c3", (BACKEND, [940, 1150], [1, 2]))], 4),
            resp([message_item("x")], 5),
        ],
        REFS_PARTIAL,
        one,
    )
    assert [calculation_status(r.trace) for r in (current, stale, failed, recovered)] == [
        "current",
        "stale_after_search",
        "superseded_by_failed_attempt",
        "current",
    ]
    none = await run_agent([resp([message_item("x")], 1)], {}, one)
    assert calculation_status(none.trace) == "none"
