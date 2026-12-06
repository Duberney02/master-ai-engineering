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
        "LOGFIRE_IGNORE_NO_CONFIG": "1",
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
    assert report["statuses"] == {"priv-valid": 200, "priv-422": 422, "priv-502": 502}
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
    assert {"http.method", "http.route", "fastapi.route.name"} <= keys or {"http.method", "http.target"} <= keys
    assert any(k.startswith("http.status_code") or k == "http.response.status_code" for k in keys)
