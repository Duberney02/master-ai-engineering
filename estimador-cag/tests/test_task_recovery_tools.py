"""Tools of the task recovery agent: verifiable derivation (AC05, AC06). Offline."""

import json

import pytest

from app.generation.agentic.estimation_tools import ReferenceSearchError
from app.generation.agentic.reference_ledger import ReferenceHit
from app.generation.agentic.task_recovery_tools import (
    DERIVE_TASK_HOURS,
    SEARCH_TASK_REFERENCES,
    DeriveTaskHoursArgs,
    TaskRecoveryDispatcher,
    tool_definitions,
)
from app.generation.rag.task_hours import weighted_consensus
from tests._agent_fakes import FakeResponsesClient  # noqa: F401  (import check of the shared fakes)
from tests._task_recovery import TASKS, KeyedSearcher, hit


class Call:
    def __init__(self, name, payload, call_id="c"):
        self.name, self.call_id = name, call_id
        self.arguments = payload if isinstance(payload, str) else json.dumps(payload)


def make(by_task=None, **kw):
    return TaskRecoveryDispatcher(KeyedSearcher(by_task, **kw), weighted_consensus, TASKS)


async def search(d, task_id="t01", query="reformulated master data"):
    return await d.dispatch(Call(SEARCH_TASK_REFERENCES, {"task_id": task_id, "query": query}))


async def derive(d, task_id, ids, **extra):
    return await d.dispatch(Call(DERIVE_TASK_HOURS, {"task_id": task_id, "source_ids": ids, **extra}))


def test_schemas_are_flat_strict_and_carry_no_numeric_input():
    tools = {t["name"]: t for t in tool_definitions()}
    assert set(tools) == {SEARCH_TASK_REFERENCES, DERIVE_TASK_HOURS}
    for tool in tools.values():
        params = tool["parameters"]
        assert tool["strict"] is True and tool["type"] == "function" and params["additionalProperties"] is False
        assert set(params["required"]) == set(params["properties"])
    assert set(tools[DERIVE_TASK_HOURS]["parameters"]["properties"]) == {"task_id", "source_ids"}


async def test_valid_derivation_uses_ledger_hours_and_the_existing_consensus():
    d = make({"t01": [hit(1, 30, 0.2), hit(2, 40, 0.3)]})
    assert (await search(d)).ok
    outcome = await derive(d, "t01", [1, 2])
    expected = weighted_consensus([(30, 0.2), (40, 0.3)])
    assert outcome.ok and outcome.result["estimated_hours"] == expected.hours
    derivation = d.derivations["t01"]
    assert (derivation.estimated_hours, derivation.reliability, derivation.dispersion) == (
        expected.hours,
        expected.reliability,
        expected.dispersion,
    )
    assert [(n.estimated_hours, n.distance) for n in derivation.neighbors] == [(30, 0.2), (40, 0.3)]


@pytest.mark.parametrize("extra", [{"estimated_hours": 5}, {"distance": 0.1}, {"neighbors": []}, {"reliability": 1}])
async def test_hours_distances_or_reliability_from_the_model_are_rejected_and_never_used(extra):
    d = make({"t01": [hit(1, 30)]})
    await search(d)
    outcome = await derive(d, "t01", [1], **extra)
    assert not outcome.ok and outcome.error_kind == "invalid_arguments" and d.derivations == {}


def test_the_argument_model_has_no_numeric_fields():
    assert set(DeriveTaskHoursArgs.model_fields) == {"task_id", "source_ids"}


async def test_invented_unknown_reference_is_rejected_without_calculating():
    d = make({"t01": [hit(1, 30)]})
    await search(d)
    outcome = await derive(d, "t01", [1, 999])
    assert outcome.error_kind == "unverified_references" and d.derivations == {}
    assert {i["code"] for i in outcome.result["error"]["issues"]} == {"unknown_source"}


async def test_reference_retrieved_for_another_task_is_rejected():
    d = make({"t01": [hit(1, 30)], "t02": [hit(2, 50)]})
    await search(d, "t01")
    await search(d, "t02")
    outcome = await derive(d, "t01", [2])
    assert outcome.error_kind == "unverified_references"
    assert outcome.result["error"]["issues"][0]["code"] == "not_associated_with_task"


