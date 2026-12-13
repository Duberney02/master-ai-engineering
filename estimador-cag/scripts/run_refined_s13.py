#!/usr/bin/env python3
"""Runner académico offline de Session 13 – Refined (B04). NO hace ninguna llamada a proveedores ni a PostgreSQL.

Recorre START → Gate 1 → RESUME → Gate 2 → RESUME → END en un único hilo con `MemorySaver` y autoaprueba los dos gates
(Gate 1 acepta la estructura propuesta; Gate 2 valida y solicita propuesta). Exige `--memory` (el checkpointer
PostgreSQL corresponde a B05) y `--stub`; sin ellos se niega (código 2). Todas las operaciones externas son SIMULADAS:

* LLM de clasificación, análisis y propuesta: un generador guionizado que responde con el contrato JSON de cada
  plantilla real (`refined_classification`, `refined_analysis`, `refined_proposal`); análisis y propuesta solo
  devuelven referencias tipadas y el código renderiza cifras, alcance y referencias;
* estructura: el escenario explícito del arnés S12 (`--scenario aligned`, por defecto, con estratos fundamentado,
  recuperable y sin cobertura; o `meridiano`), datos de entrada no generados. La transcripción MERIDIANO solo alimenta
  la clasificación simulada;
* retrieval: ranking LÉXICO determinista sobre el corpus sintético `historical_task` (arnés S12, semilla 90);
* Recovery Agent: política guionizada sobre el SDK de Responses simulado, en continuación local (`store=False`,
  razonamiento cifrado opaco, sin `previous_response_id`). El destino es un ID FICTICIO registrado solo durante la
  ejecución con soporte positivo de continuación local (A01-R2 H04): ningún modelo real queda acreditado.

La salida acredita contratos de ingeniería (traspasos, gates, ramas, recuperación, informe, propuesta, mismo hilo,
límite finito de recursión), NO la calidad semántica de ningún modelo ni del retrieval real.

    docker compose -f docker-compose.verify.yml -p verify-<nombre> run --rm --entrypoint python api-test \\
        scripts/run_refined_s13.py --memory --stub [--scenario aligned|meridiano] [--out /tmp/refined-s13.json]

Imprime `ACCEPTANCE: PASS` (código 0) o `ACCEPTANCE: FAIL` (código 1).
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
WORKFLOW_ID = "5b0c1d7e-13aa-4f1e-9c51-3e0d5a0f13b4"
_TASK_LINE = re.compile(r"- id: (t\d+)\n  module: (.*)\n  task: (.*)\n", re.MULTILINE)


def _between(text: str, tag: str) -> str:
    return text.split(f"<{tag}>", 1)[1].split(f"</{tag}>", 1)[0].strip()


class StubGenerator:
    """Generador SIMULADO (firma de `generate_from_messages`): una respuesta JSON por plantilla Refined."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def __call__(self, messages, accept=None, **options):
        from app.foundation.llm.wrapper import Completion

        system, user = messages[0]["content"], messages[-1]["content"]
        if "<report>" in user:
            kind, payload = "analysis", self._analysis(json.loads(_between(user, "report")))
        elif "<basis>" in user:
            kind, payload = "proposal", self._proposal(json.loads(_between(user, "basis")))
        elif "<transcript>" in user and "complexity" in system:
            kind = "classification"
            payload = {
                "complexity": "high",
                "brief": {
                    "function": "Agricultural cooperative platform: agronomic backend, field app and member portal",
                    "technologies": [],
                    "sector": "agriculture",
                    "scale": "medium",
                    "country": "Spain",
                    "regulations": [],
                    "constraints": [],
                },
            }
        else:
            raise AssertionError("unexpected prompt for the stub generator")
        self.calls.append(kind)
        return Completion(text=json.dumps(payload), model="stub", provider="stub", input_tokens=500, output_tokens=200)

    @staticmethod
    def _analysis(report: dict) -> dict:
        action = {"no_match": "add_manual_estimate", "contradiction": "review_references"}
        return {
            "weak_point_notes": [
                {
                    "position": point["position"],
                    "signal": signal,
                    "action": action.get(signal, "seek_more_evidence"),
                    "priority": "high" if signal == "no_match" else "medium",
                }
                for point in report["weak_points"]
                for signal in point["signals"]
            ]
        }

    @staticmethod
    def _proposal(basis: dict) -> dict:
        assumptions = ["scope_limited_to_lines"]
        if basis["unestimated_count"]:
            assumptions.append("unestimated_excluded")
        return {
            "line_notes": [
                {"position": line["position"], "emphasis": "pending_estimate"}
                for line in basis["lines"]
                if line["hours"] is None
            ],
            "assumptions": assumptions,
        }


