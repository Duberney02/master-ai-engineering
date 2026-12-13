"""Helpers for the Selective Agent Task Recovery tests (Session 12 refined). Offline.

Fakes script the provider and the retrieval: they prove engineering contracts (selection, verification, consolidation,
limits, trace), NOT the semantic quality of any model or of the real retrieval.
"""

import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date

from app.config import Settings
from app.foundation.llm import lifecycle
from app.foundation.llm.responses import ResponsesClient
from app.generation.agentic.estimation_agent import StatefulAuthorization
from app.generation.agentic.estimation_tools import SearchOutcome
from app.generation.agentic.reference_ledger import ReferenceHit
from app.generation.agentic.task_recovery_tools import RecoveryTask
from app.generation.rag.retriever import NO_VECTOR_DISTANCE
from app.generation.rag.schemas import RetrievalResult, RetrievedChunk, TaskHoursModuleInput, TaskHoursTaskInput
from tests._agent_fakes import function_call_item, make_response

PRICES = {"gpt-5": {"input": 1.25, "cached_input": 0.125, "output": 10.0}}
AUTH = StatefulAuthorization("synthetic", "owner-authorization-test")

# A01-R2 H04: destination of the Refined local continuation in tests. A FICTITIOUS ID registered only inside the test
# (or the `--stub` runner): fakes never accredit a real model for `lifecycle.LOCAL_CONTINUATION`.
LOCAL_MODEL = "stub-local-continuation"
LOCAL_PRICES = {LOCAL_MODEL: PRICES["gpt-5"]}


def local_continuation_entry(**changes) -> lifecycle.ModelEntry:
    base = {
        "provider": "openai",
        "model": LOCAL_MODEL,
        "kind": "alias",
        "source": "tests (fake SDK, not a provider verification)",
        "verified_on": date(2026, 12, 9),
        "verified_uses": frozenset({lifecycle.LOCAL_CONTINUATION}),
    }
    return lifecycle.ModelEntry(**{**base, **changes})


@contextmanager
def registered_local_destination(entry: lifecycle.ModelEntry | None = None) -> Iterator[lifecycle.ModelEntry]:
    """Registers the fictitious destination in the F10 registry for the block and restores the registry afterwards."""
    entry = entry or local_continuation_entry()
    key = (entry.provider, entry.model)
    previous = lifecycle.REGISTRY.get(key)
    lifecycle.REGISTRY[key] = entry
    try:
        yield entry
    finally:
        if previous is None:
            lifecycle.REGISTRY.pop(key, None)
        else:
            lifecycle.REGISTRY[key] = previous


def local_settings(**kw) -> Settings:
    """Settings whose agent uses the fictitious local-continuation destination (with its price)."""
    return settings(**{"agent_model": LOCAL_MODEL, "model_prices": {**PRICES, **LOCAL_PRICES}, **kw})


def settings(**kw) -> Settings:
    base = {"agent_model": "gpt-5", "model_prices": PRICES}
    return Settings(llm_provider="openai", openai_api_key="sk-test", _env_file=None, **{**base, **kw})


def client_for(cfg, fake) -> ResponsesClient:
    return ResponsesClient(cfg, client=fake)


def task_chunk(
    chunk_id, hours, distance, *, budget_id=None, content=None, collection="budget", chunk_type="historical_task"
):
    return RetrievedChunk(
        id=chunk_id,
        content=content or f"Module: M\nTask: historical task {chunk_id}",
        chunk_type=chunk_type,
        distance=distance,
        budget_id=budget_id or f"BUD-{chunk_id}",
        document_id=chunk_id * 10,
        collection=collection,
        estimated_hours=hours,
    )


def lexical_chunk(chunk_id, hours):
    """A lexical-branch hit: the retriever gives it the sentinel distance."""
    return task_chunk(chunk_id, hours, NO_VECTOR_DISTANCE)


class ScriptedRetriever:
    """Stands in for `ChunkRetriever`: the result depends on a marker found in the query text. Like the vector branch
    it drops chunks above `distance_threshold` (the sentinel distance of lexical hits bypasses it) and caps at `top_k`."""

    def __init__(self, by_marker: dict[str, list[RetrievedChunk]]):
        self.by_marker = by_marker
        self.calls: list[dict] = []

    async def search(self, query_text, **kw):
        self.calls.append({"query_text": query_text, **kw})
        chunks: list[RetrievedChunk] = []
        for marker, found in self.by_marker.items():
            if marker in query_text:
                chunks = found
                break
        kept = [c for c in chunks if c.distance == NO_VECTOR_DISTANCE or c.distance <= kw["distance_threshold"]]
        return RetrievalResult(chunks=kept[: kw["top_k"]], low_confidence=not kept, candidates_evaluated=len(chunks))


def modules(*groups: tuple[str, list[str]]) -> list[TaskHoursModuleInput]:
    return [
        TaskHoursModuleInput(name=name, tasks=[TaskHoursTaskInput(name=t, description=f"About {t}.") for t in tasks])
        for name, tasks in groups
    ]


def search_call(task_id, query, call_id):
    return function_call_item(
        "search_task_references",
        json.dumps({"task_id": task_id, "query": query}),
        call_id=call_id,
        item_id=f"fc_{call_id}",
    )


def derive_call(task_id, source_ids, call_id, **extra):
    return function_call_item(
        "derive_task_hours",
        json.dumps({"task_id": task_id, "source_ids": source_ids, **extra}),
        call_id=call_id,
        item_id=f"fc_{call_id}",
    )


def resp(output, n, **kw):
    kw.setdefault("input_tokens", 1000)
    kw.setdefault("output_tokens", 500)
    return make_response(output, response_id=f"resp_{n}", **kw)


def hit(source_id, hours, distance=0.2, *, vector=True, budget=None) -> ReferenceHit:
    return ReferenceHit(
        source_id=source_id,
        hours=hours,
        budget_id=budget or f"B-{source_id}",
        distance=distance,
        has_vector_distance=vector,
        content=f"Module: M\nTask: historical {source_id}",
    )


class KeyedSearcher:
    """Agent-layer port fake keyed by task id (tests only)."""

    def __init__(self, by_task: dict[str, list[ReferenceHit]] | None = None, *, error=None):
        self.by_task = by_task or {}
        self.error = error
        self.specs = []

    async def search(self, spec):
        self.specs.append(spec)
        if self.error is not None:
            raise self.error
        hits = self.by_task.get(spec.component_name, [])
        return SearchOutcome(hits=tuple(hits), retrieved=len(hits))


TASKS = (
    RecoveryTask("t01", "Backend", "Master data CRUD", "Plots and crops."),
    RecoveryTask("t02", "Backend", "Field notebook", None),
)
