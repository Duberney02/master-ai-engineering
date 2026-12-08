"""Session 13 · LangGraph workflow, offline (S13-AC01..AC08, AC10, AC12 offline half, AC13).

Everything external is a fake (classifier, selector, searcher, in-memory checkpointer, local span exporter). The tests
check engineering contracts: topology, state, node purity, single extraction, verifiable evidence, deterministic
figures, internal status, thread isolation and spans without content. They prove no semantic quality.
"""

import copy
import hashlib
import json
import operator
import typing
from pathlib import Path

import pytest

from app.config import ModelPrice
from app.domain.adaptive_estimation import AdaptiveEstimationError
from app.domain.graph import NODE_NAMES, EstimationState, GraphDeps, QualityParams, RunContext
from app.domain.graph.nodes import make_nodes
from app.domain.graph.state import BudgetMatch
from app.generation.agentic.complexity_router import ComplexityRouter
from tests._adaptive import (
    COMPLEX_CLASSIFICATION,
    PARTIAL_REFS,
    SIMPLE_CLASSIFICATION,
    ClassifierGenerator,
)
from tests._agent_scope import ANALYTICS, BACKEND, FULL, MOBILE, SAP, Searcher
from tests._graph import ALL_REFS, TRANSCRIPT, GraphHarness, SelectionGenerator

PRICE = ModelPrice(input=0.25, output=2.0)
pytestmark = [
    pytest.mark.filterwarnings("ignore:No logs or spans will be created"),
    pytest.mark.filterwarnings("ignore:Failed to introspect calling code"),  # Logfire not configured in these tests
]


async def _run(h: GraphHarness, transcript=TRANSCRIPT, project=False):
    return await h.conductor.run(transcript, project=project)


# --- AC01: topology -----------------------------------------------------------------------------------------------


def test_ac01_graph_has_five_sequential_nodes():
    h = GraphHarness()
    drawable = h.graph.get_graph()
    nodes = [n for n in drawable.nodes if not n.startswith("__")]
    assert (
        nodes
        == list(NODE_NAMES)
        == [
            "extract_requirements",
            "classify_components",
            "search_budgets",
            "generate_estimate",
            "validate_and_consolidate",
        ]
    )
    edges = {(e.source, e.target) for e in drawable.edges}
    chain = ["__start__", *NODE_NAMES, "__end__"]
    assert edges == set(zip(chain, chain[1:], strict=False))
    assert all(not e.conditional for e in drawable.edges)


# --- AC02: typed state and accumulating reducers ------------------------------------------------------------------


def test_ac02_state_is_typed_with_accumulating_reducers():
    hints = typing.get_type_hints(EstimationState, include_extras=True)
    for field in ("transcript", "requirements", "components", "budget_matches", "estimate", "status", "errors"):
        assert field in hints
    matches, errors = hints["budget_matches"], hints["errors"]
    assert (
        typing.get_args(matches)[1] is operator.add and typing.get_args(typing.get_args(matches)[0])[0] is BudgetMatch
    )
    assert typing.get_args(errors)[1] is operator.add and typing.get_args(typing.get_args(errors)[0])[0] is str
    assert set(typing.get_args(hints["status"])) == {"validated", "needs_review"}


@pytest.mark.asyncio
async def test_ac02_final_state_is_serializable_and_free_of_infrastructure():
    h = GraphHarness()
    await _run(h)
    saved = h.saver.get_tuple({"configurable": {"thread_id": next(iter(h.saver.storage))}})
    values = saved.checkpoint["channel_values"]
    assert set(values) >= {"transcript", "requirements", "components", "budget_matches", "estimate", "status", "errors"}
    flat = repr(values)
    for forbidden in ("embedding", "RunContext", "Ledger", "Searcher", "sk-test"):
        assert forbidden not in flat


# --- AC03: nodes do not mutate and return partial updates ---------------------------------------------------------


