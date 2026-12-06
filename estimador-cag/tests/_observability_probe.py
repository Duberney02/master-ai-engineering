"""Probe (own process: the instrumentations are global). Prints every exported span attribute as JSON.

Used by `test_observability_s13.py` to prove that the automatic instrumentations do not export bodies, sensitive
headers or SQL parameters. No telemetry leaves the process: export is disabled and spans go to an in-memory exporter.
"""

import asyncio
import json
import os

import asyncpg
import httpx
import psycopg
from fastapi import FastAPI
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import SecretStr

from app.config import Settings
from app.foundation.observability import configure_observability

SECRET = "TOP-SECRET-CLIENT-NAME"


async def main() -> None:
    exporter = InMemorySpanExporter()
    second = InMemorySpanExporter()  # a second registered exporter must receive the same redacted spans
    app = FastAPI()

    @app.post("/echo")
    async def echo(body: dict):  # noqa: ANN202
        return {"ok": True}

    cfg = Settings(_env_file=None, logfire_token=SecretStr("pylf_v1_fake_token_for_tests"))
    exported = configure_observability(
        cfg, app, span_processors=[SimpleSpanProcessor(exporter), SimpleSpanProcessor(second)]
    )
    headers = {"Authorization": f"Bearer {SECRET}", "Cookie": f"sid={SECRET}"}

    # Local server on the loopback (default transport, which is the one the instrumentation wraps).
    async def handle(reader, writer):
        await reader.readuntil(b"\r\n\r\n")
        body = json.dumps({"echo": SECRET}).encode()
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\n")
        writer.write(f"Content-Length: {len(body)}\r\n\r\n".encode() + body)
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as client:
        await client.post("/v1", json={"transcript": SECRET}, headers=headers)
    server.close()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://app") as client:
        await client.post("/echo", json={"transcript": SECRET}, headers=headers)
    url = os.environ.get("TEST_DATABASE_URL")
    if url:
        dsn = url.replace("postgresql+asyncpg://", "postgresql://")
        async with await psycopg.AsyncConnection.connect(dsn) as conn:
            await conn.execute("select %s::text", (SECRET,))
        conn2 = await asyncpg.connect(dsn)
        await conn2.fetch("select $1::text", SECRET)
        await conn2.close()
    # Failures: a refused connection with a secret password and a failing SQL statement must not leak either.
    try:
        await psycopg.AsyncConnection.connect(f"postgresql://user:{SECRET}@127.0.0.1:1/db", connect_timeout=1)
    except Exception:  # noqa: BLE001
        pass
    if url:
        try:
            async with await psycopg.AsyncConnection.connect(dsn) as conn:
                await conn.execute("select %s::int", (SECRET,))
        except Exception:  # noqa: BLE001
            pass
    import logfire

    spans = exporter.get_finished_spans()
    print(
        json.dumps(
            {
                "exported": exported,
                "names": [s.name for s in spans],
                "attributes": [dict(s.attributes or {}) for s in spans],
                "events": [{k: str(v) for k, v in dict(e.attributes or {}).items()} for s in spans for e in s.events],
                "status": [s.status.description for s in spans],
                "second": {
                    "attributes": [dict(s.attributes or {}) for s in second.get_finished_spans()],
                    "events": [
                        {k: str(v) for k, v in dict(e.attributes or {}).items()}
                        for s in second.get_finished_spans()
                        for e in s.events
                    ],
                    "status": [s.status.description for s in second.get_finished_spans()],
                },
                "first_processor": type(logfire.DEFAULT_LOGFIRE_INSTANCE.config.additional_span_processors[0]).__name__,
                "send_to_logfire": bool(logfire.DEFAULT_LOGFIRE_INSTANCE.config.send_to_logfire),
                "scopes": sorted({s.instrumentation_scope.name for s in spans if s.instrumentation_scope}),
            },
            default=str,
        )
    )


asyncio.run(main())
