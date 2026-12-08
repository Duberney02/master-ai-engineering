"""Engine adapter between the conductor and the compiled graph (Session 13).

The conductor owns enablement, eligibility, deadline, cache, authorization and projection; this adapter only runs ONE
effective execution: a brand-new `thread_id` (never the session id, the idempotency key or the request id), a fresh
`RunContext` and `await graph.ainvoke(...)`. A cache hit never reaches it, so it never creates a thread.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass

from app.domain.agent_estimate import AssembledEstimate, QualityReport
from app.domain.graph.context import CONTEXT_KEY, JudgeUsage, QualityParams, RunContext
from app.domain.graph.nodes import GraphFailure
from app.domain.graph.selection_budget import SelectionUsage
from app.domain.graph.state import GraphStatus
from app.foundation.llm.structured import Generator
from app.generation.agentic.complexity_router import RouterOutcome

ENGINE_NAME = "langgraph"
ENGINE_VERSION = "s13-v2"


@dataclass(frozen=True)
class GraphExecution:
    thread_id: str
    status: GraphStatus
    assembled: AssembledEstimate
    report: QualityReport
    errors: tuple[str, ...]
    searches: int


class LangGraphEstimationEngine:
    def __init__(self, graph) -> None:
        self._graph = graph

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
        selection_usage: SelectionUsage,
        on_search: Callable[[int], None],
        judge_usage: JudgeUsage,
        request_id: str | None = None,
    ) -> GraphExecution:
        import logfire

        thread_id = str(uuid.uuid4())
        run = RunContext(
            routed=routed,
            thread_id=thread_id,
            request_id=request_id,
            selection_generate=selection_generate,
            validation_generate=validation_generate,
            quality=quality,
            selection_usage=selection_usage,
            on_search=on_search,
            judge_usage=judge_usage,
        )
        config = {"configurable": {"thread_id": thread_id, CONTEXT_KEY: run}}
        started = time.monotonic()
        failure: BaseException | None = None
        state: dict = {}
        # One parent span per EFFECTIVE execution (a cache hit never reaches this method). It stays open for the
        # whole `await ainvoke`, so the five node spans (created in tasks that copy this context) are its children
        # and the HTTP span is its ancestor. Attributes are ids and counts only. As in the nodes, the exception is
        # caught inside the span and re-raised OUTSIDE it, so the span never records its message or traceback
        # (cancellation included).
        with logfire.span(
            "graph.run",
            engine=ENGINE_NAME,
            engine_version=ENGINE_VERSION,
            thread_id=thread_id,
            request_id=request_id or "",
        ) as span:
            try:
                state = await self._graph.ainvoke(
                    {"transcript": transcript, "budget_matches": [], "errors": []}, config=config
                )
            except BaseException as exc:  # noqa: BLE001  (re-raised below, outside the span)
                failure = exc
                span.set_attribute("failure_kind", exc.kind if isinstance(exc, GraphFailure) else type(exc).__name__)
            else:
                span.set_attribute("graph_status", state.get("status", ""))
            span.set_attribute("duration_ms", int((time.monotonic() - started) * 1000))
        if failure is not None:
            raise failure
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