@pytest.mark.asyncio
async def test_ac03_nodes_do_not_mutate_and_return_partial_updates():
    h = GraphHarness()
    router = ComplexityRouter(h.cfg, ClassifierGenerator(COMPLEX_CLASSIFICATION))
    routed = await router.classify(TRANSCRIPT)
    from app.domain.graph.selection_budget import SelectionTarget, SelectionUsage

    nodes = make_nodes(GraphDeps(searcher=Searcher(ALL_REFS)))
    run = RunContext(
        routed=routed,
        thread_id="t",
        request_id=None,
        selection_generate=h.selector,
        validation_generate=h.rag_generator,
        quality=QualityParams(0.05, False, None),
        selection_usage=SelectionUsage(SelectionTarget.resolve(h.cfg)),
        on_search=lambda count: None,
    )
    config = {"configurable": {"run_context": run}}
    state: dict = {"transcript": TRANSCRIPT, "budget_matches": [], "errors": []}
    expected_keys = {
        "extract_requirements": {"requirements"},
        "classify_components": {"components"},
        "search_budgets": {"budget_matches"},
        "generate_estimate": {"selection", "estimate", "errors"},
        "validate_and_consolidate": {"estimate", "status"},
    }
    for name in NODE_NAMES:
        before = copy.deepcopy(state)
        update = await nodes[name](state, config)
        assert state == before, f"{name} mutated its input state"
        assert set(update) == expected_keys[name]
        # apply the reducers like the runtime does
        for key, value in update.items():
            state[key] = state.get(key, []) + value if key in ("budget_matches", "errors") else value
    assert state["status"] == "validated"


# --- AC04: one extraction, manifest preserved ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ac04_single_classification_and_manifest_preserved():
    h = GraphHarness()
    outcome = await _run(h)
    assert len(h.classifier.calls) == 1  # the router's call is the only extraction
    assert len(h.selector.calls) == 1  # selection of evidence, not extraction
    names = [m.name for m in outcome.estimate.modules]
    assert names == list(FULL.names)  # the router's manifest, same order and names
    stages = {s.stage: s for s in outcome.usage_by_stage}
    assert stages["classification"].calls == 1 and stages["selection"].calls == 1


# --- AC05: sequential retrieval per component ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ac05_retrieval_is_sequential_per_component():
    h = GraphHarness()
    await _run(h)
    assert h.searcher_calls == list(FULL.names)


# --- AC06: verified references and deterministic calculation --------------------------------------------------------


@pytest.mark.asyncio
async def test_ac06_figures_come_from_the_calculator_and_invented_ids_are_dropped():
    invented = {BACKEND: [1, 2, 999], SAP: [10, 11], MOBILE: [20, 21], ANALYTICS: [3, 4, 20]}
    h = GraphHarness(selector=SelectionGenerator(invented, summary="The backend takes 9999 hours."))
    outcome = await _run(h)
    estimate = outcome.estimate
    # Backend: median(940, 1150)=1045 -> 1201.8 h -> 150.2 d ; hours never come from the model
    backend = next(m for m in estimate.modules if m.name == BACKEND).tasks[0]
    assert backend.engineer_days == 150.2
    assert {s.chunk_id for s in backend.sources} == {1, 2}  # 999 (unknown) dropped
    analytics = next(m for m in estimate.modules if m.name == ANALYTICS).tasks[0]
    assert {s.chunk_id for s in analytics.sources} == {3, 4}  # 20 belongs to another component: dropped
    assert "9999" not in estimate.reasoning  # narrative with invented figures is discarded by the assembler


@pytest.mark.asyncio
async def test_ac06_selection_may_discard_insufficient_references():
    h = GraphHarness(selector=SelectionGenerator({BACKEND: [1], SAP: [], MOBILE: [20], ANALYTICS: [3]}))
    outcome = await _run(h)
    sap = next(m for m in outcome.estimate.modules if m.name == SAP).tasks[0]
    assert sap.grounded is False  # an empty selection is an unbudgeted line, not zero
    assert outcome.status == "partial"


# --- AC07: quality controls, abstention, integrity -----------------------------------------------------------------


@pytest.mark.asyncio
async def test_ac07_status_validated_and_needs_review():
    full = await _run(GraphHarness())
    assert full.agent["graph_status"] == "validated" and full.cacheable is True
    partial = await _run(GraphHarness(refs=PARTIAL_REFS))
    assert partial.agent["graph_status"] == "needs_review"
    assert partial.status == "partial" and partial.cacheable is False


