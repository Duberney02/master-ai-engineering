"""Manual Reason -> Act -> Observe loop of the estimation agent (Session 12).

No agent framework: each iteration is one `ResponsesClient.create` call. The client keeps its single responsibility
(talking to the provider); this module owns the loop, the limits, the economic control, the trace and the stop
reasons. It does not route, assemble an `Estimate` or project to the public contracts (later groups).

Per run (nothing is shared between runs): one `ToolDispatcher` with its own `ReferenceLedger`, one trace, one counter
set. `instructions`, `tools`, reasoning and `store` are sent explicitly on EVERY call, because the provider does not
carry them over with `previous_response_id`.

Control points (each failure ends the run with an explicit `stopped_reason`; nothing is retried silently):

* Every provider call attempt counts as an iteration, errors included. Every requested function call counts as a tool
  call, unknown tools and invalid arguments included. Limits are checked BEFORE each call and before each tool
  execution of a batch.
* One global deadline covers the whole run, provider calls and tool execution included; a new call never restarts it.
* Economic control: the model must have a price; before each call the next input is estimated conservatively (no cache
  discount, context growth included) and `max_output_tokens` is reduced to what the remaining cost and token budgets
  can pay for, or the run stops. After each call the real usage is accumulated; an unknown cost or usage fails closed.
  The estimated cost is a technical control, NOT a hard billing limit, NOT a spending authorization and NOT the cost of
  the whole request (classification, retrieval embeddings and validation are measured elsewhere).
* Stateful mode (`store=True`, needed by `previous_response_id`) retains the conversation at the provider. It requires
  an explicit `StatefulAuthorization` of the usage context (authorized academic or synthetic data); the deployment flag
  is not a permission to retain commercial data.
"""

from __future__ import annotations

import asyncio
import json
import math
from collections import Counter
from dataclasses import dataclass, field
from typing import Literal

import structlog
from fastapi import HTTPException

from app.config import ModelPrice, Settings
from app.foundation.llm.responses import ResponsesClient, ResponsesResult
from app.foundation.prompts.agent_loop import (
    DEFAULT_AGENT_PROMPT_VERSION,
    MANIFEST_AGENT_PROMPT_VERSION,
    load_agent_instructions,
)
from app.generation.agentic.agent_trace import AgentTrace, TraceAction, TraceStep, sanitize_arguments
from app.generation.agentic.component_manifest import ComponentManifest
from app.generation.agentic.estimation_tools import CALCULATE_ESTIMATE, ReferenceSearcher
from app.generation.agentic.reference_ledger import ReferenceLedger
from app.generation.agentic.tool_dispatcher import ToolDispatcher, ToolOutcome

logger = structlog.get_logger(__name__)

# The same function call (tool + canonical arguments) may run at most this many times; the next request stops the run.
MAX_IDENTICAL_CALLS = 2
# Consecutive `search_unavailable` observations tolerated before the run stops (the backend is probably down).
MAX_CONSECUTIVE_SEARCH_FAILURES = 3
# Smallest output budget worth paying for (reasoning plus answer); below it the run stops instead of risking truncation.
MIN_USEFUL_OUTPUT_TOKENS = 1024
# Conservative characters-per-token ratio for the pre-flight estimate of text we have not sent yet.
CHARS_PER_TOKEN_ESTIMATE = 3

StoppedReason = Literal[
    "completed",
    "no_calculation",
    "incomplete_response",
    "refusal",
    "provider_error",
    "tool_error",
    "max_iterations",
    "max_tool_calls",
    "repeated_calls",
    "max_tokens",
    "max_cost",
    "cost_unknown",
    "timeout",
]
STOPPED_REASONS = StoppedReason.__args__  # type: ignore[attr-defined]


class AgentConfigurationError(Exception):
    """The agent cannot start (missing model or price, or no authorization for stateful mode). Sanitized."""


@dataclass(frozen=True)
class StatefulAuthorization:
    """Explicit authorization of the usage context for provider-side retention (`store=True`)."""

    data_context: Literal["academic", "synthetic"]
    reference: str


@dataclass(frozen=True)
class AgentLimits:
    max_iterations: int
    max_tool_calls: int
    max_output_tokens_per_call: int
    max_total_tokens: int
    call_timeout_seconds: float
    max_seconds: float
    max_cost_usd: float

    @classmethod
    def from_settings(cls, settings: Settings) -> AgentLimits:
        return cls(
            max_iterations=settings.agent_max_iterations,
            max_tool_calls=settings.agent_max_tool_calls,
            max_output_tokens_per_call=settings.agent_max_output_tokens_per_call,
            max_total_tokens=settings.agent_max_total_tokens,
            call_timeout_seconds=settings.agent_call_timeout_seconds,
            max_seconds=settings.agent_max_seconds,
            max_cost_usd=settings.agent_max_cost_usd,
        )


