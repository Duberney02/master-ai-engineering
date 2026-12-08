"""Offline doubles of the LangGraph workflow (Session 13). Fakes check engineering contracts, not semantic quality."""

from __future__ import annotations

import json

from langgraph.checkpoint.memory import InMemorySaver

from app.config import ModelPrice
from app.domain.adaptive_estimation import AdaptiveEstimationConductor
from app.domain.graph import GraphDeps, LangGraphEstimationEngine, build_graph
from app.foundation.llm.attempt import current_attempt
from app.foundation.llm.wrapper import Completion
from app.generation.agentic.complexity_router import ComplexityRouter
from app.generation.rag.estimator import GroundedEstimator
from app.generation.rag.idempotency import IdempotencyStore
from tests._adaptive import (
    ALL_REFS,
    AUTH,
    COMPLEX_CLASSIFICATION,
    TRANSCRIPT,
    ClassifierGenerator,
    settings,
)
from tests._agent_scope import FULL, Searcher
from tests._grounded import FakeRetriever, ScriptedGenerator

__all__ = ["GraphHarness", "SelectionGenerator", "TRANSCRIPT", "FULL", "ALL_REFS"]


class SelectionGenerator:
    """Scripted selector: answers with the ids it is told to (or with everything it was offered)."""

    def __init__(
        self,
        by_component: dict[str, list[int]] | None = None,
        *,
        summary: str = "Selected.",
        cost: float | None = 0.001,
        input_tokens: int = 300,
        invalid_first: bool = False,
    ):
        self.by_component = by_component
        self.summary = summary
        self.cost = cost
        self.input_tokens = input_tokens
        self.invalid_first = invalid_first
        self.calls: list[list[dict]] = []
        self.options: list[dict] = []

    async def __call__(self, messages, accept=None, **options) -> Completion:
        self.calls.append(messages)
        self.options.append(options)
        model = options.get("model", "gpt-4o-mini")
        if (observer := current_attempt.get()) is not None:
            observer.sending("openai", model)
            if self.cost is not None:
                observer.observed(model, self.input_tokens, 80)
        if self.invalid_first and len(self.calls) == 1:
            return Completion(
                text="not json",
                model=model,
                provider="openai",
                input_tokens=self.input_tokens,
                output_tokens=80,
                request_cost_usd=self.cost,
            )
        offered = json.loads(messages[1]["content"].split("<components>\n", 1)[1].rsplit("\n</components>", 1)[0])
        chosen = (
            self.by_component
            if self.by_component is not None
            else {c["name"]: [r["id"] for r in c["candidate_references"]] for c in offered}
        )
        body = {"components": [{"name": n, "source_ids": ids} for n, ids in chosen.items()], "summary": self.summary}
        return Completion(
            text=json.dumps(body),
            model=model,
            provider="openai",
            input_tokens=self.input_tokens,
            output_tokens=80,
            request_cost_usd=self.cost,
        )


class GraphHarness:
    def __init__(self, *, refs=None, classifier=None, selector=None, checkpointer=None, **settings_kw):
        base = {
            "langgraph_orchestration_enabled": True,
            "database_url": "postgresql+asyncpg://u:p@localhost/db",
            "adaptive_stateful_data_context": "synthetic",
            "adaptive_stateful_authorization_reference": "owner-authorization-test",
            "model_prices": {"gpt-4o-mini": ModelPrice(input=0.25, output=2.0)},
        }
        self.cfg = settings(**{**base, **settings_kw})
        self.classifier = classifier or ClassifierGenerator(COMPLEX_CLASSIFICATION)
        self.selector = selector or SelectionGenerator()
        self.searcher_calls: list[str] = []
        self.generate_options: list[dict] = []
        self.refs = refs if refs is not None else ALL_REFS
        inner = Searcher(self.refs)
        outer = self

        class SpySearcher:
            async def search(self, spec):
                outer.searcher_calls.append(spec.component_name)
                return await inner.search(spec)

        self.saver = checkpointer or InMemorySaver()
        self.graph = build_graph(
            self.saver,
            GraphDeps(searcher=SpySearcher()),
        )
        self.engine = LangGraphEstimationEngine(self.graph)
        self.rag_generator = ScriptedGenerator()
        self.idempotency = IdempotencyStore(ttl=60)
        retriever = FakeRetriever()

        def rag_factory(generate):
            return GroundedEstimator(self.cfg, retriever, self.idempotency, generate=generate)

        self.conductor = AdaptiveEstimationConductor(
            self.cfg,
            router=ComplexityRouter(self.cfg, self.classifier),
            rag_factory=rag_factory,
            agent_session=self._no_agent,
            generate=self._generate,
            idempotency=self.idempotency,
            authorization=AUTH,
            graph_engine=self.engine,
        )

    def _no_agent(self):
        raise AssertionError("the manual agent must not run with the LangGraph engine")

    async def _generate(self, messages, accept=None, **options):
        # Base generator of the conductor: the selection prompt goes to the selector, anything else (judge) to RAG's.
        self.generate_options.append(options)
        if messages and "select which retrieved historical references" in messages[0]["content"]:
            return await self.selector(messages, accept, **options)
        return await self.rag_generator(messages, accept, **options)