@pytest.mark.asyncio
@pytest.mark.parametrize("violation", ["unknown", "duplicate", "missing_id", "repeated_id", "foreign_id"])
async def test_s13r_selection_violations_survive_normalization(violation):
    class Selector(SelectionGenerator):
        async def __call__(self, messages, accept=None, **options):
            answer = await super().__call__(messages, accept, **options)
            data = json.loads(answer.text)
            rows = data["components"]
            if violation == "unknown":
                rows.append({"name": "Componente ajeno", "source_ids": [999]})
            elif violation == "duplicate":
                rows.append({"name": f" {BACKEND.lower()} ", "source_ids": [2, 999]})
            else:
                rows[0]["source_ids"].append({"missing_id": 999, "repeated_id": 1, "foreign_id": 20}[violation])
            return answer.model_copy(update={"text": json.dumps(data)})

    h = GraphHarness(selector=Selector({BACKEND: [1], SAP: [10], MOBILE: [20], ANALYTICS: [3]}))
    outcome = await _run(h)
    saved = h.saver.get_tuple({"configurable": {"thread_id": outcome.agent["thread_id"]}})
    state = saved.checkpoint["channel_values"]
    if violation in {"unknown", "duplicate"}:
        assert f"selection_{violation}_components:1" in state["errors"]
    if violation == "duplicate":  # dos infracciones de la misma fila: alias duplicado e ID inexistente
        assert "selection_reference_unknown:1" in state["errors"]
    assert "selection_discarded_references:1" in state["errors"]
    assert state["selection"][BACKEND] == [1]
    assert outcome.status == "complete"
    assert outcome.agent["graph_status"] == "needs_review" and not outcome.cacheable


@pytest.mark.asyncio
async def test_s13r_gate_degrades_even_if_confidence_is_already_low():
    h = GraphHarness(
        selector=SelectionGenerator({BACKEND: [1], SAP: [10], MOBILE: [20], ANALYTICS: [3]}),
        hallucination_numeric_tolerance=0.05,
    )
    outcome = await _run(h)
    assert outcome.status == "complete" and outcome.estimate.confidence == "low"
    assert outcome.agent["graph_status"] == "needs_review" and not outcome.cacheable


@pytest.mark.asyncio
async def test_s13r_rejected_narrative_prevents_validated():
    outcome = await _run(GraphHarness(selector=SelectionGenerator(summary=f"{BACKEND}: 9999 hours.")))
    assert outcome.status == "complete"
    assert "9999" not in outcome.estimate.reasoning
    assert outcome.agent["graph_status"] == "needs_review" and not outcome.cacheable


@pytest.mark.asyncio
async def test_ac07_no_evidence_is_an_honest_abstention_needs_review():
    h = GraphHarness(refs={})
    outcome = await _run(h)
    assert outcome.agent["graph_status"] == "needs_review"
    assert outcome.estimate.confidence == "insufficient" and outcome.status == "insufficient"
    assert h.selector.calls == []  # nothing to select, no call made


@pytest.mark.asyncio
async def test_ac07_invalid_selector_output_is_a_sanitized_error_not_a_valid_estimate():
    class Broken(SelectionGenerator):
        async def __call__(self, messages, accept=None, **options):
            c = await super().__call__(messages, accept, **options)
            return c.model_copy(update={"text": "not json"}) if hasattr(c, "model_copy") else _replace_text(c)

    def _replace_text(c):
        from dataclasses import replace

        return replace(c, text="not json")

    h = GraphHarness(selector=Broken())
    with pytest.raises(AdaptiveEstimationError) as err:
        await _run(h)
    assert err.value.status_code == 502 and err.value.detail == "Adaptive estimation failed"
    assert err.value.kind == "graph_selection_invalid_output"


# --- AC08/AC13: contracts, activation, no fallback ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ac08_projection_and_estimate_contract_unchanged():
    h = GraphHarness()
    outcome = await _run(h, project=True)
    assert outcome.result is not None and outcome.result.model_dump()  # existing business projection
    assert "status" not in outcome.estimate.model_dump()  # the academic status is NOT an HTTP field
    assert outcome.cacheable is True


