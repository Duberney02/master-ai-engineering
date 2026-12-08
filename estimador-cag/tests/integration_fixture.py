"""Upstream de integración para Go: rutas FastAPI reales con dependencias simuladas y barreras deterministas (solo pruebas)."""

import asyncio
import os
from contextlib import asynccontextmanager

from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from starlette.responses import StreamingResponse

from app import dependencies
from app.api import estimations
from app.dependencies import get_history, get_pipeline
from app.domain import adaptive_estimation
from app.domain.history import EstimationHistory
from app.domain.pipeline import EstimationPipeline
from app.domain.schemas import EstimationResult
from app.foundation.llm.cache import EstimationCache
from app.foundation.llm.wrapper import Completion
from app.generation.rag.analysis.comparison import ChunkingComparator
from app.main import app, create_app
from tests._adaptive import ALL_REFS
from tests._agent_scope import Searcher as FixtureSearcher
from tests._fakes import openai_settings
from tests._graph import GraphHarness, SelectionGenerator

_ACTIVE = os.environ.get("S13_INTEGRATION_ACTIVE") == "1"
_DB_URL = os.environ["TEST_DATABASE_URL"]
settings = (
    GraphHarness(
        database_url=_DB_URL,
        redis_url=os.environ["REDIS_URL"],
        app_env="production",
        generation_model="gpt-4o-mini",
    ).cfg
    if _ACTIVE
    else openai_settings(moderation_enabled=False)
)
if _ACTIVE:
    app = create_app(settings)
engine = create_async_engine(_DB_URL)
result_cache = EstimationCache(settings)
mode = ""
state = {}
_graph_runtime = None


_original_adaptive_logger = adaptive_estimation.logger


class CaptureAdaptiveLogger:
    def info(self, event, *args, **attrs):
        if event in {"estimate_strategy_completed", "estimate_strategy_failed", "estimate_strategy_cancelled"}:
            state["terminal"].append({
                "event": event,
                "kind": attrs.get("kind"),
                "usage_by_stage": attrs.get("usage_by_stage", {}),
            })
        return _original_adaptive_logger.info(event, *args, **attrs)


    def __getattr__(self, name):
        return getattr(_original_adaptive_logger, name)


adaptive_estimation.logger = CaptureAdaptiveLogger()


@app.post("/__test/reset/{scenario}")
async def reset(scenario: str):
    global mode, state
    await history._ensure_schema()
    async with engine.begin() as connection:
        await connection.execute(text("TRUNCATE estimations"))
    mode = scenario
    state = {
        "posts": 0,
        "provider_active": False,
        "provider_closed": False,
        "writing": False,
        "write_closed": False,
        "cache_writes": 0,
        "response_closed": False,
        "cache_key": None,
        "cache_entered": False,
        "cache_closed": False,
        "exact_committed": False,
        "selection_calls": 0,
        "terminal": [],
    }
    return state


@app.get("/__test/state")
async def get_state():
    async with engine.connect() as connection:
        rows = (
            await connection.execute(text("SELECT to_jsonb(e)::text FROM estimations AS e ORDER BY id"))
        ).scalars().all()
    return {**state, "committed": len(rows), "rows": rows}


@app.get("/__test/exact-cache-state")
async def exact_cache_state():
    if not _ACTIVE or not state.get("cache_key"):
        return {"exact_committed": False}
    probe = Redis.from_url(settings.redis_url, decode_responses=True)
    try:
        return {"exact_committed": await probe.get(state["cache_key"]) is not None}
    finally:
        await probe.aclose()


@asynccontextmanager
async def provider():
    state["provider_active"] = True
    try:
        yield
    finally:
        state["provider_active"] = False
        state["provider_closed"] = True


class CacheProbe:
    async def get(self, key):
        return await result_cache.get(key) if _ACTIVE else None

    async def lookup(self, request, version, model):
        return None

    async def set(self, key, payload):
        EstimationResult.model_validate(payload["result"])
        try:
            if _ACTIVE:
                state["cache_key"] = key
                state["cache_entered"] = True
                if mode == "exact-before":
                    await asyncio.Future()
                await result_cache.set(key, payload)
                state["exact_committed"] = True
            state["cache_writes"] += 1
            if _ACTIVE and mode == "exact-after":
                await asyncio.Future()
        finally:
            state["cache_closed"] = True

    async def store(self, request, version, entry):
        EstimationResult.model_validate(entry.result)
        state["cache_writes"] += 1


