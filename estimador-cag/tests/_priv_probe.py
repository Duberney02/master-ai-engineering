"""Privacy probe of the REAL application with synthetic canaries (own process; offline; export to Logfire disabled).

Every sensitive input carries a unique canary. The application runs through its real ASGI lifespan and real endpoint,
with fake providers. Two destinations are inspected: the finished spans delivered to an in-memory exporter, and the
SERIALIZED OTLP payload that a second exporter POSTs to a local sink. Prints one JSON object.
"""

import asyncio
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

CANARIES = {
    "transcript": "CANARY_TRANSCRIPT_9f3a",
    "query": "CANARY_QUERY_9f3a",
    "auth_header": "CANARY_AUTH_9f3a",
    "cookie": "CANARY_COOKIE_9f3a",
    "api_key": "CANARY_APIKEY_9f3a",
    "custom_header": "CANARY_HEADER_9f3a",
    "invalid_body": "CANARY_422BODY_9f3a",
    "prompt": "CANARY_PROMPT_9f3a",
    "provider_response": "CANARY_PROVIDER_9f3a",
    "reference_text": "CANARY_REFTEXT_9f3a",
    "provider_exception": "CANARY_EXC_9f3a",
    "sql_param": "CANARY_SQL_9f3a",
    "url_password": "CANARY_URLPASS_9f3a",
    "url_query": "CANARY_URLQUERY_9f3a",
    "request_id": "CANARY_REQUEST_ID_9f3a",
    "host": "canary-host-9f3a.invalid",
    "user_agent": "CANARY_USER_AGENT_9f3a",
    "route": "CANARY_ROUTE_9f3a",
    "baggage": "CANARY_BAGGAGE_9f3a",
    "tracestate": "CANARY_TRACESTATE_9f3a",
}
INCOMING_TRACE = "12abcdef" * 4
INCOMING_PARENT = "49abcdef12abcdef"
payloads: list[bytes] = []
outgoing: list[dict] = []


