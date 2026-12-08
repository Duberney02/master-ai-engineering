"""Sonda de exportación de telemetría (S13 remediación, 3.1/3.2). Proceso propio, destinos sintéticos.

Se ejecuta como `python tests/_export_probe.py <escenario>` desde `test_observability_policy_s13.py`. El sumidero
OTLP vive en el proceso padre (`SINK_PORT`) y cuenta por ruta, de modo que la observación no depende de este proceso
ni del valor de retorno de `force_flush()`. Toda petición de Requests hacia un host distinto de 127.0.0.1 se anota y
se rechaza sin abrir conexión: ningún escenario puede exportar fuera del proceso aislado. Imprime una línea
`EXPORT_JSON {...}`.

Solo usa APIs presentes también en `b027dd6` (`import app.main`, `configure_observability`, globals de OTel 1.44.0),
para poder ejecutar la misma sonda sobre la base y clasificar cada aserción.
"""

import json
import os
import sys
import time
from collections import Counter
from urllib.parse import urlsplit

import requests
from requests.adapters import HTTPAdapter

SCENARIO = sys.argv[1]
SINK = f"http://127.0.0.1:{os.environ.get('SINK_PORT', '9')}"
NATIVE = "https://logfire-us.pydantic.dev"
report: dict = {"scenario": SCENARIO}
external: list[str] = []
native: Counter = Counter()
_original_send = HTTPAdapter.send


def guarded_send(adapter, request, **kwargs):
    target = urlsplit(request.url)
    if target.hostname == "127.0.0.1":
        return _original_send(adapter, request, **kwargs)
    external.append(f"{target.hostname}{target.path}")
    if SCENARIO.startswith(("native", "reuse")):
        # Transporte nativo sintético: se responde sin red. Cada ruta y la validación del token se cuentan aparte.
        native[target.path] += 1
        if target.path == "/v1/info" and any("pylf_v1_us_" in v for v in request.headers.values()):
            native["token_validation"] += 1
        response = requests.Response()
        response.request, response.url, response.status_code, response._content = request, request.url, 200, b"{}"
        return response
    raise requests.ConnectionError("destino no sintético bloqueado por la sonda")


HTTPAdapter.send = guarded_send


def providers() -> dict:
    from opentelemetry import trace
    from opentelemetry._logs import _internal as logs_api
    from opentelemetry.metrics import _internal as metrics_api

    def describe(provider):
        if provider is None:
            return None
        inner = getattr(provider, "provider", None)
        return f"{type(provider).__name__}/{type(inner).__name__}" if inner is not None else type(provider).__name__

    return {
        "trace": describe(trace._TRACER_PROVIDER),
        "metrics": describe(metrics_api._METER_PROVIDER),
        "logs": describe(logs_api._LOGGER_PROVIDER),
    }


def emit_and_flush() -> None:
    """Emite una muestra de cada señal por la API global y vacía cada proveedor por separado."""
    from opentelemetry import metrics, trace
    from opentelemetry._logs import LogRecord, get_logger, get_logger_provider

    with trace.get_tracer("s13r.export").start_as_current_span("muestra"):
        get_logger("s13r.export").emit(LogRecord(body="muestra sintética"))
        metrics.get_meter("s13r.export").create_counter("s13r_muestras").add(1)
    for provider in (trace.get_tracer_provider(), get_logger_provider(), metrics.get_meter_provider()):
        flush = getattr(provider, "force_flush", None)
        if flush is not None:
            flush()  # el valor de retorno no se usa como evidencia


def import_app() -> None:
    before = set(sys.modules)
    try:
        import app.main  # noqa: F401

        report["error"] = None
    except Exception as exc:  # noqa: BLE001
        report["error"] = f"{type(exc).__name__}: {exc}"
    loaded = set(sys.modules) - before
    report["logfire_imported"] = "logfire" in loaded
    report["propagate_imported"] = "opentelemetry.propagate" in loaded


def foreign_provider(kind: str):
    from opentelemetry import trace

    if kind == "inert":
        provider = trace.NoOpTracerProvider()
    else:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor

        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(OTLPSpanExporter(endpoint=f"{SINK}/foreign/v1/traces")))
    trace.set_tracer_provider(provider)
    return provider


def positive(signal: str) -> None:
    """Control positivo independiente: exportador explícito hacia el mismo sumidero con el transporte OTLP HTTP."""
    if signal == "traces":
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor

        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(OTLPSpanExporter(endpoint=f"{SINK}/v1/traces")))
        provider.get_tracer("positivo").start_span("positivo").end()
        provider.force_flush()
    elif signal == "logs":
        from opentelemetry._logs import LogRecord
        from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
        from opentelemetry.sdk._logs import LoggerProvider
        from opentelemetry.sdk._logs.export import SimpleLogRecordProcessor

        provider = LoggerProvider()
        provider.add_log_record_processor(SimpleLogRecordProcessor(OTLPLogExporter(endpoint=f"{SINK}/v1/logs")))
        provider.get_logger("positivo").emit(LogRecord(body="positivo"))
        provider.force_flush()
    else:
        from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
        from opentelemetry.sdk.metrics import MeterProvider
        from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader

        reader = PeriodicExportingMetricReader(OTLPMetricExporter(endpoint=f"{SINK}/v1/metrics"))
        provider = MeterProvider(metric_readers=[reader])
        provider.get_meter("positivo").create_counter("positivo").add(1)
        provider.force_flush()
        provider.shutdown()


