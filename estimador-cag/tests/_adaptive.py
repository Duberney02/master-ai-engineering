"""Offline doubles for the adaptive conductor (Session 12, group 8).

Everything external is a fake: the classifier answers from a script, the agent runs over `FakeResponsesClient` and an
in-memory searcher, RAG runs over `FakeRetriever` and a scripted generator. Nothing here proves semantic quality: the
tests check engineering contracts (routing, cache, deadline, cancellation, quality propagation, contracts).
"""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager

from app.config import Settings
from app.domain.adaptive_estimation import AdaptiveEstimationConductor
from app.foundation.llm.responses import ResponsesClient
from app.foundation.llm.wrapper import Completion
from app.generation.agentic.complexity_router import ComplexityRouter
from app.generation.agentic.component_manifest import ComponentManifest
from app.generation.agentic.estimation_agent import EstimationAgent, StatefulAuthorization
from app.generation.rag.estimator import GroundedEstimator
from app.generation.rag.idempotency import IdempotencyStore
from tests._agent_fakes import FakeResponsesClient
from tests._agent_scope import (
    ANALYTICS,
    ANALYTICS_REFS,
    BACKEND,
    BACKEND_REFS,
    FULL,
    MOBILE,
    SAP,
    Searcher,
    manifest_of,
    ref,
    standard_script,
)
from tests._grounded import BRIEF, FakeRetriever, ScriptedGenerator, estimate_payload

PRICES = {"gpt-5": {"input": 1.25, "cached_input": 0.125, "output": 10.0}}
AUTH = StatefulAuthorization("synthetic", "owner-authorization-test")
# Long enough for the eligibility window (>= 100 characters) and it never carries labels or expected components.
TRANSCRIPT = (
    "Customer meeting: we need a business backend for orders, an integration with the SAP ERP, a mobile application "
    "for couriers and an analytics dashboard for the management team, all described in detail below."
)
SIMPLE_TRANSCRIPT = (
    "Customer meeting: we need a single authentication service with OAuth login and session handling for our "
    "existing portal. Nothing else is in scope for this first quote."
)
NO_SCOPE_TRANSCRIPT = (
    "Customer meeting: we talked about the weather, the football results and some day we might do something with "
    "computers, but nobody described any deliverable at all during the call."
)


def settings(**kw) -> Settings:
    base = {
        "adaptive_estimation_enabled": True,
        "complexity_classifier_model": "cls-model",
        "agent_model": "gpt-5",
        "model_prices": PRICES,
        "projection_hourly_rate_eur": 60,
        "projection_fte": 1,
        "projection_hours_per_week_per_fte": 40,
        "moderation_enabled": False,
    }
    return Settings(llm_provider="openai", openai_api_key="sk-test", _env_file=None, **{**base, **kw})


def classification(
    manifest: ComponentManifest | None, *, independent: int | None = None, retrieval=False, **kw
) -> dict:
    """The classifier's JSON answer for a manifest (`None` = legitimate absence of scope)."""
    if manifest is None:
        body = {
            "scope_status": "none",
            "components": [],
            "independent_component_count": 0,
            "external_integrations": [],
            "dependencies": [],
            "needs_differentiated_retrieval": False,
            "scope_uncertainty": "high",
            "rationale": "No deliverable is described.",
        }
    else:
        count = len(manifest.components) if independent is None else independent
        body = {
            "scope_status": "estimable",
            "components": [{"id": c.id, "name": c.name, "description": c.description} for c in manifest.components],
            "independent_component_count": count,
            "external_integrations": [],
            "dependencies": [],
            "needs_differentiated_retrieval": retrieval,
            "scope_uncertainty": "low",
            "rationale": "Scripted classification.",
        }
    body.update(kw)
    return body


SIMPLE = manifest_of(BACKEND)
COMPLEX_CLASSIFICATION = classification(FULL)
SIMPLE_CLASSIFICATION = classification(SIMPLE, independent=1)

ALL_REFS = {
    BACKEND: BACKEND_REFS,
    SAP: [ref(10, 400, "SAP connector"), ref(11, 600, "IDoc gateway")],
    MOBILE: [ref(20, 300, "Courier app"), ref(21, 500, "Customer app")],
    ANALYTICS: [*ANALYTICS_REFS, ref(4, 80, "KPI panel")],
}
PARTIAL_REFS = {k: v for k, v in ALL_REFS.items() if k != SAP}


