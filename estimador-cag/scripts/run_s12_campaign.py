#!/usr/bin/env python3
"""Real-evaluation harness of Session 12 (group 10), PREPARED in phase 10A and never run for real in this phase.

Two modes that never mix: `simulated` (default; scripted doubles, no provider client can be built) and `real` (billable;
closed by default). There is no fallback from one to the other. The real mode needs, all at once, the explicit switch
`S12_REAL_EVALUATION`, an owner's authorization file kept outside the repository, a matching server authorization
reference
and data context, approved models with a configured price, a real credential and an empty evidence directory; any unmet
condition refuses the run before a client is built (see `app/foundation/llm/campaign.py`). Every billable operation goes
through the campaign ledger (activity and cumulative budgets, attempts, models, `measured`/`estimated`/`upper_bound`).

Subcommands::

    run_s12_campaign.py plan                                   # stage plan, criteria and the exact commands (no checks)
    run_s12_campaign.py check --stage 10A --activity 10.1 ...  # evaluates the guard only; builds nothing
    run_s12_campaign.py run   --mode simulated|real --stage 10A --activity 10.1|1.4|10.2 --out DIR [--authorization
    FILE]

Activity `10.7` (stage 10B): the router over the 14 labelled cases, three independent repetitions, aggregated by
`aggregate_repetitions` (each repetition must pass; never the best one). Activities of stage 10A: `10.1`
availability/compatibility probe of gpt-5 and gpt-5-mini; `1.4` retrieval relevance over
the original corpus in an isolated database; `10.2` bounded agent debugging with gpt-5-mini (at most five runs).
The expected components of the dataset are NEVER given to a classifier or an agent; the criteria below are fixed now,
before any real run, and are not changed after seeing results.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import Settings  # noqa: E402
from app.foundation.llm.campaign import (  # noqa: E402
    APPROVED_MODELS,
    REAL_SWITCH_VALUE,
    STAGE_CAPS,
    STAGE_PLAN,
    ApprovedRun,
    BudgetExceeded,
    CampaignLedger,
    CampaignRefused,
    EmbeddingMeter,
    LedgerEntry,
    MeteredResponsesClient,
    authorize_real_run,
    load_carried,
    metered_generate,
    redact,
    response_worst_case_usd,
)
from app.foundation.llm.pricing import resolve_price  # noqa: E402

SIMPLE_CASE = "c01_academic_simple"
COMPLEX_CASE = "c02_academic_complex"  # the academy's complex transcript, unmodified
ACADEMIC_ACTIVITY = "10.3"
MAX_DEBUG_RUNS = 5
PROBE_PROMPT = "Reply with the single word OK."
PROBE_MAX_OUTPUT_TOKENS = 600  # reasoning tokens count inside the output budget

# --- criteria fixed BEFORE any real run (task 1.4). Keywords are matched (casefolded) on the label and text of a
# hit. -------
RETRIEVAL_EXPECTATIONS: dict[str, dict[str, Any]] = {
    "backend": {
        "expected": "covered",
        "keywords": ["auth", "api", "service", "backend", "transaction", "ledger", "catalog", "gateway"],
        "queries": [
            "backend service for orders and invoices REST API",
            "authentication and user management service backend",
            "transactions ledger payments backend service",
        ],
    },
    "sap": {
        "expected": "uncovered",
        "keywords": ["sap", "erp", "idoc", "rfc"],
        "queries": ["SAP ERP integration IDoc", "integration with SAP S/4HANA purchase orders", "ERP connector SAP"],
    },
    "mobile": {
        "expected": "uncovered",
        "keywords": ["mobile app", "ios", "android", "react native", "native app", "flutter"],
        "queries": ["native mobile application for couriers", "iOS and Android app", "mobile app offline sync"],
    },
    "analytics": {
        "expected": "covered",
        "keywords": ["dashboard", "report", "analytics", "kpi", "scada", "metrics"],
        "queries": ["analytics dashboard KPIs for management", "reporting and dashboards", "KPI panel metrics"],
    },
}
RETRIEVAL_CRITERIA = {
    "covered_min_queries_with_a_relevant_hit": 2 / 3,
    "covered_min_mean_precision_at_k": 0.4,
    "uncovered_max_queries_with_a_relevant_hit": 0,  # SAP and mobile are expected `unbudgeted`
    "note": "a verdict is reported, never tuned after the results; the semantic reading of the hits is the owner's",
}

PROBE_MODELS = ("gpt-5-mini", "gpt-5")


class CollaboratorsUnavailable(Exception):
    """A real collaborator is needed but the run is not authorized (or the simulated double does not exist)."""


# --- activity 10.1: availability and compatibility
# ------------------------------------------------------------------------


def _error_summary(exc: BaseException) -> dict:
    """Only the class and the HTTP status: never the provider's body, which could echo request content."""
    return {"error_type": type(exc).__name__, "status_code": getattr(exc, "status_code", None)}


async def activity_probe(sdk: Any, settings: Settings, ledger: CampaignLedger, models=PROBE_MODELS) -> dict:
    """Per model: one Responses call (reasoning effort + summary) and two Chat Completions calls (with and without
    `temperature`), each bounded by `max_output_tokens`/`max_completion_tokens` and charged to the ledger."""
    out: dict[str, Any] = {"models": {}, "prompt": PROBE_PROMPT, "max_output_tokens": PROBE_MAX_OUTPUT_TOKENS}
    for model in models:
        record: dict[str, Any] = {}
        client = MeteredResponsesClient(settings, ledger, "10.1", client=sdk)
        try:
            result = await client.create(
                model=model,
                input=PROBE_PROMPT,
                reasoning_effort="medium",
                reasoning_summary="auto",
                max_output_tokens=PROBE_MAX_OUTPUT_TOKENS,
                store=False,
                timeout_seconds=60,
            )
            record["responses"] = {
                "available": True,
                "status": result.status,
                "model": result.model,
                "effort_accepted": True,
                "reasoning_summary_returned": result.reasoning_summary_available,
                "text_chars": len(result.text),
                "usage": vars(result.usage),
                "cost_usd": result.cost_usd,
            }
        except BudgetExceeded:
            raise
        except Exception as exc:  # noqa: BLE001  (the outcome of the probe IS the error)
            record["responses"] = {"available": False, **_error_summary(exc)}
        record["chat"] = {}
        for send_temperature in (True, False):
            key = "with_temperature" if send_temperature else "without_temperature"
            price = settings.model_prices[model]
            worst = response_worst_case_usd(
                price.input,
                price.output,
                input_tokens_bound=len(PROBE_PROMPT.encode()) + 64,
                max_output_tokens=PROBE_MAX_OUTPUT_TOKENS,
            )
            ledger.preflight("10.1", worst)
            kwargs: dict[str, Any] = {
                "model": model,
                "messages": [{"role": "user", "content": PROBE_PROMPT}],
                "max_completion_tokens": PROBE_MAX_OUTPUT_TOKENS,
            }
            if send_temperature:
                kwargs["temperature"] = 0.3
            try:
                response = await sdk.chat.completions.create(**kwargs)
                usage = getattr(response, "usage", None)
                tin, tout = getattr(usage, "prompt_tokens", 0) or 0, getattr(usage, "completion_tokens", 0) or 0
                cost = round((tin * price.input + tout * price.output) / 1e6, 9) if usage is not None else None
                ledger.record(
                    LedgerEntry(
                        "10.1",
                        "chat",
                        model,
                        None,
                        len(ledger.entries) + 1,
                        tin,
                        tout,
                        0,
                        0,
                        "measured" if usage is not None else "upper_bound",
                        cost,
                        cost if cost is not None else worst,
                        "ok",
                    )
                )
                record["chat"][key] = {"accepted": True, "prompt_tokens": tin, "completion_tokens": tout}
            except Exception as exc:  # noqa: BLE001
                ledger.record(
                    LedgerEntry(
                        "10.1",
                        "chat",
                        model,
                        None,
                        len(ledger.entries) + 1,
                        0,
                        0,
                        0,
                        0,
                        "upper_bound",
                        None,
                        worst,
                        f"error:{type(exc).__name__}",
                        note="charged at its worst case",
                    )
                )
                record["chat"][key] = {"accepted": False, **_error_summary(exc)}
        out["models"][model] = record
    unavailable = [m for m, r in out["models"].items() if not r["responses"].get("available")]
    out["verdict"] = {
        "all_models_available": not unavailable,
        "unavailable": unavailable,
        "stop_without_substitution": bool(unavailable),  # a missing model stops the campaign: nothing is replaced
        "temperature_rejected_by": [
            m
            for m, r in out["models"].items()
            if not r["chat"].get("with_temperature", {}).get("accepted", True)
            and r["chat"].get("without_temperature", {}).get("accepted")
        ],
    }
    return out


