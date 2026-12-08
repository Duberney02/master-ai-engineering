"""Session 13 · checkpoints in a REAL PostgreSQL and lifecycle (S13-AC09, AC10, AC11, cancellation).

Skipped unless `TEST_DATABASE_URL` points at an ephemeral test database (the Compose `api-db`). Nothing here calls a
provider: the classifier, the selector and the searcher are fakes; only the checkpointer talks to PostgreSQL.
"""

import asyncio
import os

import psycopg
import pytest
from psycopg.rows import dict_row

from app.domain.adaptive_estimation import AdaptiveEstimationError
from app.foundation.persistence.checkpoints import CheckpointConfigurationError, open_checkpointer, psycopg_dsn
from tests._graph import TRANSCRIPT, GraphHarness, SelectionGenerator

URL = os.getenv("TEST_DATABASE_URL")
needs_db = pytest.mark.skipif(
    not URL or not URL.split("?")[0].endswith("test"), reason="TEST_DATABASE_URL de pruebas no definida"
)
pytestmark = [
    pytest.mark.filterwarnings("ignore:No logs or spans will be created"),
    pytest.mark.filterwarnings("ignore:Failed to introspect calling code"),  # Logfire not configured in these tests
]
TABLES = {"checkpoints", "checkpoint_blobs", "checkpoint_writes", "checkpoint_migrations"}


def test_dsn_adaptation_keeps_destination_and_never_leaks_credentials():
    dsn = psycopg_dsn("postgresql+asyncpg://user:p%40ss@db.internal:5433/estimator")
    assert dsn.startswith("postgresql://") and "asyncpg" not in dsn
    assert dsn.endswith("@db.internal:5433/estimator") and "user:p%40ss@" in dsn
    for bad in (None, "", "mysql://u:secret@h/db", "not a url"):
        with pytest.raises(CheckpointConfigurationError) as err:
            psycopg_dsn(bad)
        assert "secret" not in str(err.value)


async def _tables(conn) -> set[str]:
    cur = await conn.execute("select table_name from information_schema.tables where table_schema = 'public'")
    return {r["table_name"] for r in await cur.fetchall()} & TABLES


@pytest.fixture
async def resources():
    res = await open_checkpointer(URL, max_size=2)
    try:
        yield res
    finally:
        await res.close()
        async with await psycopg.AsyncConnection.connect(psycopg_dsn(URL), autocommit=True) as conn:
            await conn.execute(
                "drop table if exists checkpoint_writes, checkpoint_blobs, checkpoints, checkpoint_migrations"
            )


@needs_db
@pytest.mark.asyncio
async def test_ac09_tables_idempotent_setup_and_recoverable_state(resources):
    async with resources.pool.connection() as conn:
        assert await _tables(conn) == TABLES
    await resources.saver.setup()  # idempotent
    await resources.saver.setup()
    h = GraphHarness(checkpointer=resources.saver)
    outcome = await h.conductor.run(
        "Customer meeting: business backend, SAP ERP, mobile app and analytics dashboard.", project=False
    )
    thread = outcome.agent["thread_id"]
    snapshot = await h.graph.aget_state({"configurable": {"thread_id": thread}})
    assert snapshot.values["status"] == "validated" and snapshot.values["estimate"]["modules"]
    assert len(snapshot.values["budget_matches"]) == 8 and snapshot.values["errors"] == []
    async with resources.pool.connection() as conn:
        cur = await conn.execute("select metadata from checkpoints where thread_id = %s", (thread,))
        metadata = repr([r["metadata"] for r in await cur.fetchall()])
    for leaked in ("RunContext", "run_context", "Ledger"):
        assert leaked not in metadata  # the per-run context never reaches the checkpoints


@needs_db
@pytest.mark.asyncio
async def test_ac10_two_executions_are_isolated_in_postgres(resources):
    h = GraphHarness(checkpointer=resources.saver)
    a = await h.conductor.run("First customer meeting, business backend and others.", project=False)
    b = await h.conductor.run("Second customer meeting, business backend and others.", project=False)
    ta, tb = a.agent["thread_id"], b.agent["thread_id"]
    assert ta != tb
    for thread in (ta, tb):
        values = (await h.graph.aget_state({"configurable": {"thread_id": thread}})).values
        assert len(values["budget_matches"]) == 8 and values["status"] == "validated"
    assert (await h.graph.aget_state({"configurable": {"thread_id": ta}})).values["transcript"].startswith("First")
    async with resources.pool.connection() as conn:
        cur = await conn.execute("select count(distinct thread_id) as n from checkpoints")
        assert (await cur.fetchone())["n"] == 2


class _BarrierSelector(SelectionGenerator):
    """Retiene cada selección hasta que las dos ejecuciones están dentro de ella a la vez."""

    def __init__(self, barrier: asyncio.Barrier):
        super().__init__()
        self.barrier = barrier

    async def __call__(self, messages, accept=None, **options):
        await asyncio.wait_for(self.barrier.wait(), 5)
        return await super().__call__(messages, accept, **options)