async def fake_generation(system, user):
    async with provider():
        if mode == "before":
            await asyncio.Future()
        result = EstimationResult(
            summary="Resultado de prueba",
            confidence_pct=70,
            phases=[{"name": "Fase", "duration_weeks": 1, "cost_eur": 0}],
            total_duration_weeks=1,
            total_cost_eur=0,
        )
        return Completion(text=result.model_dump_json(exclude={"out_of_scope"}), model="fake", provider="openai")


class Pipeline(EstimationPipeline):
    def __init__(self):
        cache = CacheProbe()
        adaptive = None
        if _ACTIVE:
            runtime = _graph_runtime
            graph_harness = GraphHarness(
                selector=GatedSelection(), checkpointer=runtime.resources.saver, database_url=_DB_URL,
                redis_url=settings.redis_url,
            )
            from app.domain.graph import GraphDeps, LangGraphEstimationEngine, build_graph

            graph = build_graph(runtime.resources.saver, GraphDeps(searcher=FixtureSearcher(ALL_REFS)))
            graph_harness.conductor._graph_engine = LangGraphEstimationEngine(graph)
            adaptive = GraphHarness(
                selector=GatedSelection(), checkpointer=runtime.resources.saver, database_url=_DB_URL,
                redis_url=settings.redis_url,
            ).conductor
            adaptive._graph_engine = LangGraphEstimationEngine(graph)
        super().__init__(settings, exact_cache=cache, semantic_cache=cache, generate=fake_generation, adaptive=adaptive)

    async def check_input(self, request, prompt_version):
        state["posts"] += 1
        await super().check_input(request, prompt_version)


class GatedSelection(SelectionGenerator):
    async def __call__(self, messages, accept=None, **options):
        state["selection_calls"] += 1
        async with provider():
            if mode == "before":
                from app.foundation.llm.attempt import current_attempt

                current_attempt.get().sending("openai", options["model"])
                await asyncio.Future()
            return await super().__call__(messages, accept, **options)


class GatedSession(AsyncSession):
    async def commit(self):
        try:
            if mode == "write":
                await self.flush()
                state["writing"] = True
                await asyncio.Future()
            await super().commit()
        finally:
            state["write_closed"] = True


class History(EstimationHistory):
    def _sessions(self):
        return async_sessionmaker(engine, expire_on_commit=False, class_=GatedSession)


history = History(settings, engine=engine)


async def fake_transcription(*args):
    state["posts"] += 1
    async with provider():
        yield "Primer token"
        await asyncio.Future()


_original_compute_stats = ChunkingComparator.compute_stats


async def lab_compute_stats(self, budgets):
    """Comparación del Chunking Lab: en el escenario `lab` queda retenida como si el proveedor no respondiera."""
    state["posts"] += 1
    if mode != "lab":
        return await _original_compute_stats(self, budgets)
    async with provider():
        await asyncio.Future()


ChunkingComparator.compute_stats = lab_compute_stats


@app.middleware("http")
async def hold_after_result(request, call_next):
    response = await call_next(request)
    if request.url.path == "/api/v1/estimate" and mode == "rest-after":
        # La escritura ya está confirmada: se retiene la respuesta hasta que el cliente se desconecte.
        try:
            while not await request.is_disconnected():
                await asyncio.sleep(0.05)
        finally:
            state["response_closed"] = True
    if request.url.path != "/api/v1/estimate/stream" or mode != "after":
        return response
    original = response.body_iterator

    async def gated():
        try:
            async for chunk in original:
                yield chunk
                if chunk.startswith(b"event: result"):
                    await asyncio.Future()
        finally:
            await original.aclose()
            state["response_closed"] = True

    return StreamingResponse(gated(), status_code=response.status_code, headers=dict(response.headers))


app.dependency_overrides[get_pipeline] = Pipeline
app.dependency_overrides[get_history] = lambda: history
if _ACTIVE:
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def active_lifespan(_):
        global _graph_runtime
        await history._ensure_schema()
        _graph_runtime = await dependencies.open_graph_resources(settings)
        try:
            yield
        finally:
            if _graph_runtime is not None:
                await _graph_runtime.resources.close()
                _graph_runtime = None

    app.router.lifespan_context = active_lifespan
estimations.generate_estimation_stream = fake_transcription