# --- activity 10.1 (second probe): strict Structured Outputs of the Responses API ----------------------------------

STRUCTURED_PROBE_MODEL = "gpt-5-mini"
STRUCTURED_PROBE_NAME = "structured_output_probe"
STRUCTURED_PROBE_PROMPT = "Describe the synthetic software component 'login form' and say whether it is estimable."
STRUCTURED_PROBE_MAX_OUTPUT_TOKENS = 1500  # reasoning tokens count inside the output budget
STRUCTURED_PROBE_LIMIT_USD = 0.05  # owner sub-limit, inside the remaining balance of 10.1
STRUCTURED_PROBE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"component": {"type": "string"}, "estimable": {"type": "boolean"}},
    "required": ["component", "estimable"],
    "additionalProperties": False,
}


def structured_probe_request() -> dict[str, Any]:
    """The exact keyword arguments of the single call: a strict JSON Schema through `text.format`, `store=False`, no
    `temperature`, a bounded output."""
    from app.foundation.llm.responses import json_schema_format

    return {
        "model": STRUCTURED_PROBE_MODEL,
        "input": STRUCTURED_PROBE_PROMPT,
        "reasoning_effort": "low",
        "reasoning_summary": None,
        "max_output_tokens": STRUCTURED_PROBE_MAX_OUTPUT_TOKENS,
        "store": False,
        "text_format": json_schema_format(STRUCTURED_PROBE_NAME, STRUCTURED_PROBE_SCHEMA),
    }


def _validate_probe_json(text: str) -> dict[str, Any]:
    """Local validation after the provider answered: exactly the schema, nothing else."""
    try:
        value = json.loads(text)
    except ValueError:
        return {"valid_json": False, "matches_schema": False}
    ok = (
        isinstance(value, dict)
        and set(value) == {"component", "estimable"}
        and isinstance(value["component"], str)
        and isinstance(value["estimable"], bool)
    )
    return {"valid_json": True, "matches_schema": ok, "value": value if ok else None}


async def activity_structured_probe(sdk: Any, settings: Settings, ledger: CampaignLedger) -> dict:
    """ONE real call (no retry, whatever happens) that asks for strict Structured Outputs. A valid JSON answer is
    NOT enough: support is confirmed only when the request carried `text.format` with `strict=true`, the provider
    completed without refusal or truncation and the content validates against the schema."""
    from app.foundation.llm.responses import build_request

    request = structured_probe_request()
    price = resolve_price(settings, STRUCTURED_PROBE_MODEL)
    if price is None:
        raise BudgetExceeded("the probe model has no configured price")
    sent = build_request(**request)
    bound = len(json.dumps(sent, ensure_ascii=False).encode("utf-8")) + 64
    worst = response_worst_case_usd(
        price.input, price.output, input_tokens_bound=bound, max_output_tokens=STRUCTURED_PROBE_MAX_OUTPUT_TOKENS
    )
    if worst > STRUCTURED_PROBE_LIMIT_USD:
        raise BudgetExceeded(f"worst case {worst:.6f} USD exceeds the probe sub-limit of {STRUCTURED_PROBE_LIMIT_USD}")
    client = MeteredResponsesClient(settings, ledger, "10.1", client=sdk)  # the metered client gates on the ledger too
    out: dict[str, Any] = {
        "requested_model": STRUCTURED_PROBE_MODEL,
        "sent_payload_sanitized": sent,
        "json_schema": STRUCTURED_PROBE_SCHEMA,
        "strict": sent["text"]["format"]["strict"],
        "worst_case_usd": worst,
        "sub_limit_usd": STRUCTURED_PROBE_LIMIT_USD,
        "calls_made": 1,
    }
    started = time.monotonic()
    try:
        result = await client.create(timeout_seconds=60, **request)
    except BudgetExceeded:
        raise
    except Exception as exc:  # noqa: BLE001  (the outcome of the probe IS the error)
        out |= {"called": True, "error": _error_summary(exc), "duration_ms": int((time.monotonic() - started) * 1000)}
        out["verdict"] = {"structured_outputs_confirmed": False, "reason": "the provider rejected or failed the call"}
        return out
    local = _validate_probe_json(result.text)
    confirmed = (
        result.status == "completed"
        and result.refusal is None
        and result.incomplete_reason is None
        and local["matches_schema"]
        and out["strict"] is True
    )
    out |= {
        "called": True,
        "effective_model": result.model,
        "snapshot": result.model if result.model != STRUCTURED_PROBE_MODEL else None,
        "response_id": result.response_id,
        "status": result.status,
        "incomplete_reason": result.incomplete_reason,
        "refusal": result.refusal,
        "result_json": local.get("value"),
        "result_text": result.text,
        "local_validation": {k: v for k, v in local.items() if k != "value"},
        "usage": vars(result.usage),
        "cost_usd": result.cost_usd,
        "duration_ms": result.latency_ms,
        "store": result.store,
    }
    out["verdict"] = {
        "structured_outputs_confirmed": confirmed,
        "scope": f"{result.model} only; nothing is inferred for gpt-5",
        "reason": "strict text.format sent, completed without refusal or truncation, content matches the schema"
        if confirmed
        else "a valid JSON answer is not enough: status, refusal, truncation or the schema check failed",
    }
    return out


# --- activity 1.4: retrieval relevance
# -----------------------------------------------------------------------------------


async def activity_retrieval(searcher: Any, ledger: CampaignLedger | None = None) -> dict:
    """Fixed queries per component over the isolated original corpus. Relevance is a keyword rule fixed in advance; the
    counts and the verdict are reported as they come out. Every query keeps what the owner needs to read the hits
    (source ids, budget, historical component, canonical hours, excerpt, distances, applied filters, duplicates, the
    embedding tokens the provider reported for it and its duration)."""
    import time

    from app.generation.agentic.estimation_tools import SearchSpec

    per_component: dict[str, Any] = {}
    for component, spec in RETRIEVAL_EXPECTATIONS.items():
        rows = []
        for query in spec["queries"]:
            before = len(ledger.entries) if ledger is not None else 0
            started = time.monotonic()
            outcome = await searcher.search(SearchSpec(query=query, component_name=component))
            elapsed_ms = int((time.monotonic() - started) * 1000)
            new = ledger.entries[before:] if ledger is not None else []
            seen: dict[tuple, int] = {}
            for h in outcome.hits:
                seen[(h.budget_id, h.component_label)] = seen.get((h.budget_id, h.component_label), 0) + 1
            hits = []
            for h in outcome.hits:
                matched = [k for k in spec["keywords"] if k in f"{h.component_label or ''} {h.content}".casefold()]
                hits.append(
                    {
                        "source_id": h.source_id,
                        "budget_id": h.budget_id,
                        "document_id": h.document_id,
                        "historical_component": h.component_label,
                        "canonical_hours": h.hours,
                        "sector": h.sector,
                        "project_year": h.project_year,
                        "chunk_type": "budget_component",
                        "vector_distance": round(h.distance, 4) if h.has_vector_distance else None,
                        "lexical_only": not h.has_vector_distance,
                        "rerank_score": h.relevance_score,
                        "excerpt": h.content[:300],
                        "keyword_proxy_matched": matched,
                        "duplicate_historical_component": seen[(h.budget_id, h.component_label)] > 1,
                    }
                )
            relevant = [x for x in hits if x["keyword_proxy_matched"]]
            rows.append(
                {
                    "query": query,
                    "target_component": component,
                    "applied": getattr(outcome, "applied", None),
                    "retrieved_before_exclusions": getattr(outcome, "retrieved", None),
                    "excluded_without_usable_hours": getattr(outcome, "excluded_without_usable_hours", None),
                    "returned": len(hits),
                    "relevant": len(relevant),
                    "precision_at_k": (len(relevant) / len(hits)) if hits else 0.0,
                    "any_relevant": bool(relevant),
                    "hits": hits,
                    "duration_ms": elapsed_ms,
                    "embedding_tokens_measured_by_provider": sum(
                        e.input_tokens for e in new if e.operation == "embeddings"
                    ),
                    "embedding_cost_usd": round(sum(e.charged_usd for e in new if e.operation == "embeddings"), 9),
                }
            )
        with_hit = sum(r["any_relevant"] for r in rows) / len(rows)
        mean_precision = sum(r["precision_at_k"] for r in rows) / len(rows)
        if spec["expected"] == "covered":
            ok = (
                with_hit >= RETRIEVAL_CRITERIA["covered_min_queries_with_a_relevant_hit"]
                and mean_precision >= RETRIEVAL_CRITERIA["covered_min_mean_precision_at_k"]
            )
        else:
            ok = sum(r["any_relevant"] for r in rows) <= RETRIEVAL_CRITERIA["uncovered_max_queries_with_a_relevant_hit"]
        per_component[component] = {
            "expected": spec["expected"],
            "queries_with_a_relevant_hit": with_hit,
            "mean_precision_at_k": mean_precision,
            "meets_criterion": ok,
            "rows": rows,
        }
    return {
        "criteria": RETRIEVAL_CRITERIA,
        "components": per_component,
        "automatic_criteria_met": all(c["meets_criterion"] for c in per_component.values()),
        "semantic_review": "PENDING: the keyword rule is only a proxy; the owner reads the excerpts",
    }


