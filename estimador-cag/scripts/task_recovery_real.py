"""Real mode of the Selective Agent Task Recovery harness (Session 12 refined, group 9A: preparation only).

Everything here is EXECUTABLE but gated: nothing billable happens unless the owner supplies an authorization file and
every gate passes. Order of operations (any failure stops the run and preserves the evidence in the manifest):

1. frozen scenario (SHA-256) and effective configuration check against the approved profile;
2. preflight of EVERY authorization the planned operations need, before any operation (economic, ingestion, storage);
3. isolation check (the isolated Compose project, never the homelab services);
4. model metadata probe (`models.retrieve`: no inference, no tokens; the model is never substituted);
5. isolated ingestion of the existing synthetic corpus (idempotent), only with the ingestion authorization;
6. the conductor over the frozen `aligned` scenario; the agent only runs with a `StatefulAuthorization`;
7. classification (criteria recorded in the manifest BEFORE the first operation) and reconciliation of the cost ledger.

Economic authorization, ingestion authorization and storage authorization are three distinct sections: none can
stand in for another. The amounts below are the PROPOSED profile; they are not a spending authorization.

No framework, no service and no general economic-governance system: one ledger, one manifest, one JSON file.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import sys
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data" / "task_recovery"
SCENARIO_PATH = DATA / "scenario_corpus_aligned.json"
FROZEN_SCENARIO_SHA256 = "347bcee2dc5e504076d0d28b7583106b8f231a244d6021d5b2ae65208ba0bb0e"

PROJECT = "demo-s12r-i16"
MODEL = "gpt-5"
PLANNED_TOTAL_USD = 0.50
AGENT_CAP_USD = 0.40
# Reserve for everything outside the agent cap: ingestion embeddings and query embeddings.
EMBEDDING_RESERVE_USD = 0.01
MIN_GRANT_USD = round(AGENT_CAP_USD + EMBEDDING_RESERVE_USD, 2)
# Measured offline on the synthetic corpus (seed 90, 60 projects, 1 543 chunks) with tiktoken `cl100k_base`.
INGEST_ESTIMATED_TOKENS = 109_192
INGEST_PROJECTS = 60
CORPUS_SEED = 90
EMBEDDING_PRICE_PER_MILLION_USD = 0.02  # same constant as `chunking/pricing.py`, checked by a test

# Effective configuration the proposal approves (the environment must match exactly).
PROFILE: dict = {
    "agent_model": MODEL,
    "agent_reasoning_effort": "medium",
    "agent_max_iterations": 16,
    "agent_max_tool_calls": 15,
    "agent_max_total_tokens": 100_000,
    "agent_max_output_tokens_per_call": 16_000,
    "agent_call_timeout_seconds": 120,
    "agent_max_seconds": 300,
    "agent_max_cost_usd": AGENT_CAP_USD,
    "synthesis_enabled": False,
    "reranker_enabled": False,
    "retrieval_search_mode": "vector",
    "task_hours_top_k": 5,
    "task_hours_distance_threshold": 0.45,
    "embedding_model": "text-embedding-3-small",
    "embedding_dimensions": 1536,
}
PRICE_PROFILE = {"input": 1.25, "cached_input": 0.125, "output": 10.0}

# Recorded BEFORE any execution (and hashed into the manifest): how the outcome will be classified.
CRITERIA: dict = {
    "task_classes": {
        "grounded_control_ok": "stratum A task grounded by the initial pass: no recovery needed (functional control).",
        "control_unexpected_candidate": "stratum A task that the initial pass did not ground (informational).",
        "recovered_pending_semantic_review": (
            "stratum B task with an accepted derivation; becomes `effective_recovery` only if the owner judges the "
            "cited references comparable, otherwise `semantic_failure`."
        ),
        "abstention": "stratum B task left unresolved: honest abstention, not a failure.",
        "correct_abstention": "stratum C task left unresolved without derivation or invented figures.",
        "semantic_failure": "stratum C task with an accepted derivation (no coverage exists, so it is not comparable).",
        "discarded_by_limits": "candidate whose recovery was discarded because a limit ended the run (atomic D6).",
        "technical_failure": "candidate whose recovery was discarded because of a technical failure.",
    },
    "run_classes": {
        "no_candidates": "the initial pass grounded every task; the agent was not invoked.",
        "applied": "the run ended `completed` and the consolidation was applied (tasks classified individually).",
        "recovery_discarded_by_limits": (
            "max_iterations, max_tool_calls, max_tokens, max_cost, repeated_calls or a global timeout."
        ),
        "technical_failure": (
            "provider error, call timeout, tool error, unknown cost, refusal, incomplete response, inconsistent "
            "consolidation, or an exception."
        ),
    },
    "comparability": (
        "A reference is comparable only if its excerpt describes the same kind of technical deliverable as the task "
        "(same mechanism, not merely shared words) with plausible hours; vocabulary-only overlap is not comparable."
    ),
}
CRITERIA_SHA256 = hashlib.sha256(json.dumps(CRITERIA, sort_keys=True).encode()).hexdigest()
LIMIT_STOPS = {"max_iterations", "max_tool_calls", "max_tokens", "max_cost", "repeated_calls"}

CODE_FILES = (
    "app/domain/task_recovery.py",
    "app/generation/agentic/task_recovery_agent.py",
    "app/generation/agentic/task_recovery_tools.py",
    "app/foundation/prompts/task_recovery/v1/system.md",
    "data/task_recovery/scenario_corpus_aligned.json",
    "data/task_recovery/sample_transcript_meridiano.txt",
    "scripts/run_task_recovery_s12.py",
    "scripts/task_recovery_real.py",
)


class RealModeError(Exception):
    """A gate refused the run. `kind` is machine-readable; the message never echoes secrets or values."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind
        self.message = message


