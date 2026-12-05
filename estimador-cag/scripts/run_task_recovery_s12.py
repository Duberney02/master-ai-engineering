#!/usr/bin/env python3
"""Offline harness of the Selective Agent Task Recovery (Session 12 refined). Makes NO call to any provider.

`--stub` is the offline mode. Two doubles stand in for the real world and are SIMULATED:

* retrieval: a deterministic LEXICAL ranking over the synthetic `historical_task` corpus
  (`build_task_corpus.py`, seed 90).
  Its "distances" come from vocabulary overlap, not from embeddings: they say nothing about real semantic retrieval;
* the agent: a scripted policy that searches each selected task with the `reformulation` of the scenario file and
  derives from the derivable references. It says nothing about what a real model would do.

The output proves ENGINEERING contracts (selection, verification, atomic consolidation, evidence, reproducibility).
Real runs (`--real`, group 9B) need the owner's explicit authorization file and pass through the gates of
`task_recovery_real.py`; without them the run is refused.

    docker compose -f docker-compose.verify.yml run --rm --entrypoint python api-test \\
        scripts/run_task_recovery_s12.py --stub --scenario aligned --out /tmp/s12-recovery.json

Scenarios: `aligned` (three strata A/B/C built from the corpus vocabulary) and `meridiano` (academic transcript;
explicit module/task structure, see `data/task_recovery/PROVENANCE.md`). It prints `ACCEPTANCE: PASS` (exit 0) or
`ACCEPTANCE: FAIL` (exit 1).
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

DATA = ROOT / "data" / "task_recovery"
TRANSCRIPT = DATA / "sample_transcript_meridiano.txt"
TRANSCRIPT_SHA256 = "f44a58b8d83e67af5024e333707fe6f5ff9871c6e78ad6546cbb084c436edf96"
SCENARIOS = {"aligned": DATA / "scenario_corpus_aligned.json", "meridiano": DATA / "meridiano_structure.json"}
_STOP = {"module", "task", "the", "and", "for", "with", "per", "each", "its", "from", "into", "that", "this", "when"}
_TASK_LINE = re.compile(r"- id: (t\d+)\n  module: (.*)\n  task: (.*)\n", re.MULTILINE)


def tokens(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) > 2 and w not in _STOP}


def load_scenario(name: str):
    """(modules, per-task metadata keyed by (module, task)) from a scenario file."""
    from app.generation.rag.schemas import TaskHoursModuleInput, TaskHoursTaskInput

    raw = json.loads(SCENARIOS[name].read_text(encoding="utf-8"))
    modules, meta = [], {}
    for module in raw["modules"]:
        tasks = []
        for task in module["tasks"]:
            tasks.append(TaskHoursTaskInput(name=task["name"], description=task.get("description")))
            meta[(module["name"], task["name"])] = task
        modules.append(TaskHoursModuleInput(name=module["name"], tasks=tasks))
    return modules, meta


class LexicalSimRetriever:
    """SIMULATED retrieval: set-cosine over vocabulary, as a stand-in for the vector branch. Deterministic."""

    def __init__(self, corpus: list[dict]) -> None:
        self.entries = []
        for project in corpus:
            for component in project["components"]:
                text = f"{component['name']} {component['description']}"
                self.entries.append((component, project["budget_id"], tokens(text)))
        self.calls: list[dict] = []

    async def search(self, query_text, **kw):
        from app.generation.rag.schemas import RetrievalResult, RetrievedChunk

        self.calls.append({"query_text": query_text, "top_k": kw["top_k"], "chunk_types": kw["filters"].chunk_types})
        q = tokens(query_text)
        scored = []
        for index, (component, budget_id, words) in enumerate(self.entries):
            overlap = len(q & words)
            if overlap:
                scored.append((1.0 - overlap / (len(q) * len(words)) ** 0.5, index, component, budget_id))
        scored.sort(key=lambda item: (item[0], item[1]))
        chunks = [
            RetrievedChunk(
                id=index + 1,
                content=f"Module: {c['module']}\nTask: {c['name']}\n{c['description']}",
                chunk_type="historical_task",
                distance=round(distance, 4),
                budget_id=budget_id,
                document_id=index + 1,
                estimated_hours=float(c["estimated_hours"]),
            )
            for distance, index, c, budget_id in scored
            if distance <= kw["distance_threshold"]
        ]
        return RetrievalResult(
            chunks=chunks[: kw["top_k"]], low_confidence=not chunks, candidates_evaluated=len(scored)
        )


def policy_client(meta):
    """SIMULATED agent: one response searching every selected task, one deriving, one final."""
    from tests._agent_fakes import FakeResponsesClient, function_call_item, make_response, message_item

    class Policy(FakeResponsesClient):
        async def create(self, **kwargs):
            self.requests.append(kwargs)
            n = len(self.requests)
            if n == 1:
                content = kwargs["input"][0]["content"]
                calls = []
                for task_id, module, name in _TASK_LINE.findall(content):
                    query = (meta.get((module, name)) or {}).get("reformulation") or name
                    calls.append(
                        function_call_item(
                            "search_task_references",
                            json.dumps({"task_id": task_id, "query": query}),
                            call_id=f"s{task_id}",
                            item_id=f"fc_s{task_id}",
                        )
                    )
                output = calls
            else:
                derive = []
                if n == 2:
                    for item in kwargs["input"]:
                        result = json.loads(item["output"])
                        ids = [r["source_id"] for r in result.get("references", []) if r["derivable"]][:3]
                        if ids:
                            derive.append(
                                function_call_item(
                                    "derive_task_hours",
                                    json.dumps({"task_id": result["task_id"], "source_ids": ids}),
                                    call_id=f"d{result['task_id']}",
                                    item_id=f"fc_d{result['task_id']}",
                                )
                            )
                output = derive or [message_item("Derived what had comparable references; the rest stays unresolved.")]
            return make_response(output, response_id=f"resp_{n}", input_tokens=1500, output_tokens=400)

    return Policy()


async def run(scenario: str, **limits) -> tuple[dict, bool]:
    from build_task_corpus import generate_corpus

    from app.domain.task_recovery import TaskRecoveryConductor
    from app.foundation.llm.responses import ResponsesClient
    from app.generation.rag.task_hours import TaskHoursEstimator
    from tests._task_recovery import AUTH, settings

    modules, meta = load_scenario(scenario)
    retriever = LexicalSimRetriever(generate_corpus())
    cfg = settings(**limits)
    fake = policy_client(meta)
    estimator = TaskHoursEstimator(cfg, retriever)
    conductor = TaskRecoveryConductor(cfg, estimator, retriever, ResponsesClient(cfg, client=fake))
    initial = await TaskHoursEstimator(cfg, LexicalSimRetriever(generate_corpus())).estimate_all(modules)
    outcome = await conductor.recover(modules, authorization=AUTH)

    rows, flat = [], [(m.name, t) for m in modules for t in m.tasks]
    for (module, task), before, after in zip(flat, initial.tasks, outcome.result.tasks, strict=True):
        info = meta.get((module, task.name), {})
        rows.append(
            {
                "module": module,
                "task": task.name,
                "stratum": info.get("stratum"),
                "before": {
                    "has_match": before.has_match,
                    "hours": before.estimated_hours,
                    "reliability": before.reliability,
                },
                "after": {
                    "has_match": after.has_match,
                    "hours": after.estimated_hours,
                    "reliability": after.reliability,
                },
                "candidate": not before.has_match,
                "recovered": (not before.has_match) and after.has_match,
                "references": [n.source_id for n in after.neighbors]
                if (not before.has_match and after.has_match)
                else [],
            }
        )
    ev = outcome.evidence
    checks = {
        "same_task_count_and_order": [(r["module"], r["task"]) for r in rows] == [(m, t.name) for m, t in flat],
        "grounded_tasks_untouched": all(
            a == b for b, a in zip(initial.tasks, outcome.result.tasks, strict=True) if b.has_match
        ),
        "only_candidates_changed": all(r["candidate"] or r["before"] == r["after"] for r in rows),
        "recovered_have_hours_and_references": all(
            r["after"]["hours"] and r["references"] for r in rows if r["recovered"]
        ),
        "recovery_only_historical_task": all(c["chunk_types"] == ["historical_task"] for c in retriever.calls),
        "agent_not_called_without_candidates": ev.agent_invoked or not any(r["candidate"] for r in rows),
        "status_consistent": (ev.status == "applied") == ev.applied and (ev.accepted_recoveries == () or ev.applied),
    }
    report = {
        "evidence_levels": {
            "simulated": "retrieval distances (lexical overlap), the agent policy and token usage",
            "structural": checks,
            "semantic": "NOT evaluated",
        },
        "scenario": scenario,
        "transcript": {
            "path": str(TRANSCRIPT.relative_to(ROOT)),
            "sha256": hashlib.sha256(TRANSCRIPT.read_bytes()).hexdigest(),
        },
        "candidates": [
            {"module": r["module"], "task": r["task"], "stratum": r["stratum"]} for r in rows if r["candidate"]
        ],
        "tasks": rows,
        "recovery": {
            "status": ev.status,
            "stopped_reason": ev.stopped_reason,
            "error_kind": ev.error_kind,
            "applied": ev.applied,
            "computed": list(ev.computed_derivations),
            "accepted": list(ev.accepted_recoveries),
            "usage": ev.usage,
            "model": ev.model,
            "store": ev.store,
        },
        "trace": ev.trace.to_dict() if ev.trace else None,
    }
    return report, all(checks.values()) and checks["same_task_count_and_order"]


def summarize(report: dict) -> None:
    rows = report["tasks"]
    print(f"scenario={report['scenario']} tasks={len(rows)} candidates={len(report['candidates'])}")
    for stratum in sorted({r["stratum"] for r in rows if r["stratum"]}):
        group = [r for r in rows if r["stratum"] == stratum]
        print(
            f"  stratum {stratum}: {len(group)} tasks, initially unmatched {sum(r['candidate'] for r in group)}, "
            f"recovered {sum(r['recovered'] for r in group)}"
        )
    rec = report["recovery"]
    print(f"  recovery: status={rec['status']} stopped_reason={rec['stopped_reason']} accepted={rec['accepted']}")
    print(f"  usage (SIMULATED): {rec['usage']}")
    for row in rows:
        mark = "RECOVERED" if row["recovered"] else ("unresolved" if row["candidate"] else "grounded")
        print(f"    [{mark:10s}] {row['module']} / {row['task']} -> {row['after']['hours']}")


def main(argv: list[str] | None = None, *, real_deps=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--stub", action="store_true", help="offline run with simulated retrieval and agent")
    parser.add_argument("--real", action="store_true", help="real run: gated by the owner's authorization file")
    parser.add_argument("--scenario", choices=sorted(SCENARIOS), default="aligned")
    parser.add_argument("--max-tool-calls", type=int, help="override AGENT_MAX_TOOL_CALLS (1-30) for this offline run")
    parser.add_argument("--max-iterations", type=int, help="override AGENT_MAX_ITERATIONS (1-30) for this offline run")
    parser.add_argument("--out", help="write the full report (JSON)")
    parser.add_argument(
        "--authorization", help="real mode: JSON file with the economic, ingestion and storage sections"
    )
    parser.add_argument("--manifest", help="real mode: evidence file, written before the first operation")
    parser.add_argument("--project", default="", help="real mode: isolated Compose project (must be demo-s12r-i16)")
    parser.add_argument(
        "--api", default="http://estimador-cag:8000", help="real mode: API used for the isolated ingestion"
    )
    parser.add_argument(
        "--skip-ingest", action="store_true", help="real mode: corpus already indexed in the isolated project"
    )
    args = parser.parse_args(argv)
    if args.real and args.stub:
        print("Refused: --real and --stub are mutually exclusive.", file=sys.stderr)
        return 2
    if args.real:
        if not args.manifest:
            print(
                "Refused: --real needs --manifest (evidence is written before the first operation) and the owner's "
                "explicit economic authorization (--authorization).",
                file=sys.stderr,
            )
            return 2
        from task_recovery_real import RealDeps, real_run

        deps = real_deps if real_deps is not None else RealDeps.production(api_base=args.api)
        return asyncio.run(
            real_run(
                scenario=args.scenario,
                authorization_path=Path(args.authorization) if args.authorization else None,
                manifest_path=Path(args.manifest),
                project=args.project,
                skip_ingest=args.skip_ingest,
                deps=deps,
            )
        )
    if not args.stub:
        print(
            "Refused: real runs make billable provider calls and need the owner's explicit economic authorization "
            "(--real with --authorization); the offline run needs --stub.",
            file=sys.stderr,
        )
        return 2
    if hashlib.sha256(TRANSCRIPT.read_bytes()).hexdigest() != TRANSCRIPT_SHA256:
        print("ACCEPTANCE: FAIL (the academic transcript does not match its recorded SHA-256)", file=sys.stderr)
        return 1
    limits = {
        key: value
        for key, value in (("agent_max_tool_calls", args.max_tool_calls), ("agent_max_iterations", args.max_iterations))
        if value is not None
    }
    report, ok = asyncio.run(run(args.scenario, **limits))
    summarize(report)
    if args.out:
        Path(args.out).write_text(json.dumps(report, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    print("ACCEPTANCE: PASS" if ok else "ACCEPTANCE: FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
