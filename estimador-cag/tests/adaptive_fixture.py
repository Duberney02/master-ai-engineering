"""Upstream for the adaptive end-to-end run (Session 12, Phase 9). Tests and verification only.

The REAL FastAPI app (`app.main`) with its real routers, pipeline, session service, guardrails, conductor code and history
(PostgreSQL), behind the real Nginx and Go. Only the external collaborators are doubles: the classifier, the agent's
Responses client, the retrieval and the RAG/CAG generators. Everything it returns is SIMULATED (synthetic references
and numbers): it proves the contract and flow from React's entry point to Python, never semantic quality.

The scenario is picked by a marker in the transcript (`[S-COMPLETE]`, `[S-PARTIAL]`, `[S-NOSCOPE]`, `[S-NOAUTH]`,
`[S-FAIL]`, `[S-SIMPLE]`, `[S-HANG]`; none = complete). `GET /__test/state` reports what really ran; `POST /__test/reset`
clears it and truncates the history.
"""

import asyncio
import os

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.dependencies import get_history, get_pipeline, get_session_estimation_service
from app.domain.adaptive_estimation import AdaptiveEstimationConductor
from app.domain.history import EstimationHistory
from app.domain.pipeline import EstimationPipeline
from app.domain.session_estimation import SessionEstimationService
from app.foundation.llm.wrapper import Completion
from app.main import app
from tests._acb import ScriptedGenerator as CagGenerator
from tests._adaptive import (
    PARTIAL_REFS,
    ClassifierGenerator,
    Harness,
    agent_harness,
    classification,
    rag_harness,
    settings,
)
from tests._agent_fakes import make_response, message_item

cfg = settings()
engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
harnesses: list[Harness] = []
flags = {"classifier_cancelled": False}


class HangingClassifier(ClassifierGenerator):
    async def __call__(self, messages, accept=None, **options):
        self.calls.append({})
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            flags["classifier_cancelled"] = True
            raise
        raise AssertionError("unreachable")


def scenario(transcript: str) -> Harness:
    if "[S-NOSCOPE]" in transcript:
        h = Harness(ClassifierGenerator(classification(None)))
    elif "[S-HANG]" in transcript:
        h = Harness(HangingClassifier({}), agent_script=None)
    elif "[S-PARTIAL]" in transcript:
        h = agent_harness(refs=PARTIAL_REFS)
    elif "[S-NOAUTH]" in transcript:
        h = agent_harness(authorization=None)
    elif "[S-FAIL]" in transcript:
        from tests._adaptive import COMPLEX_CLASSIFICATION

        h = Harness(
            ClassifierGenerator(COMPLEX_CLASSIFICATION),
            agent_script=[make_response([message_item("I give up")], response_id="r1")],
        )
    elif "[S-SIMPLE]" in transcript:
        h = rag_harness()
    else:
        h = agent_harness()
    harnesses.append(h)
    return h


# --- deliberately WRONG behaviours (negative control of the E2E harness). They live ONLY in this test fixture: no operational
# code is changed to simulate them. `e2e.mjs adaptive-control` must see its detectors FAIL on each of them.
async def _faulty(transcript, project, deadline_at):
    from dataclasses import replace

    from app.domain.adaptive_estimation import AdaptiveEstimationError
    from app.domain.schemas import EstimationResult

    if "[F-WRONG]" in transcript:  # a complex scope sent to RAG instead of the agent
        h = rag_harness()
        harnesses.append(h)
        return await h.conductor.run(transcript, project=project, deadline_at=deadline_at)
    if "[F-FALLBACK]" in transcript:  # the forbidden silent fallback: the agent fails and RAG answers instead
        from tests._adaptive import COMPLEX_CLASSIFICATION

        failing = Harness(
            ClassifierGenerator(COMPLEX_CLASSIFICATION),
            agent_script=[make_response([message_item("I give up")], response_id="r1")],
        )
        harnesses.append(failing)
        try:
            return await failing.conductor.run(transcript, project=project, deadline_at=deadline_at)
        except AdaptiveEstimationError:
            fallback = rag_harness()
            harnesses.append(fallback)
            return await fallback.conductor.run(transcript, project=project, deadline_at=deadline_at)
    if "[F-ABSTAIN-VALID]" in transcript:  # an abstention presented as a valid zero-cost estimate
        h = agent_harness(refs=PARTIAL_REFS)
        harnesses.append(h)
        outcome = await h.conductor.run(transcript, project=project, deadline_at=deadline_at)
        fake = EstimationResult(
            summary="Estimación orientativa completa del proyecto.",
            confidence_pct=80,
            phases=[{"name": "Proyecto", "duration_weeks": 1, "cost_eur": 0}],
            total_duration_weeks=1,
            total_cost_eur=0,
        )
        return replace(outcome, result=fake, cacheable=False)
    return None