# --- authorizations ----------------------------------------------------------------------------------------------


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def _reference(section: dict, problems: list[str]) -> str:
    ref = section.get("reference")
    if not isinstance(ref, str) or not ref.strip() or len(ref) > 200:
        problems.append("reference")
        return ""
    return ref.strip()


@dataclass(frozen=True)
class EconomicGrant:
    reference: str
    max_total_usd: float


@dataclass(frozen=True)
class IngestGrant:
    reference: str


@dataclass(frozen=True)
class Authorizations:
    """The three SEPARATE authorizations. A missing or invalid section never falls back to another one."""

    economic: object = None
    ingest: object = None
    storage: object = None

    @classmethod
    def load(cls, path: Path | None) -> Authorizations:
        if path is None or not path.is_file():
            return cls()
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise RealModeError("authorization_invalid", "the authorization file is not valid JSON") from None
        if not isinstance(raw, dict):
            raise RealModeError("authorization_invalid", "the authorization file must be a JSON object")
        return cls(economic=raw.get("economic"), ingest=raw.get("ingest"), storage=raw.get("storage"))

    def require_economic(self) -> EconomicGrant:
        if not isinstance(self.economic, dict):
            raise RealModeError("economic_authorization_missing", "no economic authorization")
        problems: list[str] = []
        ref = _reference(self.economic, problems)
        amount = _number(self.economic.get("max_total_usd"))
        if amount is None or amount < MIN_GRANT_USD:
            problems.append(f"max_total_usd (minimum {MIN_GRANT_USD})")
        if self.economic.get("scenario_sha256") != FROZEN_SCENARIO_SHA256:
            problems.append("scenario_sha256")
        if self.economic.get("model") != MODEL:
            problems.append("model")
        if problems:
            raise RealModeError("economic_authorization_invalid", "invalid fields: " + ", ".join(problems))
        return EconomicGrant(ref, min(amount, PLANNED_TOTAL_USD))

    def require_ingest(self) -> IngestGrant:
        if not isinstance(self.ingest, dict):
            raise RealModeError("ingest_authorization_missing", "no ingestion authorization")
        problems: list[str] = []
        ref = _reference(self.ingest, problems)
        expected = {"compose_project": PROJECT, "corpus": "synthetic-task-corpus", "seed": CORPUS_SEED}
        for key, value in expected.items():
            if self.ingest.get(key) != value or isinstance(self.ingest.get(key), bool):
                problems.append(key)
        if self.ingest.get("projects") != INGEST_PROJECTS:
            problems.append("projects")
        if problems:
            raise RealModeError("ingest_authorization_invalid", "invalid fields: " + ", ".join(problems))
        return IngestGrant(ref)

    def require_storage(self):
        from app.generation.agentic.estimation_agent import StatefulAuthorization

        if not isinstance(self.storage, dict):
            raise RealModeError("storage_authorization_missing", "no storage authorization")
        problems: list[str] = []
        ref = _reference(self.storage, problems)
        if self.storage.get("data_context") != "synthetic":
            problems.append("data_context (only 'synthetic')")
        if problems:
            raise RealModeError("storage_authorization_invalid", "invalid fields: " + ", ".join(problems))
        return StatefulAuthorization("synthetic", ref)


