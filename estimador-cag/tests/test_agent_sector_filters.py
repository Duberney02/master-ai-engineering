"""Sector filter contract and bounded recovery (Session 12 stabilization). Offline.

The fakes script the corpus; they prove that PYTHON separates an invalid filter from "no evidence", never that a real
model will behave better. The sequence of run 4 of task 10.2 (an invented `Fintech` filter against a corpus whose
sector is `finance`) is reproduced as a contract test.
"""

import asyncio
import json

import pytest

from app.foundation.llm.responses import FunctionCall
from app.generation.agentic.estimation_tools import MAX_LISTED_SECTORS, ReferenceSearchError, SearchOutcome, SearchSpec
from app.generation.agentic.reference_ledger import ReferenceHit
from app.generation.agentic.tool_dispatcher import ToolDispatcher

CORPUS = ("education", "finance", "health", "retail")


def hit(source_id, hours=120.0, sector="finance"):
    return ReferenceHit(
        source_id=source_id, hours=hours, budget_id=f"B-{source_id}", sector=sector, component_label="x"
    )


class CorpusSearcher:
    """Scripted corpus: `by_sector[sector]` hits; the unfiltered search returns the union."""

    def __init__(self, by_sector, *, catalog=CORPUS, catalog_error=False, search_error_when_unfiltered=False):
        self.by_sector = by_sector
        self.catalog = catalog
        self.catalog_error = catalog_error
        self.search_error_when_unfiltered = search_error_when_unfiltered
        self.specs: list[SearchSpec] = []
        self.catalog_calls = 0

    async def available_sectors(self):
        self.catalog_calls += 1
        if self.catalog_error:
            raise ReferenceSearchError("sector catalog unavailable")
        return tuple(self.catalog)

    async def search(self, spec):
        self.specs.append(spec)
        if spec.sectors:
            hits = [h for s in spec.sectors for h in self.by_sector.get(s, [])]
        else:
            if self.search_error_when_unfiltered:
                raise ReferenceSearchError("boom")
            hits = [h for hs in self.by_sector.values() for h in hs]
        return SearchOutcome(hits=tuple(hits), retrieved=len(hits))


def call(**overrides):
    args = {
        "query": "OAuth 2.0 authentication backend",
        "component_name": None,
        "component_type": None,
        "date_range": None,
        "sectors": None,
        **overrides,
    }
    return FunctionCall(call_id="c1", name="search_budgets", arguments=json.dumps(args))


FINANCE = {"finance": [hit(1)]}


async def test_valid_sector_is_searched_as_given_without_recovery():
    searcher = CorpusSearcher(FINANCE)
    out = await ToolDispatcher(searcher).dispatch(call(sectors=["finance"]))
    assert out.ok and out.result["count"] == 1 and out.extra_searches == 0
    assert [s.sectors for s in searcher.specs] == [("finance",)]
    assert "sector_filter_relaxed" not in out.result and out.result["evidence_status"] == "references_found"


async def test_unknown_sector_is_a_recoverable_error_that_lists_valid_sectors_and_searches_nothing():
    searcher = CorpusSearcher(FINANCE)
    out = await ToolDispatcher(searcher).dispatch(call(sectors=["Fintech"]))
    assert not out.ok and out.error_kind == "unknown_sector" and searcher.specs == []
    error = out.result["error"]
    assert error["valid_sectors"] == list(CORPUS) and error["unknown_count"] == 1
    assert "Fintech" not in out.output  # the value sent is not echoed
    assert "references" not in out.result and "evidence_status" not in out.result


async def test_an_unknown_sector_is_never_mapped_to_a_similar_one():
    searcher = CorpusSearcher(FINANCE)
    for wrong in ("Fintech", "financial", "fin", "banking", "finance-services"):
        out = await ToolDispatcher(searcher).dispatch(call(sectors=[wrong]))
        assert out.error_kind == "unknown_sector"
    assert searcher.specs == []


