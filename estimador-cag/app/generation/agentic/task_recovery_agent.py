"""Manual Reason -> Act -> Observe loop of the Selective Agent Task Recovery (Session 12 refined).

A module of its own (approved decision D2): `EstimationAgent` is NOT parametrized or refactored. What is shared:

* the provider client (`ResponsesClient`), `AgentLimits`, `StatefulAuthorization`,
  `AgentTrace`/`TraceStep`/`TraceAction`,
  `ReferenceLedger` and the constants of the component loop;
* the ECONOMIC and LIMIT policy (pre-flight output budget, accumulation of usage and cost, overrun,
  exhaustion), which is
  not duplicated: the methods of `EstimationAgent` are applied to a minimal policy host that carries only `_limits` and
  `_price`. They never read anything else from `self` (covered by tests that exercise real limits).

What is duplicated is only the coordination that cannot be shared: the loop that drives these two tools, its
termination rule and its tool executor.

Differences from the component loop (by design):

* The scope is the list of SELECTED tasks (no transcript reaches the model).
* `completed` does NOT require a derivation: leaving every task unresolved is a legitimate, honest ending.
* The run only reports; consolidation is the conductor's job, and only a `completed` run may be applied (atomic).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from dataclasses import dataclass, field

import structlog
from fastapi import HTTPException

from app.config import ModelPrice, Settings
from app.foundation.llm.responses import ResponsesClient
from app.foundation.prompts.task_recovery import DEFAULT_TASK_RECOVERY_PROMPT_VERSION, load_task_recovery_instructions
from app.generation.agentic.agent_trace import AgentTrace, TraceAction, TraceStep, sanitize_arguments
from app.generation.agentic.estimation_agent import (
    MAX_CONSECUTIVE_SEARCH_FAILURES,
    MAX_IDENTICAL_CALLS,
    STOPPED_REASONS,
    AgentConfigurationError,
    AgentLimits,
    EstimationAgent,
    StatefulAuthorization,
    _canonical_call_key,
    _State,
    estimate_tokens,
)
from app.generation.agentic.estimation_tools import ReferenceSearcher
from app.generation.agentic.reference_ledger import ReferenceLedger
from app.generation.agentic.task_recovery_tools import (
    SEARCH_TASK_REFERENCES,
    ConsensusFn,
    RecoveryTask,
    TaskDerivation,
    TaskRecoveryDispatcher,
)
from app.generation.agentic.tool_dispatcher import ToolOutcome

logger = structlog.get_logger(__name__)


@dataclass
class RecoveryRunResult:
    stopped_reason: str
    error_kind: str | None
    trace: AgentTrace
    ledger: ReferenceLedger = field(repr=False)
    tasks: tuple[RecoveryTask, ...]
    # Hours CALCULATED by `derive_task_hours` in this run. They are diagnostic until the conductor accepts them.
    derivations: dict[str, TaskDerivation]
    distances: dict[tuple[str, int], float] = field(repr=False)
    searched_tasks: tuple[str, ...]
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

    @property
    def satisfactory(self) -> bool:
        """The loop ended normally. Only then may the conductor apply the derivations (atomic consolidation)."""
        return self.stopped_reason == "completed"

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


class _PolicyHost:
    """The only attributes the shared economic/limit methods of `EstimationAgent` read from `self`."""

    def __init__(self, limits: AgentLimits, price: ModelPrice) -> None:
        self._limits = limits
        self._price = price


def _wrap_tasks(tasks: Sequence[RecoveryTask]) -> str:
    lines = []
    for task in tasks:
        description = " ".join((task.description or "").split())
        lines.append(
            f"- id: {task.task_id}\n  module: {task.module}\n  task: {task.name}\n  description: {description}"
        )
    body = "\n".join(lines).replace("</tasks>", "<\\/tasks>")
    return f"<tasks>\n{body}\n</tasks>"


class TaskRecoveryAgent:
    def __init__(
        self,
        settings: Settings,
        client: ResponsesClient,
        searcher: ReferenceSearcher,
        consensus: ConsensusFn,
        *,
        prompt_version: str = DEFAULT_TASK_RECOVERY_PROMPT_VERSION,
    ) -> None:
        # Same model and price as the component agent: a model is never substituted silently.
        model = settings.agent_model
        if not model:
            raise AgentConfigurationError("AGENT_MODEL is not configured")
        price = settings.model_prices.get(model)
        if price is None:
            raise AgentConfigurationError("AGENT_MODEL has no configured price")
        self._settings = settings
        self._client = client
        self._searcher = searcher
        self._consensus = consensus
        self._model = model
        self._effort = settings.agent_reasoning_effort
        self._limits = AgentLimits.from_settings(settings)
        self._policy = _PolicyHost(self._limits, price)
        self._instructions = load_task_recovery_instructions(prompt_version)
        self._tools = TaskRecoveryDispatcher.definitions()

    async def run(
        self,
        tasks: Sequence[RecoveryTask],
        *,
        authorization: StatefulAuthorization | None,
        trace: AgentTrace | None = None,
        remaining_seconds: float | None = None,
    ) -> RecoveryRunResult:
        """Run the loop once over the selected tasks. Cancellation propagates (the passed `trace` keeps the evidence);
        after the configuration checks every other ending is a result with its `stopped_reason`."""
        if authorization is None or not authorization.reference.strip():
            raise AgentConfigurationError(
                "stateful execution requires an explicit authorization of the usage context "
                "(authorized academic or synthetic data)"
            )
        if not tasks:
            raise AgentConfigurationError("the recovery agent needs at least one selected task")
        trace = trace if trace is not None else AgentTrace()
        trace.model, trace.store = self._model, True
        instructions = self._instructions
        trace.prompt_version, trace.prompt_sha256 = instructions.version, instructions.sha256
        trace.stateful_context, trace.stateful_authorization = authorization.data_context, authorization.reference
        dispatcher = TaskRecoveryDispatcher(self._searcher, self._consensus, tuple(tasks))
        state = _State()
        loop = asyncio.get_running_loop()
        started = loop.time()
        budget = self._limits.max_seconds
        if remaining_seconds is not None:
            budget = min(budget, max(remaining_seconds, 0.0))
        deadline = started + budget
        try:
            await self._loop(tasks, dispatcher, state, trace, loop, deadline)
        except asyncio.CancelledError:
            trace.stopped_reason, trace.error_kind = "cancelled", "cancelled"
            logger.info("task_recovery_run_cancelled", run_id=trace.run_id, iterations=state.iterations)
            raise
        return self._result(tasks, state, trace, dispatcher, int((loop.time() - started) * 1000))

    # --- the loop --------------------------------------------------------------------------------------------------

    async def _loop(self, tasks, dispatcher, state, trace, loop, deadline) -> None:
        content = _wrap_tasks(tasks)
        instructions = self._instructions
        pending_input: list[dict] = [{"role": "user", "content": content}]
        previous_response_id: str | None = None
        fixed = estimate_tokens(instructions.text + json.dumps(self._tools))
        next_input_estimate = fixed + estimate_tokens(content)
        while state.stop is None:
            plan = EstimationAgent._plan_call(self._policy, state, next_input_estimate, deadline - loop.time())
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
            EstimationAgent._record_response(step, result)
            if not EstimationAgent._account(self._policy, state, step, result):
                break
            previous_response_id = result.response_id
            state.last_context_tokens = result.usage.input_tokens + result.usage.output_tokens
            overrun = EstimationAgent._overrun(self._policy, state)
            if overrun is not None:
                # Consumption ABOVE a limit invalidates the run, whatever the response says.
                state.stop, state.error_kind = overrun, "budget_exceeded"
                state.final_text = result.text
                EstimationAgent._skip_all(step, result, "budget")
                break
            if result.refusal is not None:
                state.stop = "refusal"
                break
            if result.status != "completed":
                step.error = result.incomplete_reason or result.status
                EstimationAgent._skip_all(step, result, "incomplete")  # possibly truncated arguments: never executed
                state.stop = "incomplete_response"
                break
            if not result.function_calls:
                # Honest ending: derived tasks or not, the model has nothing else to do.
                state.final_text = result.text
                state.stop = "completed"
                break
            if state.iterations >= self._limits.max_iterations:
                EstimationAgent._skip_all(step, result, "max_iterations")
                state.stop = "max_iterations"
                break
            if EstimationAgent._budget_exhausted(self._policy, state):
                EstimationAgent._skip_all(step, result, "budget")
                break
            outputs = await self._run_tools(result, step, dispatcher, state, loop, deadline)
            if state.stop is not None:
                break
            pending_input = outputs
            next_input_estimate = state.last_context_tokens + sum(
                estimate_tokens(item["output"]) + 50 for item in outputs
            )

    # --- tools -----------------------------------------------------------------------------------------------------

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
                EstimationAgent._skip_all_from(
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
            try:
                async with asyncio.timeout(remaining_seconds):
                    outcome = await dispatcher.dispatch(call)
            except TimeoutError:
                action.status = "skipped_timeout"
                action.duration_ms = int((loop.time() - tool_started) * 1000)
                state.stop, state.error_kind = "timeout", "global_timeout"
                EstimationAgent._skip_all_from(step, calls[index + 1 :], "timeout")
                return outputs
            action.duration_ms = int((loop.time() - tool_started) * 1000)
            action.status = "ok" if outcome.ok else (outcome.error_kind or "error")
            action.observation = outcome.result
            outputs.append(outcome.to_function_call_output())
            self._observe(state, outcome)
            if state.stop is not None:
                EstimationAgent._skip_all_from(step, calls[index + 1 :], "tool_error")
                return outputs
        return outputs

    @staticmethod
    def _observe(state: _State, outcome: ToolOutcome) -> None:
        if outcome.error_kind == "search_unavailable":
            state.consecutive_search_failures += 1
        elif outcome.name == SEARCH_TASK_REFERENCES and outcome.ok:
            state.consecutive_search_failures = 0
        if outcome.error_kind == "internal":
            state.stop, state.error_kind = "tool_error", "internal"
        elif state.consecutive_search_failures >= MAX_CONSECUTIVE_SEARCH_FAILURES:
            state.stop, state.error_kind = "tool_error", "search_unavailable"

    # --- result ----------------------------------------------------------------------------------------------------

    def _result(self, tasks, state, trace, dispatcher, duration_ms) -> RecoveryRunResult:
        assert state.stop in STOPPED_REASONS, state.stop
        trace.stopped_reason, trace.error_kind = state.stop, state.error_kind
        logger.info(
            "task_recovery_run_finished",
            run_id=trace.run_id,
            stopped_reason=state.stop,
            error_kind=state.error_kind,
            selected=len(tasks),
            derived=len(dispatcher.derivations),
            iterations=state.iterations,
            tool_calls=state.tool_calls,
            input_tokens=state.input_tokens,
            output_tokens=state.output_tokens,
            cost_usd=state.cost_usd,
            duration_ms=duration_ms,
            model=self._model,
            store=True,
        )
        return RecoveryRunResult(
            stopped_reason=state.stop,
            error_kind=state.error_kind,
            trace=trace,
            ledger=dispatcher.ledger,
            tasks=tuple(tasks),
            derivations=dict(dispatcher.derivations),
            distances=dict(dispatcher.distances),
            searched_tasks=tuple(dispatcher.searched_tasks),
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
        )


__all__ = ["RecoveryRunResult", "TaskRecoveryAgent"]