# --- configuration, isolation, scenario ----------------------------------------------------------------------------


def check_profile(settings) -> list[str]:
    """Names of the effective settings that differ from the approved profile (empty = matches)."""
    mismatches = [
        f"{name} (expected {expected!r})" for name, expected in PROFILE.items() if getattr(settings, name) != expected
    ]
    price = settings.model_prices.get(MODEL)
    if price is None or (price.input, price.cached_input, price.output) != (
        PRICE_PROFILE["input"],
        PRICE_PROFILE["cached_input"],
        PRICE_PROFILE["output"],
    ):
        mismatches.append(f"model_prices[{MODEL}] (expected {PRICE_PROFILE})")
    if not settings.openai_api_key:
        mismatches.append("openai_api_key (not configured)")
    return mismatches


def check_isolation(env: Mapping[str, str], project: str) -> None:
    """The run only operates inside the isolated Compose project, never against homelab services."""
    if project != PROJECT or env.get("DEMO_COMPOSE_PROJECT") != PROJECT:
        raise RealModeError(
            "isolation", f"the isolated project must be {PROJECT!r} (--project and DEMO_COMPOSE_PROJECT)"
        )
    database_host = urlparse(env.get("DATABASE_URL", "")).hostname
    if database_host != "postgres":
        raise RealModeError("isolation", "DATABASE_URL must point to the project's own `postgres` service")
    redis_url = env.get("REDIS_URL")
    if redis_url and urlparse(redis_url).hostname != "redis":
        raise RealModeError("isolation", "REDIS_URL must point to the project's own `redis` service")


def scenario_sha256() -> str:
    return hashlib.sha256(SCENARIO_PATH.read_bytes()).hexdigest()


def code_hashes() -> dict[str, str]:
    return {
        name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in CODE_FILES if (ROOT / name).is_file()
    }


# --- ledger, meter, manifest ----------------------------------------------------------------------------------------


@dataclass
class CostLedger:
    """One ledger per run: what each operation cost (measured) or is estimated to cost, against the granted ceiling."""

    ceiling_usd: float
    entries: list[dict] = field(default_factory=list)

    def add(self, operation: str, usd: float, *, tokens: int | None = None, estimated: bool = False) -> None:
        self.entries.append({"operation": operation, "usd": round(usd, 9), "tokens": tokens, "estimated": estimated})

    @property
    def total_usd(self) -> float:
        return round(sum(e["usd"] for e in self.entries), 9)

    @property
    def remaining_usd(self) -> float:
        return round(self.ceiling_usd - self.total_usd, 9)

    @property
    def exceeded(self) -> bool:
        return self.total_usd > self.ceiling_usd


class EmbeddingMeter:
    """Receives the tokens the PROVIDER reports for each query embedding (hook of `OpenAIEmbedder`)."""

    def __init__(self) -> None:
        self.tokens = 0
        self.calls = 0

    def add(self, tokens: int) -> None:
        self.tokens += tokens
        self.calls += 1

    @property
    def usd(self) -> float:
        return self.tokens / 1_000_000 * EMBEDDING_PRICE_PER_MILLION_USD