# --- activity 10.2: bounded agent debugging
# -------------------------------------------------------------------------------


def _manifest_view(manifest: Any) -> list[dict] | None:
    if manifest is None or not hasattr(manifest, "components"):
        return None
    return [{"id": c.id, "name": c.name, "description": c.description} for c in manifest.components]


def agent_run_evidence(run: Any, manifest: Any) -> dict:
    """What the owner needs to review ONE agent run, built only from what really happened: the manifest the router
    produced, the sanitized trace (queries, observations, the reasoning summaries the API returned), the per-component
    matrix and the deterministic result. Semantic relevance is NEVER assigned here (`semantic_assessment` is pending the
    owner's review) and a reference that was not selected is NOT said to have been discarded as irrelevant."""
    trace = getattr(run, "trace", None)
    steps = list(getattr(trace, "steps", []) or [])
    actions = [a for step in steps for a in step.actions]
    searches = [a for a in actions if a.tool == "search_budgets"]
    calculations = [a for a in actions if a.tool == "calculate_estimate"]
    last_ok = next((a for a in reversed(calculations) if a.status == "ok"), None)
    ledger = getattr(run, "ledger", None)
    canonical = {e.source_id: e for e in ledger.entries()} if ledger is not None else {}
    selected_by_component: dict[str, list[int]] = {}
    if last_ok is not None:
        for c in last_ok.arguments.get("components", []):
            selected_by_component[str(c.get("name"))] = list(c.get("source_ids", []))
    result_by_component: dict[str, Any] = {}
    calculation = getattr(run, "calculation", None) or {}
    for c in calculation.get("components", []) if isinstance(calculation, dict) else []:
        result_by_component[str(c.get("name"))] = c
    matrix = []
    names = [c["name"] for c in (_manifest_view(manifest) or [])] or sorted(selected_by_component)
    for name in names:
        component_searches = [a for a in searches if (a.arguments or {}).get("component_name") == name]
        retrieved: dict[int, dict] = {}
        for a in component_searches:
            for ref in (a.observation or {}).get("references", []):
                retrieved.setdefault(ref["source_id"], ref)
        selected = selected_by_component.get(name, [])
        matrix.append(
            {
                "component": name,
                "search_queries": [a.arguments.get("query") for a in component_searches],
                "searches": [
                    {
                        "query": a.arguments.get("query"),
                        "status": a.status,
                        "references_offered": [r["source_id"] for r in (a.observation or {}).get("references", [])],
                    }
                    for a in component_searches
                ],
                "retrieved_references": [
                    {
                        "source_id": sid,
                        "budget_id": ref.get("budget_id"),
                        "estimated_hours": ref.get("estimated_hours"),
                        "canonical_hours_in_reference_ledger": getattr(canonical.get(sid), "hours", None),
                        "relevance_score": ref.get("relevance_score"),
                        "excerpt": ref.get("excerpt"),
                    }
                    for sid, ref in retrieved.items()
                ],
                "selected_source_ids": selected,
                "unselected_source_ids": [sid for sid in retrieved if sid not in selected],
                "unselected_note": "not selected; this does NOT mean the model judged them irrelevant "
                "(it expressed no reason)",
                "semantic_assessment": "pending: owner review (relevant | partial | irrelevant | insufficient)",
                "calculation": result_by_component.get(name),
            }
        )
    return {
        "manifest": _manifest_view(manifest),
        "component_matrix": matrix,
        "calculation": calculation or None,
        "estimate_complete": getattr(run, "estimate_complete", None),
        "unbudgeted_components": list(getattr(run, "unbudgeted_components", ()) or ()),
        "final_text": getattr(run, "final_text", None),
        "trace": trace.to_dict() if hasattr(trace, "to_dict") else None,
        "api_capabilities_observed": {
            "strict_function_tools_sent": all(t.get("strict") is True for t in _tool_definitions()),
            "function_calls_executed": len(actions),
            "responses_with_a_reasoning_summary": sum(
                1 for s_ in steps if getattr(s_, "reasoning_summary_available", False)
            ),
            "responses_total": len(steps),
            "continued_with_previous_response_id": max(
                0, sum(1 for s_ in steps if getattr(s_, "response_id", None)) - 1
            ),
            "structured_outputs_strict_at_provider": False,
            "structured_outputs_note": "the agent loop uses strict function calling; the classifier validates JSON "
            "locally "
            "(Pydantic), which is NOT provider-side strict Structured Outputs",
        },
    }


def _tool_definitions() -> list[dict]:
    try:
        from app.generation.agentic.tool_dispatcher import ToolDispatcher

        return ToolDispatcher.definitions()
    except Exception:  # noqa: BLE001
        return []


SUFFICIENCY_CHECKS = (
    "normal_termination",
    "valid_manifest",
    "real_search_recorded",
    "deterministic_calculation_executed",
    "references_verified_in_the_run_ledger",
    "estimate_complete",
    "no_integrity_failure",
    "required_evidence_present",
)


def technical_sufficiency(run: Any, evidence: dict | None, unknown_cost_calls: int = 0) -> dict:
    """Is ONE debug run technically sufficient to stop the 10.2 debugging? It accredits engineering viability only;
    it is never a semantic judgment and `stopped_reason == "completed"` alone is not enough (an incomplete estimate,
    with an unbudgeted component, does not stop the activity). Used ONLY by `activity_agent_debug`: 10.7 needs its
    predefined repetitions and keeps every result."""
    evidence = evidence or {}
    steps = list(getattr(getattr(run, "trace", None), "steps", []) or [])
    actions = [a for step in steps for a in step.actions]
    searches_ok = [a for a in actions if a.tool == "search_budgets" and a.status == "ok"]
    calculations_ok = [a for a in actions if a.tool == "calculate_estimate" and a.status == "ok"]
    matrix = evidence.get("component_matrix") or []
    selected = [sid for row in matrix for sid in row.get("selected_source_ids", [])]
    canonical = {
        ref["source_id"]: ref.get("canonical_hours_in_reference_ledger")
        for row in matrix
        for ref in row.get("retrieved_references", [])
    }
    checks = {
        "normal_termination": getattr(run, "stopped_reason", None) == "completed",
        "valid_manifest": bool(evidence.get("manifest")),
        "real_search_recorded": bool(searches_ok),
        "deterministic_calculation_executed": bool(calculations_ok) and bool(evidence.get("calculation")),
        "references_verified_in_the_run_ledger": bool(selected)
        and all(canonical.get(sid) is not None for sid in selected),
        "estimate_complete": getattr(run, "estimate_complete", None) is True
        and not list(getattr(run, "unbudgeted_components", ()) or ()),
        "no_integrity_failure": getattr(run, "error_kind", None) is None
        and not any(a.status == "internal" for a in actions)
        and unknown_cost_calls == 0,
        "required_evidence_present": bool(matrix)
        and bool(evidence.get("trace"))
        and "api_capabilities_observed" in evidence,
    }
    failed = [name for name in SUFFICIENCY_CHECKS if not checks[name]]
    return {"sufficient": not failed, "checks": checks, "failed": failed}