def recovery_policy(meta):
    """Recovery Agent SIMULADO en continuación local: busca cada tarea seleccionada, deriva y termina."""
    from tests._agent_fakes import FakeResponsesClient, function_call_item, make_response, message_item

    class Policy(FakeResponsesClient):
        async def create(self, **kwargs):
            self.requests.append(kwargs)
            n = len(self.requests)
            reasoning = {"type": "reasoning", "id": f"rs_{n}", "summary": [], "encrypted_content": f"opaque-{n}"}
            output: list[dict] = []
            if n == 1:
                for task_id, module, name in _TASK_LINE.findall(kwargs["input"][0]["content"]):
                    query = (meta.get((module, name)) or {}).get("reformulation") or name
                    output.append(
                        function_call_item(
                            "search_task_references",
                            json.dumps({"task_id": task_id, "query": query}),
                            call_id=f"s{task_id}",
                            item_id=f"fc_s{task_id}",
                        )
                    )
            elif n == 2:
                for item in kwargs["input"]:
                    if item.get("type") != "function_call_output":
                        continue
                    result = json.loads(item["output"])
                    ids = [r["source_id"] for r in result.get("references", []) if r["derivable"]][:3]
                    if ids:
                        output.append(
                            function_call_item(
                                "derive_task_hours",
                                json.dumps({"task_id": result["task_id"], "source_ids": ids}),
                                call_id=f"d{result['task_id']}",
                                item_id=f"fc_d{result['task_id']}",
                            )
                        )
            if not output:
                output = [message_item("Derived what had comparable references; the rest stays unresolved.")]
            return make_response([reasoning, *output], response_id=f"resp_{n}", input_tokens=1500, output_tokens=400)

    return Policy()


async def run(scenario: str = "aligned") -> tuple[dict, bool]:
    from tests._task_recovery import registered_local_destination

    with registered_local_destination():  # destino ficticio, solo dentro de esta ejecución simulada
        return await _run(scenario)