@pytest.mark.asyncio
async def test_ac13_rag_route_is_untouched_by_the_engine():
    h = GraphHarness(classifier=ClassifierGenerator(SIMPLE_CLASSIFICATION))
    with pytest.raises(Exception):  # RAG runs over the (empty) fake retriever; the graph must not be involved
        await _run(h)
    assert h.searcher_calls == []


@pytest.mark.asyncio
async def test_ac13_no_silent_fallback_when_the_engine_is_missing():
    h = GraphHarness()
    h.conductor._graph_engine = None
    with pytest.raises(AdaptiveEstimationError) as err:
        await _run(h)
    assert err.value.kind == "graph_unavailable"


def test_ac13_switch_is_off_by_default_and_validated():
    from app.config import Settings

    assert Settings(_env_file=None).langgraph_orchestration_enabled is False
    with pytest.raises(ValueError, match="LANGGRAPH_ORCHESTRATION_ENABLED requires"):
        Settings(_env_file=None, langgraph_orchestration_enabled=True)


@pytest.mark.asyncio
async def test_ac13_cache_namespace_has_engine_identity_only_when_enabled():
    on = GraphHarness()
    off = GraphHarness(langgraph_orchestration_enabled=False, database_url=None)
    assert await on.conductor.namespace() != await off.conductor.namespace()


# --- AC10: independent thread ids ----------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ac10_each_execution_gets_a_new_thread_and_state_does_not_accumulate():
    h = GraphHarness()
    first = await _run(h)
    second = await _run(h)
    assert first.agent["thread_id"] != second.agent["thread_id"]
    for outcome in (first, second):
        tup = h.saver.get_tuple({"configurable": {"thread_id": outcome.agent["thread_id"]}})
        values = tup.checkpoint["channel_values"]
        assert len(values["budget_matches"]) == 8  # 2 + 2 + 2 + 2: no duplication by the reducer, none across threads
        assert values["errors"] == []


@pytest.mark.asyncio
async def test_ac10_idempotent_hit_creates_no_thread():
    h = GraphHarness()
    long_transcript = TRANSCRIPT * 2
    await h.conductor.from_transcript(long_transcript, "key-1", legacy=_unused)
    threads = len(h.saver.storage)
    await h.conductor.from_transcript(long_transcript, "key-1", legacy=_unused)
    assert len(h.saver.storage) == threads == 1


async def _unused():
    raise AssertionError("not the legacy path")


# --- AC12 (offline half): exactly one span per node, without content --------------------------------------------------


@pytest.mark.asyncio
async def test_ac12_offline_one_span_per_node_and_no_sensitive_content(capfire):
    h = GraphHarness()
    outcome = await _run(h)
    spans = [s for s in capfire.exporter.exported_spans_as_dict() if s["name"].startswith("graph.node")]
    assert [s["attributes"]["node"] for s in spans] == list(NODE_NAMES)
    for span in spans:
        attrs = span["attributes"]
        assert attrs["thread_id"] == outcome.agent["thread_id"]
        assert "duration_ms" in attrs
    last = spans[-1]["attributes"]
    assert last["validation_status"] == "validated" and last["component_count"] == 4 and last["reference_count"] == 8
    dump = repr(capfire.exporter.exported_spans_as_dict())
    for secret in (
        "business backend",
        "SAP ERP",
        "couriers",
        "Scope of the",
        "Estimated hours",
        "select which retrieved",  # the selection prompt
        "Selected.",  # the provider answer
        "Component:",  # reference text
    ):
        assert secret.lower() not in dump.lower()


# --- D08: the academic transcript is the one pinned by S12 ------------------------------------------------------------


def test_d08_academic_transcript_is_the_pinned_s12_fixture():
    path = Path(__file__).parent.parent / "data/complexity_router/transcripts/c02_academic_complex.txt"
    assert hashlib.sha256(path.read_bytes()).hexdigest() == (
        "cc8cd536db246b2d5b189e746c990927c8c4d71abab2eee91fe2dc8ef5303c35"
    )
    from tests.test_router_dataset import PINNED

    assert PINNED["c02_academic_complex"] == hashlib.sha256(path.read_bytes()).hexdigest()