class Manifest:
    """Evidence file written BEFORE the first operation and rewritten (atomically) after every step, so a failure,
    an abnormal termination or a cancellation always leaves a readable record."""

    def __init__(self, path: Path, base: dict) -> None:
        self.path = path
        self.data = dict(base)
        self.flush()

    def update(self, **values) -> None:
        self.data.update(values)
        self.flush()

    def step(self, name: str, status: str, **detail) -> None:
        self.data.setdefault("steps", []).append({"step": name, "status": status, "at": _now(), **detail})
        self.flush()

    def flush(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(self.data, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
        os.replace(tmp, self.path)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


# --- classification --------------------------------------------------------------------------------------------------


def classify(rows: list[dict], recovery: dict) -> dict:
    """Run and per-task classes from the criteria recorded in `CRITERIA`. Machine classification never decides the
    semantic comparability of a recovery: those tasks stay `recovered_pending_semantic_review` for the owner."""
    if recovery["status"] == "not_needed":
        run_class = "no_candidates"
    elif recovery["applied"]:
        run_class = "applied"
    elif recovery["stopped_reason"] in LIMIT_STOPS or (
        recovery["stopped_reason"] == "timeout" and recovery["error_kind"] == "global_timeout"
    ):
        run_class = "recovery_discarded_by_limits"
    else:
        run_class = "technical_failure"
    tasks = []
    for row in rows:
        if not row["candidate"]:
            cls = "grounded_control_ok" if row["stratum"] == "A" else "not_candidate"
        elif run_class == "recovery_discarded_by_limits":
            cls = "discarded_by_limits"
        elif run_class == "technical_failure":
            cls = "technical_failure"
        elif row["stratum"] == "A":
            cls = "control_unexpected_candidate"
        elif row["stratum"] == "B":
            cls = "recovered_pending_semantic_review" if row["recovered"] else "abstention"
        else:
            cls = "semantic_failure" if row["recovered"] else "correct_abstention"
        tasks.append({"module": row["module"], "task": row["task"], "stratum": row["stratum"], "class": cls})
    return {
        "run_class": run_class,
        "tasks": tasks,
        "owner_review_required": [t["task"] for t in tasks if t["class"] == "recovered_pending_semantic_review"],
    }


# --- dependencies (injected in tests; real in production) ---------------------------------------------------------


@dataclass
class RealDeps:
    settings: object
    env: Mapping[str, str]
    models_retrieve: Callable[[str], Awaitable[dict]]
    ingest: Callable[[], Awaitable[dict]]
    build_conductor: Callable[[object, EmbeddingMeter], object]

    @classmethod
    def production(
        cls,
        *,
        api_base: str,
        settings=None,
        env: Mapping[str, str] | None = None,
        openai_http_client=None,
        ingest_transport=None,
    ) -> RealDeps:
        """Real wiring. Constructing it makes no network call: every operation is a lazy callable."""
        from app.config import get_settings

        settings = settings if settings is not None else get_settings()

        async def models_retrieve(model: str) -> dict:
            from openai import AsyncOpenAI

            client = AsyncOpenAI(
                api_key=settings.openai_api_key, max_retries=0, timeout=30, http_client=openai_http_client
            )
            try:
                found = await client.models.retrieve(model)
            finally:
                await client.close()
            return {"id": found.id, "owned_by": getattr(found, "owned_by", None)}

        async def ingest() -> dict:
            import httpx

            sys.path.insert(0, str(ROOT / "scripts"))
            from build_task_corpus import generate_corpus, ingest_corpus

            corpus = generate_corpus(count=INGEST_PROJECTS, seed=CORPUS_SEED)

            def run() -> tuple[int, int]:
                with httpx.Client(base_url=api_base, timeout=120, transport=ingest_transport) as client:
                    return ingest_corpus(corpus, client)

            created, skipped = await asyncio.to_thread(run)
            return {"created": created, "skipped": skipped, "projects": len(corpus)}

        def build_conductor(run_settings, meter: EmbeddingMeter):
            from app.dependencies import get_rag_session_factory, get_reranker
            from app.domain.task_recovery import TaskRecoveryConductor
            from app.foundation.llm.responses import ResponsesClient
            from app.generation.rag.embedding.embedder import OpenAIEmbedder
            from app.generation.rag.retriever import ChunkRetriever
            from app.generation.rag.task_hours import TaskHoursEstimator

            retriever = ChunkRetriever(
                get_rag_session_factory(),
                OpenAIEmbedder(on_usage=meter.add),
                ef_search=run_settings.hnsw_ef_search,
                reranker=get_reranker(),
                recall_top_k=run_settings.retrieval_recall_top_k,
                rerank_top_n=run_settings.rerank_top_n,
                rrf_k=run_settings.rrf_k,
            )
            estimator = TaskHoursEstimator(run_settings, retriever)
            return TaskRecoveryConductor(run_settings, estimator, retriever, ResponsesClient(run_settings))

        return cls(
            settings=settings,
            env=env if env is not None else os.environ,
            models_retrieve=models_retrieve,
            ingest=ingest,
            build_conductor=build_conductor,
        )


# --- the run -----------------------------------------------------------------------------------------------------


def _rows(modules, meta, evidence) -> list[dict]:
    selected = {(s["module"], s["task"]): s["task_id"] for s in evidence.selected}
    accepted = set(evidence.accepted_recoveries)
    rows = []
    for module in modules:
        for task in module.tasks:
            task_id = selected.get((module.name, task.name))
            info = meta[(module.name, task.name)]
            rows.append(
                {
                    "module": module.name,
                    "task": task.name,
                    "stratum": info.get("stratum"),
                    "candidate": task_id is not None,
                    "recovered": task_id in accepted,
                }
            )
    return rows


async def real_run(
    *,
    scenario: str,
    authorization_path: Path | None,
    manifest_path: Path,
    project: str,
    skip_ingest: bool,
    deps: RealDeps,
) -> int:
    """Exit codes: 0 completed, 1 technical failure, 3 refused by a gate, 4 manifest not writable, 5 budget overrun."""
    base = {
        "run_id": uuid.uuid4().hex,
        "started_at": _now(),
        "status": "started",
        "mode": "real",
        "project": project,
        "scenario": {"name": scenario, "sha256": None, "frozen_sha256": FROZEN_SCENARIO_SHA256},
        "criteria": CRITERIA,
        "criteria_sha256": CRITERIA_SHA256,
        "profile": PROFILE,
        "price_profile": PRICE_PROFILE,
        "planned": {
            "total_usd": PLANNED_TOTAL_USD,
            "agent_cap_usd": AGENT_CAP_USD,
            "reserve_usd": EMBEDDING_RESERVE_USD,
        },
        "code_hashes": code_hashes(),
        "steps": [],
    }
    try:
        manifest = Manifest(manifest_path, base)
    except OSError:
        print("The manifest cannot be written: refusing to run without evidence.", file=sys.stderr)
        return 4
    ledger: CostLedger | None = None
    trace = None
    meter = EmbeddingMeter()
    try:
        # 1. scenario and configuration
        if scenario != "aligned":
            raise RealModeError("scenario_not_allowed", "only the frozen `aligned` scenario can run in real mode")
        actual = scenario_sha256()
        manifest.update(scenario={**base["scenario"], "sha256": actual})
        if actual != FROZEN_SCENARIO_SHA256:
            raise RealModeError("scenario_changed", "the scenario does not match its frozen SHA-256")
        mismatches = check_profile(deps.settings)
        if mismatches:
            raise RealModeError("config_mismatch", "effective configuration differs: " + "; ".join(mismatches))
        manifest.step("config", "ok")
        # 2. authorizations: every one the planned operations need is validated BEFORE any operation
        auth = Authorizations.load(authorization_path)
        grant = auth.require_economic()
        ingest_grant = None if skip_ingest else auth.require_ingest()
        stateful = auth.require_storage()
        manifest.step(
            "authorizations",
            "ok",
            economic={"reference": grant.reference, "max_total_usd": grant.max_total_usd},
            ingest=None if ingest_grant is None else {"reference": ingest_grant.reference},
            storage={"reference": stateful.reference, "data_context": stateful.data_context},
        )
        # 3. isolation
        check_isolation(deps.env, project)
        manifest.step("isolation", "ok", project=project)
        # 4. ledger and effective agent cap
        ledger = CostLedger(ceiling_usd=grant.max_total_usd)
        agent_cap = round(min(deps.settings.agent_max_cost_usd, grant.max_total_usd - EMBEDDING_RESERVE_USD), 6)
        run_settings = deps.settings.model_copy(update={"agent_max_cost_usd": agent_cap})
        manifest.update(effective={"agent_max_cost_usd": agent_cap, "ceiling_usd": ledger.ceiling_usd})
        # 5. model metadata probe (no inference, no tokens); never substitutes the model
        try:
            info = await deps.models_retrieve(MODEL)
        except Exception as exc:  # noqa: BLE001
            raise RealModeError("model_unavailable", f"models.retrieve failed ({type(exc).__name__})") from None
        if info.get("id") != MODEL:
            raise RealModeError("model_unavailable", "the provider returned a different model; no substitution")
        manifest.step("model_probe", "ok", model=info)
        # 6. isolated ingestion of the existing synthetic corpus (idempotent)
        if ingest_grant is not None:
            ingested = await deps.ingest()
            created = ingested.get("created", 0)
            tokens = round(INGEST_ESTIMATED_TOKENS * created / INGEST_PROJECTS)
            ledger.add(
                "ingest_embeddings",
                tokens / 1_000_000 * EMBEDDING_PRICE_PER_MILLION_USD,
                tokens=tokens,
                estimated=True,
            )
            manifest.step("ingest", "ok", result=ingested, estimated_tokens=tokens)
            manifest.update(ledger=ledger.entries)
        # 7. economic gate before the first query embedding and the first `store=True` request
        if ledger.remaining_usd < agent_cap:
            raise RealModeError("budget_exceeded", "the remaining budget cannot cover the agent cap")
        from run_task_recovery_s12 import load_scenario

        from app.generation.agentic.agent_trace import AgentTrace

        modules, meta = load_scenario(scenario)  # only name and description reach the conductor
        conductor = deps.build_conductor(run_settings, meter)
        trace = AgentTrace()

        def persist_initial(initial) -> None:
            # Evidence only, written BEFORE the Recovery Agent starts: the complete initial result (hours, reliability,
            # dispersion, neighbours, has_match, ranges) and which tasks the deterministic pass left unresolved.
            from app.domain.task_recovery import select_candidates

            manifest.update(
                initial_result=initial.model_dump(mode="json"),
                initial_candidates=[
                    {"index": i, "module": initial.tasks[i].module, "task": initial.tasks[i].task}
                    for i in select_candidates(initial)
                ],
            )

        manifest.step("recovery", "started")
        try:
            outcome = await conductor.recover(modules, authorization=stateful, trace=trace, on_initial=persist_initial)
        finally:
            # evidence is preserved whatever happens (failure, limit, cancellation)
            agent_cost = round(sum(s.cost_usd or 0.0 for s in trace.steps), 9)
            ledger.add(
                "agent",
                agent_cost,
                tokens=sum(
                    (s.usage or {}).get("input_tokens", 0) + (s.usage or {}).get("output_tokens", 0)
                    for s in trace.steps
                ),
            )
            ledger.add("query_embeddings", meter.usd, tokens=meter.tokens)
            manifest.update(ledger=ledger.entries, trace=trace.to_dict())
        evidence = outcome.evidence
        manifest.update(final_result=outcome.result.model_dump(mode="json"))  # complete final result (== initial if D6)
        rows = _rows(modules, meta, evidence)
        recovery = {
            "status": evidence.status,
            "stopped_reason": evidence.stopped_reason,
            "error_kind": evidence.error_kind,
            "applied": evidence.applied,
            "computed": list(evidence.computed_derivations),
            "accepted": list(evidence.accepted_recoveries),
            "usage": evidence.usage,
            "model": evidence.model,
            "store": evidence.store,
        }
        classification = classify(rows, recovery)
        overrun = ledger.exceeded
        manifest.update(
            status="completed",
            finished_at=_now(),
            recovery=recovery,
            tasks=rows,
            classification=classification,
            ledger=ledger.entries,
            totals={
                "usd": ledger.total_usd,
                "ceiling_usd": ledger.ceiling_usd,
                "budget_overrun": overrun,
                "includes_estimates": any(e["estimated"] for e in ledger.entries),
            },
        )
        if overrun:
            return 5
        return 1 if classification["run_class"] == "technical_failure" else 0
    except RealModeError as exc:
        manifest.update(status="aborted", finished_at=_now(), abort={"kind": exc.kind, "message": exc.message})
        print(f"Refused by a gate ({exc.kind}): {exc.message}", file=sys.stderr)
        return 3
    except asyncio.CancelledError:
        manifest.update(status="cancelled", finished_at=_now())
        raise
    except Exception as exc:  # noqa: BLE001  (the manifest keeps the kind, never the message)
        manifest.update(status="failed", finished_at=_now(), error={"type": type(exc).__name__})
        print(f"Run failed ({type(exc).__name__}); evidence preserved in the manifest.", file=sys.stderr)
        return 1