class ClassifierGenerator:
    """Scripted classifier: each call returns a dict/str or raises; usage and cost are reported on the completion."""

    def __init__(self, *outcomes, delay: float = 0.0):
        self.outcomes = list(outcomes)
        self.delay = delay
        self.calls: list[dict] = []

    async def __call__(self, messages, accept=None, **options) -> Completion:
        self.calls.append({"messages": messages, **options})
        if self.delay:
            await asyncio.sleep(self.delay)
        outcome = self.outcomes.pop(0) if len(self.outcomes) > 1 else self.outcomes[0]
        if isinstance(outcome, BaseException):
            raise outcome
        text = outcome if isinstance(outcome, str) else json.dumps(outcome)
        return Completion(
            text=text, model="cls-model", provider="openai", input_tokens=400, output_tokens=150, request_cost_usd=0.001
        )


class NeverGenerator:
    """Blocks forever, to test cancellation and deadlines."""

    def __init__(self):
        self.calls = 0

    async def __call__(self, messages, accept=None, **options) -> Completion:
        self.calls += 1
        await asyncio.Event().wait()
        raise AssertionError("unreachable")


class Harness:
    """A conductor wired to fakes plus the spies that the tests inspect."""

    def __init__(
        self,
        classifier,
        *,
        agent_script=None,
        refs=None,
        rag_outcomes=None,
        retriever=None,
        authorization=AUTH,
        idempotency=None,
        cfg: Settings | None = None,
        searcher=None,
        responses_client=None,
        judge=None,
        **settings_kw,
    ):
        self.cfg = cfg or settings(**settings_kw)
        self.classifier = classifier
        self.agent_script = agent_script
        self.refs = refs if refs is not None else ALL_REFS
        self.responses = responses_client
        self.searcher = searcher
        self.retriever = retriever or FakeRetriever()
        # Base generator of RAG and of the validation judge (the classifier has its own).
        self.rag_generator = judge or ScriptedGenerator(*(rag_outcomes or []))
        self.idempotency = idempotency or IdempotencyStore(ttl=60)
        self.agent_runs: list[dict] = []
        self.agent_sessions = 0
        self.rag_instances: list[GroundedEstimator] = []
        self.authorization = authorization
        self.conductor = AdaptiveEstimationConductor(
            self.cfg,
            router=ComplexityRouter(self.cfg, classifier),
            rag_factory=self._rag_factory,
            agent_session=self._agent_session,
            generate=self.rag_generator,
            idempotency=self.idempotency,
            authorization=authorization,
        )

    def _rag_factory(self, generate):
        rag = GroundedEstimator(self.cfg, self.retriever, self.idempotency, generate=generate)
        self.rag_instances.append(rag)
        return rag

    @asynccontextmanager
    async def _agent_session(self):
        self.agent_sessions += 1
        if self.responses is not None:
            fake = self.responses
        else:
            if self.agent_script is None:
                raise AssertionError("the agent must not be called in this test")
            fake = FakeResponsesClient(self.agent_script)
        agent = EstimationAgent(self.cfg, ResponsesClient(self.cfg, client=fake), self.searcher or Searcher(self.refs))
        original = agent.run
        harness = self

        async def spy(transcript, **kw):
            harness.agent_runs.append({"transcript": transcript, **kw})
            return await original(transcript, **kw)

        agent.run = spy
        self.fake_responses = fake
        yield agent

    @property
    def rag_llm_calls(self) -> int:
        return len(self.rag_generator.calls) if hasattr(self.rag_generator, "calls") else 0


def agent_harness(manifest=FULL, refs=None, *, classifier=None, **kw) -> Harness:
    refs = refs if refs is not None else ALL_REFS
    return Harness(
        classifier or ClassifierGenerator(classification(manifest)),
        agent_script=standard_script(refs, manifest),
        refs=refs,
        **kw,
    )


def rag_harness(*, classifier=None, rag_outcomes=None, **kw) -> Harness:
    return Harness(
        classifier or ClassifierGenerator(SIMPLE_CLASSIFICATION),
        rag_outcomes=rag_outcomes if rag_outcomes is not None else [BRIEF, estimate_payload()],
        **kw,
    )


__all__ = [
    "ALL_REFS",
    "AUTH",
    "COMPLEX_CLASSIFICATION",
    "NO_SCOPE_TRANSCRIPT",
    "PARTIAL_REFS",
    "SIMPLE",
    "SIMPLE_CLASSIFICATION",
    "SIMPLE_TRANSCRIPT",
    "TRANSCRIPT",
    "ClassifierGenerator",
    "Harness",
    "NeverGenerator",
    "agent_harness",
    "classification",
    "rag_harness",
    "settings",
]
