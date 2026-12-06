"""Engine adapter between the conductor and the compiled graph (Session 13).

The conductor owns enablement, eligibility, deadline, cache, authorization and projection; this adapter only runs ONE
effective execution: a brand-new `thread_id` (never the session id, the idempotency key or the request id), a fresh
`RunContext` and `await graph.ainvoke(...)`. A cache hit never reaches it, so it never creates a thread.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from app.domain.agent_estimate import AssembledEstimate, QualityReport
from app.domain.graph.context import CONTEXT_KEY, QualityParams, RunContext
from app.domain.graph.nodes import GraphFailure
from app.domain.graph.state import GraphStatus
from app.foundation.llm.structured import Generator
from app.generation.agentic.complexity_router import RouterOutcome

ENGINE_NAME = "langgraph"
ENGINE_VERSION = "s13-v1"


@dataclass(frozen=True)
class GraphExecution:
    thread_id: str
    status: GraphStatus
    assembled: AssembledEstimate
    report: QualityReport
    errors: tuple[str, ...]
    searches: int


class LangGraphEstimationEngine:
    def __init__(self, graph, *, selection_model: str | None = None) -> None:
        self._graph = graph
        self.selection_model = selection_model

    @staticmethod
    def engine_identity() -> tuple[str, str]:
        return ENGINE_NAME, ENGINE_VERSION

    async def run(
        self,
        transcript: str,
        routed: RouterOutcome,
        *,
        selection_generate: Generator,
        validation_generate: Generator,
        quality: QualityParams,
        request_id: str | None = None,
    ) -> GraphExecution:
        thread_id = str(uuid.uuid4())
        run = RunContext(
            routed=routed,
            thread_id=thread_id,
            request_id=request_id,
            selection_generate=selection_generate,
            validation_generate=validation_generate,
            quality=quality,
        )
        config = {"configurable": {"thread_id": thread_id, CONTEXT_KEY: run}}
        state = await self._graph.ainvoke({"transcript": transcript, "budget_matches": [], "errors": []}, config=config)
        if run.assembled is None or run.report is None or "status" not in state:
            raise GraphFailure("incomplete_execution")
        return GraphExecution(
            thread_id=thread_id,
            status=state["status"],
            assembled=run.assembled,
            report=run.report,
            errors=tuple(state.get("errors", ())),
            searches=run.search_calls,
        )