# --- AC06: the shared assembly primitive keeps the S12 guarantees ---------------------------------------------------------


@pytest.mark.asyncio
async def test_ac06_shared_primitive_equals_the_manual_assembly():
    from app.domain.agent_estimate import EstimateAssemblyError, assemble_estimate, assemble_from_selection
    from tests._agent_scope import run_agent, standard_script

    run = await run_agent(standard_script(ALL_REFS, FULL), ALL_REFS, FULL)
    manual = assemble_estimate(run, FULL)
    selection = {c.name: [h.source_id for h in ALL_REFS[c.name]] for c in FULL.components}
    shared = assemble_from_selection(FULL, run.ledger, selection, searched=run.searched_components, narrative="Done.")
    assert shared.estimate.model_dump() == manual.estimate.model_dump()
    assert shared.status == manual.status == "complete"
    # integrity: a source shared by two components, or never retrieved for the component, is refused
    with pytest.raises(EstimateAssemblyError, match="unverified_references"):
        assemble_from_selection(
            FULL,
            run.ledger,
            {**selection, SAP: [*selection[SAP], selection[MOBILE][0]]},
            searched=run.searched_components,
        )
    with pytest.raises(EstimateAssemblyError, match="unbudgeted_without_search"):
        assemble_from_selection(FULL, run.ledger, {}, searched=[])


# --- review: evidence in the checkpoint, errors in spans, technical ceilings -------------------------------------------


@pytest.mark.asyncio
async def test_review_checkpoint_keeps_ids_hours_provenance_and_citations():
    h = GraphHarness()
    outcome = await _run(h)
    values = h.saver.get_tuple({"configurable": {"thread_id": outcome.agent["thread_id"]}}).checkpoint["channel_values"]
    match = next(m for m in values["budget_matches"] if m["source_id"] == 1)
    assert match["hours"] == 940.0 and match["component_id"] == "business" and match["budget_id"] == "BUD-T-001"
    assert match["document_id"] == 10 and match["sector"] == "finance" and match["project_year"] == 2024
    assert "content" not in match  # ids and provenance, never the reference text
    assert values["selection"][BACKEND] == [1, 2]
    task = values["estimate"]["modules"][0]["tasks"][0]
    assert task["sources"][0]["chunk_id"] == 1 and task["sources"][0]["evidence"]  # literal evidence of the estimate


@pytest.mark.asyncio
async def test_review_exception_text_never_reaches_spans(capfire):
    class Leaky(SelectionGenerator):
        async def __call__(self, messages, accept=None, **options):
            raise RuntimeError("provider said: TOP-SECRET-CLIENT-NAME password=hunter2")

    h = GraphHarness(selector=Leaky())
    with pytest.raises(Exception):
        await _run(h)
    dump = repr(capfire.exporter.exported_spans_as_dict())
    assert "TOP-SECRET" not in dump and "hunter2" not in dump and "exception.message" not in dump
    assert "RuntimeError" in dump  # only the type is exported


@pytest.mark.asyncio
async def test_review_technical_ceilings_are_enforced():
    from app.generation.agentic.component_manifest import ComponentManifest

    h = GraphHarness(agent_max_tool_calls=3)  # the 4-component manifest exceeds the search ceiling
    h.graph = None
    from app.domain.graph import GraphDeps, LangGraphEstimationEngine, build_graph

    deps = GraphDeps(searcher=Searcher(ALL_REFS), max_searches=3)
    h.conductor._graph_engine = LangGraphEstimationEngine(build_graph(h.saver, deps))
    with pytest.raises(AdaptiveEstimationError) as err:
        await _run(h)
    assert err.value.kind == "graph_search_limit_exceeded"
    assert ComponentManifest is not None
    deps = GraphDeps(searcher=Searcher(ALL_REFS), max_cost_usd=0.0001)
    h.conductor._graph_engine = LangGraphEstimationEngine(build_graph(h.saver, deps))
    with pytest.raises(AdaptiveEstimationError) as err:
        await _run(h)
    assert err.value.kind == "graph_budget_limit_exceeded"  # selection completion costs 0.001 > 0.0001