async def _run(scenario: str) -> tuple[dict, bool]:
    from build_task_corpus import generate_corpus
    from langgraph.checkpoint.memory import MemorySaver
    from run_task_recovery_s12 import LexicalSimRetriever, load_scenario

    from app.domain.refined.analysis import build_reliability_report, make_analysis_step
    from app.domain.refined.classification import EffortMap, make_classify_step
    from app.domain.refined.graph import (
        FINAL_GATE,
        REFINED_RECURSION_LIMIT,
        STRUCTURE_GATE,
        RefinedDeps,
        _review_rows,
        build_refined_graph,
        initial_state,
        pending_gate,
        resume_gate,
        run_config,
    )
    from app.domain.refined.proposal import (
        InMemoryProposalStore,
        ProposalBasis,
        ProposalNarrative,
        ProposalService,
        make_proposal_step,
        render_proposal,
    )
    from app.domain.refined.steps import make_estimate_task_step, make_recovery_step, make_resolve_options_step
    from app.domain.task_recovery import TaskRecoveryConductor
    from app.foundation.llm.responses import ResponsesClient
    from app.generation.rag.schemas import StructureModule, StructureResult, StructureTask
    from app.generation.rag.task_hours import TaskHoursEstimator
    from tests._task_recovery import AUTH, local_settings

    modules, meta = load_scenario(scenario)
    structure_result = StructureResult(
        modules=[
            StructureModule(
                name=module.name,
                tasks=[StructureTask(name=task.name, description=task.description) for task in module.tasks],
            )
            for module in modules
        ]
    )
    structure_calls: list[str] = []

    async def structure(query, effort):
        structure_calls.append(effort)
        return structure_result

    cfg = local_settings()
    retriever = LexicalSimRetriever(generate_corpus())
    estimator = TaskHoursEstimator(cfg, retriever)
    branch_calls: list[str] = []
    estimate_step = make_estimate_task_step(estimator)

    async def estimate(task, options):
        branch_calls.append(task.branch_id)
        return await estimate_step(task, options)

    policy = recovery_policy(meta)
    conductor = TaskRecoveryConductor(cfg, estimator, retriever, ResponsesClient(cfg, client=policy))
    generator = StubGenerator()
    store = InMemoryProposalStore()
    deps = RefinedDeps(
        classify=make_classify_step(generator),
        structure=structure,
        resolve_options=make_resolve_options_step(estimator),
        estimate_task=estimate,
        recover=make_recovery_step(conductor, AUTH),
        analyze=make_analysis_step(generator),
        proposal=ProposalService(enabled=True, generate=make_proposal_step(generator), store=store),
        effort_map=EffortMap(),
    )
    graph = build_refined_graph(MemorySaver(), deps)
    config = run_config(WORKFLOW_ID)
    transcript = TRANSCRIPT.read_text(encoding="utf-8")

    gates: list[dict] = []
    await graph.ainvoke(initial_state(WORKFLOW_ID, transcript), config)
    gates.append(await pending_gate(graph, config))
    await resume_gate(
        graph, config, gate=STRUCTURE_GATE, revision=0, decision={"gate": STRUCTURE_GATE, "action": "approve"}
    )
    gates.append(await pending_gate(graph, config))
    await resume_gate(
        graph,
        config,
        gate=FINAL_GATE,
        revision=1,
        decision={"gate": FINAL_GATE, "validated": True, "want_proposal": True},
    )
    snapshot = await graph.aget_state(config)
    state = snapshot.values
    rows = _review_rows(state)
    approved = state.get("approved_tasks") or []
    proposal = (state.get("proposal") or {}).get("proposal") or {}
    basis = proposal.get("basis") or {}
    metrics = state.get("review_metrics") or {}
    recovery_requests = policy.requests

    checks = {
        "end_reached": snapshot.next == () and not snapshot.interrupts,
        "same_thread": snapshot.config["configurable"]["thread_id"] == WORKFLOW_ID
        and state["workflow_id"] == WORKFLOW_ID,
        "two_gates_in_order": gates == [{"gate": STRUCTURE_GATE, "revision": 0}, {"gate": FINAL_GATE, "revision": 1}],
        "two_decisions_consumed": bool(state.get("structure_decision"))
        and bool(state.get("final_decision"))
        and state["revision"] == 2,
        "finite_recursion_limit": isinstance(config["recursion_limit"], int)
        and 0 < config["recursion_limit"] == REFINED_RECURSION_LIMIT,
        "one_classification_one_structure": generator.calls.count("classification") == 1 and len(structure_calls) == 1,
        "one_branch_per_approved_task": len(branch_calls) == len(approved) == len(set(branch_calls)) > 0,
        "recovery_local_continuation": all(
            r.get("store") is False and "previous_response_id" not in r for r in recovery_requests
        ),
        "report_is_deterministic": state.get("reliability_report")
        == build_reliability_report(rows, revision=state["revision"]).model_dump(mode="json"),
        "analysis_accepted_or_not_needed": (state.get("analysis") or {}).get("status") in {"accepted", "not_needed"},
        "validated": state["execution_status"] == "completed" and state["outcome"] == "validated",
        "one_proposal_for_the_revision": generator.calls.count("proposal") == 1
        and (state.get("proposal") or {}).get("status") == "completed"
        and basis.get("revision") == state["revision"],
        "proposal_matches_revision": [(line["module"], line["task"], line["hours"]) for line in basis.get("lines", [])]
        == [(row.module, row.task, row.effective_hours) for row in rows]
        and basis.get("total_hours") == metrics.get("total_hours"),
        "proposal_document_rendered_from_basis": bool(proposal)
        and proposal.get("document")
        == render_proposal(
            ProposalNarrative.model_validate(proposal["narrative"]), ProposalBasis.model_validate(basis)
        ).model_dump(mode="json"),
    }
    report = {
        "evidence_levels": {
            "simulated": "LLM (classification, analysis, proposal), structure, lexical retrieval, recovery agent",
            "structural": checks,
            "semantic": "NOT evaluated",
        },
        "workflow_id": WORKFLOW_ID,
        "scenario": scenario,
        "transcript": {
            "path": str(TRANSCRIPT.relative_to(ROOT)),
            "sha256": hashlib.sha256(TRANSCRIPT.read_bytes()).hexdigest(),
        },
        "gates": gates,
        "recursion_limit": config["recursion_limit"],
        "branches": len(branch_calls),
        "recovery": state.get("recovery"),
        "recovery_requests": len(recovery_requests),
        "metrics": metrics,
        "weak_points": len((state.get("reliability_report") or {}).get("weak_points", [])),
        "analysis": (state.get("analysis") or {}).get("status"),
        "proposal": {
            "status": (state.get("proposal") or {}).get("status"),
            "basis_sha256": proposal.get("basis_sha256"),
        },
        "llm_calls": generator.calls,
    }
    return report, all(checks.values())