class MarkerConductor(AdaptiveEstimationConductor):
    """The real conductor, built per request over the scenario's doubles; everything else delegates to a default one."""

    def __init__(self):
        self._default = agent_harness().conductor
        self.__dict__.update({k: v for k, v in self._default.__dict__.items()})

    async def run(self, transcript, *, project, deadline_at=None):
        faulty = await _faulty(transcript, project, deadline_at)
        if faulty is not None:
            return faulty
        return await scenario(transcript).conductor.run(transcript, project=project, deadline_at=deadline_at)


conductor = MarkerConductor()
cag = CagGenerator()  # the conversational CAG path of sessions (later turns, non-default options)
cag_for_pipeline = CagGenerator()
cag_pipeline_calls = {"n": 0}


async def pipeline_cag(system, user):
    """The historical CAG path of `/api/v1/estimate` (ineligible requests)."""
    cag_pipeline_calls["n"] += 1
    completion = await cag_for_pipeline([{"role": "system", "content": system}, {"role": "user", "content": user}])
    return Completion(text=completion.text, model="cag-fixture", provider="openai")


class ExactProbe:
    def __init__(self):
        self.store = {}

    async def get(self, key):
        return self.store.get(key)

    async def set(self, key, value):
        self.store[key] = value


class NoSemantic:
    async def lookup(self, *args, **kwargs):
        return None

    async def store(self, *args, **kwargs):
        return None


exact = ExactProbe()
pipeline = EstimationPipeline(
    cfg, exact_cache=exact, semantic_cache=NoSemantic(), generate=pipeline_cag, adaptive=conductor
)
service = SessionEstimationService(cfg, generate=cag, adaptive=conductor)
history = EstimationHistory(cfg, engine=engine)


@app.post("/__test/reset")
async def reset():
    await history._ensure_schema()
    async with engine.begin() as connection:
        await connection.execute(text("TRUNCATE estimations"))
    harnesses.clear()
    exact.store.clear()
    cag.calls.clear()
    cag_for_pipeline.calls.clear()
    cag_pipeline_calls["n"] = 0
    flags["classifier_cancelled"] = False
    return {"ok": True}


@app.get("/__test/state")
async def state():
    async with engine.connect() as connection:
        rows = (await connection.execute(text("SELECT count(*) FROM estimations"))).scalar_one()
    last_cag_user = ""
    if cag.estimator_calls:
        last_cag_user = " ".join(str(m["content"]) for m in cag.estimator_calls[-1][0])
    return {
        "classifier_calls": sum(len(h.classifier.calls) for h in harnesses),
        "agent_sessions": sum(h.agent_sessions for h in harnesses),
        "rag_llm_calls": sum(h.rag_llm_calls for h in harnesses),
        "retrieval_calls": sum(len(h.retriever.calls) for h in harnesses),
        "cag_session_calls": len(cag.estimator_calls),
        "cag_pipeline_calls": cag_pipeline_calls["n"],
        "history_rows": rows,
        "classifier_cancelled": flags["classifier_cancelled"],
        "last_cag_turn_has_adaptive_references": "Referencias:" in last_cag_user,
        "exact_cache_entries": len(exact.store),
    }


app.dependency_overrides[get_pipeline] = lambda: pipeline
app.dependency_overrides[get_session_estimation_service] = lambda: service
app.dependency_overrides[get_history] = lambda: history