@dataclass
class AgentRunResult:
    stopped_reason: str
    error_kind: str | None
    trace: AgentTrace
    ledger: ReferenceLedger = field(repr=False)
    # Output of the last successful `calculate_estimate` (deterministic), kept for the validations that follow.
    calculation: dict | None
    # None without a calculation; otherwise whether every requested component was budgeted.
    estimate_complete: bool | None
    unbudgeted_components: tuple[str, ...]
    final_text: str
    iterations: int
    tool_calls: int
    input_tokens: int
    output_tokens: int
    cached_tokens: int
    reasoning_tokens: int
    cost_usd: float
    duration_ms: int
    model: str
    store: bool
    # Components with at least one successful search, and the scope the run was given (None without a manifest).
    searched_components: tuple[str, ...] = ()
    manifest: ComponentManifest | None = None

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    @property
    def loop_completed(self) -> bool:
        """The loop ended normally AND produced a calculation. It says nothing about completeness of the estimate."""
        return self.stopped_reason == "completed"


@dataclass
class _State:
    iterations: int = 0
    tool_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    reasoning_tokens: int = 0
    cost_usd: float = 0.0
    last_context_tokens: int = 0
    calculation: dict | None = None
    final_text: str = ""
    identical: Counter = field(default_factory=Counter)
    consecutive_search_failures: int = 0
    stop: str | None = None
    error_kind: str | None = None

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


def estimate_tokens(text: str) -> int:
    return math.ceil(len(text) / CHARS_PER_TOKEN_ESTIMATE)


def _canonical_call_key(name: str, arguments: str) -> tuple[str, str]:
    try:
        return name, json.dumps(json.loads(arguments), sort_keys=True, separators=(",", ":"))
    except (ValueError, RecursionError, TypeError):
        return name, "raw:" + str(arguments)


def _wrap_transcript(transcript: str) -> str:
    safe = transcript.replace("</transcript>", "<\\/transcript>")
    return f"<transcript>\n{safe}\n</transcript>"