async def activity_agent_debug(collab: Any, ledger: CampaignLedger, *, runs: int = MAX_DEBUG_RUNS) -> dict:
    """At most five runs of the agent over the simple academic transcript; five is a LIMIT, not a target. The manifest
    comes from the router (a real classification of the TRANSCRIPT only); the expected components are never an input.
    The agent is debugged in isolation, which is a harness decision, not a product selector.

    After every run the activity stops, making no further call, when: the run is technically sufficient
    (`technical_sufficiency`: evidence of viability, not of semantic quality), the budget cannot pay another run, a cost
    is unknown, the same failure repeats (systematic), the 80 % rule applies, or the maximum is reached."""
    runs = min(runs, MAX_DEBUG_RUNS)
    transcript = collab.transcript
    results: list[dict] = []
    stop = "max_runs"
    for index in range(1, runs + 1):
        if ledger.should_stop("10.2", progress=bool(results and results[-1].get("completed"))):
            results.append({"run": index, "skipped": "stop policy: 80 % of the budget without progress"})
            stop = "stop_policy_80_percent"
            break
        before = len(ledger.entries)
        try:
            routed = await collab.router.classify(transcript)
            run = await collab.run_agent(transcript, routed)
        except BudgetExceeded as exc:
            results.append({"run": index, "stopped": f"budget: {redact(str(exc))}"})
            stop = "insufficient_budget"
            break
        steps = run.trace.steps
        consumed: dict[str, dict] = {}
        for e in ledger.entries[before:]:
            slot = consumed.setdefault(e.operation, {"calls": 0, "charged_usd": 0.0, "unknown_cost_calls": 0})
            slot["calls"] += 1
            slot["charged_usd"] = round(slot["charged_usd"] + e.charged_usd, 9)
            slot["unknown_cost_calls"] += e.cost_usd is None
        evidence = agent_run_evidence(run, getattr(routed, "manifest", None))
        sufficiency = technical_sufficiency(run, evidence, sum(v["unknown_cost_calls"] for v in consumed.values()))
        results.append(
            {
                "run": index,
                "completed": run.stopped_reason == "completed",
                "stopped_reason": run.stopped_reason,
                "error_kind": run.error_kind,
                "iterations": run.iterations,
                "tool_calls": run.tool_calls,
                "searches": sum(1 for s in steps for a in s.actions if a.tool == "search_budgets"),
                "reasoning_summaries": sum(len(s.reasoning_summaries) for s in steps),
                "cost_usd": run.cost_usd,
                "duration_ms": run.duration_ms,
                "model": run.model,
                "input_tokens": run.input_tokens,
                "output_tokens": run.output_tokens,
                "ledger_consumption_by_operation": consumed,
                "technical_sufficiency": sufficiency,
                "evidence": evidence,
            }
        )
        if sufficiency["sufficient"]:
            stop = "evidence_sufficient"  # technical viability only; the semantic review stays with the owner
            break
        last = results[-1]
        if not last["completed"] and last["stopped_reason"] in {"cost_unknown", "provider_error"}:
            stop = "cost_unknown" if last["stopped_reason"] == "cost_unknown" else "systematic_failure"
            break  # not retried
        if len(results) >= 2 and not last["completed"] and results[-2].get("stopped_reason") == last["stopped_reason"]:
            stop = "systematic_failure"  # the same failure twice in a row
            break
    return {
        "max_runs": MAX_DEBUG_RUNS,
        "runs": results,
        "executed": sum("iterations" in r for r in results),
        "stop": stop,
        "stop_note": "five runs is a limit, not a target; `evidence_sufficient` is technical, not semantic",
    }


async def activity_academic_run(collab: Any, ledger: CampaignLedger) -> dict:
    """The final academic demonstration: exactly ONE agent run over the complex transcript. The manifest comes from a
    single real classification of the transcript; nothing is retried and a failed run is reported, never repeated.
    The model's actions are never scripted; the evidence is built only from what happened."""
    before = len(ledger.entries)
    result: dict[str, Any] = {"runs_planned": 1, "runs_executed": 0}
    try:
        routed = await collab.router.classify(collab.transcript)
        run = await collab.run_agent(collab.transcript, routed)
    except BudgetExceeded as exc:
        return result | {"stopped": f"budget: {redact(str(exc))}"}
    consumed: dict[str, dict] = {}
    for e in ledger.entries[before:]:
        slot = consumed.setdefault(e.operation, {"calls": 0, "charged_usd": 0.0, "unknown_cost_calls": 0})
        slot["calls"] += 1
        slot["charged_usd"] = round(slot["charged_usd"] + e.charged_usd, 9)
        slot["unknown_cost_calls"] += e.cost_usd is None
    evidence = agent_run_evidence(run, getattr(routed, "manifest", None))
    steps = run.trace.steps
    return result | {
        "runs_executed": 1,
        "stopped_reason": run.stopped_reason,
        "error_kind": run.error_kind,
        "iterations": run.iterations,
        "tool_calls": run.tool_calls,
        "searches": sum(1 for s in steps for a in s.actions if a.tool == "search_budgets"),
        "calculations": sum(1 for s in steps for a in s.actions if a.tool == "calculate_estimate"),
        "reasoning_summaries": sum(len(s.reasoning_summaries) for s in steps),
        "cost_usd": run.cost_usd,
        "duration_ms": run.duration_ms,
        "model": run.model,
        "input_tokens": run.input_tokens,
        "output_tokens": run.output_tokens,
        "ledger_consumption_by_operation": consumed,
        "technical_sufficiency": technical_sufficiency(
            run, evidence, sum(v["unknown_cost_calls"] for v in consumed.values())
        ),
        "evidence": evidence,
    }


def academic_preflight(settings: Settings, env: Any, transcript: str, ledger: CampaignLedger) -> dict:
    """Offline conditions of the single academic run, checked BEFORE any billable call."""
    problems = []
    if settings.agent_model != "gpt-5":
        problems.append("the agent model must be exactly gpt-5")
    if settings.agent_reasoning_effort != "medium":
        problems.append("AGENT_REASONING_EFFORT must be medium")
    if settings.complexity_classifier_model != "gpt-5-mini":
        problems.append("the manifest classifier must be exactly gpt-5-mini")
    if settings.llm_retries != 0:
        problems.append("LLM_RETRIES must be 0")
    if settings.llm_send_temperature:
        problems.append("LLM_SEND_TEMPERATURE must be false")
    if settings.fallback_provider:
        problems.append("a fallback provider is configured")
    remaining = ledger.remaining(ACADEMIC_ACTIVITY)
    if settings.agent_max_cost_usd >= remaining:
        problems.append(f"AGENT_MAX_COST_USD {settings.agent_max_cost_usd} must stay below the balance {remaining}")
    if resolve_price(settings, "gpt-5") is None or resolve_price(settings, "gpt-5-mini") is None:
        problems.append("a model has no configured price")
    if problems:
        raise CampaignRefused(problems)
    return {
        "transcript_case": COMPLEX_CASE,
        "transcript_sha256": hashlib.sha256(transcript.encode("utf-8")).hexdigest(),
        "agent_model": settings.agent_model,
        "agent_reasoning_effort": settings.agent_reasoning_effort,
        "manifest_classifier": settings.complexity_classifier_model,
        "agent_max_cost_usd": settings.agent_max_cost_usd,
        "sdk_retries": settings.llm_retries,
        "balance_usd": remaining,
        "single_run": True,
    }


# --- activity 10.7: router evaluation (three independent repetitions)
# -----------------------------------------------------------


ROUTER_ACTIVITY = "10.7"
ROUTER_REPETITIONS = 3
INFRASTRUCTURE_KINDS = ("provider_error", "timeout")
MAX_CONSECUTIVE_INFRASTRUCTURE_FAILURES = 2
# Assumptions of the preflight for a correction payload (NOT guarantees: the per-call gate sizes the real payload).
CORRECTION_PREVIOUS_ANSWER_BYTES = 6000 * 4  # `_PREVIOUS_ANSWER_LIMIT` characters at the UTF-8 maximum
CORRECTION_MESSAGE_BYTES = 2000 * 4