def native_positive_metrics() -> None:
    """Control positivo de métricas sobre el transporte nativo (sesión OTLP de Logfire y adaptador de Requests)."""
    from logfire._internal.exporters.otlp import OTLPExporterHttpSession
    from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader

    exporter = OTLPMetricExporter(endpoint=f"{NATIVE}/v1/metrics", session=OTLPExporterHttpSession())
    provider = MeterProvider(metric_readers=[PeriodicExportingMetricReader(exporter)])
    provider.get_meter("positivo").create_counter("positivo").add(1)
    provider.force_flush()
    provider.shutdown()


def settings(token: str | None, export: bool):
    from pydantic import SecretStr

    from app.config import Settings

    return Settings(
        _env_file=None,
        langgraph_orchestration_enabled=True,
        logfire_export_enabled=export,
        logfire_token=SecretStr(token) if token else None,
    )


def second_app(cfg):
    """Segunda aplicación activa: composición real si existe (`create_app`), si no la llamada de la base."""
    import app.main as main

    if hasattr(main, "create_app"):
        return main.create_app(cfg)
    from fastapi import FastAPI

    from app.foundation.observability import configure_observability

    application = FastAPI()
    application.get("/health")(lambda: {"ok": True})
    configure_observability(cfg, application)
    return application


async def health_spans(application, exporter) -> int:
    import httpx

    before = len(exporter.get_finished_spans())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=application), base_url="http://probe") as client:
        await client.get("/health")
    import logfire

    logfire.force_flush()
    return sum(
        1
        for s in exporter.get_finished_spans()[before:]
        if s.attributes and s.attributes.get("http.route") == "/health"
    )


def main() -> None:
    import asyncio

    if SCENARIO.startswith("files"):
        # Directorios efectivos: los propios del servicio si existen; en la base, los valores por defecto de Logfire
        # (`pyproject.toml` del directorio actual y `.logfire/`), donde la sonda también deja los archivos sintéticos.
        from pathlib import Path

        import logfire

        import app.foundation.observability as obs

        if hasattr(obs, "_DATA_DIR"):
            obs._CONFIG_DIR = obs._DATA_DIR = Path.cwd() / ".logfire"
        calls = []
        real_configure = logfire.configure
        logfire.configure = lambda *a, **k: (calls.append(1), real_configure(*a, **k))[1]
        import_app()
        report["configure_calls"] = len(calls)
        report["providers"] = providers()
        emit_and_flush()
        time.sleep(1.5)  # hilo de validación del token de la base
    elif SCENARIO == "ambient":
        import_app()
        report["providers"] = providers()
        emit_and_flush()
    elif SCENARIO.startswith("positive:"):
        positive(SCENARIO.split(":", 1)[1])
    elif SCENARIO.startswith("foreign:"):
        provider = foreign_provider(SCENARIO.split(":", 1)[1])
        import_app()
        from opentelemetry import trace

        report["providers"] = providers()
        report["foreign_intact"] = trace._TRACER_PROVIDER is provider
        emit_and_flush()
    elif SCENARIO == "native_off":
        import_app()
        emit_and_flush()
        native_positive_metrics()
        time.sleep(3)  # más allá de la primera espera de DiskRetryer (1–2 s) y del hilo de validación
        report["native"] = dict(native)
    elif SCENARIO == "valid_off":
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor
        from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

        import app.foundation.observability as obs

        memory = InMemorySpanExporter()
        obs.EXTRA_SPAN_PROCESSORS.append(SimpleSpanProcessor(memory))
        import_app()
        import app.main as main

        report["providers"] = providers()
        report["http_spans"] = asyncio.run(health_spans(main.app, memory))
        emit_and_flush()
        spans = memory.get_finished_spans()
        report["resource_keys"] = sorted({k for s in spans for k in s.resource.attributes})
    elif SCENARIO == "reuse":
        from opentelemetry import propagate
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor
        from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

        import app.foundation.observability as obs

        memory = InMemorySpanExporter()
        obs.EXTRA_SPAN_PROCESSORS.append(SimpleSpanProcessor(memory))
        original_propagator = propagate.get_global_textmap()
        import_app()  # primera aplicación activa con el token sintético A del entorno
        import app.main as main

        time.sleep(1.5)  # el hilo `check_logfire_token` termina antes de contar
        first = providers()
        validations = native["token_validation"]
        same = second_app(settings(os.environ["LOGFIRE_TOKEN"], True))
        time.sleep(1.5)
        report["same_policy"] = {
            "providers_unchanged": providers() == first,
            "extra_validations": native["token_validation"] - validations,
            "http_spans": asyncio.run(health_spans(same, memory)),
        }
        before = providers()
        validations = native["token_validation"]
        try:
            second_app(settings("pylf_v1_us_" + "b" * 40, True))
            report["conflict_error"] = None
        except Exception as exc:  # noqa: BLE001
            report["conflict_error"] = f"{type(exc).__name__}: {exc}"
        time.sleep(1.5)
        report["conflict"] = {
            "providers_unchanged": providers() == before,
            "extra_validations": native["token_validation"] - validations,
            "first_app_http_spans": asyncio.run(health_spans(main.app, memory)),
        }
        from fastapi import FastAPI

        off = FastAPI()
        off.get("/health")(lambda: {"ok": True})
        if hasattr(main, "create_app"):
            from app.config import Settings

            off = main.create_app(Settings(_env_file=None, langgraph_orchestration_enabled=False))
        report["off"] = {
            "instrumented": bool(getattr(off.state, "_s13_instrumented", False)),
            "http_spans": asyncio.run(health_spans(off, memory)),
        }
        report["same_propagator"] = propagate.get_global_textmap() is original_propagator
        report["native"] = dict(native)
    else:
        raise SystemExit(f"escenario desconocido: {SCENARIO}")
    report["external"] = sorted(set(external)) if not SCENARIO.startswith(("native", "reuse")) else []
    print("EXPORT_JSON " + json.dumps(report))


main()
