"""Logfire como complemento de Structlog (Sesión 13). Nunca se activa con la capacidad apagada.

Autorizaciones separadas: la exportación a Logfire exige `LOGFIRE_EXPORT_ENABLED=true` Y un token; sin ambas nada sale
del proceso (`send_to_logfire=False`). Las instrumentaciones automáticas se registran sin capturar cuerpos HTTP,
encabezados ni parámetros SQL: `instrument_httpx` y `instrument_fastapi` no capturan cuerpos ni cabeceras por defecto,
y `instrument_asyncpg` / `instrument_psycopg` se llaman con `enable_commenter=False` y sin `capture_parameters`. Los
spans de nodo llevan solo identificadores y cardinalidades. Los mensajes y trazas de excepciones registrados por las
instrumentaciones se redactan (un error de PostgreSQL puede citar el parámetro SQL): solo se conserva el tipo.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from threading import RLock
from types import MappingProxyType
from typing import Any
from urllib.parse import urlsplit

import logfire
import structlog
from logfire._internal import config as logfire_config
from logfire._internal.exporters.otlp import OTLPExporterHttpSession
from logfire.propagate import NoExtractTraceContextPropagator, WarnOnExtractTraceContextPropagator
from opentelemetry import propagate, trace
from opentelemetry._logs import _internal as logs_api
from opentelemetry.instrumentation.fastapi import _flatten_routes
from opentelemetry.metrics import _internal as metrics_api
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import Event, ReadableSpan, SpanProcessor
from opentelemetry.trace import Status
from requests import RequestException
from starlette.routing import Match

from app.config import Settings
from app.foundation.telemetry_policy import ObservabilityPolicyError, check_environment, check_files

logger = structlog.get_logger(__name__)


_HTTP_METHOD_KEYS = ("http.method", "http.request.method")
_HTTP_KEYS = {
    *_HTTP_METHOD_KEYS, "http.route", "http.status_code", "http.response.status_code", "logfire.span_type",
}
_GRAPH_KEYS = {
    "engine", "engine_version", "graph_status", "thread_id", "request_id", "node", "duration_ms",
    "component_count", "reference_count", "validation_status", "failure_kind", "logfire.span_type",
    "selection_provider", "selection_model", "selection_reported_model", "selection_attempts_sent",
    "selection_local_hits", "selection_input_tokens", "selection_output_tokens", "selection_usage_state",
    "selection_cost_usd", "selection_cost_observed_usd", "judge_status", "judge_model", "judge_attempts_sent",
    "judge_input_tokens", "judge_output_tokens", "judge_usage_state", "judge_cost_observed_usd",
}
_SQL_OPERATIONS = {"select", "insert", "update", "delete", "create", "alter", "drop", "with"}
# Claves de recurso documentadas (T2). Logfire 4.41.0 añade siempre `process.pid` y `logfire.version` y escribe el
# entorno como `deployment.environment.name` (nombre semconv vigente de `deployment.environment`).
_RESOURCE_KEYS = {"deployment.environment", "deployment.environment.name", "host.name", "host.arch",
                  "service.instance.id"}
_RESOURCE_PREFIXES = ("service.", "telemetry.sdk.", "process.runtime.", "os.")


def _documented_resource(resource: Resource) -> Resource:
    attributes = resource.attributes
    kept = {k: v for k, v in attributes.items() if k in _RESOURCE_KEYS or k.startswith(_RESOURCE_PREFIXES)}
    return resource if len(kept) == len(attributes) else Resource(kept, resource.schema_url)


def safe_request_attributes_mapper(request, attributes):
    """`instrument_fastapi` mapper: retains only the registered route template.

    By default Logfire puts them on the HTTP span (`fastapi.arguments.values` / `.errors`), which exported the whole
    request body (the transcript) in the first real campaign. Do not copy the provided attributes; the route comes
    from Starlette's matched route object, where dynamic path segments remain `{parameter}` templates."""
    scope = getattr(request, "scope", {})
    route = scope.get("route") if isinstance(scope, dict) else None
    template = getattr(route, "path", None)
    return {"http.route": template} if isinstance(template, str) else {}


def _safe_server_request_hook(span, scope):
    """Resuelve el path contra rutas registradas y añade al span únicamente la plantilla segura."""
    if not span.is_recording():
        return
    app = scope.get("app") if isinstance(scope, dict) else None
    path = None
    for route in _flatten_routes(getattr(app, "routes", ())):
        match, _ = route.matches(scope)
        template = getattr(route, "path", None)
        if match == Match.FULL and isinstance(template, str):
            path = template
            break
    if path is not None:
        span.set_attribute("http.route", path)