def router_preflight(router: Any, dataset: Any, settings: Settings, ledger: CampaignLedger, repetitions: int) -> dict:
    """Economic preflight of 10.7 BEFORE any call. Sizes the 42 initial requests with their effective messages, the
    correction requests with explicit assumptions, and compares the theoretical maximum (84 calls) with the budget.
    Refuses when the approved design does not fit: repetitions, corrections and thresholds are never reduced."""
    from app.generation.agentic.complexity_router import CLASSIFIER_ATTEMPTS, CLASSIFIER_MAX_TOKENS

    price = resolve_price(settings, router.prompt_identity[0])
    if price is None:
        raise CampaignRefused([f"the classifier model {router.prompt_identity[0]} has no configured price"])
    problems = []
    if settings.llm_retries != 0:
        problems.append("LLM_RETRIES must be 0: an SDK retry would be a billable call outside the ledger")
    if settings.fallback_provider:
        problems.append("a fallback provider is configured: it would add calls outside the approved model")
    if settings.complexity_classifier_model != "gpt-5-mini":
        problems.append("the classifier model must be exactly gpt-5-mini")
    if settings.llm_send_temperature:
        problems.append("LLM_SEND_TEMPERATURE must be false (EVAL_SEND_TEMPERATURE=false): no temperature is sent")
    if CLASSIFIER_ATTEMPTS != 2:
        problems.append("the correction policy changed: at most ONE correction per classification is approved")
    if problems:
        raise CampaignRefused(problems)

    def worst(input_bytes: int) -> float:
        return response_worst_case_usd(
            price.input, price.output, input_tokens_bound=input_bytes, max_output_tokens=CLASSIFIER_MAX_TOKENS
        )

    cases = []
    for case in dataset.cases:
        base = _call_bytes(router.request_messages(case.transcript))
        cases.append(
            {
                "case": case.id,
                "initial_bytes": base,
                "initial_worst_usd": worst(base),
                "correction_bytes_assumed": base + CORRECTION_PREVIOUS_ANSWER_BYTES + CORRECTION_MESSAGE_BYTES,
                "correction_worst_usd": worst(base + CORRECTION_PREVIOUS_ANSWER_BYTES + CORRECTION_MESSAGE_BYTES),
            }
        )
    initial = round(sum(c["initial_worst_usd"] for c in cases) * repetitions, 6)
    correction = round(sum(c["correction_worst_usd"] for c in cases) * repetitions, 6)
    remaining = ledger.remaining(ROUTER_ACTIVITY)
    out = {
        "classifications": len(cases) * repetitions,
        "initial_calls": len(cases) * repetitions,
        "max_correction_calls": len(cases) * repetitions,
        "max_calls": 2 * len(cases) * repetitions,
        "max_completion_tokens": CLASSIFIER_MAX_TOKENS,
        "sdk_retries": settings.llm_retries,
        "initial_worst_case_usd": initial,
        "correction_worst_case_usd_assumed": correction,
        "theoretical_maximum_usd": round(initial + correction, 6),
        "remaining_budget_usd": remaining,
        "margin_usd": round(remaining - initial - correction, 6),
        "method": "worst case per call = bytes bound for the input (1 token per byte) x input tariff + "
        "max_completion_tokens x output tariff. The correction payload ASSUMES a previous answer of at most "
        "6000 characters (4 bytes each) and a correction message of at most 2000 characters: assumptions, not "
        "guarantees; the ledger sizes every real payload before each call and refuses what does not fit.",
        "cases": cases,
    }
    out["sufficient"] = out["margin_usd"] >= 0
    if not out["sufficient"]:
        raise CampaignRefused(
            [f"the theoretical maximum {out['theoretical_maximum_usd']} USD exceeds the budget {remaining} USD"]
        )
    return out


def _call_bytes(messages: list[dict]) -> int:
    return len(json.dumps(messages, ensure_ascii=False, default=str).encode("utf-8"))


class ClassificationLog:
    """Keeps, per (case, repetition), every provider call of the classifier: the initial answer, the invalid one and
    its correction. It records; it decides nothing."""

    def __init__(self) -> None:
        self.current: tuple[str, int] | None = None
        self.calls: list[dict] = []

    def wrap(self, generate: Any) -> Any:
        async def recording(messages: list[dict], *args: Any, **options: Any) -> Any:
            started = time.monotonic()
            case_id, repetition = self.current or ("?", 0)
            record = {
                "case_id": case_id,
                "repetition_id": repetition,
                "attempt_in_classification": sum(
                    1 for c in self.calls if (c["case_id"], c["repetition_id"]) == (case_id, repetition)
                )
                + 1,
                "is_correction": len(messages) > 2,
            }
            try:
                completion = await generate(messages, *args, **options)
            except BaseException as exc:
                self.calls.append(
                    {
                        **record,
                        "error": type(exc).__name__,
                        # already sanitized by the provider layer (no body, no URL, no key)
                        "status_code": getattr(exc, "status_code", None),
                        "detail": getattr(exc, "detail", None),
                        "duration_ms": _ms(started),
                    }
                )
                raise
            self.calls.append(
                {
                    **record,
                    "model_effective": completion.model,
                    "input_tokens": completion.input_tokens,
                    "output_tokens": completion.output_tokens,
                    "cached_input_tokens": None,  # the Chat primitive does not report it: never invented
                    "usage_available": completion.usage_available,
                    "cache_hit": completion.cache_hit,
                    "cost_usd": completion.request_cost_usd,
                    "finish_reason": completion.finish_reason,
                    "duration_ms": _ms(started),
                    "text": completion.text,
                }
            )
            return completion

        return recording


def classify_failure(kind: str, calls: list[dict]) -> str:
    """Operational class of a failed classification, from its OWN provider calls: authentication, rate_limit, timeout,
    request_rejected (invalid model or options), provider_error, or the non-infrastructure kinds unchanged."""
    errors = [c for c in calls if c.get("error")]
    if kind not in INFRASTRUCTURE_KINDS or not errors:
        return kind
    status, detail = errors[-1].get("status_code"), str(errors[-1].get("detail") or "")
    if "authentication" in detail.lower():
        return "authentication"
    if status == 429:
        return "rate_limit"
    if status == 504 or kind == "timeout":
        return "timeout"
    if status == 400:
        return "request_rejected"
    return "provider_error"


FATAL_FAILURE_CLASSES = ("authentication", "request_rejected")


def _ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


def _expected_view(case: Any) -> list[dict]:
    return [{"name": c.name, "keywords": list(c.keywords)} for c in case.expected_components]


def _manifest_comparison(case: Any, outcome: Any) -> dict:
    """What the owner needs to review the (keyword) matching: expected and produced components side by side. The
    counts of omissions, extras and the possible merges or splits are mechanical hints, NOT semantic verdicts."""
    from app.generation.agentic.router_evaluation import match_components

    produced = (
        []
        if outcome.manifest is None
        else [{"name": c.name, "description": c.description} for c in outcome.manifest.components]
    )
    matched = match_components(case, outcome)
    expected = len(case.expected_components)
    return {
        "expected": _expected_view(case),
        "produced": produced,
        "matched_one_to_one": matched,
        "omitted": expected - matched,
        "extra": len(produced) - matched,
        "possible_merge": len(produced) < expected,
        "possible_split": len(produced) > expected,
        "needs_owner_review": matched != expected or len(produced) != expected,
        "method_note": "keyword matching is an approximation, not semantic equivalence",
    }


