"""The five nodes of the estimation workflow (Session 13).

Contract of every node: it receives the state WITHOUT mutating it, returns only the fields it changes (and only NEW
items for the accumulating reducers), receives its external dependencies by injection (`GraphDeps`) and the per-run
resources through the `RunContext` of the run config, and never shares mutable state between executions. The first two
nodes only materialize and validate the classification that the conductor already obtained (no LLM call); the third
retrieves sequentially, component by component; the fourth asks for a verifiable selection of ids and delegates every
figure to the deterministic calculator; the fifth applies the S11 controls and sets the internal `status`.

Logs and spans carry counts and ids only: no transcript, no component names, no references' content.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import wraps
from typing import Any

import logfire
import structlog
from langchain_core.runnables import RunnableConfig

from app.config import ModelPrice
from app.domain.agent_estimate import assemble_from_selection, review_assembled
from app.domain.budget_search import BudgetReferenceSearcher
from app.domain.graph.context import CONTEXT_KEY, RunContext
from app.domain.graph.state import BudgetMatch, EstimationState, PlannedComponent, RequirementsSummary
from app.foundation.llm.pricing import token_cost_usd
from app.generation.agentic.estimate_calculator import normalize_name
from app.generation.agentic.estimation_agent import estimate_tokens
from app.generation.agentic.estimation_tools import MAX_QUERY_CHARS, ReferenceSearchError, SearchSpec
from app.generation.agentic.reference_selection import (
    SELECTION_ATTEMPTS,
    SELECTION_MAX_TOKENS,
    ReferenceSelector,
)

logger = structlog.get_logger(__name__)

NODE_NAMES = (
    "extract_requirements",
    "classify_components",
    "search_budgets",
    "generate_estimate",
    "validate_and_consolidate",
)
Node = Callable[[EstimationState, Any], Awaitable[dict]]


class GraphFailure(Exception):
    """A fatal failure of the workflow (integrity, retrieval, quality). `kind` is machine-readable and sanitized."""

    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


@dataclass(frozen=True)
class GraphDeps:
    """External dependencies, injected once: stateless, shared between executions and never stored in the state."""

    searcher: BudgetReferenceSearcher
    selection_model: str | None = None
    # Technical ceilings inherited from the agent settings (`AGENT_MAX_TOOL_CALLS`, `AGENT_MAX_TOTAL_TOKENS`,
    # `AGENT_MAX_COST_USD`); they bound one execution and are not a spending authorization.
    max_searches: int = 15
    max_total_tokens: int = 200_000
    max_cost_usd: float = 1.0
    # Configured price of the selection model (`resolve_price`); without it the worst case is unknown and the call is
    # refused before it is made (fail closed, like the manual agent).
    selection_price: ModelPrice | None = None


def _run(config: RunnableConfig | None) -> RunContext:
    run = (config or {}).get("configurable", {}).get(CONTEXT_KEY)
    if not isinstance(run, RunContext):
        raise GraphFailure("missing_run_context")
    return run


def _span_attributes(state: EstimationState, update: dict) -> dict:
    components = update.get("components", state.get("components")) or []
    matches = list(state.get("budget_matches") or []) + list(update.get("budget_matches") or [])
    attrs: dict = {"component_count": len(components), "reference_count": len(matches)}
    status = update.get("status", state.get("status"))
    if status:
        attrs["validation_status"] = status
    return attrs


def traced_node(name: str) -> Callable[[Node], Node]:
    """Exactly one explicit span per executed node, with bounded attributes (never content)."""

    def decorate(fn: Node) -> Node:
        @wraps(fn)
        async def wrapper(state: EstimationState, config: RunnableConfig) -> dict:
            run = _run(config)
            started = time.monotonic()
            failure: BaseException | None = None
            update: dict = {}
            with logfire.span(
                "graph.node {node}", node=name, thread_id=run.thread_id, request_id=run.request_id or ""
            ) as span:
                try:
                    update = await fn(state, config)
                except BaseException as exc:  # noqa: BLE001  (re-raised below, outside the span)
                    # Never let the span record the exception: its message and traceback can carry provider, SQL or
                    # transcript text. Only the sanitized kind (or the exception type) is exported.
                    failure = exc
                    kind = exc.kind if isinstance(exc, GraphFailure) else type(exc).__name__
                    span.set_attribute("failure_kind", kind)
                else:
                    span.set_attributes(
                        {**_span_attributes(state, update), "duration_ms": int((time.monotonic() - started) * 1000)}
                    )
            if failure is not None:
                raise failure
            return update

        return wrapper

    return decorate


def make_nodes(deps: GraphDeps) -> dict[str, Node]:
    @traced_node("extract_requirements")
    async def extract_requirements(state: EstimationState, config: RunnableConfig) -> dict:
        run = _run(config)
        assessment = run.routed.assessment
        if not state.get("transcript") or not assessment.has_scope or run.routed.manifest is None:
            raise GraphFailure("no_estimable_scope")
        summary: RequirementsSummary = {
            "scope_status": assessment.scope_status,
            "component_count": len(assessment.components),
            "independent_component_count": assessment.independent_component_count,
            "integrations": list(assessment.external_integrations),
            "needs_differentiated_retrieval": assessment.needs_differentiated_retrieval,
            "scope_uncertainty": assessment.scope_uncertainty,
        }
        return {"requirements": summary}

    @traced_node("classify_components")
    async def classify_components(state: EstimationState, config: RunnableConfig) -> dict:
        run = _run(config)
        manifest = run.routed.manifest
        requirements = state.get("requirements")
        if manifest is None or requirements is None or requirements["component_count"] != len(manifest.components):
            raise GraphFailure("manifest_mismatch")
        components: list[PlannedComponent] = [
            {"id": c.id, "name": c.name, "description": c.description} for c in manifest.components
        ]
        return {"components": components}

    @traced_node("search_budgets")
    async def search_budgets(state: EstimationState, config: RunnableConfig) -> dict:
        run = _run(config)
        manifest = run.routed.manifest
        planned = state.get("components") or []
        if manifest is None or [c["name"] for c in planned] != list(manifest.names):
            raise GraphFailure("manifest_mismatch")
        if len(manifest.components) > deps.max_searches:
            # Same technical ceiling as the manual loop (`AGENT_MAX_TOOL_CALLS`): one search per component.
            raise GraphFailure("search_limit_exceeded")
        new: list[BudgetMatch] = []
        for component in manifest.components:  # sequential: no fan-out, no parallelism
            query = f"{component.name}: {component.description}"[:MAX_QUERY_CHARS]
            try:
                outcome = await deps.searcher.search(SearchSpec(query=query, component_name=component.name))
            except ReferenceSearchError:
                raise GraphFailure("retrieval_failed") from None
            run.search_calls += 1
            run.ledger.register(component.name, run.search_calls, outcome.hits)
            run.searched.append(component.name)
            seen: set[int] = set()
            for hit in outcome.hits:
                canonical = run.ledger.canonical_id(hit.source_id)
                entry = run.ledger.get(canonical) if canonical is not None else None
                if entry is None or canonical in seen:
                    continue
                seen.add(canonical)
                new.append(
                    {
                        "component_id": component.id,
                        "source_id": entry.source_id,
                        "hours": entry.hours,
                        "distance": entry.distance,
                        "relevance_score": entry.relevance_score,
                        "budget_id": entry.budget_id,
                        "document_id": entry.document_id,
                        "sector": entry.sector,
                        "project_year": entry.project_year,
                    }
                )
        return {"budget_matches": new}

    @traced_node("generate_estimate")
    async def generate_estimate(state: EstimationState, config: RunnableConfig) -> dict:
        run = _run(config)
        manifest = run.routed.manifest
        if manifest is None:
            raise GraphFailure("manifest_mismatch")
        ledger = run.ledger
        candidates = {
            c.name: [e for e in ledger.entries() if normalize_name(c.name) in ledger.origins(e.source_id)]
            for c in manifest.components
        }
        errors: list[str] = []
        proposed: dict[str, tuple[int, ...]] = {}
        summary = ""
        if any(candidates.values()):  # no candidates at all: nothing to select, and no call is made
            selector = ReferenceSelector(run.selection_generate, deps.selection_model)
            # BEFORE the billable call: worst case of every attempt (heuristic input size + the output ceiling).
            worst_input = sum(estimate_tokens(m["content"]) for m in selector.messages(manifest, candidates))
            worst_tokens = SELECTION_ATTEMPTS * (worst_input + SELECTION_MAX_TOKENS)
            worst_cost = token_cost_usd(
                deps.selection_price, SELECTION_ATTEMPTS * worst_input, SELECTION_ATTEMPTS * SELECTION_MAX_TOKENS
            )
            if worst_cost is None:
                raise GraphFailure("budget_unknown_price")
            if worst_tokens > deps.max_total_tokens or worst_cost > deps.max_cost_usd:
                raise GraphFailure("budget_limit_exceeded")
            result = await selector.select(manifest, candidates)
            proposed, summary = result.selection, result.summary
            # AFTER it: measured consumption of every attempt; a consumption that cannot be measured is refused.
            tokens = sum(c.input_tokens + c.output_tokens for c in result.completions)
            costs = [c.request_cost_usd for c in result.completions]
            if any(c is None for c in costs):
                raise GraphFailure("budget_unknown_consumption")
            if tokens > deps.max_total_tokens or sum(costs) > deps.max_cost_usd:
                raise GraphFailure("budget_limit_exceeded")
            if result.unknown_components:
                errors.append(f"selection_unknown_components:{len(result.unknown_components)}")
        verified: dict[str, list[int]] = {}
        owners: dict[int, str] = {}
        discarded = 0
        for component in manifest.components:
            allowed = {e.source_id for e in candidates[component.name]}
            keep: list[int] = []
            for source_id in proposed.get(component.name, ()):
                if source_id in keep or source_id not in allowed or source_id in owners:
                    discarded += 1
                    continue
                owners[source_id] = component.name
                keep.append(source_id)
            verified[component.name] = keep
        if discarded:
            errors.append(f"selection_discarded_references:{discarded}")
        assembled = assemble_from_selection(manifest, ledger, verified, searched=run.searched, narrative=summary)
        run.assembled = assembled
        return {
            "selection": verified,
            "estimate": assembled.estimate.model_dump(mode="json"),
            "errors": errors,
        }

    @traced_node("validate_and_consolidate")
    async def validate_and_consolidate(state: EstimationState, config: RunnableConfig) -> dict:
        run = _run(config)
        assembled = run.assembled
        if assembled is None:
            raise GraphFailure("missing_assembly")
        quality = run.quality
        report = await review_assembled(
            assembled,
            tolerance=quality.tolerance,
            generate=run.validation_generate,
            use_judge=quality.use_judge,
            judge_model=quality.judge_model,
        )
        if not report.accepted:
            raise GraphFailure("quality_rejected")  # an integrity failure never becomes an apparently valid estimate
        run.report = report
        degraded = report.estimate.confidence != assembled.estimate.confidence
        validated = assembled.status == "complete" and not report.abstention and not degraded
        return {
            "estimate": report.estimate.model_dump(mode="json"),
            "status": "validated" if validated else "needs_review",
        }

    return {
        "extract_requirements": extract_requirements,
        "classify_components": classify_components,
        "search_budgets": search_budgets,
        "generate_estimate": generate_estimate,
        "validate_and_consolidate": validate_and_consolidate,
    }