class RedactSpanProcessor(SpanProcessor):
    """Last line of defence, applied to every span BEFORE any exporter (Logfire's own and any additional one).

    * Strips message, stacktrace and status description of recorded exceptions (a database error can quote the offending
      SQL parameter and a provider error can quote the prompt); only the exception type survives.
    * Strips the query string and fragment of URL attributes (and of the HTTP span message) and drops `url.query`.
    * Limits the span resource to the documented keys (T2) before any exporter serialises it.

    It must be the FIRST additional processor: Logfire runs them in order on the same span object, before its own
    exporter. It writes the private `_events`, `_status` and `_attributes` of `ReadableSpan` (there is no public setter
    for a finished span): a regression test fails if an OpenTelemetry upgrade breaks it."""

    _KEPT = ("exception.type", "exception.escaped")

    def on_end(self, span: ReadableSpan) -> None:
        events = tuple(
            Event(
                e.name,
                {k: v for k, v in (e.attributes or {}).items() if k in self._KEPT},
                e.timestamp,
            )
            for e in span.events
            if e.name == "exception"
        )
        span._events = events  # type: ignore[attr-defined]
        if span.status.description:
            span._status = Status(span.status.status_code)  # type: ignore[attr-defined]
        attributes = span.attributes or {}
        method = next((attributes[key] for key in _HTTP_METHOD_KEYS if key in attributes), None)
        if method is not None:
            route = attributes.get("http.route")
            name = f"{method} {route}" if route else str(method)
            cleaned = {key: value for key, value in attributes.items() if key in _HTTP_KEYS}
        elif span.name == "graph.run" or span.name.startswith("graph.node"):
            name = span.name
            cleaned = {key: value for key, value in attributes.items() if key in _GRAPH_KEYS}
        else:
            cleaned = {key: attributes[key] for key in ("db.system", "db.system.name", "logfire.span_type")
                       if key in attributes}
            sql = str(attributes.get("db.statement", attributes.get("db.query.text", ""))).strip().split()
            operation = sql[0].lower() if sql else ""
            if operation in _SQL_OPERATIONS:
                cleaned["db.operation"] = operation
            name = f"db.{operation}" if operation in _SQL_OPERATIONS else "instrumentación"
        cleaned["logfire.msg"] = name
        span._name = name  # type: ignore[attr-defined]
        span._attributes = MappingProxyType(cleaned)  # type: ignore[attr-defined]
        span._resource = _documented_resource(span.resource)  # type: ignore[attr-defined]


RedactExceptionsProcessor = RedactSpanProcessor  # previous name, kept for compatibility


# Test seam: processors appended here (e.g. a local in-memory exporter) are registered AFTER the redactor when the
# application configures observability at import time. Empty in production.
EXTRA_SPAN_PROCESSORS: list = []
_configured_export: bool | None = None
_configured_policy: tuple | None = None
_owned_providers: tuple | None = None
_configuration_lock = RLock()
_CONFIG_DIR = Path(__file__).resolve().parent
_DATA_DIR = _CONFIG_DIR
_CONTRACT_HEADERS = {b"x-request-id", b"x-api-key", b"authorization", b"content-type", b"cookie"}


def _providers() -> tuple:
    # Estado de instalación en OTel 1.44.0. Un proveedor inerte instalado también tiene propietario.
    return trace._TRACER_PROVIDER, metrics_api._METER_PROVIDER, logs_api._LOGGER_PROVIDER


def _origin(url: str) -> tuple:
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username is not None or parsed.password is not None:
        raise ObservabilityPolicyError("destino nativo")
    return parsed.hostname, parsed.port or 443


def _native_options(token: str):
    raw_url = logfire_config.get_base_url_from_token(token, warn_unknown_region=False)
    origin = _origin(raw_url)

    class NativeSession(OTLPExporterHttpSession):
        def __init__(self):
            super().__init__()
            self.trust_env = False

        def send(self, request, **kwargs):
            if _origin(request.url) != origin:
                raise ObservabilityPolicyError("destino nativo")
            kwargs["allow_redirects"] = False
            return super().send(request, **kwargs)

        def _add_task(self, data, url, kwargs, exception):
            # DiskRetryer de Logfire 4.41.0 construye otra Session sin el guardia.
            # Conservamos los exportadores nativos y descartamos la cola diferida.
            return None

    def check_response(helper):
        # La validación nativa usa otra Session. Requests llama al hook antes de seguir la redirección.
        response = helper.response
        if _origin(response.url) != origin or response.is_redirect:
            raise RequestException("Destino nativo de telemetría rechazado")
        if urlsplit(response.url).path == "/v1/info" and response.status_code != 200:
            raise RequestException("Validación nativa de telemetría rechazada")

    return logfire.AdvancedOptions(base_url=raw_url, server_response_hook=check_response), NativeSession


