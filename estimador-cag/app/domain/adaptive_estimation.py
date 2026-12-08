"""Adaptive estimation conductor (Session 12).

The single place that composes the Complexity Router, the RAG strategy (`GroundedEstimator`, never duplicated), the
agent strategy (manual loop, ledger, assembler), the S11 quality controls and the deterministic projection. Nothing of
this lives in Go, React, the Responses client or the tool dispatcher.

Rules that this module owns:

* Enablement and eligibility. The conductor only exists with `ADAPTIVE_ESTIMATION_ENABLED` (a temporary deployment
  switch that never selects a strategy). `check_eligibility` is a pure function of the request; an ineligible request
  follows the historical path and is logged with `strategy=legacy_cag` and the exclusion reason (no content).
  Eligibility is decided BEFORE anything runs: a failed adaptive execution is never turned into an exclusion and is
  never re-run on another path.
* One absolute deadline per request (`ADAPTIVE_REQUEST_DEADLINE_SECONDS`) around classification, retrieval, the agent
  loop or the RAG pipeline, assembly, the quality gate and the projection. The agent receives what is left of it and
  `AGENT_MAX_SECONDS` can only shorten it. Cancellation propagates untouched.
* The strategy comes only from the router's deterministic decision. An agentic run always receives the manifest that the
  router extracted (prompt `v2`; no second extraction, no placeholder, no fallback to prompt `v1`). A transcript with no
  estimable scope is neither sent to the agent nor to RAG: native contract -> insufficient estimate, business
  contract -> the existing abstention.
* `StatefulAuthorization` is built ONLY from trusted server settings (`ADAPTIVE_STATEFUL_*`), never from the
  transcript, the classifier, the agent or request parameters. Without it a request routed to the agent stops before
  any stateful call. There is no silent fallback to RAG for any agent failure, limit, timeout or rejection.
* Quality: the projection uses the estimate that the S11 controls left (`QualityReport.estimate`, or the estimate the
  RAG pipeline returned after its own gate); nothing invalidated or lowered is restored from the original calculation.
* Observability: one `estimate_strategy_completed` event per request (strategy, models, tokens, cost, duration and,
  for the agent, iterations, tool calls, `stopped_reason` and `store`) with consumption by stage (`usage_by_stage`).
  The agent budget is a technical control of the loop, not a limit for the whole request.

Failures are `AdaptiveEstimationError` (the existing generic 502) with a machine-readable `kind`, also in the log.
Logs carry counts, ids and kinds only: no transcript, no component names, no credentials.
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from typing import Literal

import psycopg
import structlog
from fastapi import HTTPException
from pydantic import ValidationError

from app.config import Settings
from app.domain.agent_estimate import EstimateAssemblyError, assemble_estimate, review_assembled
from app.domain.estimate_projection import (
    ProjectionParameters,
    no_scope_abstention,
    project,
    project_native,
)
from app.domain.graph import GraphFailure, LangGraphEstimationEngine, QualityParams
from app.domain.graph.context import JudgeUsage
from app.domain.graph.selection_budget import SelectionRejected, SelectionTarget, SelectionUsage
from app.domain.schemas import EstimationResult
from app.domain.schemas.adaptive_cache import AdaptiveProvenance, GenerationDestination, GenerationUsage
from app.domain.schemas.project_estimation import DetailLevel, OutputFormat
from app.foundation.llm import lifecycle
from app.foundation.llm.cache import digest
from app.foundation.llm.runtime_config import effective_settings, request_retrieval, request_settings
from app.foundation.llm.service import without_provider_storage
from app.foundation.llm.structured import Generator, StructuredOutputError
from app.foundation.llm.wrapper import (
    Completion,
    LLMWrapper,
    anthropic_request_options,
    openai_output_options,
    openai_request_options,
)
from app.foundation.prompts.agent_loop import MANIFEST_AGENT_PROMPT_VERSION, load_agent_instructions
from app.generation.agentic.agent_trace import AgentTrace
from app.generation.agentic.complexity_router import (
    RULE_VERSION,
    ComplexityClassificationError,
    ComplexityRouter,
    RouterOutcome,
)
from app.generation.agentic.estimation_agent import (
    AgentConfigurationError,
    AgentRunResult,
    EstimationAgent,
    StatefulAuthorization,
)
from app.generation.agentic.estimation_tools import MAX_QUERY_CHARS
from app.generation.rag.errors import RagError
from app.generation.rag.estimator import _GENERATION_MAX_TOKENS, GroundedEstimator, insufficient_estimate
from app.generation.rag.idempotency import IdempotencyStore
from app.generation.rag.schemas import Estimate

logger = structlog.get_logger(__name__)

Strategy = Literal["rag", "agent", "none", "legacy_cag"]

MIN_TRANSCRIPT_CHARS = 100
MAX_TRANSCRIPT_CHARS = 50_000
DEFAULT_DETAIL_LEVEL = DetailLevel.MEDIUM
DEFAULT_OUTPUT_FORMAT = OutputFormat.PHASES_TABLE
CONTRACT_VERSION = "adaptive-v1"
# One embedded query is at most MAX_QUERY_CHARS characters plus a short component-type hint (<= 32 characters).
# ESTIMATE (heuristic, NOT a bound): 1 token per 3 characters, the agent's own heuristic.
EMBEDDING_QUERY_TOKEN_ESTIMATE = math.ceil((MAX_QUERY_CHARS + 32) / 3)
# UPPER BOUND (guaranteed): a token of a byte-level BPE (cl100k_base) covers at least one UTF-8 byte and a
# character takes
# at most 4 bytes, so the query has at most 4 x characters tokens. The API also rejects inputs above 8 192 tokens.
EMBEDDING_QUERY_TOKEN_UPPER_BOUND = min(4 * (MAX_QUERY_CHARS + 32), 8192)
GENERIC_DETAIL = "Adaptive estimation failed"


# --- eligibility (pure) --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Eligibility:
    eligible: bool
    reason: str  # "eligible" or the exclusion reason (never request content)


def check_eligibility(
    *,
    description_chars: int,
    has_reference_projects: bool = False,
    has_critic_feedback: bool = False,
    detail_level: DetailLevel = DEFAULT_DETAIL_LEVEL,
    output_format: OutputFormat = DEFAULT_OUTPUT_FORMAT,
    default_audience: bool = True,
    has_history: bool = False,
) -> Eligibility:
    """Pure declaration of what the adaptive path acts on. It has no parameter that chooses a strategy."""
    if has_history:
        return Eligibility(False, "later_turn")
    if has_critic_feedback:
        return Eligibility(False, "critic_feedback")
    if has_reference_projects:
        return Eligibility(False, "reference_projects")
    if detail_level != DEFAULT_DETAIL_LEVEL:
        return Eligibility(False, "non_default_detail_level")
    if output_format != DEFAULT_OUTPUT_FORMAT:
        return Eligibility(False, "non_default_output_format")
    if not default_audience:
        return Eligibility(False, "non_default_tier")
    if description_chars < MIN_TRANSCRIPT_CHARS:
        return Eligibility(False, "input_too_short")
    if description_chars > MAX_TRANSCRIPT_CHARS:
        return Eligibility(False, "input_too_long")
    return Eligibility(True, "eligible")


# --- usage by stage ------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class StageUsage:
    """Consumption of one stage. `cost_usd=None` means unknown (never 0 by default); `measured=False` means that the
    stage consumes resources that the platform does not report (e.g. query embeddings)."""

    stage: str
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    reasoning_tokens: int = 0
    cost_usd: float | None = 0.0
    duration_ms: int = 0
    measured: bool = True
    # Retrieval only, kept apart from the LLM token counters (never added to them). The retriever does not report the
    # query-embedding tokens, so neither figure is a measurement:
    #  * `estimated_embedding_tokens`: a HEURISTIC (1 token per 3 characters of the longest accepted query). It is
    # neither
    #    a bound nor a measurement.
    #  * `upper_bound_embedding_tokens`: a GUARANTEED bound (every token of a byte-level BPE covers at least one
    # UTF-8 byte).
    # The only measurement is the provider's `usage.prompt_tokens`, recorded by the campaign ledger when it is enabled.
    estimated_embedding_tokens: int = 0
    upper_bound_embedding_tokens: int = 0
    selection_detail: dict = field(default_factory=dict)

    def as_log(self) -> dict:
        return {
            "calls": self.calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cached_tokens": self.cached_tokens,
            "reasoning_tokens": self.reasoning_tokens,
            "cost_usd": self.cost_usd,
            "duration_ms": self.duration_ms,
            "measured": self.measured,
            "estimated_embedding_tokens": self.estimated_embedding_tokens,
            "upper_bound_embedding_tokens": self.upper_bound_embedding_tokens,
            **self.selection_detail,
        }


class UsageRecorder:
    """Forwards to the real generator and records every completion, so that the consumption of a stage survives a
    failure in a later step."""

    def __init__(self, generate: Generator) -> None:
        self._generate = generate
        self.completions: list[Completion] = []

    async def __call__(self, *args, **kwargs) -> Completion:
        completion = await self._generate(*args, **kwargs)
        self.completions.append(completion)
        return completion

    def usage(self, stage: str) -> StageUsage:
        known = all(c.usage_available for c in self.completions)
        costs = [c.request_cost_usd for c in self.completions]
        return StageUsage(
            stage=stage,
            calls=len(self.completions),
            input_tokens=sum(c.input_tokens for c in self.completions),
            output_tokens=sum(c.output_tokens for c in self.completions),
            cost_usd=None if not known or any(c is None for c in costs) else round(sum(costs), 9),
            duration_ms=sum(c.latency_ms for c in self.completions),
        )


def make_adaptive_result_key(request, prompt_version: str, namespace: str) -> str:
    """Exact-cache key of the adaptive path: its own prefix and the configuration namespace (CAG keys never match)."""
    return f"estimation:{CONTRACT_VERSION}:" + digest(
        {"request": request.model_dump(mode="json"), "prompt_version": prompt_version, "namespace": namespace}
    )


def _sum_cost(stages: tuple[StageUsage, ...]) -> float | None:
    measured = [s.cost_usd for s in stages if s.calls and s.measured]
    return None if any(c is None for c in measured) else round(sum(measured), 9)


# --- results and errors --------------------------------------------------------------------------------------------


class AdaptiveEstimationError(HTTPException):
    """Non-recoverable failure of an adaptive execution: the generic 502, with the real cause only in `kind`."""

    def __init__(
        self, kind: str, usage_by_stage: tuple[StageUsage, ...] = (), strategy: Strategy | None = None
    ) -> None:
        super().__init__(status_code=502, detail=GENERIC_DETAIL)
        self.kind = kind
        self.usage_by_stage = usage_by_stage
        self.strategy = strategy


async def within_deadline(awaitable, deadline_at: float | None, *, strategy: Strategy | None = None):
    """Await `awaitable` without outliving an absolute request deadline (`None` = unbounded, the historical behaviour).

    Expiry is the controlled `timeout` error; cancellation propagates untouched. It never extends or restarts the
    budget:
    the deadline is the one taken at the entry of the request."""
    if deadline_at is None:
        return await awaitable
    try:
        async with asyncio.timeout_at(deadline_at):
            return await awaitable
    except TimeoutError:
        if _terminal.get() is None:
            logger.error("estimate_strategy_failed", kind="timeout", strategy=strategy, stage="pre_or_post_execution")
        raise AdaptiveEstimationError("timeout", (), strategy) from None


@dataclass(frozen=True)
class AdaptiveOutcome:
    strategy: Strategy
    status: str  # "rag" | "complete" | "partial" | "insufficient" | "no_scope"
    estimate: Estimate  # native contract, after the S11 controls
    result: EstimationResult | None  # business contract; only when a projection was requested
    usage_by_stage: tuple[StageUsage, ...]
    model: str  # model of the executing stage
    provider: str = "openai"
    cacheable: bool = False
    duration_ms: int = 0
    classifier_model: str = ""
    agent: dict = field(default_factory=dict)
    provenance: AdaptiveProvenance | None = None

    @property
    def input_tokens(self) -> int:
        return sum(s.input_tokens for s in self.usage_by_stage)

    @property
    def output_tokens(self) -> int:
        return sum(s.output_tokens for s in self.usage_by_stage)

    @property
    def cost_usd(self) -> float | None:
        return _sum_cost(self.usage_by_stage)

    def stage_completions(self) -> list[Completion]:
        """One synthetic completion per stage that consumed anything, executing stage last, so that the existing turn
        metrics (tokens, cost, model of the last call) describe the strategy that really ran."""
        items = [
            Completion(
                model=self.classifier_model if s.stage == "classification" else self.model,
                provider=self.provider,
                input_tokens=s.input_tokens,
                output_tokens=s.output_tokens,
                request_cost_usd=s.cost_usd,
                estimated_cost_usd=s.cost_usd,
                latency_ms=s.duration_ms,
            )
            for s in self.usage_by_stage
            if s.calls and s.stage != "retrieval"
        ]
        return items


@dataclass
class _Context:
    """What a run has consumed so far, so that a failure still reports its usage by stage."""

    classification: RouterOutcome | None = None
    classifier_usage: StageUsage | None = None
    recorders: dict[str, UsageRecorder] = field(default_factory=dict)
    agent_run: AgentRunResult | None = None
    graph_searches: int = 0
    selection: SelectionUsage | None = None
    judge: JudgeUsage | None = None
    strategy: Strategy | None = None

    def usage(self) -> tuple[StageUsage, ...]:
        stages: list[StageUsage] = []
        if self.classifier_usage is not None:
            stages.append(self.classifier_usage)
        stages.extend(r.usage(stage) for stage, r in self.recorders.items() if r.completions)
        if self.selection is not None:
            selection = self.selection
            stages.append(StageUsage(
                "selection", calls=selection.calls, input_tokens=selection.input_tokens,
                output_tokens=selection.output_tokens, reasoning_tokens=selection.reasoning_tokens,
                cached_tokens=selection.cached_tokens,
                cost_usd=(
                    round(selection.subtotal, 9)
                    if selection.observed_calls and not selection.unknown_calls
                    else None
                ),
                measured=selection.observed_calls > 0 and selection.unknown_calls == 0,
                selection_detail={
                    "model": selection.target.model, "provider": selection.target.provider,
                    "local_hits": selection.local_hits, "observed_calls": selection.observed_calls,
                    "unknown_calls": selection.unknown_calls,
                    "historical_tokens": selection.historical_tokens,
                    "known_subtotal_usd": round(selection.subtotal, 9) if selection.observed_calls else None,
                },
            ))
        if self.judge is not None and self.judge.calls:
            judge = self.judge
            stages.append(StageUsage(
                "validation", calls=judge.calls, input_tokens=judge.input_tokens, output_tokens=judge.output_tokens,
                cached_tokens=judge.cached_tokens, reasoning_tokens=judge.reasoning_tokens,
                cost_usd=(
                    round(judge.subtotal, 9)
                    if judge.subtotal is not None and not (judge.unknown or judge.unknown_price)
                    else None
                ),
                measured=judge.observed > 0 and judge.unknown == 0,
                selection_detail={"model": judge.model, "attempts_sent": judge.sent, "unknown_calls": judge.unknown,
                                  "known_subtotal_usd": judge.subtotal},
            ))
        if self.agent_run is not None:
            run = self.agent_run
            searches = sum(1 for step in run.trace.steps for a in step.actions if a.tool == "search_budgets")
            stages.append(
                StageUsage(
                    "retrieval",
                    calls=searches,
                    cost_usd=None,
                    measured=False,
                    estimated_embedding_tokens=searches * EMBEDDING_QUERY_TOKEN_ESTIMATE,
                    upper_bound_embedding_tokens=searches * EMBEDDING_QUERY_TOKEN_UPPER_BOUND,
                )
            )
            stages.append(
                StageUsage(
                    "agent_loop",
                    calls=run.iterations,
                    input_tokens=run.input_tokens,
                    output_tokens=run.output_tokens,
                    cached_tokens=run.cached_tokens,
                    reasoning_tokens=run.reasoning_tokens,
                    cost_usd=run.cost_usd,
                    duration_ms=run.duration_ms,
                )
            )
        if self.graph_searches:
            stages.append(
                StageUsage(
                    "retrieval",
                    calls=self.graph_searches,
                    cost_usd=None,
                    measured=False,
                    estimated_embedding_tokens=self.graph_searches * EMBEDDING_QUERY_TOKEN_ESTIMATE,
                    upper_bound_embedding_tokens=self.graph_searches * EMBEDDING_QUERY_TOKEN_UPPER_BOUND,
                )
            )
        return tuple(stages)


@dataclass
class _Terminal:
    context: _Context | None = None
    result: dict = field(default_factory=dict)
    failure_kind: str | None = None

    def attributes(self) -> dict:
        if self.context is None:
            return self.result
        return {
            **self.result,
            "strategy": self.context.strategy,
            "usage_by_stage": {stage.stage: stage.as_log() for stage in self.context.usage()},
        }


_terminal: ContextVar[_Terminal | None] = ContextVar("adaptive_terminal", default=None)


@contextmanager
def strategy_terminal(active: bool):
    """Emite el desenlace efectivo desde el propietario de las escrituras exteriores."""
    if not active:
        yield
        return
    terminal = _Terminal()
    marker = _terminal.set(terminal)
    try:
        yield
    except (asyncio.CancelledError, Exception) as exc:
        attrs = terminal.attributes()
        if isinstance(exc, asyncio.CancelledError) or isinstance(exc, HTTPException) and exc.status_code == 499:
            logger.info("estimate_strategy_cancelled", **attrs)
        else:
            cause = exc.__cause__
            kind = terminal.failure_kind or getattr(exc, "kind", getattr(cause, "kind", type(exc).__name__))
            logger.error("estimate_strategy_failed", kind=kind, **attrs)
        raise
    else:
        logger.info("estimate_strategy_completed", **terminal.attributes())
    finally:
        _terminal.reset(marker)


def ensure_connected() -> None:
    task = asyncio.current_task()
    if _terminal.get() is not None and task is not None and task.cancelling():
        raise asyncio.CancelledError


AgentSession = Callable[[], AbstractAsyncContextManager[EstimationAgent]]
RagFactory = Callable[[Generator], GroundedEstimator]
Legacy = Callable[[], Awaitable]


class AdaptiveEstimationConductor:
    def __init__(
        self,
        settings: Settings,
        *,
        router: ComplexityRouter,
        rag_factory: RagFactory,
        agent_session: AgentSession,
        generate: Generator,
        idempotency: IdempotencyStore | None = None,
        authorization: StatefulAuthorization | None = None,
        graph_engine: LangGraphEstimationEngine | None = None,
    ) -> None:
        self._settings = settings
        self._router = router
        self._rag_factory = rag_factory
        self._agent_session = agent_session
        self._generate = generate
        self._idempotency = idempotency
        self._authorization = authorization
        self._graph_engine = graph_engine

    # --- eligibility, cache identity ------------------------------------------------------------------------------

    @staticmethod
    def check_eligibility(**kwargs) -> Eligibility:
        return check_eligibility(**kwargs)

    @property
    def langgraph_enabled(self) -> bool:
        return self._settings.langgraph_orchestration_enabled

    @asynccontextmanager
    async def retrieval_snapshot(self, deadline_at: float | None = None):
        if not self.langgraph_enabled:
            yield
            return

        async def resolve():
            return await within_deadline(self._rag_factory(self._generate).retrieval_toggles(), deadline_at)

        async with request_retrieval(resolve):
            yield

    async def namespace(self) -> str:
        """Identity of the adaptive configuration. Any change of model, prompt, policy, retrieval, quality control,
        projection parameter, authorization context or contract version gives a different key space, and the CAG path
        (whose keys never contain it) can never serve or be served by an adaptive entry."""
        s = (await effective_settings(self._settings)
             if self._settings.langgraph_orchestration_enabled else self._settings)
        toggles = await self._rag_factory(self._generate).retrieval_toggles()
        router_prompt = self._router.prompt_identity
        agent_prompt = load_agent_instructions(MANIFEST_AGENT_PROMPT_VERSION)
        payload = {
                "contract": CONTRACT_VERSION,
                "classifier": s.complexity_classifier_model,
                "router_prompt": router_prompt,
                "routing_rule": RULE_VERSION,
                "agent": s.agent_model,
                "agent_prompt": [agent_prompt.version, agent_prompt.sha256],
                "agent_effort": s.agent_reasoning_effort,
                "agent_search": [s.agent_search_top_k, s.agent_search_distance_threshold],
                "rag": {
                    "model": s.effective_model(),
                    "generation": s.generation_model,
                    "reformulation": s.reformulation_model,
                    "judge": s.hallucination_judge_model,
                    "top_k": s.retrieval_top_k,
                    "threshold": s.retrieval_distance_threshold,
                    "max_context_tokens": s.max_context_tokens,
                },
                "retrieval": vars(toggles),
                "projection": [s.projection_hourly_rate_eur, s.projection_fte, s.projection_hours_per_week_per_fte],
                "stateful": s.adaptive_stateful_data_context if self._authorization else None,
        }
        if s.langgraph_orchestration_enabled:
            # Engine identity: a manual-agent result is never served as a LangGraph one (nor the reverse). Added ONLY
            # with the switch on, so every historical key is unchanged with it off.
            payload["engine"] = list(LangGraphEstimationEngine.engine_identity()) + [
                SelectionTarget.resolve(s).identity()
            ]
            payload["rag"]["destinations"] = [destination.model_dump() for destination in self._rag_targets(s)]
        return digest(payload)

    @staticmethod
    def _rag_targets(settings: Settings) -> list[GenerationDestination]:
        return [
            GenerationDestination(
                provider=provider, model=model,
                options=({**openai_request_options(settings), **openai_output_options(_GENERATION_MAX_TOKENS, None)}
                         if provider == "openai" else anthropic_request_options(_GENERATION_MAX_TOKENS, None)),
            )
            for provider, model in LLMWrapper(settings).targets(
                settings.generation_model or settings.effective_model(), True
            )
        ]

    @staticmethod
    def _selection_destination(target: SelectionTarget) -> GenerationDestination:
        return GenerationDestination(provider=target.provider, model=target.model, options=dict(target.params))

    async def usable_result(self, strategy: str, raw: object, *, replay: bool = False) -> bool:
        """Primero valida el destino de la estrategia conocida, luego la procedencia del acierto."""
        if strategy not in ("rag", "agent") and isinstance(raw, dict):
            strategy = raw.get("strategy", "")
        settings = await effective_settings(self._settings)
        destinations = []
        if strategy == "agent":
            target = SelectionTarget.resolve(settings)
            try:
                target.validate()
            except SelectionRejected as exc:
                raise AdaptiveEstimationError(f"graph_{exc.kind}", (), "agent") from None
            destinations = [self._selection_destination(target)]
        elif strategy == "rag":
            destinations = self._rag_targets(settings)
            current = destinations[0]
            if lifecycle.problem(current.provider, current.model, "text", current.options):
                raise AdaptiveEstimationError("rag_generation_target_unusable", (), "rag")

        try:
            origin = AdaptiveProvenance.model_validate(raw)
        except ValidationError:
            origin = None
        valid = False
        if origin is not None and destinations and origin.strategy == strategy and origin.requested == destinations[0]:
            effective = origin.effective
            valid = (
                effective in destinations
                and not lifecycle.problem(effective.provider, effective.model, "text", effective.options)
                and not lifecycle.problem(effective.provider, origin.reported_model, "text", effective.options)
            )
        if replay and not valid:
            raise AdaptiveEstimationError("adaptive_replay_unusable", ())
        return valid

    # --- public entry points --------------------------------------------------------------------------------------

    def record_legacy(self, reason: str) -> None:
        """One event for a request that follows the historical path (exclusion reason only, no content)."""
        self._record_completion(strategy="legacy_cag", eligibility_reason=reason, cache_hit=False)

    def record_cache_hit(self, layer: str, *, strategy: str = "") -> None:
        """A cache hit is reported as such: it ran no classification and no loop."""
        self._record_completion(
            strategy=strategy or None,
            cache_hit=True,
            cache_layer=layer,
            usage_by_stage={},
        )

    async def from_transcript(
        self, transcript: str, idempotency_key: str | None, *, legacy: Callable[[], Awaitable[Estimate]]
    ) -> Estimate:
        """`POST /v1/estimate/from-transcript`: native `Estimate`; idempotent with a key of its own namespace."""
        deadline_at = self.start_deadline()
        eligibility = check_eligibility(description_chars=len(transcript))
        if not eligibility.eligible:
            self.record_legacy(eligibility.reason)
            return await legacy()
        if self._settings.langgraph_orchestration_enabled:
            return await self._from_transcript_active(transcript, idempotency_key, deadline_at)
        key = None
        if idempotency_key and self._idempotency is not None:
            key = f"adaptive:{(await self.namespace())[:24]}:{idempotency_key}"
            cached = await self._idempotency.get(key)
            if cached is not None:
                self.record_cache_hit("idempotency")
                return cached
        outcome = await self.run(transcript, project=False, deadline_at=deadline_at)
        if key is not None and outcome.cacheable:
            await self._idempotency.set(key, outcome.estimate)
        return outcome.estimate

    async def _from_transcript_active(
        self, transcript: str, idempotency_key: str | None, deadline_at: float
    ) -> Estimate:
        resolved = await within_deadline(effective_settings(self._settings), deadline_at)
        async with request_settings(self._settings, resolved), self.retrieval_snapshot(deadline_at):
            key = None
            if idempotency_key and self._idempotency is not None:
                key, estimate = await within_deadline(self._read_replay(idempotency_key), deadline_at)
                if estimate is not None:
                    self.record_cache_hit("idempotency")
                    return estimate
            outcome = await self.run(transcript, project=False, deadline_at=deadline_at)
            if key is not None and outcome.cacheable and outcome.provenance is not None:
                ensure_connected()
                await self._idempotency.set_adaptive(key, outcome.estimate, outcome.provenance.model_dump(mode="json"))
            return outcome.estimate

    async def _read_replay(self, idempotency_key: str) -> tuple[str, Estimate | None]:
        key = f"adaptive:{(await self.namespace())[:24]}:{idempotency_key}"
        cached = await self._idempotency.get_adaptive(key)
        if cached is None:
            return key, None
        estimate, provenance = cached
        await self.usable_result("", provenance, replay=True)
        return key, estimate

    def start_deadline(self) -> float:
        """Absolute deadline (event-loop time) of a request that starts NOW. Callers take it at the entry of the
        request, so that guardrails, cache lookups and the wait for a session lock are inside the same budget."""
        return asyncio.get_running_loop().time() + self._settings.adaptive_request_deadline_seconds

    async def run(self, transcript: str, *, project: bool, deadline_at: float | None = None) -> AdaptiveOutcome:
        """Classify, execute the chosen strategy and apply the controls, all inside ONE absolute deadline.

        `deadline_at` (from `start_deadline`, taken at the entry of the request) can only SHORTEN the budget that starts
        here; without it the budget starts now.

        `project=True` also produces the business `EstimationResult`. Raises `AdaptiveEstimationError` (or the router's
        own 502) on any failure; there is never a fallback to another strategy. Cancellation propagates."""
        loop = asyncio.get_running_loop()
        started = loop.time()
        deadline = started + self._settings.adaptive_request_deadline_seconds
        if deadline_at is not None:
            deadline = min(deadline, deadline_at)
        ctx = _Context()
        terminal = _terminal.get()
        if terminal is not None:
            terminal.context = ctx
        try:
            async with asyncio.timeout_at(deadline):
                if self._settings.langgraph_orchestration_enabled:
                    async with request_settings(self._settings), self.retrieval_snapshot():
                        outcome = await self._run(transcript, project, ctx, deadline)
                else:
                    outcome = await self._run(transcript, project, ctx, deadline)
        except asyncio.CancelledError:
            if terminal is None:
                logger.info("estimate_strategy_cancelled", strategy=ctx.strategy)
            raise
        except TimeoutError:
            raise self._failed("timeout", ctx) from None
        except ComplexityClassificationError as exc:
            ctx.classifier_usage = self._classifier_stage(exc.usage)
            self._log_failure(exc.kind, ctx)
            raise
        except AdaptiveEstimationError:
            raise
        except EstimateAssemblyError as exc:
            raise self._failed(f"assembly_{exc.code}", ctx) from None
        except AgentConfigurationError:
            raise self._failed("agent_configuration", ctx) from None
        except (GraphFailure, SelectionRejected) as exc:
            raise self._failed(f"graph_{exc.kind}", ctx) from None
        except StructuredOutputError:
            raise self._failed("graph_selection_invalid_output", ctx) from None
        except psycopg.Error:
            raise self._failed("graph_persistence", ctx) from None
        except RagError:
            raise self._failed("rag_failed", ctx) from None
        except HTTPException as exc:
            raise self._failed(f"provider_{exc.status_code}", ctx) from None
        outcome = replace(outcome, duration_ms=int((loop.time() - started) * 1000))
        self._log_completed(outcome)
        return outcome

    # --- internals ------------------------------------------------------------------------------------------------

    def _recorder(self, ctx: _Context, stage: str) -> UsageRecorder:
        recorder = UsageRecorder(self._generate)
        ctx.recorders[stage] = recorder
        return recorder

    @staticmethod
    def _classifier_stage(usage) -> StageUsage | None:
        if usage is None:
            return None
        return StageUsage(
            "classification",
            calls=usage.attempts,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cost_usd=usage.cost_usd,
            duration_ms=usage.duration_ms,
        )

    def _failed(self, kind: str, ctx: _Context) -> AdaptiveEstimationError:
        self._log_failure(kind, ctx)
        return AdaptiveEstimationError(kind, ctx.usage(), ctx.strategy)

    def _log_failure(self, kind: str, ctx: _Context) -> None:
        if (terminal := _terminal.get()) is not None:
            terminal.failure_kind = kind
            return
        logger.error(
            "estimate_strategy_failed",
            kind=kind,
            strategy=ctx.strategy,
            usage_by_stage={s.stage: s.as_log() for s in ctx.usage()},
        )

    def _log_completed(self, outcome: AdaptiveOutcome) -> None:
        self._record_completion(
            strategy=outcome.strategy,
            status=outcome.status,
            cache_hit=False,
            classifier_model=outcome.classifier_model,
            model=outcome.model,
            input_tokens=outcome.input_tokens,
            output_tokens=outcome.output_tokens,
            cached_tokens=sum(s.cached_tokens for s in outcome.usage_by_stage),
            reasoning_tokens=sum(s.reasoning_tokens for s in outcome.usage_by_stage),
            cost_usd=outcome.cost_usd,
            duration_ms=outcome.duration_ms,
            usage_by_stage={s.stage: s.as_log() for s in outcome.usage_by_stage},
            **outcome.agent,
        )

    @staticmethod
    def _record_completion(**attrs) -> None:
        if (terminal := _terminal.get()) is not None:
            terminal.result = attrs
        else:
            logger.info("estimate_strategy_completed", **attrs)

    async def _run(self, transcript: str, project: bool, ctx: _Context, deadline: float) -> AdaptiveOutcome:
        routed = await self._router.classify(transcript)
        ctx.classification = routed
        ctx.classifier_usage = self._classifier_stage(routed.usage)
        if not routed.has_scope:
            ctx.strategy = "none"
            return self._no_scope(routed, ctx, project)
        ctx.strategy = routed.decision.strategy
        if ctx.strategy == "rag":
            return await self._run_rag(transcript, routed, ctx, project)
        return await self._run_agent(transcript, routed, ctx, project, deadline)

    def _no_scope(self, routed: RouterOutcome, ctx: _Context, project: bool) -> AdaptiveOutcome:
        explanation = "The description does not contain an estimable scope, so nothing was estimated."
        return AdaptiveOutcome(
            strategy="none",
            status="no_scope",
            estimate=insufficient_estimate(explanation),
            result=no_scope_abstention() if project else None,
            usage_by_stage=ctx.usage(),
            model=routed.model,
            classifier_model=routed.model,
            cacheable=False,
        )

    async def _run_rag(self, transcript: str, routed: RouterOutcome, ctx: _Context, project: bool) -> AdaptiveOutcome:
        recorder = self._recorder(ctx, "rag_pipeline")
        rag = self._rag_factory(recorder)
        provenance = None
        if self._settings.langgraph_orchestration_enabled:
            destinations = self._rag_targets(await effective_settings(self._settings))
            completions: list[Completion] = []
            run = await rag.estimate_with_evidence(transcript, on_generation=completions.append)
            if completions:
                completion = completions[-1]
                provider = completion.provider
                effective_model = completion.sent_payload.get("model") or completion.model
                options = {key: value for key, value in completion.sent_payload.items() if key != "model"}
                origin = next((candidate for candidate in destinations
                               if candidate.provider == provider and candidate.model == effective_model
                               and (not options or candidate.options == options)), None)
                if origin is not None:
                    provenance = AdaptiveProvenance(
                        strategy="rag", requested=destinations[0], effective=origin,
                        reported_model=completion.model or None, usage=GenerationUsage.from_completion(completion),
                    )
        else:
            run = await rag.estimate_with_evidence(transcript)
        estimate = run.estimate
        result = project_native(estimate, self._projection()) if project else None
        cacheable = (not result.out_of_scope) if result is not None else estimate.confidence != "insufficient"
        return AdaptiveOutcome(
            strategy="rag",
            status="rag",
            estimate=estimate,
            result=result,
            usage_by_stage=ctx.usage(),
            model=self._settings.generation_model or self._settings.effective_model(),
            classifier_model=routed.model,
            cacheable=cacheable,
            provenance=provenance,
        )

    async def _run_agent(
        self, transcript: str, routed: RouterOutcome, ctx: _Context, project: bool, deadline: float
    ) -> AdaptiveOutcome:
        if self._authorization is None:
            raise self._failed("stateful_authorization_missing", ctx)  # before any stateful call; no RAG fallback
        loop = asyncio.get_running_loop()
        remaining = deadline - loop.time()
        if remaining <= 0:
            raise self._failed("timeout", ctx)
        if self._settings.langgraph_orchestration_enabled:
            return await self._run_graph(transcript, routed, ctx, project)  # explicit engine: no fallback either way
        manifest = routed.manifest  # the router's validated manifest: never regenerated, never replaced
        # Motor apagado (AC21): el juez conserva el registrador histórico por etapa; el observador separado del juez
        # (`JudgeUsage`, T15) pertenece solo al grafo.
        validation = self._recorder(ctx, "validation")
        trace = AgentTrace()
        async with self._agent_session() as agent:
            run = await agent.run(
                transcript,
                authorization=self._authorization,
                trace=trace,
                manifest=manifest,
                remaining_seconds=remaining,
            )
        ctx.agent_run = run
        if run.stopped_reason != "completed":
            kind = run.error_kind or run.stopped_reason
            raise self._failed(f"agent_{kind}", ctx)
        assembled = assemble_estimate(run, manifest)
        toggles = await self._rag_factory(self._generate).retrieval_toggles()
        report = await review_assembled(
            assembled,
            tolerance=toggles.hallucination_numeric_tolerance,
            generate=validation,
            use_judge=toggles.hallucination_gate_enabled,
            judge_model=self._settings.hallucination_judge_model or self._settings.generation_model,
        )
        if not report.accepted:
            raise self._failed("quality_rejected", ctx)
        effective = report.estimate  # the estimate AFTER the S11 controls
        result = project_result(assembled, self._projection(), effective) if project else None
        complete = assembled.status == "complete" and not report.abstention
        cacheable = (not result.out_of_scope) if result is not None else complete
        return AdaptiveOutcome(
            strategy="agent",
            status=assembled.status,
            estimate=effective,
            result=result,
            usage_by_stage=ctx.usage(),
            model=run.model,
            classifier_model=routed.model,
            cacheable=cacheable,
            agent={
                "iterations": run.iterations,
                "tool_calls": run.tool_calls,
                "stopped_reason": run.stopped_reason,
                "store": run.store,
            },
        )

    async def _run_graph(self, transcript: str, routed: RouterOutcome, ctx: _Context, project: bool) -> AdaptiveOutcome:
        """LangGraph engine (Session 13). The classification is the router's one (single extraction); the graph's
        nodes never call the classifier again. A failure is an `AdaptiveEstimationError`, never a manual-agent run."""
        if self._graph_engine is None:
            raise self._failed("graph_unavailable", ctx)
        settings = await effective_settings(self._settings)
        target = SelectionTarget.resolve(settings)
        ctx.selection = SelectionUsage(target)
        target.validate()
        ctx.judge = JudgeUsage(
            settings,
            settings.hallucination_judge_model or settings.generation_model or settings.effective_model(),
        )
        toggles = await self._rag_factory(self._generate).retrieval_toggles()
        quality = QualityParams(
            tolerance=toggles.hallucination_numeric_tolerance,
            use_judge=toggles.hallucination_gate_enabled,
            judge_model=settings.hallucination_judge_model or settings.generation_model,
        )
        completion = None

        async def selection(messages, accept=None, **options):
            nonlocal completion
            completion = await self._generate(messages, accept=accept, allow_fallback=False, sdk_retries=0, **options)
            return completion

        def searched(count: int) -> None:
            ctx.graph_searches = count

        execution = await self._graph_engine.run(
            transcript,
            routed,
            # Explicit `store=False` on every OpenAI call of the engine (selection and judge).
            selection_generate=without_provider_storage(selection),
            validation_generate=without_provider_storage(ctx.judge.observing(self._generate)),
            quality=quality,
            selection_usage=ctx.selection,
            on_search=searched,
            judge_usage=ctx.judge,
            request_id=structlog.contextvars.get_contextvars().get("server_request_id"),
        )
        ctx.graph_searches = execution.searches
        assembled, report = execution.assembled, execution.report
        effective = report.estimate  # the estimate AFTER the S11 controls
        result = project_result(assembled, self._projection(), effective) if project else None
        complete = execution.status == "validated"
        cacheable = (not result.out_of_scope) if result is not None else complete
        return AdaptiveOutcome(
            strategy="agent",
            status=assembled.status,
            estimate=effective,
            result=result,
            usage_by_stage=ctx.usage(),
            model=target.model,
            provider=target.provider,
            classifier_model=routed.model,
            cacheable=cacheable and complete,
            provenance=AdaptiveProvenance(
                strategy="agent", requested=self._selection_destination(target),
                effective=self._selection_destination(target), reported_model=ctx.selection.reported_model,
                usage=GenerationUsage.from_completion(completion),
            ) if completion is not None else None,
            agent={
                "engine": "langgraph",
                "thread_id": execution.thread_id,
                "graph_status": execution.status,
            },
        )

    def _projection(self) -> ProjectionParameters:
        return ProjectionParameters.from_settings(self._settings)


def project_result(assembled, params: ProjectionParameters, effective: Estimate) -> EstimationResult:
    """Business projection of an assembled estimate with the estimate the quality controls left (never the original)."""
    return project(assembled, params, estimate=effective)


__all__ = [
    "CONTRACT_VERSION",
    "AdaptiveEstimationConductor",
    "AdaptiveEstimationError",
    "AdaptiveOutcome",
    "Eligibility",
    "StageUsage",
    "Strategy",
    "UsageRecorder",
    "within_deadline",
    "check_eligibility",
    "make_adaptive_result_key",
]
