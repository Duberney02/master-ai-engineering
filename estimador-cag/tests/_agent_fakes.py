"""Fakes of the OpenAI Responses API for offline tests (Session 12).

Responses are built with the real SDK models (`openai.types.responses.Response`), so the shapes (function_call,
reasoning, message, usage details) are validated against the pinned SDK. These fakes verify engineering contracts
only: they say nothing about semantic quality or about the real availability of any model.
"""

import asyncio
from collections.abc import Callable
from typing import Any

from openai.types.responses import Response


def reasoning_item(item_id: str = "rs_1", summary: list[str] | None = None) -> dict:
    return {
        "type": "reasoning",
        "id": item_id,
        "summary": [{"type": "summary_text", "text": text} for text in summary or []],
    }


def function_call_item(name: str, arguments: str, call_id: str = "call_1", item_id: str = "fc_1") -> dict:
    return {
        "type": "function_call",
        "id": item_id,
        "call_id": call_id,
        "name": name,
        "arguments": arguments,
        "status": "completed",
    }


def message_item(text: str | None = None, *, refusal: str | None = None, item_id: str = "msg_1") -> dict:
    part = (
        {"type": "refusal", "refusal": refusal}
        if refusal is not None
        else {
            "type": "output_text",
            "text": text or "",
            "annotations": [],
        }
    )
    return {"type": "message", "id": item_id, "role": "assistant", "status": "completed", "content": [part]}


def make_response(
    output: list[dict],
    *,
    response_id: str = "resp_1",
    model: str = "gpt-5",
    status: str = "completed",
    incomplete_reason: str | None = None,
    input_tokens: int | None = 100,
    output_tokens: int = 50,
    cached_tokens: int = 0,
    reasoning_tokens: int = 0,
) -> Response:
    usage = (
        None
        if input_tokens is None
        else {
            "input_tokens": input_tokens,
            "input_tokens_details": {"cached_tokens": cached_tokens, "cache_write_tokens": 0},
            "output_tokens": output_tokens,
            "output_tokens_details": {"reasoning_tokens": reasoning_tokens},
            "total_tokens": input_tokens + output_tokens,
        }
    )
    return Response.model_validate(
        {
            "id": response_id,
            "object": "response",
            "created_at": 0,
            "model": model,
            "status": status,
            "incomplete_details": {"reason": incomplete_reason} if incomplete_reason else None,
            "output": output,
            "parallel_tool_calls": False,
            "tool_choice": "auto",
            "tools": [],
            "usage": usage,
        }
    )


class FakeResponsesClient:
    """Stands in for `AsyncOpenAI`: exposes `.responses.create` and records every request.

    `script` items are consumed in order: a ready `Response`, an exception to raise, or a callable that receives the
    request kwargs and returns one of those.
    """

    def __init__(self, script: list[Any] | None = None):
        self.script = list(script or [])
        self.requests: list[dict] = []
        self.closed = False
        self.responses = self

    async def create(self, **kwargs: Any) -> Response:
        self.requests.append(kwargs)
        if not self.script:
            raise AssertionError("FakeResponsesClient has no scripted response left")
        item = self.script.pop(0)
        if isinstance(item, Callable) and not isinstance(item, Response):
            item = item(kwargs)
        if isinstance(item, BaseException):
            raise item
        return item

    async def close(self) -> None:
        self.closed = True


class HangingResponsesClient(FakeResponsesClient):
    """`create` never returns until cancelled; `started` is set when the call begins."""

    def __init__(self):
        super().__init__()
        self.started = asyncio.Event()
        self.cancelled = False

    async def create(self, **kwargs: Any) -> Response:
        self.requests.append(kwargs)
        self.started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        raise AssertionError("unreachable")


# --- retrieval fakes (Session 12, tools) -------------------------------------------------------------------------
# For tests only. They are NOT a fallback of normal execution and they say nothing about the semantic quality of the
# real retrieval: they return exactly what the test scripts.

from app.generation.agentic.estimation_tools import SearchOutcome, SearchSpec  # noqa: E402
from app.generation.rag.schemas import RetrievalResult, RetrievedChunk  # noqa: E402


def stub_reference(
    id: int,
    component: str,
    hours: float | None,
    *,
    budget_id: str = "BUD-T-001",
    sector: str = "finance",
    distance: float = 0.2,
    year: int = 2024,
) -> dict:
    """A reference with the shape of the academic stub (`reference_retrieval.py`): `{id, content_preview, ...}`."""
    hours_line = "" if hours is None else f"\nEstimated hours: {int(hours) if float(hours).is_integer() else hours}"
    return {
        "id": id,
        "content_preview": f"[Project: synthetic test project]\nComponent: {component}\nDescription: test{hours_line}",
        "sector": sector,
        "budget_id": budget_id,
        "estimated_hours": hours,
        "distance": distance,
        "year": year,
    }


def chunk_from_stub(reference: dict, **overrides) -> RetrievedChunk:
    values = {
        "id": reference["id"],
        "content": reference["content_preview"],
        "sector": reference["sector"],
        "project_year": reference.get("year", 2024),
        "chunk_type": "budget_component",
        "distance": reference["distance"],
        "budget_id": reference["budget_id"],
        "document_id": reference["id"] * 10,
        "collection": "budget",
    }
    values.update(overrides)
    return RetrievedChunk(**values)


class FakeChunkRetriever:
    """Stands in for `ChunkRetriever`: records each `search` call and returns scripted chunks (capped at `top_k`)."""

    def __init__(self, chunks: list[RetrievedChunk] | None = None, *, error: Exception | None = None):
        self.chunks = list(chunks or [])
        self.error = error
        self.calls: list[dict] = []

    async def search(self, query_text: str, **kwargs) -> RetrievalResult:
        self.calls.append({"query_text": query_text, **kwargs})
        if self.error is not None:
            raise self.error
        chunks = self.chunks[: kwargs["top_k"]]
        return RetrievalResult(chunks=chunks, low_confidence=not chunks, candidates_evaluated=len(self.chunks))


class FakeReferenceSearcher:
    """Agent-layer port fake: `search(spec)` returns scripted outcomes in order (the last one repeats)."""

    def __init__(self, outcomes: list[SearchOutcome | Exception]):
        self.outcomes = list(outcomes)
        self.specs: list[SearchSpec] = []

    async def search(self, spec: SearchSpec) -> SearchOutcome:
        self.specs.append(spec)
        item = self.outcomes.pop(0) if len(self.outcomes) > 1 else self.outcomes[0]
        if isinstance(item, Exception):
            raise item
        return item
