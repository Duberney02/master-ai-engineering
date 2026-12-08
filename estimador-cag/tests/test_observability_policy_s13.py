"""Contratos de arranque y transporte de S13 con procesos y destinos sintéticos."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from app.foundation.telemetry_policy import ObservabilityPolicyError, check_files


def probe(source, *, argv=None, cwd=None, **env):
    root = Path(__file__).parent.parent
    return subprocess.run(
        argv or [sys.executable, "-c", source],
        env={
            "PATH": os.environ["PATH"],
            "HOME": "/nonexistent",
            "PYTHONPATH": str(root),
            "TIKTOKEN_CACHE_DIR": os.environ.get("TIKTOKEN_CACHE_DIR", "/opt/tiktoken-cache"),
            "OPENAI_API_KEY": "sk-test-dummy",
            "ADAPTIVE_ESTIMATION_ENABLED": "true",
            "LANGGRAPH_ORCHESTRATION_ENABLED": "true",
            "ADAPTIVE_STATEFUL_DATA_CONTEXT": "synthetic",
            "ADAPTIVE_STATEFUL_AUTHORIZATION_REFERENCE": "owner-authorization-fixture",
            "DATABASE_URL": "postgresql+asyncpg://u:p@localhost/db",
            "COMPLEXITY_CLASSIFIER_MODEL": "cls-model",
            "AGENT_MODEL": "gpt-4o-mini",
            "PROJECTION_HOURLY_RATE_EUR": "60",
            "PROJECTION_FTE": "1",
            "PROJECTION_HOURS_PER_WEEK_PER_FTE": "40",
            **env,
        },
        cwd=cwd or root,
        capture_output=True,
        text=True,
        timeout=60,
    )


@pytest.mark.parametrize("export", ["false", "true"])
@pytest.mark.parametrize(
    "source",
    ["OTEL_PROPAGATORS", "OTEL_EXPORTER_OTLP_ENDPOINT", "OTEL_RESOURCE_ATTRIBUTES",
     "LOGFIRE_CONFIG_DIR", "LOGFIRE_CREDENTIALS_DIR", "LOGFIRE_BASE_URL", "LOGFIRE_SEND_TO_LOGFIRE",
     "HTTPS_PROXY", "CURL_CA_BUNDLE", "NETRC"],
)
def test_s13r_rejects_ambient_sources_before_effect(source, export):
    result = probe(
        "import sys\n"
        "try:\n"
        "    import app.main\n"
        "except Exception as exc:\n"
        "    print(type(exc).__name__, str(exc), int('logfire' in sys.modules))\n",
        LOGFIRE_EXPORT_ENABLED=export,
        **{source: "CANARIO-ENTORNO-S13"},
    )
    assert result.returncode == 0
    assert "ObservabilityPolicyError" in result.stdout and source in result.stdout
    assert result.stdout.strip().endswith("0")
    assert "CANARIO-ENTORNO-S13" not in result.stdout + result.stderr


def test_s13r_apagado_no_evalua_la_politica():
    result = probe(
        "import app.main; print('app lista')",
        OTEL_EXPORTER_OTLP_ENDPOINT="http://fixture.invalid",
        LANGGRAPH_ORCHESTRATION_ENABLED="false",
    )
    assert result.returncode == 0 and "app lista" in result.stdout


@pytest.mark.parametrize(
    ("relative_path", "content", "source"),
    [
        ("config/pyproject.toml", "[tool.logfire]\nconsole = true\n", "[tool.logfire]"),
        ("config/pyproject.toml", "[tool.logfire\n", "[tool.logfire]"),
        ("data/logfire_credentials.json", '{"token":"CANARY-FILE-CREDENTIAL"}', "logfire_credentials.json"),
    ],
)
def test_s13r_rejects_synthetic_conflicting_files_without_echoing_content(tmp_path, relative_path, content, source):
    config_dir, data_dir = tmp_path / "config", tmp_path / "data"
    config_dir.mkdir()
    data_dir.mkdir()
    target = (config_dir / "pyproject.toml") if relative_path.startswith("config/") else (data_dir / "logfire_credentials.json")
    target.write_text(content, encoding="utf-8")
    with pytest.raises(ObservabilityPolicyError) as error:
        check_files(config_dir, data_dir)
    assert str(error.value) == f"Fuente de telemetría no autorizada: {source}"
    assert "CANARY-FILE-CREDENTIAL" not in str(error.value)


def test_s13r_rejects_synthetic_netrc_before_importing_logfire(tmp_path):
    netrc = tmp_path / ".netrc"
    netrc.write_text("machine fixture.invalid login synthetic password CANARY-NETRC", encoding="utf-8")
    result = probe(
        "import sys\n"
        "try:\n"
        "    import app.main\n"
        "except Exception as exc:\n"
        "    print(type(exc).__name__, str(exc), int('logfire' in sys.modules))\n",
        HOME=str(tmp_path),
    )
    assert result.returncode == 0
    assert "ObservabilityPolicyError Fuente de telemetría no autorizada: .netrc 0" in result.stdout
    assert "CANARY-NETRC" not in result.stdout + result.stderr


def test_s13r_native_transport_rejects_redirect_for_both_signals_and_token():
    result = probe(
        """