def _fields(propagator) -> frozenset[bytes]:
    try:
        fields = frozenset(field.lower().encode("ascii") for field in propagator.fields)
    except (AttributeError, UnicodeError):
        raise ObservabilityPolicyError("campos del propagador") from None
    if fields & _CONTRACT_HEADERS:
        raise ObservabilityPolicyError("campos del propagador")
    return fields | {b"traceparent", b"tracestate", b"baggage"}


def _instrument_app(app: Any) -> None:
    if getattr(app.state, "_s13_instrumented", False):
        return
    logfire.instrument_fastapi(
        app,
        capture_headers=False,
        request_attributes_mapper=safe_request_attributes_mapper,
        server_request_hook=_safe_server_request_hook,
    )
    build_instrumented_stack = app.build_middleware_stack

    def build_stack():
        stack = build_instrumented_stack()

        async def without_incoming_context(scope, receive, send):
            if scope["type"] == "http":
                filtered_headers = _fields(propagate.get_global_textmap())
                headers = [
                    (key, value)
                    for key, value in scope.get("headers", ())
                    if key.lower() not in filtered_headers
                ]
                scope = {**scope, "headers": headers}
            await stack(scope, receive, send)

        return without_incoming_context

    app.build_middleware_stack = build_stack
    app.state._s13_instrumented = True
    app.state.langgraph_telemetry = True


def configure_observability(settings: Settings, app: Any | None = None, *, span_processors: Sequence = ()) -> bool:
    """Configura Logfire una sola vez y, si se da `app`, instrumenta FastAPI. Devuelve si hay exportación real.

    Debe llamarse al CREAR la aplicación (antes de que se construya su pila de middleware): instrumentar FastAPI dentro
    del `lifespan` no crea el span HTTP y deja los spans internos como raíces. Es idempotente: una segunda llamada no
    duplica la configuración ni las instrumentaciones. El ciclo de vida de los recursos asíncronos (pool, grafo) sigue
    en el `lifespan`; aquí solo hay configuración síncrona y sin conexiones."""
    global _configured_export, _configured_policy, _owned_providers
    check_environment()
    check_files(_CONFIG_DIR, _DATA_DIR)
    token = settings.logfire_token if settings.logfire_export_enabled else None
    export = bool(token and token.get_secret_value().strip())
    processors = (*span_processors, *EXTRA_SPAN_PROCESSORS)
    policy = (token if export else None, settings.app_env, _CONFIG_DIR, _DATA_DIR, processors)
    with _configuration_lock:
        current = _providers()
        if _owned_providers is None:
            if any(provider is not None for provider in current):
                raise ObservabilityPolicyError("proveedor global")
        elif any(provider is not owned for provider, owned in zip(current, _owned_providers, strict=True)):
            raise ObservabilityPolicyError("proveedor global")
        elif _configured_policy != policy:
            raise ObservabilityPolicyError("configuración propia conflictiva")

        original = propagate.get_global_textmap()
        if isinstance(original, (NoExtractTraceContextPropagator, WarnOnExtractTraceContextPropagator)):
            raise ObservabilityPolicyError("propagador global")
        _fields(original)

        if _owned_providers is None:
            original_session = logfire_config.OTLPExporterHttpSession
            advanced = None
            if export:
                advanced, logfire_config.OTLPExporterHttpSession = _native_options(token.get_secret_value())
            try:
                logfire.configure(
                    service_name="estimador-cag",
                    service_version="s13",
                    environment=settings.app_env,
                    send_to_logfire=export,
                    token=token.get_secret_value() if export else None,
                    config_dir=_CONFIG_DIR,
                    data_dir=_DATA_DIR,
                    console=False,
                    metrics=False,
                    distributed_tracing=True,
                    add_baggage_to_attributes=False,
                    inspect_arguments=False,
                    advanced=advanced,
                    additional_span_processors=[RedactSpanProcessor(), *processors],
                )
            finally:
                logfire_config.OTLPExporterHttpSession = original_session
            if propagate.get_global_textmap() is not original:
                raise ObservabilityPolicyError("propagador global")
            _owned_providers = _providers()
            _configured_policy = policy
            _configured_export = export
            logfire.instrument_httpx(capture_headers=False, capture_request_body=False, capture_response_body=False)
            logfire.instrument_asyncpg()
            logfire.instrument_psycopg()
            logger.info("observability_configured", export_enabled=export)
        if app is not None:
            _instrument_app(app)
        if propagate.get_global_textmap() is not original:
            raise ObservabilityPolicyError("propagador global")
        return export
