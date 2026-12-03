"""`search_budgets` adapter over the existing retriever (Session 12, group 4). Offline fakes, no semantic claims."""

import pytest

from app.config import Settings
from app.domain.budget_search import BudgetReferenceSearcher, component_label, enriched_query
from app.foundation.llm.runtime_config import RetrievalToggles
from app.generation.agentic.estimation_tools import ReferenceSearchError, SearchSpec
from app.generation.rag.errors import EmbedderUnavailableError, RetrievalError
from app.generation.rag.retriever import NO_VECTOR_DISTANCE, RetrievalFilters
from tests._agent_fakes import FakeChunkRetriever, chunk_from_stub, stub_reference


def _settings(**kw) -> Settings:
    return Settings(llm_provider="openai", openai_api_key="sk-test", _env_file=None, **kw)


class FakeRuntime:
    def __init__(self, toggles):
        self._toggles = toggles

    async def effective(self):
        return self._toggles


def _toggles(**kw):
    values = dict(RetrievalToggles.from_settings(_settings()).__dict__)
    values.update(kw)
    return RetrievalToggles(**values)


def _searcher(chunks=None, *, settings=None, runtime=None, error=None):
    retriever = FakeChunkRetriever(chunks, error=error)
    return BudgetReferenceSearcher(settings or _settings(), retriever, runtime_retrieval=runtime), retriever


async def test_delegates_to_the_existing_retriever_with_budget_component_filter():
    chunks = [chunk_from_stub(stub_reference(1, "Auth", 940)), chunk_from_stub(stub_reference(2, "Ledger", 1150))]
    searcher, retriever = _searcher(chunks)
    outcome = await searcher.search(SearchSpec(query="payments backend", component_name="backend"))
    assert len(retriever.calls) == 1
    call = retriever.calls[0]
    assert call["filters"] == RetrievalFilters(chunk_types=["budget_component"])
    assert call["top_k"] == 5 and call["distance_threshold"] == 0.6 and call["rerank_top_n"] == 5
    assert call["query_text"] == "payments backend"
    assert [h.source_id for h in outcome.hits] == [1, 2] and [h.hours for h in outcome.hits] == [940.0, 1150.0]


async def test_search_mode_and_rerank_come_from_runtime_config_with_the_same_precedence():
    runtime = FakeRuntime(_toggles(search_mode="hybrid", rerank=True))
    searcher, retriever = _searcher([], runtime=runtime)
    outcome = await searcher.search(SearchSpec(query="analytics dashboard"))
    assert retriever.calls[0]["search_mode"] == "hybrid" and retriever.calls[0]["rerank"] is True
    assert outcome.applied["search_mode"] == "hybrid" and outcome.applied["rerank"] is True


async def test_without_runtime_config_the_settings_defaults_apply():
    searcher, retriever = _searcher([], settings=_settings(retrieval_search_mode="hybrid", reranker_enabled=True))
    await searcher.search(SearchSpec(query="analytics dashboard"))
    assert retriever.calls[0]["search_mode"] == "hybrid" and retriever.calls[0]["rerank"] is True


async def test_agent_parameters_are_used_and_rag_defaults_are_untouched():
    settings = _settings(agent_search_top_k=3, agent_search_distance_threshold=0.45)
    chunks = [chunk_from_stub(stub_reference(i, f"C{i}", 100 + i)) for i in range(1, 8)]
    searcher, retriever = _searcher(chunks, settings=settings)
    outcome = await searcher.search(SearchSpec(query="some component"))
    call = retriever.calls[0]
    assert (call["top_k"], call["distance_threshold"], call["rerank_top_n"]) == (3, 0.45, 3)
    assert len(outcome.hits) == 3
    assert (settings.retrieval_top_k, settings.retrieval_distance_threshold, settings.rerank_top_n) == (10, 0.6, 5)


async def test_filters_years_and_sectors_are_passed_exactly_without_widening():
    searcher, retriever = _searcher([])
    await searcher.search(
        SearchSpec(query="integration", project_year_min=2022, project_year_max=2024, sectors=("finance", "healthcare"))
    )
    assert retriever.calls[0]["filters"] == RetrievalFilters(
        sectors=["finance", "healthcare"],
        project_year_min=2022,
        project_year_max=2024,
        chunk_types=["budget_component"],
    )
    await searcher.search(SearchSpec(query="integration", project_year_min=2023))
    assert retriever.calls[1]["filters"].project_year_max is None and retriever.calls[1]["filters"].sectors is None


async def test_component_type_is_only_a_query_hint_and_never_a_filter():
    searcher, retriever = _searcher([])
    await searcher.search(SearchSpec(query="app for drivers", component_type="mobile"))
    call = retriever.calls[0]
    assert call["query_text"] == "app for drivers mobile"
    assert call["filters"] == RetrievalFilters(chunk_types=["budget_component"])  # nothing about component type
    assert enriched_query(SearchSpec(query="x y z", component_type="other")) == "x y z"
    assert enriched_query(SearchSpec(query="x y z")) == "x y z"


