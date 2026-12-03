"""`search_budgets` adapter over the existing hybrid retrieval and reranking (Session 12).

It does NOT implement a retrieval pipeline: it calls the same `ChunkRetriever` as the RAG, with the search mode and
reranking that are effective at runtime (`RuntimeRetrievalConfig`, same precedence as the other retrieval paths). It
translates the agent's `SearchSpec` into `RetrievalFilters` and the retriever's `RetrievedChunk` into the RAG-free
`ReferenceHit` the agent layer understands (`generation/agentic` must not import `generation/rag`).

Semantics worth knowing (they are PROVISIONAL until the semantic evaluation of task 1.4):

* `agent_search_distance_threshold` is a cosine DISTANCE (0 identical, 2 opposite; lower is closer) and the retriever
  applies it only to the vector branch. In `hybrid` mode lexical hits bypass it and carry the sentinel distance
  `NO_VECTOR_DISTANCE`, reported as `has_vector_distance=false`.
* `relevance_score` is the reranker's score (higher is better). It is a different quantity and is never mixed with
  the distance.
* `agent_search_top_k` caps the references returned. With reranking on, the retriever returns `rerank_top_n`
  results, so that value is set to the same `top_k` for this search only (the historical defaults are untouched).
* `component_type` only enriches the query text; there is no component-type column to filter on.
* `date_range` has annual precision: it becomes `project_year_min` / `project_year_max`.
* Only `chunk_type="budget_component"` is searched; task-level chunks are never mixed with whole components.
"""

from __future__ import annotations

import re

import structlog

from app.config import Settings
from app.foundation.llm.runtime_config import RetrievalToggles, RuntimeRetrievalConfig
from app.generation.agentic.estimation_tools import (
    BUDGET_COMPONENT_CHUNK_TYPE,
    MAX_LISTED_SECTORS,
    ReferenceSearchError,
    SearchOutcome,
    SearchSpec,
)
from app.generation.agentic.reference_ledger import ReferenceHit, usable_hours
from app.generation.rag.errors import RagError
from app.generation.rag.quality.hallucination import chunk_hours
from app.generation.rag.retriever import NO_VECTOR_DISTANCE, ChunkRetriever, RetrievalFilters
from app.generation.rag.schemas import RetrievedChunk

logger = structlog.get_logger(__name__)

_COMPONENT_LINE = re.compile(r"^Component:\s*(.+?)\s*$", re.MULTILINE)


def component_label(content: str) -> str | None:
    """Label of the historical component, from the chunk text produced by the structural chunker."""
    match = _COMPONENT_LINE.search(content)
    return match.group(1) if match else None


def enriched_query(spec: SearchSpec) -> str:
    """The component type is a semantic hint appended to the query; `other` adds nothing."""
    if spec.component_type and spec.component_type != "other":
        return f"{spec.query} {spec.component_type}"
    return spec.query


class BudgetReferenceSearcher:
    def __init__(
        self,
        settings: Settings,
        retriever: ChunkRetriever,
        *,
        runtime_retrieval: RuntimeRetrievalConfig | None = None,
    ) -> None:
        self._settings = settings
        self._retriever = retriever
        self._runtime_retrieval = runtime_retrieval

    async def _toggles(self) -> RetrievalToggles:
        if self._runtime_retrieval is None:
            return RetrievalToggles.from_settings(self._settings)
        return await self._runtime_retrieval.effective()

    async def available_sectors(self) -> tuple[str, ...]:
        """Sectors of the budget components in the corpus, from the same table the filter runs on."""
        try:
            values = await self._retriever.distinct_sectors([BUDGET_COMPONENT_CHUNK_TYPE], MAX_LISTED_SECTORS + 1)
        except RagError:
            raise ReferenceSearchError("sector catalog unavailable") from None
        return tuple(values)

    async def search(self, spec: SearchSpec) -> SearchOutcome:
        toggles = await self._toggles()
        top_k = self._settings.agent_search_top_k
        threshold = self._settings.agent_search_distance_threshold
        filters = RetrievalFilters(
            sectors=list(spec.sectors) if spec.sectors else None,
            project_year_min=spec.project_year_min,
            project_year_max=spec.project_year_max,
            chunk_types=[BUDGET_COMPONENT_CHUNK_TYPE],
        )
        try:
            result = await self._retriever.search(
                enriched_query(spec),
                top_k=top_k,
                distance_threshold=threshold,
                filters=filters,
                search_mode=toggles.search_mode,
                rerank=toggles.rerank,
                rerank_top_n=top_k,
            )
        except RagError:
            # Sanitized: the retriever already logged the cause; no provider, SQL or vector detail goes further.
            raise ReferenceSearchError("reference search failed") from None
        hits: list[ReferenceHit] = []
        no_hours = other_granularity = 0
        for chunk in result.chunks:
            if chunk.chunk_type != BUDGET_COMPONENT_CHUNK_TYPE or chunk.collection != "budget":
                other_granularity += 1
                continue
            hours = chunk_hours(chunk)
            if not usable_hours(hours):
                no_hours += 1
                continue
            hits.append(_to_hit(chunk, hours))
        applied = {
            "search_mode": toggles.search_mode,
            "rerank": toggles.rerank,
            "top_k": top_k,
            "distance_threshold": threshold,
            "distance_threshold_applies_to": "vector branch only (cosine distance, lower is closer)",
            "project_year_min": spec.project_year_min,
            "project_year_max": spec.project_year_max,
            "sectors": list(spec.sectors) if spec.sectors else None,
        }
        return SearchOutcome(
            hits=tuple(hits),
            applied=applied,
            retrieved=len(result.chunks),
            excluded_without_usable_hours=no_hours,
            excluded_other_granularity=other_granularity,
        )


def _to_hit(chunk: RetrievedChunk, hours: float) -> ReferenceHit:
    return ReferenceHit(
        source_id=chunk.id,
        hours=hours,
        budget_id=chunk.budget_id,
        document_id=chunk.document_id,
        sector=chunk.sector,
        project_year=chunk.project_year,
        distance=chunk.distance,
        has_vector_distance=chunk.distance != NO_VECTOR_DISTANCE,
        relevance_score=chunk.relevance_score,
        content=chunk.content,
        component_label=component_label(chunk.content),
    )