@pytest.mark.parametrize("variant", ["Finance", "FINANCE", "  finance ", "fi​nance".replace("​", "")])
async def test_case_and_whitespace_variants_resolve_only_to_the_identical_valid_sector(variant):
    searcher = CorpusSearcher(FINANCE)
    out = await ToolDispatcher(searcher).dispatch(call(sectors=[variant]))
    assert out.ok and searcher.specs[0].sectors == ("finance",)
    if variant.strip() != "finance":  # surrounding spaces are already trimmed by the argument validation
        assert out.result["applied"]["sectors_normalized_by_case_or_whitespace"] is True


async def test_an_ambiguous_normalized_form_is_unknown_not_guessed():
    searcher = CorpusSearcher({}, catalog=("Finance", "finance"))
    out = await ToolDispatcher(searcher).dispatch(call(sectors=["FINANCE"]))
    assert out.error_kind == "unknown_sector" and searcher.specs == []
    exact = await ToolDispatcher(searcher).dispatch(call(sectors=["finance"]))
    assert exact.ok


async def test_mixed_valid_and_unknown_sectors_are_rejected_as_a_whole():
    searcher = CorpusSearcher(FINANCE)
    out = await ToolDispatcher(searcher).dispatch(call(sectors=["finance", "Fintech"]))
    assert out.error_kind == "unknown_sector" and out.result["error"]["unknown_count"] == 1 and searcher.specs == []


async def test_repeating_a_variant_does_not_duplicate_the_resolved_sector():
    searcher = CorpusSearcher(FINANCE)
    out = await ToolDispatcher(searcher).dispatch(call(sectors=["finance", "Finance"]))
    assert out.ok and searcher.specs[0].sectors == ("finance",)


async def test_the_valid_sector_list_is_bounded_and_flags_truncation():
    many = tuple(f"sector-{i:03d}" for i in range(MAX_LISTED_SECTORS + 1))
    out = await ToolDispatcher(CorpusSearcher({}, catalog=many)).dispatch(call(sectors=["nope"]))
    error = out.result["error"]
    assert len(error["valid_sectors"]) == MAX_LISTED_SECTORS and error["valid_sectors_truncated"] is True


async def test_the_catalog_is_read_once_per_run_and_never_for_unfiltered_searches():
    searcher = CorpusSearcher(FINANCE)
    d = ToolDispatcher(searcher)
    await d.dispatch(call())
    assert searcher.catalog_calls == 0
    await d.dispatch(call(sectors=["finance"]))
    await d.dispatch(call(sectors=["health"], query="another query"))
    assert searcher.catalog_calls == 1


async def test_without_a_catalog_the_search_proceeds_as_before():
    class NoCatalog:
        specs: list = []

        async def search(self, spec):
            self.specs.append(spec)
            return SearchOutcome(hits=(hit(1),), retrieved=1)

    searcher = NoCatalog()
    out = await ToolDispatcher(searcher).dispatch(call(sectors=["Fintech"]))
    assert out.ok and searcher.specs[0].sectors == ("Fintech",)
    failing = CorpusSearcher(FINANCE, catalog_error=True)
    out = await ToolDispatcher(failing).dispatch(call(sectors=["finance"]))
    assert out.ok  # an unavailable catalog is not an invalid filter


async def test_a_valid_filter_with_no_hits_is_relaxed_once_and_reported():
    searcher = CorpusSearcher(FINANCE)
    out = await ToolDispatcher(searcher).dispatch(call(sectors=["health"]))
    assert out.ok and out.extra_searches == 1 and out.result["count"] == 1
    assert [s.sectors for s in searcher.specs] == [("health",), None]
    assert out.result["sector_filter_relaxed"] is True
    assert out.result["applied"]["sectors_requested"] == ["health"]


async def test_recovery_keeps_the_year_restriction_and_the_query():
    searcher = CorpusSearcher(FINANCE)
    out = await ToolDispatcher(searcher).dispatch(
        call(sectors=["health"], date_range={"from": "2022-01-01", "to": "2024-12-31"})
    )
    first, second = searcher.specs
    assert (
        (second.project_year_min, second.project_year_max)
        == (2022, 2024)
        == (first.project_year_min, first.project_year_max)
    )
    assert second.query == first.query and out.extra_searches == 1