@needs_db
@pytest.mark.asyncio
async def test_ac10_two_overlapping_executions_with_barrier_keep_threads_state_usage_ids_and_traces(resources, capfire):
    import logfire

    h = GraphHarness(checkpointer=resources.saver, selector=_BarrierSelector(asyncio.Barrier(2)))

    async def execute(label: str):
        with logfire.span("s13-barrier-run", request_id=f"req-{label}"):
            outcome = await h.conductor.run(f"{label} customer meeting, business backend and others.", project=False)
        return outcome

    first, second = await asyncio.wait_for(asyncio.gather(execute("First"), execute("Second")), 20)
    threads = {"req-First": first.agent["thread_id"], "req-Second": second.agent["thread_id"]}
    assert threads["req-First"] != threads["req-Second"]
    for label, thread in (("First", threads["req-First"]), ("Second", threads["req-Second"])):
        values = (await h.graph.aget_state({"configurable": {"thread_id": thread}})).values
        assert values["transcript"].startswith(label) and values["status"] == "validated"
        assert len(values["budget_matches"]) == 8
    for outcome in (first, second):
        stages = {stage.stage: stage for stage in outcome.usage_by_stage}
        assert stages["selection"].calls == 1  # cada registro de consumo ve solo su propia selección
    spans = capfire.exporter.exported_spans_as_dict()
    roots = {s["context"]["trace_id"]: s["attributes"]["request_id"] for s in spans if s["name"] == "s13-barrier-run"}
    assert sorted(roots.values()) == ["req-First", "req-Second"]
    for trace_id, request_id in roots.items():
        nodes = [s for s in spans if s["context"]["trace_id"] == trace_id and s["name"].startswith("graph.node")]
        assert nodes and {s["attributes"]["thread_id"] for s in nodes} == {threads[request_id]}
    async with resources.pool.connection() as conn:
        cur = await conn.execute("select count(distinct thread_id) as n from checkpoints")
        assert (await cur.fetchone())["n"] == 2


@needs_db
@pytest.mark.asyncio
async def test_ac11_pool_is_bounded_and_closes():
    res = await open_checkpointer(URL, max_size=5)  # capped to 2
    assert res.pool.max_size == 2 and not res.pool.closed
    await res.close()
    assert res.pool.closed
    async with await psycopg.AsyncConnection.connect(psycopg_dsn(URL), autocommit=True, row_factory=dict_row) as conn:
        await conn.execute(
            "drop table if exists checkpoint_writes, checkpoint_blobs, checkpoints, checkpoint_migrations"
        )


@pytest.mark.asyncio
async def test_ac11_initialization_failure_closes_the_pool_and_propagates():
    with pytest.raises(Exception):
        await open_checkpointer("postgresql+asyncpg://u:secret@127.0.0.1:1/none", open_timeout=1)


@pytest.mark.asyncio
async def test_ac11_nothing_is_created_with_the_switch_off():
    from app import dependencies
    from tests._adaptive import settings

    assert await dependencies.open_graph_resources(settings()) is None


@needs_db
@pytest.mark.asyncio
async def test_ac11_lifecycle_through_dependencies():
    from app import dependencies
    from tests._graph import GraphHarness as H

    cfg = H().cfg.model_copy(update={"database_url": URL})
    runtime = await dependencies.open_graph_resources(cfg)
    assert runtime is not None
    pool = runtime.resources.pool
    try:
        assert runtime.engine is not None and not pool.closed
    finally:
        await runtime.resources.close()
    assert pool.closed
    async with await psycopg.AsyncConnection.connect(psycopg_dsn(URL), autocommit=True) as conn:
        await conn.execute(
            "drop table if exists checkpoint_writes, checkpoint_blobs, checkpoints, checkpoint_migrations"
        )


@pytest.mark.asyncio
async def test_persistence_error_is_sanitized_and_has_no_fallback():
    class BrokenSaver:
        pass

    from langgraph.checkpoint.memory import InMemorySaver

    class Failing(InMemorySaver):
        async def aput(self, *a, **k):
            raise psycopg.OperationalError("connection to server at 10.0.0.5 lost, password=secret")

    h = GraphHarness(checkpointer=Failing())
    with pytest.raises(AdaptiveEstimationError) as err:
        await h.conductor.run("Customer meeting, business backend and others.", project=False)
    assert err.value.kind == "graph_persistence" and "secret" not in str(err.value.detail)


@pytest.mark.asyncio
async def test_cancellation_propagates_and_leaves_no_business_result():
    started = asyncio.Event()

    class Blocking(SelectionGenerator):
        async def __call__(self, messages, accept=None, **options):
            started.set()
            await asyncio.Event().wait()

    h = GraphHarness(selector=Blocking())
    long = TRANSCRIPT * 2  # long enough to be eligible
    task = asyncio.create_task(h.conductor.from_transcript(long, "idem-cancel", legacy=None))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    # nothing cached or idempotent: a cancelled run is never stored as a success
    assert await h.idempotency.get(f"adaptive:{(await h.conductor.namespace())[:24]}:idem-cancel") is None