async def test_historical_task_chunks_are_never_mixed_with_components():
    task = chunk_from_stub(stub_reference(9, "Push notifications", 20), chunk_type="historical_task")
    other = chunk_from_stub(stub_reference(10, "Transcript", 30), collection="transcript")
    good = chunk_from_stub(stub_reference(1, "Auth", 940))
    searcher, retriever = _searcher([task, other, good])
    outcome = await searcher.search(SearchSpec(query="auth"))
    assert [h.source_id for h in outcome.hits] == [1] and outcome.excluded_other_granularity == 2
    assert retriever.calls[0]["filters"].chunk_types == ["budget_component"]


async def test_empty_results_are_explicit():
    searcher, _ = _searcher([])
    outcome = await searcher.search(SearchSpec(query="sap idoc integration"))
    assert outcome.hits == () and outcome.retrieved == 0


@pytest.mark.parametrize("hours", [None, 0, -3])
async def test_references_without_usable_hours_are_excluded_and_counted(hours):
    bad = chunk_from_stub(stub_reference(5, "NoHours", hours))
    if hours is not None:  # the text carries the number, so make the metadata the source of the invalid value
        bad = bad.model_copy(update={"estimated_hours": float(hours)})
    searcher, _ = _searcher([bad, chunk_from_stub(stub_reference(6, "Ok", 100))])
    outcome = await searcher.search(SearchSpec(query="ok"))
    assert [h.source_id for h in outcome.hits] == [6] and outcome.excluded_without_usable_hours == 1


async def test_hours_fall_back_to_the_chunk_text_like_the_gate_does():
    chunk = chunk_from_stub(stub_reference(1, "Auth", 940)).model_copy(update={"estimated_hours": None})
    searcher, _ = _searcher([chunk])
    assert (await searcher.search(SearchSpec(query="auth"))).hits[0].hours == 940.0


async def test_non_finite_metadata_hours_are_excluded():
    chunk = chunk_from_stub(stub_reference(1, "Auth", 940)).model_copy(update={"estimated_hours": float("inf")})
    searcher, _ = _searcher([chunk])
    outcome = await searcher.search(SearchSpec(query="auth"))
    assert outcome.hits == () and outcome.excluded_without_usable_hours == 1


async def test_identity_provenance_and_scores_are_preserved_without_mixing_distance_and_rerank_score():
    chunk = chunk_from_stub(
        stub_reference(4, "Ledger", 140, budget_id="BUD-9", sector="healthcare", year=2023)
    ).model_copy(update={"relevance_score": 7.25, "distance": 0.31})
    lexical = chunk_from_stub(stub_reference(5, "Reports", 60, distance=NO_VECTOR_DISTANCE))
    searcher, _ = _searcher([chunk, lexical])
    first, second = (await searcher.search(SearchSpec(query="ledger"))).hits
    assert (first.source_id, first.budget_id, first.document_id, first.sector, first.project_year) == (
        4,
        "BUD-9",
        40,
        "healthcare",
        2023,
    )
    assert first.distance == 0.31 and first.relevance_score == 7.25 and first.has_vector_distance is True
    assert first.component_label == "Ledger" and "Component: Ledger" in first.content
    assert second.has_vector_distance is False and second.relevance_score is None


async def test_applied_parameters_are_reported_including_the_threshold_semantics():
    searcher, _ = _searcher([])
    applied = (await searcher.search(SearchSpec(query="x y z", project_year_min=2022))).applied
    assert applied["top_k"] == 5 and applied["distance_threshold"] == 0.6 and applied["project_year_min"] == 2022
    assert "vector branch only" in applied["distance_threshold_applies_to"]


@pytest.mark.parametrize("error", [RetrievalError("db password=x"), EmbedderUnavailableError("no key sk-live")])
async def test_retrieval_failures_become_a_sanitized_search_error(error):
    searcher, _ = _searcher(error=error)
    with pytest.raises(ReferenceSearchError) as info:
        await searcher.search(SearchSpec(query="auth"))
    assert str(info.value) == "reference search failed" and info.value.__cause__ is None


async def test_unexpected_errors_are_not_swallowed():
    searcher, _ = _searcher(error=ValueError("bug"))
    with pytest.raises(ValueError):
        await searcher.search(SearchSpec(query="auth"))


def test_component_label_is_read_from_the_structural_chunk_text():
    assert component_label("[Project: p]\n\nComponent: OAuth 2.0 backend\nDescription: d") == "OAuth 2.0 backend"
    assert component_label("no label here") is None


async def test_the_fake_retriever_is_not_a_semantic_evaluation():
    # The fake returns exactly what the test scripts: it can say nothing about the relevance of real retrieval.
    chunks = [chunk_from_stub(stub_reference(1, "Totally unrelated", 10))]
    searcher, _ = _searcher(chunks)
    assert (await searcher.search(SearchSpec(query="SAP integration"))).hits[0].source_id == 1


def test_the_searcher_is_wired_with_the_real_retriever_type_only_through_dependencies():
    from app.dependencies import get_budget_reference_searcher

    retriever, runtime = FakeChunkRetriever(), FakeRuntime(_toggles())
    searcher = get_budget_reference_searcher(retriever=retriever, runtime_retrieval=runtime)
    assert isinstance(searcher, BudgetReferenceSearcher)