class Sink(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if self.path.startswith("/v1/traces"):
            payloads.append(body)
        self.send_response(200)
        self.end_headers()

    def do_GET(self):
        if self.path.startswith("/outgoing"):
            outgoing.append({k.lower(): v for k, v in self.headers.items()})
        self.send_response(200)
        self.end_headers()

    def log_message(self, *args):
        pass


server = HTTPServer(("127.0.0.1", 0), Sink)
threading.Thread(target=server.serve_forever, daemon=True).start()
PORT = server.server_address[1]
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter  # noqa: E402
from opentelemetry.propagate import get_global_textmap  # noqa: E402
from opentelemetry.sdk.trace.export import SimpleSpanProcessor  # noqa: E402
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter  # noqa: E402

import app.foundation.observability as obs  # noqa: E402

exporter = InMemorySpanExporter()
obs.EXTRA_SPAN_PROCESSORS.append(SimpleSpanProcessor(exporter))
obs.EXTRA_SPAN_PROCESSORS.append(
    SimpleSpanProcessor(OTLPSpanExporter(endpoint=f"http://127.0.0.1:{PORT}/v1/traces"))
)
original_propagator = get_global_textmap()

import asyncpg  # noqa: E402
import httpx  # noqa: E402
import logfire  # noqa: E402
import psycopg  # noqa: E402
from fastapi import FastAPI, Request  # noqa: E402
from opentelemetry import baggage, propagate, trace  # noqa: E402
from pydantic import BaseModel  # noqa: E402

from app import dependencies  # noqa: E402
from app.foundation.persistence.checkpoints import psycopg_dsn  # noqa: E402
from app.generation.agentic.component_manifest import ComponentManifest, ManifestComponent  # noqa: E402
from app.main import app  # noqa: E402  (configures Logfire and instruments FastAPI at creation)
from tests._adaptive import ClassifierGenerator, classification  # noqa: E402
from tests._agent_scope import ANALYTICS, BACKEND, MOBILE, SAP, ref  # noqa: E402
from tests._asgi import asgi_lifespan  # noqa: E402
from tests._graph import GraphHarness, SelectionGenerator  # noqa: E402

TRANSCRIPT = (
    f"Customer meeting {CANARIES['transcript']}: we need a business backend for orders, an integration with the SAP "
    "ERP, a mobile application for couriers and an analytics dashboard, all described in detail below."
)
manifest = ComponentManifest.from_components(
    ManifestComponent(id=n.lower().split()[0], name=n, description=f"Scope of the {n.lower()} {CANARIES['prompt']}.")
    for n in (BACKEND, SAP, MOBILE, ANALYTICS)
)
REFS = {
    BACKEND: [ref(1, 940, f"{CANARIES['reference_text']} Auth service"), ref(2, 1150, "Ledger service")],
    SAP: [ref(10, 400, "SAP connector"), ref(11, 600, "IDoc gateway")],
    MOBILE: [ref(20, 300, "Courier app"), ref(21, 500, "Customer app")],
    ANALYTICS: [ref(3, 60, "Dashboard"), ref(4, 80, "KPI panel")],
}
HEADERS = {
    "X-API-Key": CANARIES["api_key"],
    "Authorization": f"Bearer {CANARIES['auth_header']}",
    "Cookie": f"sid={CANARIES['cookie']}",
    "X-Secret-Note": CANARIES["custom_header"],
    "Host": CANARIES["host"],
    "User-Agent": CANARIES["user_agent"],
    "traceparent": f"00-{INCOMING_TRACE}-{INCOMING_PARENT}-01",
    "tracestate": f"fixture={CANARIES['tracestate']}",
    "baggage": f"fixture={CANARIES['baggage']}",
}


PROBE_HEADERS = {**HEADERS, "X-Request-ID": CANARIES["request_id"]}


class ProbeBody(BaseModel):
    mode: str


handler_views: list[dict] = []


@app.post("/probe/{segment}")
async def probe_route(segment: str, body: ProbeBody, request: Request):
    """Observa lo que recibe el handler y realiza una llamada saliente instrumentada (propagación legítima)."""
    span_context = trace.get_current_span().get_span_context()
    handler_views.append(
        {
            "trace_id": format(span_context.trace_id, "032x"),
            "baggage": dict(baggage.get_all()),
            "contract": {k: request.headers.get(k) for k in ("x-request-id", "x-api-key", "authorization", "content-type")},
            "propagation_seen": sorted(k for k in ("traceparent", "tracestate", "baggage") if k in request.headers),
        }
    )
    async with httpx.AsyncClient() as c:
        await c.get(f"http://127.0.0.1:{PORT}/outgoing")
    if body.mode == "fail":
        raise RuntimeError("probe failure")
    return {"ok": bool(segment)}


# Otra aplicación del mismo proceso, sin la capacidad: extrae con el propagador global y no recibe el filtro.
other = FastAPI()


@other.get("/extract")
async def other_extract(request: Request):
    context = propagate.extract(dict(request.headers))
    extracted = trace.get_current_span(context).get_span_context()
    return {"trace_id": format(extracted.trace_id, "032x"), "baggage": dict(baggage.get_all(context))}


class Leaky(SelectionGenerator):
    async def __call__(self, messages, accept=None, **options):
        raise RuntimeError(f"provider said: {CANARIES['provider_exception']}")


def harness(saver, selector=None):
    return GraphHarness(
        checkpointer=saver,
        refs=REFS,
        classifier=ClassifierGenerator(classification(manifest)),
        selector=selector or SelectionGenerator(summary=f"Selected. {CANARIES['provider_response']}"),
    )


async def main() -> None:
    url = os.environ["TEST_DATABASE_URL"]
    out: dict = {"statuses": {}}
    async with asgi_lifespan(app):
        saver = app.state.graph_runtime.resources.saver
        holder = {"h": harness(saver)}
        app.dependency_overrides[dependencies.get_adaptive_conductor] = lambda: holder["h"].conductor
        app.dependency_overrides[dependencies.get_grounded_estimator] = lambda: object()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://probe") as client:

            async def call(name, method, path, **kw):
                r = await client.request(
                    method, path, headers={**HEADERS, "X-Request-ID": CANARIES["request_id"]}, **kw
                )
                assert r.headers["X-Request-ID"] == CANARIES["request_id"]
                out["statuses"][name] = r.status_code

            q = f"?token={CANARIES['query']}"
            await call("priv-valid", "POST", "/v1/estimate/from-transcript" + q, json={"transcript": TRANSCRIPT * 2})
            await call(
                "priv-422",
                "POST",
                "/v1/estimate/from-transcript" + q,
                json={"transcript": [CANARIES["invalid_body"]], "extra": CANARIES["invalid_body"]},
            )
            holder["h"] = harness(saver, Leaky())
            await call("priv-502", "POST", "/v1/estimate/from-transcript", json={"transcript": TRANSCRIPT * 2 + " x"})
            for name, mode, expected in (("probe-valid", "ok", 200), ("probe-422", None, 422)):
                body = {"mode": mode} if mode else {"wrong": CANARIES["invalid_body"]}
                r = await client.post("/probe/" + CANARIES["route"], headers=PROBE_HEADERS, json=body)
                out["statuses"][name] = r.status_code
                assert r.status_code == expected
        failing = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=failing, base_url="http://probe") as client:
            r = await client.post("/probe/" + CANARIES["route"], headers=PROBE_HEADERS, json={"mode": "fail"})
            out["statuses"]["probe-500"] = r.status_code
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=other), base_url="http://other") as client:
            out["other_app"] = (await client.get("/extract", headers=HEADERS)).json()
        out["other_app"]["instrumented"] = bool(getattr(other.state, "_s13_instrumented", False))
        # URLs with credentials and query, through the instrumented httpx (default transport) to the local sink
        async with httpx.AsyncClient() as c:
            await c.post(
                f"http://user:{CANARIES['url_password']}@127.0.0.1:{PORT}/other?x={CANARIES['url_query']}", json={}
            )
        # SQL parameters and database errors (psycopg and asyncpg are instrumented)
        dsn = psycopg_dsn(url)
        async with await psycopg.AsyncConnection.connect(dsn) as conn:
            try:
                await conn.execute("select %s::int", (CANARIES["sql_param"],))
            except Exception:  # noqa: BLE001
                pass
        conn2 = await asyncpg.connect(dsn)
        try:
            await conn2.fetch("select $1::int", CANARIES["sql_param"])
        except Exception:  # noqa: BLE001
            pass
        await conn2.close()
    logfire.force_flush()
    spans = exporter.get_finished_spans()
    dump = "\n".join(s.to_json() for s in spans)
    raw = b"".join(payloads)
    out["leak_locations"] = sorted(
        {
            f"{span.name[:30]}::{key}"
            for span in spans
            for key, value in dict(span.attributes or {}).items()
            if any(c in str(value) for c in CANARIES.values())
        }
    )
    out["spans_count"] = len(spans)
    out["resource_keys"] = sorted({key for span in spans for key in span.resource.attributes})
    out["span_hits"] = {k: dump.count(v) for k, v in CANARIES.items()}
    out["otlp_payloads"] = len(payloads)
    out["otlp_bytes"] = len(raw)
    out["otlp_hits"] = {k: raw.count(v.encode()) for k, v in CANARIES.items()}
    out["otlp_hits"]["traceparent"] = raw.count(bytes.fromhex(INCOMING_TRACE))
    out["span_hits"]["traceparent"] = dump.count(INCOMING_TRACE)
    out["same_propagator"] = get_global_textmap() is original_propagator
    out["span_hits"]["incoming_parent"] = dump.count(INCOMING_PARENT)
    out["otlp_hits"]["incoming_parent"] = raw.count(bytes.fromhex(INCOMING_PARENT))
    servers = [s for s in spans if s.kind == trace.SpanKind.SERVER]
    out["server_spans"] = [
        {
            "route": s.attributes.get("http.route"),
            "status": s.attributes.get("http.status_code", s.attributes.get("http.response.status_code")),
            "name": s.name,
            "trace_id": format(s.context.trace_id, "032x"),
            "parent": format(s.parent.span_id, "016x") if s.parent else None,
        }
        for s in servers
    ]
    out["handler_views"] = handler_views
    out["outgoing"] = [
        {"traceparent": h.get("traceparent"), "tracestate": h.get("tracestate"), "baggage": h.get("baggage")}
        for h in outgoing
    ]
    http = next(s for s in spans if s.attributes.get("http.route") == "/v1/estimate/from-transcript")
    out["http_span_attribute_keys"] = sorted(http.attributes)
    out["fastapi_arguments_present"] = any(
        k.startswith("fastapi.arguments.") and "timestamp" not in k for k in http.attributes
    )
    async with await psycopg.AsyncConnection.connect(psycopg_dsn(url), autocommit=True) as conn:
        await conn.execute(
            "drop table if exists checkpoint_writes, checkpoint_blobs, checkpoints, checkpoint_migrations"
        )
    print("PROBE_JSON " + json.dumps(out))


asyncio.run(main())