async def test_reference_from_another_run_is_rejected_isolation():
    first = make({"t01": [hit(1, 30)]})
    await search(first)
    second = make({"t01": [hit(7, 20)]})
    await search(second)
    outcome = await derive(second, "t01", [1])  # id 1 only exists in the first run
    assert outcome.error_kind == "unverified_references" and second.ledger.get(1) is None


async def test_lexical_sentinel_distance_cannot_enter_the_consensus_even_with_hours():
    d = make({"t01": [hit(1, 30, 1.0, vector=False), hit(2, 40, 0.3)]})
    result = await search(d)
    flags = {r["source_id"]: r["derivable"] for r in result.result["references"]}
    assert flags == {1: False, 2: True}
    outcome = await derive(d, "t01", [1])
    assert outcome.result["error"]["issues"][0]["code"] == "no_vector_distance"
    assert (await derive(d, "t01", [2])).ok


@pytest.mark.parametrize("distance", [float("nan"), float("inf"), -0.1, 2.5])
async def test_invalid_distances_are_not_derivable(distance):
    d = make({"t01": [hit(1, 30, distance)]})
    result = await search(d)
    assert result.result["references"][0]["derivable"] is False
    assert (await derive(d, "t01", [1])).error_kind == "unverified_references"


async def test_rerank_score_is_never_used_as_distance():
    h = ReferenceHit(source_id=1, hours=30, distance=1.0, has_vector_distance=False, relevance_score=0.97, content="x")
    d = make({"t01": [h]})
    await search(d)
    assert (await derive(d, "t01", [1])).error_kind == "unverified_references" and ("t01", 1) not in d.distances


async def test_duplicates_empty_lists_and_double_derivation():
    d = make({"t01": [hit(1, 30)]})
    await search(d)
    assert (await derive(d, "t01", [1, 1])).result["error"]["issues"][0]["code"] == "duplicate_source"
    assert (await derive(d, "t01", [])).error_kind == "invalid_arguments"
    assert (await derive(d, "t01", [1])).ok
    assert (await derive(d, "t01", [1])).error_kind == "already_derived"


async def test_unknown_or_unselected_task_id_is_rejected_for_both_tools():
    d = make({"t01": [hit(1, 30)]})
    for outcome in (await search(d, "t99"), await derive(d, "t99", [1])):
        assert outcome.error_kind == "unknown_task" and outcome.result["error"]["selected_task_ids"] == ["t01", "t02"]
    assert d.searcher.specs == [] and d.derivations == {}


async def test_references_without_usable_hours_are_not_citable():
    d = make({"t01": [hit(1, None), hit(2, 0), hit(3, 25)]})
    result = await search(d)
    assert [r["source_id"] for r in result.result["references"]] == [3]
    assert (await derive(d, "t01", [1])).error_kind == "unverified_references"


async def test_the_smallest_real_distance_seen_for_the_task_is_the_canonical_one():
    d = TaskRecoveryDispatcher(KeyedSearcher(), weighted_consensus, TASKS)
    d.searcher.by_task = {"t01": [hit(1, 30, 0.40)]}
    await search(d)
    d.searcher.by_task = {"t01": [hit(1, 30, 0.25)]}
    await search(d, query="another wording")
    assert d.distances[("t01", 1)] == 0.25


async def test_search_query_is_chunk_shaped_and_scoped_to_the_task():
    d = make({"t01": [hit(1, 30)]})
    await search(d, query="plot registry")
    spec = d.searcher.specs[0]
    assert spec.query == "Module: Backend\nTask: plot registry" and spec.component_name == "t01"


async def test_errors_are_sanitized_observations():
    d = make(error=ReferenceSearchError("SQL secret"))
    out = await search(d)
    assert out.error_kind == "search_unavailable" and out.retryable and "SQL" not in out.output
    for payload, kind in (("not json", "invalid_json"), ("[]", "invalid_json")):
        assert (await d.dispatch(Call(SEARCH_TASK_REFERENCES, payload))).error_kind == kind
    assert (await d.dispatch(Call("search_budgets", {}))).error_kind == "unknown_tool"