def summarize(report: dict) -> None:
    metrics = report["metrics"]
    print(
        f"scenario={report['scenario']} workflow={report['workflow_id']} gates={[g['gate'] for g in report['gates']]}"
    )
    print(f"  branches={report['branches']} recursion_limit={report['recursion_limit']}")
    print(f"  recovery={report['recovery']} requests={report['recovery_requests']}")
    print(
        f"  tasks={metrics.get('task_count')} backed_ratio={metrics.get('backed_ratio')} "
        f"total_hours={metrics.get('total_hours')} weak_points={report['weak_points']}"
    )
    print(f"  analysis={report['analysis']} proposal={report['proposal']['status']} llm_calls={report['llm_calls']}")
    for name, ok in report["evidence_levels"]["structural"].items():
        print(f"    [{'ok' if ok else 'FAIL':4s}] {name}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--memory", action="store_true", help="checkpointer en memoria (MemorySaver)")
    parser.add_argument("--stub", action="store_true", help="todas las operaciones externas simuladas")
    parser.add_argument("--scenario", choices=("aligned", "meridiano"), default="aligned")
    parser.add_argument("--out", help="escribe el informe completo (JSON)")
    args = parser.parse_args(argv)
    if not (args.memory and args.stub):
        print(
            "Refused: this runner only supports --memory --stub (offline, no providers, no PostgreSQL). Persistent "
            "and real runs belong to later blocks and need their own authorization.",
            file=sys.stderr,
        )
        return 2
    if hashlib.sha256(TRANSCRIPT.read_bytes()).hexdigest() != TRANSCRIPT_SHA256:
        print("ACCEPTANCE: FAIL (the academic transcript does not match its recorded SHA-256)", file=sys.stderr)
        return 1
    report, ok = asyncio.run(run(args.scenario))
    summarize(report)
    if args.out:
        Path(args.out).write_text(json.dumps(report, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    print("ACCEPTANCE: PASS" if ok else "ACCEPTANCE: FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