async def activity_router(
    router: Any,
    dataset: Any,
    ledger: CampaignLedger,
    *,
    repetitions: int = ROUTER_REPETITIONS,
    log: ClassificationLog | None = None,
    preflight: dict | None = None,
) -> dict:
    """The 14 labelled cases, `repetitions` times, each a separate classification. The classifier receives only the
    transcript. EVERY classification is kept (never the best one, never an unfavourable one dropped). Only
    infrastructure conditions stop the campaign (budget, unknown cost, repeated infrastructure failure, cached
    completion); a semantically wrong classification never does. A stopped campaign is declared INCOMPLETE and is
    never presented as 42 classifications."""
    from app.generation.agentic.complexity_router import ComplexityClassificationError
    from app.generation.agentic.router_evaluation import (
        aggregate_repetitions,
        build_report,
        failed_result,
        score_outcome,
    )

    log = log or ClassificationLog()
    records: list[dict] = []
    reports = []
    stop: dict[str, Any] | None = None
    consecutive_infrastructure = 0
    for repetition in range(1, repetitions + 1):
        results = []
        for case in dataset.cases:
            log.current = (case.id, repetition)
            before = len(ledger.entries)
            started = time.monotonic()
            record: dict[str, Any] = {
                "case_id": case.id,
                "repetition_id": repetition,
                "unique_id": f"{case.id}#r{repetition}",
            }
            try:
                outcome = await router.classify(case.transcript)
            except BudgetExceeded as exc:
                stop = {"reason": "budget", "case_id": case.id, "repetition_id": repetition, "detail": str(exc)}
                record |= {"status": "not_completed", "stopped_by": "budget"}
                records.append(record)
                break
            except ComplexityClassificationError as exc:
                kind = exc.kind
                own_calls = [c for c in log.calls if (c["case_id"], c["repetition_id"]) == (case.id, repetition)]
                failure_class = classify_failure(kind, own_calls)
                results.append(failed_result(case))
                record |= {
                    "status": "error",
                    "error_kind": kind,
                    "failure_class": failure_class,
                    "attempts": exc.usage.attempts if exc.usage else 0,
                    "strategy_correct": False,
                    "duration_ms": _ms(started),
                }
                consecutive_infrastructure = consecutive_infrastructure + 1 if kind in INFRASTRUCTURE_KINDS else 0
            else:
                consecutive_infrastructure = 0
                scored = score_outcome(case, outcome)
                results.append(scored)
                record |= {
                    "status": "completed",
                    "scope_status": outcome.assessment.scope_status,
                    "selected_strategy": outcome.decision.strategy if outcome.decision else None,
                    "rule": outcome.decision.rule if outcome.decision else None,
                    "features": dict(outcome.decision.features) if outcome.decision else None,
                    "expected_strategy": case.expected_strategy,
                    "strategy_correct": scored.strategy_correct,
                    "independent_count": outcome.assessment.independent_component_count,
                    "expected_independent_components": case.expected_independent_components,
                    "manifest_recall": scored.manifest_recall,
                    "manifest_precision": scored.manifest_precision,
                    "manifest": _manifest_comparison(case, outcome),
                    "attempts": outcome.usage.attempts,
                    "corrected": outcome.usage.attempts > 1,
                    "usage_known": outcome.usage.usage_known,
                    "duration_ms": outcome.usage.duration_ms,
                }
            new_entries = ledger.entries[before:]
            record["ledger_attempts"] = [asdict_entry(e) for e in new_entries]
            record["provider_calls"] = [
                c for c in log.calls if (c["case_id"], c["repetition_id"]) == (case.id, repetition)
            ]
            records.append(record)
            if record.get("failure_class") in FATAL_FAILURE_CLASSES:
                stop = {
                    "reason": "fatal_provider_error",
                    "failure_class": record["failure_class"],
                    "case_id": case.id,
                    "repetition_id": repetition,
                }
            elif any(e.status == "cache_hit" for e in new_entries):
                stop = {"reason": "cached_completion", "case_id": case.id, "repetition_id": repetition}
            elif any(e.cost_usd is None and e.status == "ok" for e in new_entries):
                stop = {"reason": "cost_unknown", "case_id": case.id, "repetition_id": repetition}
            elif consecutive_infrastructure >= MAX_CONSECUTIVE_INFRASTRUCTURE_FAILURES:
                stop = {"reason": "infrastructure_failure", "case_id": case.id, "repetition_id": repetition}
            if stop:
                break
        if stop:
            break
        reports.append(build_report(dataset, results))
    completed = [r for r in records if r.get("status") in ("completed", "error")]
    out: dict[str, Any] = {
        "preflight": preflight,
        "classifications_planned": len(dataset.cases) * repetitions,
        "classifications_completed": len(completed),
        "repetitions_complete": len(reports),
        "complete": stop is None and len(completed) == len(dataset.cases) * repetitions,
        "stop": stop,
        "records": records,
        "provider_calls": log.calls,
    }
    if reports:
        out["aggregate"] = aggregate_repetitions(reports, dataset)
    out["verdict"] = (
        "INCOMPLETE: no verdict (the campaign was stopped; partial results are kept)"
        if not out["complete"]
        else ("PASS" if out["aggregate"]["all_repetitions_pass"] else "FAIL")
    )
    return out


def asdict_entry(entry: LedgerEntry) -> dict:
    from dataclasses import asdict

    return asdict(entry)


# --- modes, guard and entry point
# ------------------------------------------------------------------------------------------


@dataclass
class Plan:
    stage: str
    activity: str


def exact_commands() -> list[str]:
    """The exact commands of stage 10A. Every one needs the owner's authorization; none is run by this phase."""
    env = "S12_AUTH_FILE=<owner file outside the repository> S12_DATA_CONTEXT=academic S12_AUTH_REFERENCE=<reference>"
    run = f"{env} S12_REAL_EVALUATION={REAL_SWITCH_VALUE} MODE=real PROJECT=verify-s11s12 RUN=s12-10a verification/verify-ragas-s11.sh"  # noqa: E501
    return [
        "# the key is read by the harness from estimador-cag/.env (ignored by Git) and is never typed, printed or",
        "# written",
        "# 0. read-only guard check, builds no client and bills nothing (any unmet condition is listed and exits 2)",
        "docker compose -f docker-compose.verify.yml -p s12-eval run --rm --entrypoint python api-test scripts/run_s12_campaign.py check --stage 10A --activity 10.1 --authorization /auth/authorization.json --out /tmp/s12-check  # with -v <authorization.json>:/auth/authorization.json:ro and the S12_* variables",  # noqa: E501
        "# 1. 10.1 availability and compatibility of gpt-5 and gpt-5-mini (cap 0.10 USD, six bounded calls)",
        f"{run} s12-probe",  # noqa: E501
        "# 2. 1.4: isolated database and API, then the ONLY embedding ingestion (original corpus: 52 chunks, 4 126",
        "# tokens by the",
        "#    local tokenizer, 19 385 UTF-8 bytes as the guaranteed bound; billed through the API, not metered by",
        "# the ledger)",
        f"{run} prepare",  # noqa: E501
        f"{run} ingest",  # noqa: E501
        f"{run} s12-retrieval",  # noqa: E501
        "# 3. 10.2 bounded agent debugging with gpt-5-mini (cap 0.50 USD, at most 5 runs, AGENT_MAX_COST_USD=0.25)",
        f"{run} s12-agent-debug",  # noqa: E501
        "# 4. cleanup of the isolated resources",
        f"{run} clean",  # noqa: E501
    ]


def _configured_models(settings: Settings, activity: str) -> dict[str, str | None]:
    if activity == "10.1":
        return {f"probe:{m}": m for m in PROBE_MODELS}
    if activity == "10.7":
        return {"classifier": settings.complexity_classifier_model}
    if activity == "1.4":
        return {"embeddings": settings.embedding_model}
    return {
        "classifier": settings.complexity_classifier_model,
        "agent": settings.agent_model,
        "embeddings": settings.embedding_model,
    }


def guard(args, env=os.environ) -> ApprovedRun:
    settings = Settings(_env_file=None)
    return authorize_real_run(
        env,
        Path(args.authorization) if args.authorization else None,
        stage=args.stage,
        activity=args.activity,
        configured_models=_configured_models(settings, args.activity),
        priced_models=set(settings.model_prices),
        evidence_dir=Path(args.out),
    )


def block_real_clients() -> list[str]:
    """Simulated mode: any construction of a provider client is recorded and aborts the run."""
    import app.foundation.llm.responses as responses
    import app.foundation.llm.service as service

    attempts: list[str] = []

    def blocked(name):
        def _raise(*_a, **_k):
            attempts.append(name)
            raise RuntimeError(f"real provider client {name} blocked in simulated mode")

        return _raise

    responses.AsyncOpenAI = blocked("responses.AsyncOpenAI")
    service.AsyncOpenAI = blocked("service.AsyncOpenAI")
    return attempts


async def run_simulated(args, factories) -> dict:
    """Same activity code over scripted doubles (`factories` supplies them); no provider client can be built."""
    attempts = block_real_clients()
    evidence = Path(args.out)
    ledger = CampaignLedger(
        evidence / "ledger.jsonl",
        activity_budgets_usd={args.activity: STAGE_PLAN[args.stage][args.activity]},
        total_cap_usd=STAGE_CAPS[args.stage],
    )
    result = await factories[args.activity](ledger)
    return {
        "mode": "simulated",
        "activity": args.activity,
        "result": result,
        "ledger": ledger.summary(),
        "real_clients_constructed": attempts,
    }


