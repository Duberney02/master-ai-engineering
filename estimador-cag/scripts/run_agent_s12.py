#!/usr/bin/env python3
"""Offline harness of the Session 12 adaptive estimation (task 9.1). Makes NO call to any provider.

Only `--stub` is implemented: every model is a scripted double and the retrieval returns synthetic references, so the
output proves ENGINEERING contracts (routing, manifest, tools, assembly, quality controls, projection, reproducibility),
never semantic quality. Real runs belong to group 10 and need the owner's explicit authorization; without `--stub` this
script refuses to run.

It reports three evidence levels separately: `simulated` (numbers produced by doubles), `structural` (checks that hold
whatever the model says) and `semantic` (not evaluated). It then runs the conductor twice over the academic complex
transcript and prints `ACCEPTANCE: PASS` (exit 0) or `ACCEPTANCE: FAIL` (exit 1)::

    docker compose -f docker-compose.verify.yml run --rm --entrypoint python api-test \\
        scripts/run_agent_s12.py --stub --out /tmp/s12-stub.json
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.foundation.llm.wrapper import Completion  # noqa: E402
from app.foundation.prompts.complexity_router import load_router_instructions  # noqa: E402
from app.generation.agentic.complexity_router import ComplexityRouter  # noqa: E402
from app.generation.agentic.router_evaluation import evaluate, load_dataset  # noqa: E402

APPROVED_DATASET_VERSION = 2
COMPLEX_CASE = "c02_academic_complex"


class StubClassifier:
    """Scripted classifier. It answers from the dataset labels (so its numbers are SIMULATED) and records what it
    was given, to prove that only the system prompt and the wrapped transcript reach a classifier."""

    def __init__(self, dataset):
        self.dataset = dataset
        self.violations: list[str] = []
        self.calls = 0
        self._system = load_router_instructions("v1").text

    async def __call__(self, messages, accept=None, **options):
        self.calls += 1
        case = next(c for c in self.dataset.cases if c.transcript in messages[-1]["content"])
        expected_user = f"<transcript>\n{case.transcript}\n</transcript>\n\nReturn the JSON object only."
        if messages[0]["content"] != self._system or messages[-1]["content"] != expected_user or len(messages) != 2:
            self.violations.append(case.id)
        if case.expected_scope == "none":
            body = {
                "scope_status": "none",
                "components": [],
                "independent_component_count": 0,
                "external_integrations": [],
                "dependencies": [],
                "needs_differentiated_retrieval": False,
                "scope_uncertainty": "high",
                "rationale": "stub",
            }
        else:
            comps = [
                {"id": f"c{i}", "name": c.name, "description": f"{c.name} {' '.join(c.keywords)}"}
                for i, c in enumerate(case.expected_components)
            ]
            body = {
                "scope_status": "estimable",
                "components": comps,
                "independent_component_count": max(case.expected_independent_components, 1),
                "external_integrations": [],
                "dependencies": [],
                "needs_differentiated_retrieval": case.needs_differentiated_retrieval,
                "scope_uncertainty": "low",
                "rationale": "stub",
            }
        return Completion(text=json.dumps(body), model="stub-classifier", provider="openai", request_cost_usd=0.0)


def _forbid_real_clients() -> list[str]:
    """Any construction of a real provider client during the run is recorded and aborts it."""
    import app.foundation.llm.responses as responses
    import app.foundation.llm.service as service

    attempts: list[str] = []

    def blocked(name):
        def _raise(*_a, **_k):
            attempts.append(name)
            raise RuntimeError(f"real provider client {name} blocked by the offline harness")

        return _raise

    responses.AsyncOpenAI = blocked("responses.AsyncOpenAI")
    service.AsyncOpenAI = blocked("service.AsyncOpenAI")
    return attempts


async def _router_report(dataset):
    stub = StubClassifier(dataset)
    from tests._adaptive import settings

    router = ComplexityRouter(settings(), stub)
    report = await evaluate(dataset, router.classify)
    return stub, report


async def _conductor_run(dataset):
    from tests._adaptive import Harness
    from tests._agent_scope import manifest_of, standard_script

    case = next(c for c in dataset.cases if c.id == COMPLEX_CASE)
    stub = StubClassifier(dataset)
    names = [c.name for c in case.expected_components]
    manifest = manifest_of(*names)
    refs = {name: _synthetic_refs(name, index) for index, name in enumerate(names)}
    harness = Harness(stub, agent_script=standard_script(refs, manifest), refs=refs)
    outcome = await harness.conductor.run(case.transcript, project=True)
    run = harness.agent_runs[0]
    return harness, outcome, run["trace"].to_dict(), stub


def _synthetic_refs(name: str, index: int):
    from tests._agent_scope import ref

    return [
        ref(100 + index * 2, 400 + 100 * index, f"{name} reference 1"),
        ref(101 + index * 2, 600 + 100 * index, f"{name} reference 2"),
    ]


def _canonical(value) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)


def _stable(outcome, trace) -> dict:
    """Everything of a run except the wall-clock fields, to compare two runs byte for byte."""

    def scrub(obj):
        if isinstance(obj, dict):
            return {k: scrub(v) for k, v in obj.items() if k not in {"duration_ms", "run_id", "latency_ms"}}
        if isinstance(obj, list):
            return [scrub(v) for v in obj]
        return obj

    return scrub(
        {
            "strategy": outcome.strategy,
            "status": outcome.status,
            "estimate": outcome.estimate.model_dump(mode="json"),
            "result": outcome.result.model_dump(mode="json"),
            "usage": [s.__dict__ for s in outcome.usage_by_stage],
            "trace": trace,
        }
    )


async def main_async(args) -> int:
    attempts = _forbid_real_clients()
    dataset = load_dataset()
    checks: dict[str, bool] = {}

    stub, report = await _router_report(dataset)
    checks["dataset_is_the_approved_version"] = dataset.version == APPROVED_DATASET_VERSION
    checks["classifier_received_only_system_prompt_and_wrapped_transcript"] = (
        stub.calls == len(dataset.cases) and not stub.violations
    )
    checks["router_report_has_all_metrics"] = all(
        hasattr(report, a)
        for a in (
            "strategy_accuracy",
            "manifest_recall",
            "manifest_precision",
            "manifest_f1",
            "routing_false_positives",
            "routing_false_negatives",
            "matching_method",
        )
    )
    checks["router_metrics_are_consistent"] = 0 <= report.manifest_f1 <= 1 and report.strategy_accuracy == 1 - len(
        report.failed_case_ids
    ) / len(dataset.cases)

    harness, first, trace, run_stub = await _conductor_run(dataset)
    harness2, second, trace2, _ = await _conductor_run(dataset)
    searches = sum(1 for s in trace["steps"] for a in s["actions"] if a["tool"] == "search_budgets")
    checks["agent_chosen_by_the_router_for_the_complex_transcript"] = first.strategy == "agent"
    checks["manifest_of_four_components_reached_the_agent"] = len(harness.agent_runs[0]["manifest"].components) == 4
    checks["more_than_one_search_and_a_verified_calculation"] = searches > 1 and first.status == "complete"
    checks["projection_is_a_complete_non_abstention"] = not first.result.out_of_scope
    checks["no_rag_was_used"] = harness.rag_llm_calls == 0 and harness.retriever.calls == []
    checks["reproducible_byte_for_byte"] = _canonical(_stable(first, trace)) == _canonical(_stable(second, trace2))
    checks["no_real_provider_client_was_constructed"] = attempts == []

    payload = {
        "evidence_level": {
            "simulated": "every number: tokens, costs, references and hours come from scripted doubles",
            "structural": sorted(k for k, v in checks.items() if v),
            "semantic": "NOT EVALUATED (routing, manifest, retrieval and estimate quality: real runs of group 10)",
        },
        "requested": {
            "model": args.model,
            "effort": args.effort,
            "note": "recorded only; no model is called in --stub",
        },
        "dataset": {
            "version": dataset.version,
            "cases": len(dataset.cases),
            "cases_sha256": dataset.cases_sha256,
            "approval": vars(dataset.approval),
        },
        "router_stub_report": {
            "strategy_accuracy": report.strategy_accuracy,
            "manifest_recall": report.manifest_recall,
            "manifest_precision": report.manifest_precision,
            "manifest_f1": report.manifest_f1,
            "routing_false_positives": list(report.routing_false_positives),
            "routing_false_negatives": list(report.routing_false_negatives),
            "matching_method": report.matching_method,
            "note": "simulated: the stub answers from the labels, so these values only exercise the harness",
        },
        "complex_transcript_run": {
            "case": COMPLEX_CASE,
            "strategy": first.strategy,
            "status": first.status,
            "estimate": first.estimate.model_dump(mode="json"),
            "projection": first.result.model_dump(mode="json"),
            "usage_by_stage": [s.__dict__ for s in first.usage_by_stage],
            "trace": trace,
        },
        "checks": checks,
        "digest": hashlib.sha256(_canonical(_stable(first, trace)).encode()).hexdigest(),
    }
    if args.out:
        Path(args.out).write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    for name, ok in checks.items():
        print(("OK   " if ok else "FAIL ") + name)
    print(f"digest={payload['digest']}")
    passed = all(checks.values())
    print("ACCEPTANCE: PASS" if passed else "ACCEPTANCE: FAIL")
    return 0 if passed else 1


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--stub", action="store_true", help="scripted doubles only (the only implemented mode)")
    parser.add_argument("--model", default=None, help="recorded only; never used to call a provider here")
    parser.add_argument("--effort", default=None, help="recorded only")
    parser.add_argument("--out", default=None, help="write the full evidence (estimate, trace, metrics) as JSON")
    args = parser.parse_args(argv)
    if not args.stub:
        print("ERROR: real runs are group 10 and need the owner's explicit authorization; use --stub.", file=sys.stderr)
        return 2
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    raise SystemExit(main())