import json
from collections import Counter, defaultdict
from unittest.mock import patch
from urllib.parse import urlsplit
from requests import Response

attempts = Counter()
statuses = defaultdict(list)
hosts = set()
synthetic_token = 'pylf_v1_us_write_fixture'
def send(adapter, request, **kwargs):
    target = urlsplit(request.url)
    hosts.add(target.hostname)
    if target.path == '/v1/info' and any(synthetic_token in value for value in request.headers.values()):
        attempts['synthetic_token_validation'] += 1
    if target.hostname == 'alternate.fixture.invalid':
        attempts['alternate'] += 1
    path = target.path
    attempts[path] += 1
    response = Response()
    response.request = request
    response.url = request.url
    response._content = b'{}'
    if path in ('/v1/traces', '/v1/logs') and attempts[path] == 1:
        response.status_code = 503
    elif path == '/alternate':
        response.status_code = 200
    else:
        response.status_code = 307
        response.headers['Location'] = 'https://alternate.fixture.invalid/alternate'
    statuses[path].append(response.status_code)
    return response

with patch('requests.adapters.HTTPAdapter.send', send):
    import time
    import app.main
    import logfire
    from opentelemetry._logs import LogRecord, get_logger
    with logfire.span('fixture'):
        get_logger('s13.fixture').emit(LogRecord(body='evento sintético'))
    logfire.force_flush()
    # DiskRetryer waits 1–2 s before its first deferred retry. Observe beyond that window.
    time.sleep(5)
    from logfire._internal.exporters import otlp
    retryers = [ref() for ref in otlp._DISK_RETRYERS if ref() is not None]
    print('ATTEMPTS ' + json.dumps({'counts': attempts, 'statuses': statuses, 'hosts': sorted(hosts),
                                    'retryers': len(retryers),
                                    'retry_threads': sum(1 for r in retryers if r.thread is not None)}))
""",
        LOGFIRE_EXPORT_ENABLED="true",
        LOGFIRE_TOKEN="pylf_v1_us_write_fixture",
    )
    assert result.returncode == 0, result.stderr[-1500:]
    observed = json.loads(next(line[9:] for line in result.stdout.splitlines() if line.startswith("ATTEMPTS ")))
    counts, statuses, hosts = observed["counts"], observed["statuses"], observed["hosts"]
    # E-01: ninguna exportación fallida crea DiskRetryer ni su hilo de reintentos diferidos (Session sin guardia).
    assert observed["retryers"] == 0 and observed["retry_threads"] == 0
    for signal in ("/v1/traces", "/v1/logs"):
        assert counts[signal] == 2 and statuses[signal] == [503, 307]
    assert counts["/v1/info"] >= 1 and set(statuses["/v1/info"]) == {307}
    assert counts["synthetic_token_validation"] >= 1
    assert counts.get("/alternate", 0) == counts.get("alternate", 0) == 0
    assert len(hosts) == 1 and "alternate.fixture.invalid" not in hosts
    assert counts.get("/v1/metrics", 0) == 0


def test_s13r_native_unavailable_creates_no_deferred_disk_retries():
    """E-01: con el destino nativo siempre en 503, ningún DiskRetryer reintenta después del vaciado."""
    result = probe(
        """