# --- real mode: collaborators are built ONLY from an `ApprovedRun`
# ------------------------------------------------------------


def _write_evidence(approved: ApprovedRun, ledger: CampaignLedger, result: dict, settings: Settings) -> None:
    out = approved.evidence_dir
    out.mkdir(parents=True, exist_ok=True)
    payload = {
        "mode": "real",
        "activity": approved.activity,
        "stage": approved.authorization.stage,
        "authorization_reference": approved.authorization.reference,
        "data_context": approved.authorization.data_context,
        "models": approved.models,
        "prices_usd_per_million": {
            m: vars(settings.model_prices[m]) for m in approved.models.values() if m in settings.model_prices
        },
        "settings": {
            "llm_send_temperature": settings.llm_send_temperature,
            "llm_reasoning_effort": settings.llm_reasoning_effort,
            "agent_reasoning_effort": settings.agent_reasoning_effort,
            "agent_max_cost_usd": settings.agent_max_cost_usd,
            "agent_max_seconds": settings.agent_max_seconds,
            "adaptive_request_deadline_seconds": settings.adaptive_request_deadline_seconds,
        },
        "result": result,
        "ledger": ledger.summary(),
    }
    (out / f"result-{approved.activity}.json").write_text(
        redact(json.dumps(payload, ensure_ascii=False, indent=2, default=str)), encoding="utf-8"
    )


def _metered_embedder(settings: Settings, ledger: CampaignLedger, activity: str, client: Any = None):
    """The query embedder of the evaluation: every call is gated by the guaranteed upper bound BEFORE it is made and
    charged with the provider-reported usage AFTER. `client` exists so the tests can inject a fake provider."""
    from app.generation.rag.embedding.embedder import OpenAIEmbedder

    meter = EmbeddingMeter(ledger, activity, settings.embedding_model)

    class MeteredEmbedder(OpenAIEmbedder):
        async def _create_with_retries(self, texts):
            meter.preflight(texts)  # the guaranteed upper bound of these inputs must fit the budget
            return await super()._create_with_retries(texts)

    return MeteredEmbedder(client=client, on_usage=meter)


def _isolated_searcher(settings: Settings, ledger: CampaignLedger, activity: str, reranker: Any = None):
    """Real retrieval over the ISOLATED database (`DATABASE_URL`), with the embedding calls metered and gated."""
    from app.domain.budget_search import BudgetReferenceSearcher
    from app.foundation.persistence.database import SessionLocal
    from app.generation.rag.retriever import ChunkRetriever

    retriever = ChunkRetriever(
        SessionLocal,
        _metered_embedder(settings, ledger, activity),
        ef_search=settings.hnsw_ef_search,
        reranker=reranker,
        recall_top_k=settings.retrieval_recall_top_k,
        rerank_top_n=settings.rerank_top_n,
        rrf_k=settings.rrf_k,
    )
    return BudgetReferenceSearcher(settings, retriever)


def resumption_required(activity: str, args: Any = None) -> bool:
    """The hybrid repetition of 1.4 and the agent debug (10.2) come AFTER charged activities of the same
    authorization: they can never start from a clean ledger."""
    return (
        activity == "10.2"
        or getattr(args, "retrieval_variant", "vector_baseline") == "hybrid_rerank"
        or (activity == "10.1" and getattr(args, "probe", "availability") == "structured")
    )


def build_ledger(approved: ApprovedRun, args: Any = None) -> CampaignLedger:
    """The ledger of a real run. With `--carry-ledger` it RESUMES the budgets of an earlier run of the same
    authorization (never a fresh campaign). A carried ledger of another authorization, beyond the cap, with other
    individual budgets or missing is refused, and so is a run that must resume but was given none."""
    authorization = approved.authorization
    carried = None
    if getattr(args, "carry_ledger", None):
        if getattr(args, "probe", "availability") == "structured" and approved.activity == "10.1":
            try:
                reconciled = "approved_reconciliation" in json.loads(
                    Path(args.carry_ledger).read_text(encoding="utf-8")
                )
            except (OSError, ValueError):
                reconciled = False
            if not reconciled:  # an obsolete consolidated ledger (before the approved repricing) is never resumed
                raise CampaignRefused(["the structured probe resumes only the approved reconciled 10A ledger"])
        carried = load_carried(
            Path(args.carry_ledger),
            reference=authorization.reference,
            cap_usd=authorization.total_cap_usd,
            budgets_usd=authorization.activity_budgets_usd,
            evidence_root=approved.evidence_dir.parent,
            exclude=approved.evidence_dir,
        )
    elif resumption_required(approved.activity, args):
        raise CampaignRefused([f"activity {approved.activity} resumes a campaign and needs --carry-ledger"])
    return CampaignLedger(
        approved.evidence_dir / "ledger.jsonl",
        activity_budgets_usd=authorization.activity_budgets_usd,
        total_cap_usd=authorization.total_cap_usd,
        carried_usd=carried,
    )


async def verify_hybrid_rerank_config(settings: Settings, reranker: Any) -> dict:
    """Proof, BEFORE any billable call, that the effective retrieval is hybrid with the cross-encoder enabled and the
    provisional parameters of the plan, and that the reranker really loads and scores (local work: nothing is billed)."""  # noqa: E501
    from app.foundation.llm.runtime_config import RetrievalToggles

    toggles = RetrievalToggles.from_settings(settings)
    problems = []
    if toggles.search_mode != "hybrid":
        problems.append(f"search mode is '{toggles.search_mode}', not 'hybrid'")
    if not toggles.rerank:
        problems.append("reranking is disabled")
    if settings.reranker_model != "cross-encoder/mmarco-mMiniLMv2-L12-H384-v1":
        problems.append(f"reranker model is '{settings.reranker_model}', not the authorized cross-encoder")
    if settings.agent_search_top_k != 5:
        problems.append(f"top_k is {settings.agent_search_top_k}, not 5")
    if settings.agent_search_distance_threshold != 0.6:
        problems.append(f"distance threshold is {settings.agent_search_distance_threshold}, not 0.6")
    if problems:
        raise RuntimeError("; ".join(problems))
    try:
        await reranker.load()
        scores = await reranker.score("backend service", ["authentication service", "mobile application"])
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"the cross-encoder cannot be loaded or used: {type(exc).__name__}") from None
    if len(scores) != 2:
        raise RuntimeError("the cross-encoder returned an unexpected number of scores")
    return {
        "search_mode": toggles.search_mode,
        "rerank": toggles.rerank,
        "top_k": settings.agent_search_top_k,
        "distance_threshold": settings.agent_search_distance_threshold,
        "reranker_model": settings.reranker_model,
        "reranker_loaded": True,
        "probe_scores": [round(float(x), 4) for x in scores],
    }


ISOLATED_DATABASE_TARGET = "api-db:5432/estimator_s11eval"
EXPECTED_CORPUS = {"chunks": 52, "documents": 15, "min_dimension": 1536, "max_dimension": 1536, "foreign_documents": 0}


def verify_isolated_environment(settings: Settings, env: Any) -> dict:
    """The run talks to the ISOLATED evaluation database and to no simulated or operational endpoint. Raises
    RuntimeError listing every deviation."""
    problems = []
    target = str(settings.database_url).split("@")[-1]
    if target != ISOLATED_DATABASE_TARGET:
        problems.append("the database is not the isolated evaluation database")
    if env.get("OPENAI_BASE_URL"):
        problems.append("OPENAI_BASE_URL is set: the provider would not be the real one")
    if env.get("REDIS_URL") or settings.redis_url:
        problems.append("a Redis cache is configured")
    if settings.llm_send_temperature:
        problems.append("LLM_SEND_TEMPERATURE must be false (the models reject temperature)")
    if settings.agent_reasoning_effort != "medium":
        problems.append(f"agent reasoning effort is '{settings.agent_reasoning_effort}', not 'medium'")
    if problems:
        raise RuntimeError("; ".join(problems))
    return {
        "database_target": target,
        "provider_endpoint": "default (no OPENAI_BASE_URL)",
        "redis": None,
        "send_temperature": False,
        "agent_reasoning_effort": settings.agent_reasoning_effort,
    }


