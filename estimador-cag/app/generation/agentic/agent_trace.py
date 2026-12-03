"""Structured trace of an agent run (Session 12).

It is built only from events that actually happened: provider responses, the reasoning summaries the API really
returned (never invented, and never the model's full internal reasoning), the tool actions and their real
observations. It is an internal object: it is not part of any public response and it is never written to operational
logs. Arguments are sanitized (long values truncated, no unparsed text kept).
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from typing import Any

MAX_ARGUMENT_STRING_CHARS = 500
MAX_ARGUMENT_ITEMS = 30


def sanitize_arguments(raw: str) -> dict:
    """Parsed arguments with bounded size; text that is not a JSON object is reduced to its length."""
    try:
        parsed = json.loads(raw)
    except (ValueError, RecursionError, TypeError):
        return {"_invalid_json": True, "length": len(raw) if isinstance(raw, str) else 0}
    if not isinstance(parsed, dict):
        return {"_not_an_object": True, "length": len(raw)}
    return _bound(parsed)


def _bound(value: Any) -> Any:
    if isinstance(value, str):
        if len(value) > MAX_ARGUMENT_STRING_CHARS:
            return value[:MAX_ARGUMENT_STRING_CHARS] + f"...[truncated {len(value) - MAX_ARGUMENT_STRING_CHARS} chars]"
        return value
    if isinstance(value, list):
        items = [_bound(v) for v in value[:MAX_ARGUMENT_ITEMS]]
        if len(value) > MAX_ARGUMENT_ITEMS:
            items.append(f"...[{len(value) - MAX_ARGUMENT_ITEMS} more items]")
        return items
    if isinstance(value, dict):
        return {str(k)[:100]: _bound(v) for k, v in list(value.items())[:MAX_ARGUMENT_ITEMS]}
    return value


@dataclass
class TraceAction:
    tool: str
    call_id: str
    arguments: dict
    # "ok", a dispatcher error kind, or "skipped_<reason>" when a limit prevented the execution.
    status: str
    tool_call_number: int | None = None
    observation: dict | None = None
    duration_ms: int = 0


@dataclass
class TraceStep:
    iteration: int
    response_id: str | None = None
    status: str = "pending"
    model: str | None = None
    # Summaries returned by the API for THIS response; empty when it returned none. They are not full reasoning.
    reasoning_summaries: list[str] = field(default_factory=list)
    reasoning_summary_available: bool = False
    usage: dict | None = None
    cost_usd: float | None = None
    duration_ms: int = 0
    max_output_tokens: int | None = None
    incomplete_reason: str | None = None
    refusal: bool = False
    error: str | None = None
    text_chars: int = 0
    actions: list[TraceAction] = field(default_factory=list)


@dataclass
class AgentTrace:
    model: str = ""
    prompt_version: str = ""
    prompt_sha256: str = ""
    store: bool = False
    stateful_context: str | None = None
    stateful_authorization: str | None = None
    run_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    steps: list[TraceStep] = field(default_factory=list)
    stopped_reason: str | None = None
    error_kind: str | None = None

    def to_dict(self) -> dict:
        from dataclasses import asdict

        return asdict(self)


def calculation_status(trace: AgentTrace) -> str:
    """Whether the last successful `calculate_estimate` can still be trusted, from the actions that really ran.

    * ``none``: no successful calculation.
    * ``current``: the last executed evidence-related action is the successful calculation.
    * ``stale_after_search``: a successful search ran AFTER it, so the evidence may have changed.
    * ``superseded_by_failed_attempt``: a later calculation attempt failed, i.e. the model tried to change the figures
      and did not succeed, so the earlier result is contradicted rather than confirmed.

    A later successful calculation makes it ``current`` again. Skipped actions never ran and are ignored.
    """
    status = "none"
    for step in trace.steps:
        for action in step.actions:
            if action.status.startswith("skipped") or action.status == "pending":
                continue
            if action.tool == "calculate_estimate":
                if action.status == "ok":
                    status = "current"
                elif status == "current":
                    status = "superseded_by_failed_attempt"
            elif action.tool == "search_budgets" and action.status == "ok" and status == "current":
                status = "stale_after_search"
    return status