async def test_zero_results_after_recovery_is_the_definitive_absence_of_evidence():
    searcher = CorpusSearcher({})
    out = await ToolDispatcher(searcher).dispatch(call(sectors=["health"]))
    assert out.ok and out.result["count"] == 0 and out.extra_searches == 1
    assert out.result["evidence_status"] == "no_evidence_after_recovery"
    assert "also after the sector filter was removed" in out.result["message"]
    assert len(searcher.specs) == 2  # exactly one recovery, never a loop


async def test_recovery_never_runs_without_a_sector_filter_or_when_hits_exist():
    searcher = CorpusSearcher({})
    out = await ToolDispatcher(searcher).dispatch(call())
    assert out.extra_searches == 0 and len(searcher.specs) == 1
    assert out.result["evidence_status"] == "no_references_under_filters"
    ok = CorpusSearcher(FINANCE)
    out = await ToolDispatcher(ok).dispatch(call(sectors=["finance"]))
    assert out.extra_searches == 0 and len(ok.specs) == 1


async def test_a_mandatory_sector_restriction_is_never_relaxed():
    searcher = CorpusSearcher(FINANCE)
    out = await ToolDispatcher(searcher, sectors_mandatory=True).dispatch(call(sectors=["health"]))
    assert out.ok and out.extra_searches == 0 and out.result["count"] == 0
    assert [s.sectors for s in searcher.specs] == [("health",)]
    assert out.result["evidence_status"] == "no_references_under_mandatory_sector"
    assert "sector_filter_relaxed" not in out.result


async def test_a_failed_recovery_search_is_search_unavailable_not_absence_of_evidence():
    searcher = CorpusSearcher({}, search_error_when_unfiltered=True)
    out = await ToolDispatcher(searcher).dispatch(call(sectors=["health"]))
    assert not out.ok and out.error_kind == "search_unavailable" and out.retryable


async def test_cancellation_during_the_recovery_propagates():
    class Hanging(CorpusSearcher):
        async def search(self, spec):
            if spec.sectors is None:
                await asyncio.Event().wait()
            return await super().search(spec)

    task = asyncio.create_task(ToolDispatcher(Hanging(FINANCE)).dispatch(call(sectors=["health"])))
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_unknown_sector_error_cannot_be_read_as_no_evidence():
    out = await ToolDispatcher(CorpusSearcher(FINANCE)).dispatch(call(sectors=["Fintech"]))
    text = out.output.lower()
    assert "unbudgeted" not in text and "no usable references" not in text


# --- agent level: the sequence of run 4 of task 10.2, reproduced with fakes ------------------------------------------
# This shows what the CODE guarantees (an invalid filter is a recoverable error, an optional empty filter is recovered,
# the limits still apply). It does not show that the real model will always behave this way.

from app.foundation.llm.responses import ResponsesClient  # noqa: E402
from app.generation.agentic.component_manifest import ComponentManifest  # noqa: E402,F401
from app.generation.agentic.estimation_agent import EstimationAgent  # noqa: E402
from tests._agent_fakes import FakeResponsesClient, function_call_item, message_item  # noqa: E402
from tests.test_estimation_agent import AUTH, TRANSCRIPT, resp, settings  # noqa: E402


def sector_call(call_id, sectors, query="OAuth 2.0 authentication backend"):
    args = {"query": query, "component_name": None, "component_type": None, "date_range": None, "sectors": sectors}
    return function_call_item("search_budgets", json.dumps(args), call_id=call_id, item_id=f"fc_{call_id}")


async def run_agent(script, searcher, **kw):
    cfg = settings(**kw)
    fake = FakeResponsesClient(script)
    agent = EstimationAgent(cfg, ResponsesClient(cfg, client=fake), searcher)
    return await agent.run(TRANSCRIPT, authorization=AUTH), fake


async def test_run4_sequence_invented_sector_is_recoverable_and_the_model_can_reformulate():
    searcher = CorpusSearcher(FINANCE)
    script = [
        resp([sector_call("a", ["Fintech"])], 1),
        resp([sector_call("b", ["finance"])], 2),
        resp([message_item("done")], 3),
    ]
    result, fake = await run_agent(script, searcher)
    actions = [a for s in result.trace.steps for a in s.actions]
    assert [a.status for a in actions] == ["unknown_sector", "ok"]
    assert actions[0].observation["error"]["valid_sectors"] == list(CORPUS)
    assert actions[1].observation["count"] == 1
    assert [s.sectors for s in searcher.specs] == [("finance",)]  # the invalid call searched nothing
    assert "valid_sectors" in fake.requests[1]["input"][-1]["output"]  # the model is shown the valid values