import json, time
from collections import Counter
from unittest.mock import patch
from urllib.parse import urlsplit
from requests import Response

attempts = Counter()
hosts = set()
def send(adapter, request, **kwargs):
    target = urlsplit(request.url)
    hosts.add(target.hostname)
    attempts[target.path] += 1
    response = Response()
    response.request, response.url, response._content = request, request.url, b'{}'
    response.status_code = 503 if target.path in ('/v1/traces', '/v1/logs') else 200
    return response

with patch('requests.adapters.HTTPAdapter.send', send):
    import app.main
    import logfire
    from opentelemetry._logs import LogRecord, get_logger
    with logfire.span('fixture'):
        get_logger('s13.fixture').emit(LogRecord(body='evento sintético'))
    logfire.force_flush()
    at_flush = dict(attempts)
    time.sleep(5)  # primera espera de DiskRetryer: 1–2 s
    from logfire._internal.exporters import otlp
    retryers = [ref() for ref in otlp._DISK_RETRYERS if ref() is not None]
    print('ATTEMPTS ' + json.dumps({'at_flush': at_flush, 'final': attempts, 'hosts': sorted(hosts),
                                    'retryers': len(retryers)}))
""",
        LOGFIRE_EXPORT_ENABLED="true",
        LOGFIRE_TOKEN="pylf_v1_us_write_fixture",
    )
    assert result.returncode == 0, result.stderr[-1500:]
    observed = json.loads(next(line[9:] for line in result.stdout.splitlines() if line.startswith("ATTEMPTS ")))
    for signal in ("/v1/traces", "/v1/logs"):
        assert observed["at_flush"].get(signal, 0) >= 1  # control positivo por señal sobre el transporte nativo
        assert observed["final"].get(signal, 0) == observed["at_flush"][signal]  # sin reintentos diferidos
    assert observed["retryers"] == 0
    assert observed["hosts"] == ["logfire-us.pydantic.dev"]


# --- 3.1/3.2 · Sumideros sintéticos por ruta, controles positivos por señal y propiedad de la configuración ---

EXPORT_PROBE = Path(__file__).parent / "_export_probe.py"
TOKEN_A = "pylf_v1_us_" + "a" * 40
SIGNALS = ("/v1/traces", "/v1/logs", "/v1/metrics")
DOCUMENTED_RESOURCE = ("service.", "telemetry.sdk.", "process.runtime.", "os.")
DOCUMENTED_KEYS = {"deployment.environment", "deployment.environment.name", "host.name", "host.arch",
                   "service.instance.id"}


class _Sink:
    """Sumidero OTLP HTTP en el proceso de pytest (loopback del contenedor aislado), con contador por ruta."""

    def __init__(self):
        import threading
        from collections import Counter
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        self.counts = Counter()
        sink = self

        class Handler(BaseHTTPRequestHandler):
            def _answer(self):
                length = int(self.headers.get("Content-Length", 0) or 0)
                if length:
                    self.rfile.read(length)
                sink.counts[f"{self.command} {self.path}"] += 1
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            do_GET = do_POST = _answer

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def settle(self, expect=None, timeout=3.0) -> dict:
        """Espera acotada: hasta ver las rutas esperadas o agotar el plazo (sin expectativa, espera el plazo)."""
        import time

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if expect and all(any(key.endswith(path) for key in self.counts) for path in expect):
                break
            time.sleep(0.1)
        return dict(self.counts)


@pytest.fixture
def sink():
    server = _Sink()
    yield server
    server.server.shutdown()


def export_probe(scenario, sink, *, cwd=None, **env):
    result = probe(None, argv=[sys.executable, str(EXPORT_PROBE), scenario], cwd=cwd, SINK_PORT=str(sink.port), **env)
    assert result.returncode == 0, result.stderr[-2000:]
    line = next(line for line in result.stdout.splitlines() if line.startswith("EXPORT_JSON "))
    return json.loads(line[len("EXPORT_JSON "):]), result


def _no_new_providers(report):
    assert report["providers"] == {"trace": None, "metrics": None, "logs": None}


@pytest.mark.parametrize("signal", ["traces", "logs", "metrics"])
def test_s13r_positive_control_reaches_the_sink_per_signal(sink, signal):
    """Positivo independiente por señal con el mismo transporte OTLP HTTP y el mismo sumidero que el rechazo."""
    report, _ = export_probe(f"positive:{signal}", sink)
    counts = sink.settle(expect=[f"/v1/{signal}"])
    assert counts.get(f"POST /v1/{signal}", 0) >= 1
    assert sum(counts.values()) == counts[f"POST /v1/{signal}"]


@pytest.mark.parametrize("export", ["false", "true"])
def test_s13r_otlp_environment_is_rejected_before_import_and_sends_nothing(sink, export):
    env = {"LOGFIRE_EXPORT_ENABLED": export, "OTEL_EXPORTER_OTLP_ENDPOINT": f"http://127.0.0.1:{sink.port}"}
    if export == "true":
        env["LOGFIRE_TOKEN"] = TOKEN_A
    report, result = export_probe("ambient", sink, **env)
    assert report["error"] == "ObservabilityPolicyError: Fuente de telemetría no autorizada: OTEL_EXPORTER_OTLP_ENDPOINT"
    assert report["logfire_imported"] is False and report["propagate_imported"] is False
    _no_new_providers(report)
    assert report["external"] == []
    assert sink.settle() == {}
    assert str(sink.port) not in result.stdout + result.stderr


@pytest.mark.parametrize("export", ["false", "true"])
@pytest.mark.parametrize(
    ("source", "value"),
    [
        ("OTEL_PROPAGATORS", "baggage"),
        ("OTEL_TRACES_EXPORTER", "otlp"),
        ("OTEL_LOGS_EXPORTER", "console"),
        ("OTEL_EXPERIMENTAL_RESOURCE_DETECTORS", "process"),
        ("OTEL_SERVICE_NAME", "CANARIO-ENTORNO-S13"),
        ("https_proxy", "http://CANARIO-ENTORNO-S13.invalid:3128"),
        ("REQUESTS_CA_BUNDLE", "/CANARIO-ENTORNO-S13.pem"),
        ("ALL_PROXY", "socks5://CANARIO-ENTORNO-S13.invalid"),
    ],
)
def test_s13r_rejects_selectors_detectors_and_requests_sources_before_import(sink, source, value, export):
    report, result = export_probe("ambient", sink, LOGFIRE_EXPORT_ENABLED=export, **{source: value})
    assert report["error"] == f"ObservabilityPolicyError: Fuente de telemetría no autorizada: {source.upper()}"
    assert report["logfire_imported"] is False and report["propagate_imported"] is False
    _no_new_providers(report)
    assert "CANARIO-ENTORNO-S13" not in result.stdout + result.stderr
    assert sink.settle(timeout=1.0) == {}


def test_s13r_disabled_selectors_are_admitted(sink):
    report, _ = export_probe(
        "ambient", sink, OTEL_TRACES_EXPORTER="none", OTEL_LOGS_EXPORTER="none", OTEL_METRICS_EXPORTER="none"
    )
    assert report["error"] is None
    assert report["external"] == [] and sink.settle(timeout=1.0) == {}


@pytest.mark.parametrize("kind", ["creds", "pyproject"])
def test_s13r_files_in_effective_dirs_are_rejected_before_configure(sink, tmp_path, kind):
    sink_url = f"http://127.0.0.1:{sink.port}"
    logfire_dir = tmp_path / ".logfire"
    logfire_dir.mkdir()
    if kind == "creds":
        (logfire_dir / "logfire_credentials.json").write_text(
            json.dumps({"token": TOKEN_A, "project_name": "fixture", "project_url": sink_url,
                        "logfire_api_url": sink_url}),
            encoding="utf-8",
        )
        source = "logfire_credentials.json"
    else:
        for directory in (tmp_path, logfire_dir):
            (directory / "pyproject.toml").write_text(f'[tool.logfire]\nbase_url = "{sink_url}"\n', encoding="utf-8")
        source = "[tool.logfire]"
    report, result = export_probe(
        f"files:{kind}", sink, cwd=tmp_path, LOGFIRE_EXPORT_ENABLED="true", LOGFIRE_TOKEN=TOKEN_A
    )
    assert report["error"] == f"ObservabilityPolicyError: Fuente de telemetría no autorizada: {source}"
    assert report["configure_calls"] == 0
    _no_new_providers(report)
    assert report["external"] == []
    assert sink.settle() == {}
    assert TOKEN_A not in result.stdout + result.stderr


@pytest.mark.parametrize("env", [{"LOGFIRE_EXPORT_ENABLED": "false", "LOGFIRE_TOKEN": TOKEN_A},
                                 {"LOGFIRE_EXPORT_ENABLED": "true"}], ids=["token-sin-interruptor", "sin-token"])
def test_s13r_without_token_or_switch_there_is_no_native_validation_nor_send(sink, env):
    report, _ = export_probe("native_off", sink, **env)
    assert report["error"] is None
    native = report["native"]
    assert native.get("/v1/metrics", 0) >= 1  # control positivo de métricas por el mismo transporte nativo
    assert native.get("token_validation", 0) == native.get("/v1/info", 0) == 0
    assert native.get("/v1/traces", 0) == native.get("/v1/logs", 0) == 0
    assert set(native) <= {"/v1/metrics"}


@pytest.mark.parametrize("kind", ["operative", "inert"])
def test_s13r_foreign_global_provider_is_rejected_and_left_intact(sink, kind):
    report, _ = export_probe(f"foreign:{kind}", sink)
    assert report["error"] == "ObservabilityPolicyError: Fuente de telemetría no autorizada: proveedor global"
    assert report["foreign_intact"] is True
    assert report["providers"]["metrics"] is None and report["providers"]["logs"] is None
    counts = sink.settle(expect=["/foreign/v1/traces"] if kind == "operative" else None, timeout=2.0)
    # El proveedor ajeno operativo sigue exportando a su propio destino; nada llega a las rutas del servicio.
    assert all(key == "POST /foreign/v1/traces" for key in counts)
    assert (counts.get("POST /foreign/v1/traces", 0) >= 1) is (kind == "operative")


def test_s13r_valid_start_with_export_off_has_no_connections_nor_metering(sink):
    report, _ = export_probe("valid_off", sink, LOGFIRE_EXPORT_ENABLED="false")
    assert report["error"] is None
    assert report["external"] == [] and sink.settle() == {}
    assert report["providers"]["metrics"] == "ProxyMeterProvider/NoOpMeterProvider"  # proxy inerte, sin medición
    assert report["http_spans"] == 1
    keys = set(report["resource_keys"])
    assert keys and all(k in DOCUMENTED_KEYS or k.startswith(DOCUMENTED_RESOURCE) for k in keys), keys


def test_s13r_same_policy_reuses_configuration_and_conflicting_credential_is_rejected(sink):
    report, _ = export_probe("reuse", sink, LOGFIRE_EXPORT_ENABLED="true", LOGFIRE_TOKEN=TOKEN_A)
    assert report["error"] is None
    assert report["native"].get("token_validation") == 1  # una sola validación en todo el proceso
    same = report["same_policy"]
    assert same == {"providers_unchanged": True, "extra_validations": 0, "http_spans": 1}
    assert report["conflict_error"] == (
        "ObservabilityPolicyError: Fuente de telemetría no autorizada: configuración propia conflictiva"
    )
    assert report["conflict"] == {"providers_unchanged": True, "extra_validations": 0, "first_app_http_spans": 1}
    assert report["off"] == {"instrumented": False, "http_spans": 0}
    assert report["same_propagator"] is True
    assert TOKEN_A[11:] not in json.dumps(report)


def test_s13r_versioned_start_excludes_autoinstrumentation():
    dockerfile = (Path(__file__).parent.parent / "Dockerfile").read_text(encoding="utf-8")
    runtime_cmd = [line for line in dockerfile.splitlines() if line.startswith("CMD") and "uvicorn" in line]
    assert len(runtime_cmd) == 1 and "uvicorn app.main:app" in runtime_cmd[0]
    assert "opentelemetry-instrument" not in dockerfile and "sitecustomize" not in dockerfile
    assert "OTEL_" not in dockerfile and "PYTHONSTARTUP" not in dockerfile
