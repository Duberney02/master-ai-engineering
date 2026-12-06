"""Probe of the REAL application (`app.main.app`) with fake providers and a local in-memory exporter (own process).

Observability is configured when the application is created (import time), so the effective application can only be
exercised in a fresh process whose environment enables it. Real lifespan (pool + checkpointer on the test PostgreSQL),
real FastAPI instrumentation and the real endpoint `POST /v1/estimate/from-transcript`; the conductor, classifier,
selector and searcher are fakes. Export to Logfire is disabled (a token is present on purpose). Prints the captured
spans (ids, names, attributes) as JSON; nothing leaves the process.
"""

import asyncio
import json
import os

from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

import app.foundation.observability as obs

exporter = InMemorySpanExporter()
obs.EXTRA_SPAN_PROCESSORS.append(SimpleSpanProcessor(exporter))

import httpx  # noqa: E402
import logfire  # noqa: E402
import psycopg  # noqa: E402

from app import dependencies  # noqa: E402
from app.foundation.persistence.checkpoints import psycopg_dsn  # noqa: E402
from app.main import app  # noqa: E402  (configures Logfire and instruments FastAPI here)
from tests._graph import TRANSCRIPT, GraphHarness, SelectionGenerator  # noqa: E402

SECRET = "TOP-SECRET-CLIENT-NAME"
HEADERS = {"X-API-Key": "probe-key"}


class Leaky(SelectionGenerator):
    async def __call__(self, messages, accept=None, **options):
        raise RuntimeError(f"provider said: {SECRET} password=hunter2")


class Blocking(SelectionGenerator):
    started = asyncio.Event()

    async def __call__(self, messages, accept=None, **options):
        Blocking.started.set()
        await asyncio.Event().wait()


class asgi_lifespan:
    """Drives the REAL ASGI lifespan protocol, exactly as uvicorn does: the application is called with a `lifespan`
    scope, which builds its middleware stack BEFORE the startup handler runs (`router.lifespan_context` alone would not)."""

    def __init__(self, application):
        self.app, self.inbox, self.outbox = application, asyncio.Queue(), asyncio.Queue()

    async def __aenter__(self):
        self.task = asyncio.create_task(
            self.app({"type": "lifespan", "asgi": {"version": "3.0"}}, self.inbox.get, self.outbox.put)
        )
        await self.inbox.put({"type": "lifespan.startup"})
        message = await self.outbox.get()
        assert message["type"] == "lifespan.startup.complete", message

    async def __aexit__(self, *exc):
        await self.inbox.put({"type": "lifespan.shutdown"})
        assert (await self.outbox.get())["type"] == "lifespan.shutdown.complete"
        await self.task


async def main() -> None:
    url = os.environ["TEST_DATABASE_URL"]
    async with asgi_lifespan(app):  # real lifespan through the ASGI protocol: opens the pool/checkpointer, closes them
        saver = dependencies._checkpoint_resources.saver
        holder: dict = {"h": GraphHarness(checkpointer=saver)}
        app.dependency_overrides[dependencies.get_adaptive_conductor] = lambda: holder["h"].conductor
        app.dependency_overrides[dependencies.get_grounded_estimator] = lambda: object()
        out: dict = {"statuses": {}}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://probe") as client:

            async def post(rid: str, transcript: str, key: str | None = None):
                body = {"transcript": transcript, **({"idempotency_key": key} if key else {})}
                r = await client.post(
                    "/v1/estimate/from-transcript", json=body, headers={**HEADERS, "X-Request-ID": rid}
                )
                out["statuses"][rid] = r.status_code

            await post("req-a", TRANSCRIPT * 2)
            await post("req-b", TRANSCRIPT * 2 + " second")
            await post("req-d1", TRANSCRIPT * 2 + " idem", key="k-idem")
            await post("req-d2", TRANSCRIPT * 2 + " idem", key="k-idem")  # idempotency hit: no execution
            holder["h"] = GraphHarness(checkpointer=saver, selector=Leaky())
            await post("req-err", TRANSCRIPT * 2 + " error")
            holder["h"] = GraphHarness(checkpointer=saver, selector=Blocking())
            task = asyncio.create_task(post("req-cancel", TRANSCRIPT * 2 + " cancel"))
            await Blocking.started.wait()
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                out["statuses"]["req-cancel"] = "cancelled"
        out["threads_in_checkpoints"] = 0
        async with await psycopg.AsyncConnection.connect(psycopg_dsn(url), autocommit=True) as conn:
            cur = await conn.execute("select count(distinct thread_id) from checkpoints")
            out["threads_in_checkpoints"] = (await cur.fetchone())[0]
    spans = exporter.get_finished_spans()
    out["send_to_logfire"] = bool(logfire.DEFAULT_LOGFIRE_INSTANCE.config.send_to_logfire)
    out["spans"] = [
        {
            "name": s.name,
            "scope": s.instrumentation_scope.name if s.instrumentation_scope else "",
            "trace_id": format(s.context.trace_id, "032x"),
            "span_id": format(s.context.span_id, "016x"),
            "parent_id": format(s.parent.span_id, "016x") if s.parent else None,
            "attributes": {k: v for k, v in dict(s.attributes or {}).items() if isinstance(v, (str, int, float, bool))},
            "events": [{k: str(v) for k, v in dict(e.attributes or {}).items()} for e in s.events],
            "status": s.status.description,
        }
        for s in spans
    ]
    async with await psycopg.AsyncConnection.connect(psycopg_dsn(url), autocommit=True) as conn:
        await conn.execute(
            "drop table if exists checkpoint_writes, checkpoint_blobs, checkpoints, checkpoint_migrations"
        )
    print("PROBE_JSON " + json.dumps(out, default=str))


asyncio.run(main())
