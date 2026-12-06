"""Session 13 · observability privacy (S13-AC13, D07), offline.

The automatic instrumentations are global, so they run in a subprocess with an in-memory exporter. Export to Logfire
is a separate authorization and stays off: a token alone sends nothing.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from app.config import Settings

PROBE = Path(__file__).parent / "_observability_probe.py"
SECRET = "TOP-SECRET-CLIENT-NAME"


def _probe() -> dict:
    root = Path(__file__).parent.parent
    # A token present in the environment (as with a real deployment) must not enable any export by itself.
    env = {
        **os.environ,
        "LOGFIRE_IGNORE_NO_CONFIG": "1",
        "PYTHONPATH": str(root),
        "LOGFIRE_TOKEN": "pylf_v1_fake_env_token",
    }
    done = subprocess.run([sys.executable, str(PROBE)], capture_output=True, text=True, env=env, timeout=120, cwd=root)
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_instrumentations_do_not_export_bodies_headers_or_sql_parameters():
    report = _probe()
    assert report["exported"] is False  # a token alone does not authorize sending telemetry
    assert report["send_to_logfire"] is False  # the effective Logfire config does not export, token in env or not
    dump = json.dumps([report["attributes"], report["events"], report["status"]])  # also recorded exceptions
    assert SECRET not in dump and "Bearer" not in dump and "sid=" not in dump
    # Every registered exporter sees the redacted spans, and the redactor runs first.
    assert report["first_processor"] == "RedactSpanProcessor"
    second = json.dumps([report["second"]["attributes"], report["second"]["events"], report["second"]["status"]])
    assert SECRET not in second and "Bearer" not in second and "sid=" not in second and "$1 =" not in second
    assert report["second"]["events"] == report["events"] and report["second"]["status"] == report["status"]
    for event in report["events"]:
        assert set(event) <= {"exception.type", "exception.escaped"}  # no message, no stacktrace
    assert all(not description for description in report["status"])  # no status description (SQL parameters)
    scopes = " ".join(report["scopes"])
    assert "httpx" in scopes and "fastapi" in scopes
    if os.getenv("TEST_DATABASE_URL"):
        assert "psycopg" in scopes and "asyncpg" in scopes
        assert any("select" in json.dumps(a) for a in report["attributes"])  # statements yes, parameters never


def test_telemetry_export_needs_its_own_authorization():
    from app.foundation.observability import configure_observability

    token_only = Settings(_env_file=None, logfire_token="pylf_v1_fake")
    assert token_only.logfire_export_enabled is False
    flag_only = Settings(_env_file=None, logfire_export_enabled=True)
    assert flag_only.logfire_token is None
    assert "pylf_v1_fake" not in repr(token_only)  # SecretStr: never printed
    assert configure_observability is not None


@pytest.mark.parametrize("name", ["LOGFIRE_TOKEN"])
def test_example_config_carries_no_real_token(name):
    root = Path(__file__).parent.parent
    compose = root.parent / "docker-compose.yml"  # absent in the service-only test container
    for path in (p for p in (root / ".env.example", compose) if p.exists()):
        text = path.read_text()
        assert name in text
        for line in text.splitlines():
            if line.strip().startswith(name) or f"{name}:" in line:
                assert "pylf_" not in line


def test_compose_does_not_redeclare_the_token():
    compose = Path(__file__).parent.parent.parent / "docker-compose.yml"
    if compose.exists():  # absent in the service-only test container
        assert not any(line.strip().startswith("LOGFIRE_TOKEN:") for line in compose.read_text().splitlines())


def test_safe_request_attributes_mapper_drops_everything_and_mutates_nothing():
    from app.foundation.observability import safe_request_attributes_mapper

    received = {"values": {"body": {"transcript": "secret"}}, "errors": [{"input": "secret"}]}
    snapshot = json.dumps(received)
    assert safe_request_attributes_mapper(object(), received) == {}
    assert json.dumps(received) == snapshot  # the structures belong to FastAPI


def test_url_attributes_and_http_messages_lose_their_query_string():
    from app.foundation.observability import _clean_attribute, _without_query

    assert _without_query("http://h/p?token=secret#frag") == "http://h/p"
    assert _clean_attribute("http.target", "/v1/x?token=secret", True) == "/v1/x"
    assert _clean_attribute("logfire.msg", "POST /v1/x  token='secret'", True) == "POST /v1/x"
    assert (
        _clean_attribute("logfire.msg", "graph.node extract_requirements", False) == "graph.node extract_requirements"
    )