class EstimationAgent:
    def __init__(
        self,
        settings: Settings,
        client: ResponsesClient,
        searcher: ReferenceSearcher,
        *,
        prompt_version: str = DEFAULT_AGENT_PROMPT_VERSION,
    ) -> None:
        model = settings.agent_model
        if not model:
            raise AgentConfigurationError("AGENT_MODEL is not configured")
        price = settings.model_prices.get(model)
        if price is None:
            raise AgentConfigurationError("AGENT_MODEL has no configured price")
        self._settings = settings
        self._client = client
        self._searcher = searcher
        self._model = model
        self._price: ModelPrice = price
        self._effort = settings.agent_reasoning_effort
        self._limits = AgentLimits.from_settings(settings)
        self._instructions = load_agent_instructions(prompt_version)
        self._manifest_instructions = load_agent_instructions(MANIFEST_AGENT_PROMPT_VERSION)
        self._tools = ToolDispatcher.definitions()

    async def run(
        self,
        transcript: str,
        *,
        authorization: StatefulAuthorization | None,
        trace: AgentTrace | None = None,
        manifest: ComponentManifest | None = None,
        remaining_seconds: float | None = None,
    ) -> AgentRunResult:
        """Run the loop once. Cancellation propagates (the passed `trace` keeps the evidence); nothing else raises
        after the configuration checks: every other ending is an `AgentRunResult` with its `stopped_reason`.

        With a `manifest` the planned scope is part of the prompt and the tools reject component names outside it; the
        assembler (not this loop) accepts or rejects the final calculation against that scope.

        `remaining_seconds` is what is left of a request-wide deadline owned by the caller: the loop never runs longer
        than that, and `AGENT_MAX_SECONDS` can only shorten it (it never restarts the clock)."""
        if authorization is None or not authorization.reference.strip():
            raise AgentConfigurationError(
                "stateful execution requires an explicit authorization of the usage context "
                "(authorized academic or synthetic data)"
            )
        trace = trace if trace is not None else AgentTrace()
        trace.model, trace.store = self._model, True
        instructions = self._manifest_instructions if manifest is not None else self._instructions
        trace.prompt_version, trace.prompt_sha256 = instructions.version, instructions.sha256
        trace.stateful_context, trace.stateful_authorization = authorization.data_context, authorization.reference
        dispatcher = ToolDispatcher(self._searcher, manifest=manifest)
        state = _State()
        loop = asyncio.get_running_loop()
        started = loop.time()
        budget = self._limits.max_seconds
        if remaining_seconds is not None:
            budget = min(budget, max(remaining_seconds, 0.0))
        deadline = started + budget
        try:
            await self._loop(transcript, dispatcher, state, trace, loop, deadline, instructions, manifest)
        except asyncio.CancelledError:
            trace.stopped_reason, trace.error_kind = "cancelled", "cancelled"
            logger.info("agent_run_cancelled", run_id=trace.run_id, iterations=state.iterations)
            raise
        return self._result(state, trace, dispatcher, int((loop.time() - started) * 1000), manifest)

    # --- the loop ------------------------------------------------------------------------------------------------

    async def _loop(self, transcript, dispatcher, state, trace, loop, deadline, instructions, manifest) -> None:
        content = _wrap_transcript(transcript)
        if manifest is not None:
            content = f"{manifest.to_prompt_block()}\n\n{content}"
        pending_input: list[dict] = [{"role": "user", "content": content}]
        previous_response_id: str | None = None
        fixed = estimate_tokens(instructions.text + json.dumps(self._tools))
        next_input_estimate = fixed + estimate_tokens(content)
        while state.stop is None:
            plan = self._plan_call(state, next_input_estimate, deadline - loop.time())
            if isinstance(plan, str):
                state.stop = plan
                break
            max_output_tokens, call_timeout = plan
            state.iterations += 1
            step = TraceStep(iteration=state.iterations, max_output_tokens=max_output_tokens)
            trace.steps.append(step)
            call_started = loop.time()
            try:
                result = await self._client.create(
                    model=self._model,
                    input=pending_input,
                    instructions=instructions.text,
                    tools=self._tools,
                    previous_response_id=previous_response_id,
                    store=True,
                    reasoning_effort=self._effort,
                    reasoning_summary="auto",
                    max_output_tokens=max_output_tokens,
                    timeout_seconds=call_timeout,
                )
            except HTTPException as exc:
                step.status, step.error = "error", f"provider_{exc.status_code}"
                step.duration_ms = int((loop.time() - call_started) * 1000)
                state.stop = "timeout" if exc.status_code == 504 else "provider_error"
                state.error_kind = (
                    ("global_timeout" if loop.time() >= deadline else "call_timeout")
                    if exc.status_code == 504
                    else f"provider_{exc.status_code}"
                )
                break
            step.duration_ms = int((loop.time() - call_started) * 1000)
            self._record_response(step, result)
            if not self._account(state, step, result):
                break
            previous_response_id = result.response_id
            state.last_context_tokens = result.usage.input_tokens + result.usage.output_tokens
            overrun = self._overrun(state)
            if overrun is not None:
                # Consumption ABOVE a limit invalidates the run, whatever the response says (exactly AT the limit does
                # not). The calculation and the trace stay as diagnostic evidence; the run is not a success.
                state.stop, state.error_kind = overrun, "budget_exceeded"
                state.final_text = result.text
                self._skip_all(step, result, "budget")
                break
            if result.refusal is not None:
                state.stop = "refusal"
                break
            if result.status != "completed":
                step.error = result.incomplete_reason or result.status
                self._skip_all(step, result, "incomplete")  # possibly truncated arguments: never executed
                state.stop = "incomplete_response"
                break
            if not result.function_calls:
                state.final_text = result.text
                state.stop = "completed" if state.calculation is not None else "no_calculation"
                break
            if state.iterations >= self._limits.max_iterations:
                self._skip_all(step, result, "max_iterations")
                state.stop = "max_iterations"
                break
            if self._budget_exhausted(state):
                self._skip_all(step, result, "budget")
                break
            outputs = await self._run_tools(result, step, dispatcher, state, loop, deadline)
            if state.stop is not None:
                break
            pending_input = outputs
            next_input_estimate = state.last_context_tokens + sum(
                estimate_tokens(item["output"]) + 50 for item in outputs
            )

    # --- pre-flight and accounting -------------------------------------------------------------------------------

    def _plan_call(self, state: _State, input_estimate: int, remaining_seconds: float):
        """Either a stop reason or `(max_output_tokens, call_timeout)` for the next call."""
        limits = self._limits
        if state.iterations >= limits.max_iterations:
            return "max_iterations"
        if remaining_seconds <= 0:
            state.error_kind = "global_timeout"
            return "timeout"
        remaining_tokens = limits.max_total_tokens - state.total_tokens
        if input_estimate >= remaining_tokens:
            return "max_tokens"
        remaining_cost = limits.max_cost_usd - state.cost_usd
        if remaining_cost <= 0:
            return "max_cost"
        input_cost = input_estimate * self._price.input / 1e6  # no cache discount: conservative
        if input_cost >= remaining_cost:
            return "max_cost"
        cap = min(limits.max_output_tokens_per_call, remaining_tokens - input_estimate)
        token_bound = cap < limits.max_output_tokens_per_call
        if self._price.output > 0:
            affordable = int((remaining_cost - input_cost) / self._price.output * 1e6)
            cost_bound = affordable < cap
            cap = min(cap, affordable)
        else:
            cost_bound = False
        floor = min(MIN_USEFUL_OUTPUT_TOKENS, limits.max_output_tokens_per_call)
        if cap < floor:
            return "max_cost" if cost_bound or not token_bound else "max_tokens"
        return cap, min(limits.call_timeout_seconds, remaining_seconds)

    def _overrun(self, state: _State) -> str | None:
        """Stop reason when the accumulated consumption is strictly ABOVE a limit; None at or below it."""
        if round(state.cost_usd, 9) > round(self._limits.max_cost_usd, 9):
            return "max_cost"
        if state.total_tokens > self._limits.max_total_tokens:
            return "max_tokens"
        return None

    def _budget_exhausted(self, state: _State) -> bool:
        """At or above a limit: there is no budget left for another call, so no tool is executed."""
        if state.cost_usd >= self._limits.max_cost_usd:
            state.stop = "max_cost"
        elif state.total_tokens >= self._limits.max_total_tokens:
            state.stop = "max_tokens"
        return state.stop is not None

    def _account(self, state: _State, step: TraceStep, result: ResponsesResult) -> bool:
        """Accumulate usage and cost once per response. False (fail closed) when they are unknown."""
        usage = result.usage
        if not usage.available or result.cost_usd is None:
            state.stop, state.error_kind = "cost_unknown", "usage_or_price_unknown"
            return False
        # `output_tokens` already contains reasoning tokens and `input_tokens` already contains cached tokens:
        # the subsets are informational and are never added again.
        state.input_tokens += usage.input_tokens
        state.output_tokens += usage.output_tokens
        state.cached_tokens += usage.cached_tokens
        state.reasoning_tokens += usage.reasoning_tokens
        state.cost_usd = round(state.cost_usd + result.cost_usd, 9)
        return True

    @staticmethod
    def _record_response(step: TraceStep, result: ResponsesResult) -> None:
        step.response_id, step.model, step.status = result.response_id, result.model, result.status
        step.reasoning_summaries = list(result.reasoning_summaries)
        step.reasoning_summary_available = result.reasoning_summary_available
        step.incomplete_reason, step.refusal = result.incomplete_reason, result.refusal is not None
        step.text_chars = len(result.text)
        step.cost_usd = result.cost_usd
        usage = result.usage
        step.usage = {
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
            "cached_tokens": usage.cached_tokens,
            "reasoning_tokens": usage.reasoning_tokens,
            "available": usage.available,
        }

    # --- tools -----------------------------------------------------------------------------------------------------

    @staticmethod
    def _skip_all(step: TraceStep, result: ResponsesResult, reason: str) -> None:
        for call in result.function_calls:
            step.actions.append(
                TraceAction(call.name, call.call_id, sanitize_arguments(call.arguments), f"skipped_{reason}")
            )

    async def _run_tools(self, result, step, dispatcher, state, loop, deadline) -> list[dict]:
        outputs: list[dict] = []
        calls = list(result.function_calls)
        for index, call in enumerate(calls):
            remaining_seconds = deadline - loop.time()
            if remaining_seconds <= 0:
                state.stop, state.error_kind = "timeout", "global_timeout"
            elif state.tool_calls >= self._limits.max_tool_calls:
                state.stop = "max_tool_calls"
            else:
                key = _canonical_call_key(call.name, call.arguments)
                if state.identical[key] >= MAX_IDENTICAL_CALLS:
                    state.stop = "repeated_calls"
            if state.stop is not None:
                self._skip_all_from(
                    step,
                    calls[index:],
                    {"timeout": "timeout", "max_tool_calls": "max_tool_calls"}.get(state.stop, "repeated"),
                )
                return outputs
            state.identical[key] += 1
            state.tool_calls += 1
            action = TraceAction(
                call.name,
                call.call_id,
                sanitize_arguments(call.arguments),
                "pending",
                tool_call_number=state.tool_calls,
            )
            step.actions.append(action)
            tool_started = loop.time()
            # a sector recovery is one more retrieval: it only runs if the tool-call limit still has room for it
            dispatcher.allow_recovery = state.tool_calls < self._limits.max_tool_calls
            try:
                # The global deadline also bounds tool execution; a cancellation of the run passes straight through.
                async with asyncio.timeout(remaining_seconds):
                    outcome = await dispatcher.dispatch(call)
            except TimeoutError:
                action.status = "skipped_timeout"
                action.duration_ms = int((loop.time() - tool_started) * 1000)
                state.stop, state.error_kind = "timeout", "global_timeout"
                self._skip_all_from(step, calls[index + 1 :], "timeout")
                return outputs
            action.duration_ms = int((loop.time() - tool_started) * 1000)
            action.status = "ok" if outcome.ok else (outcome.error_kind or "error")
            action.observation = outcome.result
            state.tool_calls += outcome.extra_searches  # a sector recovery spends the same tool-call limit
            outputs.append(outcome.to_function_call_output())
            self._observe(state, outcome)
            if state.stop is not None:
                self._skip_all_from(step, calls[index + 1 :], "tool_error")
                return outputs
        return outputs

    @staticmethod
    def _skip_all_from(step: TraceStep, calls, reason: str) -> None:
        for call in calls:
            step.actions.append(
                TraceAction(call.name, call.call_id, sanitize_arguments(call.arguments), f"skipped_{reason}")
            )

    @staticmethod
    def _observe(state: _State, outcome: ToolOutcome) -> None:
        if outcome.ok and outcome.name == CALCULATE_ESTIMATE:
            state.calculation = outcome.result
        if outcome.error_kind == "search_unavailable":
            state.consecutive_search_failures += 1
        elif outcome.name == "search_budgets" and outcome.ok:
            state.consecutive_search_failures = 0
        if outcome.error_kind == "internal":
            state.stop, state.error_kind = "tool_error", "internal"
        elif state.consecutive_search_failures >= MAX_CONSECUTIVE_SEARCH_FAILURES:
            state.stop, state.error_kind = "tool_error", "search_unavailable"

    # --- result ----------------------------------------------------------------------------------------------------

    def _result(
        self,
        state: _State,
        trace: AgentTrace,
        dispatcher: ToolDispatcher,
        duration_ms: int,
        manifest: ComponentManifest | None,
    ) -> AgentRunResult:
        ledger = dispatcher.ledger
        assert state.stop in STOPPED_REASONS, state.stop
        trace.stopped_reason, trace.error_kind = state.stop, state.error_kind
        calculation = state.calculation
        logger.info(
            "agent_run_finished",
            run_id=trace.run_id,
            stopped_reason=state.stop,
            error_kind=state.error_kind,
            iterations=state.iterations,
            tool_calls=state.tool_calls,
            input_tokens=state.input_tokens,
            output_tokens=state.output_tokens,
            cached_tokens=state.cached_tokens,
            reasoning_tokens=state.reasoning_tokens,
            cost_usd=state.cost_usd,
            duration_ms=duration_ms,
            model=self._model,
            store=True,
            estimate_complete=None if calculation is None else calculation.get("complete"),
        )
        return AgentRunResult(
            stopped_reason=state.stop,
            error_kind=state.error_kind,
            trace=trace,
            ledger=ledger,
            calculation=calculation,
            estimate_complete=None if calculation is None else bool(calculation.get("complete")),
            unbudgeted_components=tuple(calculation.get("unbudgeted_components", ())) if calculation else (),
            final_text=state.final_text,
            iterations=state.iterations,
            tool_calls=state.tool_calls,
            input_tokens=state.input_tokens,
            output_tokens=state.output_tokens,
            cached_tokens=state.cached_tokens,
            reasoning_tokens=state.reasoning_tokens,
            cost_usd=state.cost_usd,
            duration_ms=duration_ms,
            model=self._model,
            store=True,
            searched_components=tuple(dispatcher.searched_components),
            manifest=manifest,
        )


__all__ = [
    "STOPPED_REASONS",
    "AgentConfigurationError",
    "AgentLimits",
    "AgentRunResult",
    "EstimationAgent",
    "StatefulAuthorization",
    "estimate_tokens",
]
