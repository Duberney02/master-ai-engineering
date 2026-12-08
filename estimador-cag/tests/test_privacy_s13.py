"""Session 13 · privacy of the exported telemetry (PRIV-01..PRIV-10), offline.

Incident covered: `instrument_fastapi` recorded the validated endpoint arguments (`fastapi.arguments.values`) on the HTTP
span, so the whole request body (the transcript) was exported to Logfire in the first real campaign. The effective
application is exercised in its own process with SYNTHETIC canaries (never the real transcript) and fake providers; the
search covers EVERY finished span (attributes, events, status, resource) and the serialized OTLP payload delivered to a
local sink, not just the five graph spans or known keys. Nothing leaves the process.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

URL = os.getenv("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not URL or not URL.split("?")[0].endswith("test"), reason="TEST_DATABASE_URL de pruebas no definida"
)
PROBE = Path(__file__).parent / "_priv_probe.py"
CANARY_OF = {
    "PRIV-01": ["transcript"],
    "PRIV-02": ["invalid_body"],
    "PRIV-03": ["invalid_body", "transcript"],
    "PRIV-04": ["auth_header", "cookie", "api_key", "custom_header"],
    "PRIV-05": ["query", "url_password", "url_query"],
    "PRIV-06": ["prompt", "provider_response", "provider_exception"],
    "PRIV-07": ["reference_text"],
    "PRIV-08": ["sql_param", "provider_exception"],
    "S13R-01": ["request_id"],
    "S13R-02": ["host", "user_agent", "route", "traceparent", "incoming_parent", "tracestate", "baggage"],
}


@pytest.fixture(scope="module")
def report() -> dict:
    root = Path(__file__).parent.parent
    env = {
        **os.environ,
        "PYTHONPATH": str(root),
        "LLM_PROVIDER": "openai",
        "OPENAI_API_KEY": "sk-test-dummy",
        "MODERATION_ENABLED": "false",
        "ADAPTIVE_ESTIMATION_ENABLED": "true",
        "LANGGRAPH_ORCHESTRATION_ENABLED": "true",
        "COMPLEXITY_CLASSIFIER_MODEL": "cls-model",
        "AGENT_MODEL": "gpt-5",
        "MODEL_PRICES": json.dumps({"gpt-5": {"input": 1.25, "output": 10.0}}),
        "PROJECTION_HOURLY_RATE_EUR": "60",
        "PROJECTION_FTE": "1",
        "PROJECTION_HOURS_PER_WEEK_PER_FTE": "40",
        "ADAPTIVE_STATEFUL_DATA_CONTEXT": "synthetic",
        "ADAPTIVE_STATEFUL_AUTHORIZATION_REFERENCE": "owner-authorization-test",
        "DATABASE_URL": URL,
        "ESTIMATE_API_KEY": "CANARY_APIKEY_9f3a",
        "LOGFIRE_TOKEN": "pylf_v1_fake_token_for_tests",
        "LOGFIRE_EXPORT_ENABLED": "false",
    }
    env.pop("REDIS_URL", None)
    done = subprocess.run([sys.executable, str(PROBE)], capture_output=True, text=True, env=env, timeout=240, cwd=root)
    assert done.returncode == 0, done.stderr[-3000:]
    line = next(x for x in done.stdout.splitlines() if x.startswith("PROBE_JSON "))
    return json.loads(line[len("PROBE_JSON ") :])


def _clean(report, keys):
    leaked = {
        k: (report["span_hits"][k], report["otlp_hits"][k])
        for k in keys
        if report["span_hits"][k] or report["otlp_hits"][k]
    }
    assert not leaked, f"canaries found (spans, otlp): {leaked}; at {report['leak_locations']}"


def test_probe_ran_the_scenarios_and_delivered_payloads(report):
    assert report["statuses"] == {
        "priv-valid": 200, "priv-422": 422, "priv-502": 502, "probe-valid": 200, "probe-422": 422, "probe-500": 500,
    }
    assert report["spans_count"] > 20 and report["otlp_payloads"] >= 1 and report["otlp_bytes"] > 1000


@pytest.mark.parametrize("case", sorted(CANARY_OF))
def test_priv_no_canary_in_spans_or_otlp(report, case):
    _clean(report, CANARY_OF[case])


def test_priv09_no_canary_anywhere_in_any_span(report):
    assert all(v == 0 for v in report["span_hits"].values()), report["span_hits"]


def test_priv10_no_canary_in_the_serialized_otlp_payload(report):
    assert all(v == 0 for v in report["otlp_hits"].values()), report["otlp_hits"]


def test_endpoint_arguments_are_not_recorded_but_safe_information_remains(report):
    assert report["fastapi_arguments_present"] is False
    keys = set(report["http_span_attribute_keys"])
    assert {"http.method", "http.route"} <= keys, keys
    assert not {"url.path", "http.target"} & keys
    assert any(k.startswith("http.status_code") or k == "http.response.status_code" for k in keys)


def test_s13r_global_propagator_identity_is_preserved(report):
    assert report["same_propagator"]


INCOMING_TRACE = "12abcdef" * 4


def test_s13r_http_spans_use_the_route_template_for_valid_422_and_failed_requests(report):
    probes = [s for s in report["server_spans"] if s["route"] == "/probe/{segment}"]
    assert sorted(s["status"] for s in probes) == [200, 422, 500], report["server_spans"]
    assert all(s["name"] == "POST /probe/{segment}" for s in probes)


def test_s13r_incoming_trace_context_is_not_adopted(report):
    servers = report["server_spans"]
    assert len(servers) == 6, servers  # tres peticiones al endpoint real y tres a la ruta de sonda
    assert all(s["parent"] is None and s["trace_id"] != INCOMING_TRACE for s in servers), servers
    assert len({s["trace_id"] for s in servers}) == len(servers)  # el servicio genera cada Trace ID
    views = report["handler_views"]
    assert len(views) == 2 and all(v["trace_id"] != INCOMING_TRACE and v["baggage"] == {} for v in views), views


def test_s13r_contract_headers_reach_the_handler_intact(report):
    for view in report["handler_views"]:
        assert view["contract"] == {
            "x-request-id": "CANARY_REQUEST_ID_9f3a",
            "x-api-key": "CANARY_APIKEY_9f3a",
            "authorization": "Bearer CANARY_AUTH_9f3a",
            "content-type": "application/json",
        }


def test_s13r_active_application_view_has_no_propagation_headers(report):
    assert [v["propagation_seen"] for v in report["handler_views"]] == [[], []]


def test_s13r_outgoing_injection_follows_the_handler_context(report):
    traces = {v["trace_id"] for v in report["handler_views"]}
    assert len(report["outgoing"]) == 2, report["outgoing"]
    for header in report["outgoing"]:
        assert header["traceparent"] and header["traceparent"].split("-")[1] in traces


def test_s13r_outgoing_injection_does_not_carry_the_incoming_context(report):
    for header in report["outgoing"]:
        assert INCOMING_TRACE not in header["traceparent"]
        assert not header["baggage"] and not header["tracestate"]


def test_s13r_other_application_keeps_legitimate_extraction_and_has_no_filter(report):
    other = report["other_app"]
    assert other["trace_id"] == INCOMING_TRACE
    assert other["baggage"] == {"fixture": "CANARY_BAGGAGE_9f3a"}
    assert other["instrumented"] is False


def test_s13r_graph_spans_carry_only_documented_resource_keys(report):
    """AC04: el exportador en memoria recibe spans del grafo con claves de recurso de la lista documentada (T2)."""
    prefixes = ("service.", "telemetry.sdk.", "process.runtime.", "os.")
    keys = {"deployment.environment", "deployment.environment.name", "host.name", "host.arch", "service.instance.id"}
    assert report["resource_keys"]
    assert all(k in keys or k.startswith(prefixes) for k in report["resource_keys"]), report["resource_keys"]