async def test_run4_sequence_an_empty_optional_filter_is_recovered_before_any_abstention():
    searcher = CorpusSearcher(FINANCE)
    result, _ = await run_agent([resp([sector_call("a", ["health"])], 1), resp([message_item("done")], 2)], searcher)
    action = result.trace.steps[0].actions[0]
    assert action.observation["count"] == 1 and action.observation["sector_filter_relaxed"] is True
    assert result.tool_calls == 2  # the model's call plus the recovery search


async def test_a_recovery_search_spends_the_tool_call_limit():
    searcher = CorpusSearcher({})
    script = [
        resp([sector_call("a", ["health"]), sector_call("b", ["retail"], "another query")], 1),
        resp([message_item("x")], 2),
    ]
    result, _ = await run_agent(script, searcher, agent_max_tool_calls=2)
    # call "a" costs 2 (search + recovery) and exhausts the limit: "b" is skipped before it runs
    assert result.stopped_reason == "max_tool_calls" and result.tool_calls == 2
    assert [a.status for a in result.trace.steps[0].actions] == ["ok", "skipped_max_tool_calls"]
    assert len(searcher.specs) == 2


async def test_unknown_sector_errors_are_bounded_by_the_existing_limits_and_never_become_unbudgeted():
    searcher = CorpusSearcher(FINANCE)
    script = [resp([sector_call(f"c{i}", [f"Invented{i}"], f"query {i}")], i + 1) for i in range(6)]
    result, fake = await run_agent(script, searcher, agent_max_tool_calls=3)
    assert result.stopped_reason == "max_tool_calls" and result.tool_calls == 3 and searcher.specs == []
    assert result.calculation is None  # nothing was concluded from invalid searches
    assert len(fake.requests) == 4


# --- phase 10B offline checks ------------------------------------------------------------------------------------


async def test_a_real_sector_beyond_the_fifty_shown_still_validates_and_filters():
    many = tuple(f"sector-{i:03d}" for i in range(MAX_LISTED_SECTORS + 5))
    hidden = many[-1]  # exists in the corpus but is not in the list shown to the model
    searcher = CorpusSearcher({hidden: [hit(7, sector=hidden)]}, catalog=many)
    out = await ToolDispatcher(searcher).dispatch(call(sectors=[hidden]))
    assert out.ok and out.result["count"] == 1 and searcher.specs[0].sectors == (hidden,)
    assert hidden not in many[:MAX_LISTED_SECTORS]


async def test_a_recovery_search_never_exceeds_the_tool_call_limit():
    searcher = CorpusSearcher({})
    script = [resp([sector_call("a", ["health"])], 1), resp([message_item("x")], 2)]
    result, _ = await run_agent(script, searcher, agent_max_tool_calls=1)
    # the single allowed call runs, but its optional-filter recovery would be a second tool call: it is not run
    assert result.tool_calls <= 1 and len(searcher.specs) == 1


async def test_the_recovery_is_recorded_as_a_retrieval_and_not_as_a_model_function_call():
    searcher = CorpusSearcher(FINANCE)
    result, _ = await run_agent([resp([sector_call("a", ["health"])], 1), resp([message_item("done")], 2)], searcher)
    actions = [a for s in result.trace.steps for a in s.actions]
    assert len(actions) == 1  # one function call of the model ...
    assert len(searcher.specs) == 2 and searcher.specs[1].sectors is None  # ... two effective retrievals
    assert result.tool_calls == 2 and actions[0].observation["sector_filter_relaxed"] is True


async def test_a_skipped_recovery_is_never_reported_as_a_definitive_absence_of_evidence():
    result, _ = await run_agent(
        [resp([sector_call("a", ["health"])], 1), resp([message_item("x")], 2)],
        CorpusSearcher({}),
        agent_max_tool_calls=1,
    )
    observation = result.trace.steps[0].actions[0].observation
    assert observation["evidence_status"] == "no_references_recovery_not_run"
    assert "NOT a definitive absence" in observation["message"] and "unbudgeted" not in observation["message"]