async def verify_isolated_corpus(session_factory: Any) -> dict:
    """The corpus of the isolated database is exactly the original one (15 budgets, 52 chunks, 1536 dimensions, no
    foreign documents). Read-only; nothing is billed."""
    from sqlalchemy import text

    async with session_factory() as session:
        row = (
            await session.execute(
                text(
                    "select count(*), count(distinct document_id), min(vector_dims(embedding)), "
                    "max(vector_dims(embedding)) "
                    "from chunks"
                )
            )
        ).one()
        foreign = (
            await session.execute(text("select count(*) from documents where document_type <> 'historical_budget'"))
        ).scalar_one()
    found = {
        "chunks": int(row[0]),
        "documents": int(row[1]),
        "min_dimension": int(row[2] or 0),
        "max_dimension": int(row[3] or 0),
        "foreign_documents": int(foreign),
    }
    if found != EXPECTED_CORPUS:
        raise RuntimeError(f"the isolated corpus is not the original one: {found}")
    return found


async def agent_preflight(settings: Settings, env: Any, reranker: Any, session_factory: Any) -> dict:
    """Mandatory BEFORE any billable call of 10.2: hybrid retrieval with the working cross-encoder, the isolated
    environment and the original corpus. Any failure raises RuntimeError."""
    return {
        "retrieval": await verify_hybrid_rerank_config(settings, reranker),
        "environment": verify_isolated_environment(settings, env),
        "corpus": await verify_isolated_corpus(session_factory),
    }


async def run_real(approved: ApprovedRun, env, args: Any = None) -> int:
    """Only reached with an `ApprovedRun`. Builds the real clients (the credential is read from the environment by
    the SDK
    constructors below and is never stored, printed or written)."""
    from openai import AsyncOpenAI

    settings = Settings(_env_file=None)
    authorization = approved.authorization
    activity = approved.activity
    ledger = build_ledger(approved, args)
    if activity == "10.1":
        sdk = AsyncOpenAI(
            api_key=env["OPENAI_API_KEY"], timeout=60, max_retries=0
        )  # max_retries=0: one call is one charge
        if getattr(args, "probe", "availability") == "structured":
            result = await activity_structured_probe(sdk, settings, ledger)
        else:
            result = await activity_probe(sdk, settings, ledger)
    elif activity == "1.4":
        variant = getattr(args, "retrieval_variant", "vector_baseline")
        reranker = None
        preflight = None
        if variant == "hybrid_rerank":
            from app.generation.rag.retrieval.reranker import CrossEncoderReranker

            reranker = CrossEncoderReranker(settings.reranker_model)
            try:
                preflight = await verify_hybrid_rerank_config(settings, reranker)
            except RuntimeError as exc:
                print(f"PREFLIGHT FAILED (nothing billable was called): {redact(str(exc))}", file=sys.stderr)
                return 4
        result = await activity_retrieval(_isolated_searcher(settings, ledger, activity, reranker), ledger)
        result["variant"] = variant
        result["effective_config_preflight"] = preflight
        result["carried_budget_start_usd"] = ledger.carried
    elif activity == "10.7":
        from app.foundation.llm.service import generate_from_messages
        from app.generation.agentic.complexity_router import ComplexityRouter
        from app.generation.agentic.router_evaluation import load_dataset

        dataset = load_dataset()
        log = ClassificationLog()
        router = ComplexityRouter(
            settings, log.wrap(metered_generate(generate_from_messages, ledger, activity, settings))
        )
        preflight = router_preflight(router, dataset, settings, ledger, ROUTER_REPETITIONS)  # nothing billed yet
        result = await activity_router(router, dataset, ledger, log=log, preflight=preflight)
        result["dataset_identity"] = {"cases_sha256": dataset.cases_sha256, "version": dataset.version}
        result["prompt_identity"] = dict(zip(("model", "version", "sha256"), router.prompt_identity, strict=True))
    elif activity in ("10.2", ACADEMIC_ACTIVITY):
        from app.foundation.llm.service import generate_from_messages
        from app.foundation.persistence.database import SessionLocal
        from app.generation.agentic.agent_trace import AgentTrace
        from app.generation.agentic.complexity_router import ComplexityRouter
        from app.generation.agentic.estimation_agent import EstimationAgent, StatefulAuthorization
        from app.generation.agentic.router_evaluation import load_dataset
        from app.generation.rag.retrieval.reranker import CrossEncoderReranker

        reranker = CrossEncoderReranker(settings.reranker_model)
        try:
            preflight = await agent_preflight(settings, env, reranker, SessionLocal)
        except RuntimeError as exc:
            print(f"PREFLIGHT FAILED (nothing billable was called): {redact(str(exc))}", file=sys.stderr)
            return 4
        case_id = COMPLEX_CASE if activity == ACADEMIC_ACTIVITY else SIMPLE_CASE
        transcript = next(c.transcript for c in load_dataset().cases if c.id == case_id)
        if activity == ACADEMIC_ACTIVITY:
            preflight["academic"] = academic_preflight(settings, env, transcript, ledger)
        router = ComplexityRouter(settings, metered_generate(generate_from_messages, ledger, activity, settings))
        agent = EstimationAgent(
            settings,
            MeteredResponsesClient(settings, ledger, activity),
            _isolated_searcher(settings, ledger, activity, reranker),
        )
        stateful = StatefulAuthorization(authorization.data_context, authorization.reference)

        @dataclass
        class Collab:
            router: Any
            transcript: str

            async def run_agent(self, text, routed):
                return await agent.run(
                    text,
                    authorization=stateful,
                    trace=AgentTrace(),
                    manifest=routed.manifest,
                    remaining_seconds=settings.adaptive_request_deadline_seconds,
                )

        if activity == ACADEMIC_ACTIVITY:
            result = await activity_academic_run(Collab(router, transcript), ledger)
        else:
            result = await activity_agent_debug(Collab(router, transcript), ledger)
        result["effective_config_preflight"] = preflight
        result["carried_budget_start_usd"] = ledger.carried
    else:
        print(f"ERROR: activity {activity} has no real implementation in this stage", file=sys.stderr)
        return 3
    _write_evidence(approved, ledger, result, settings)
    print(json.dumps({"activity": activity, "ledger": ledger.summary()}, indent=2))
    return 0


def main(argv=None, env=os.environ, factories=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("plan")
    for name in ("check", "run"):
        p = sub.add_parser(name)
        p.add_argument("--stage", required=True, choices=sorted(STAGE_PLAN))
        p.add_argument("--activity", required=True)
        p.add_argument("--authorization")
        p.add_argument("--out", required=True)
        p.add_argument(
            "--carry-ledger", help="consolidated ledger of an earlier run of the SAME authorization (resume)"
        )
        p.add_argument("--retrieval-variant", choices=("vector_baseline", "hybrid_rerank"), default="vector_baseline")
        p.add_argument("--probe", choices=("availability", "structured"), default="availability")
        if name == "run":
            p.add_argument("--mode", choices=("simulated", "real"), default="simulated")
    args = parser.parse_args(argv)

    if args.command == "plan":
        print(
            json.dumps(
                {
                    "stages": STAGE_PLAN,
                    "stage_caps_usd": STAGE_CAPS,
                    "approved_models": list(APPROVED_MODELS),
                    "retrieval_criteria": RETRIEVAL_CRITERIA,
                    "note": "proposals, not authorizations",
                },
                indent=2,
            )
        )
        print("\n".join(exact_commands()))
        return 0
    if args.activity not in STAGE_PLAN[args.stage]:
        print(f"ERROR: activity {args.activity} is not part of stage {args.stage}", file=sys.stderr)
        return 2
    if args.command == "run" and args.mode == "simulated":
        if factories is None:
            print("ERROR: simulated mode needs the scripted doubles (run it from the test suite).", file=sys.stderr)
            return 2
        print(json.dumps(asyncio.run(run_simulated(args, factories)), indent=2, default=str))
        return 0
    try:
        approved = guard(args, env)
    except CampaignRefused as exc:
        print("REAL MODE REFUSED (nothing was called):", file=sys.stderr)
        for reason in exc.reasons:
            print(f"  - {reason}", file=sys.stderr)
        return 2
    if args.command == "check":
        print(
            f"AUTHORIZED: stage {approved.authorization.stage}, activity {approved.activity}, "
            f"reference {approved.authorization.reference}, models {approved.models}. No client was built."
        )
        return 0
    try:
        return asyncio.run(run_real(approved, env, args))
    except CampaignRefused as exc:  # raised before any client is built
        print("REAL MODE REFUSED (nothing was called):", file=sys.stderr)
        for reason in exc.reasons:
            print(f"  - {redact(reason)}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
