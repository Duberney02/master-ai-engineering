"""Logfire como complemento de Structlog (Sesión 13). Nunca se activa con la capacidad apagada.

Autorizaciones separadas: la exportación a Logfire exige `LOGFIRE_EXPORT_ENABLED=true` Y un token; sin ambas nada sale
del proceso (`send_to_logfire=False`). Las instrumentaciones automáticas se registran sin capturar cuerpos HTTP,
encabezados ni parámetros SQL: `instrument_httpx` y `instrument_fastapi` no capturan cuerpos ni cabeceras por defecto,
y `instrument_asyncpg` / `instrument_psycopg` se llaman con `enable_commenter=False` y sin `capture_parameters`. Los
spans de nodo llevan solo identificadores y cardinalidades. Los mensajes y trazas de excepciones registrados por las
instrumentaciones se redactan (un error de PostgreSQL puede citar el parámetro SQL): solo se conserva el tipo.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from types import MappingProxyType
from typing import Any

import logfire
import structlog
from opentelemetry.sdk.trace import Event, ReadableSpan, SpanProcessor
from opentelemetry.trace import Status

from app.config import Settings

logger = structlog.get_logger(__name__)


_URL_QUERY_DROPPED = ("url.query", "http.query")


def _without_query(value):
    """A URL or target without query string or fragment (query parameters can carry tokens or identifiers)."""
    return value.split("?", 1)[0].split("#", 1)[0] if isinstance(value, str) else value


_QUERY_IN_TEXT = re.compile(r"\?[^\s]*")
_HTTP_METHOD_KEYS = ("http.method", "http.request.method")


def _clean_attribute(key: str, value, is_http: bool):
    if key.endswith(("url", "target", "url.full")):
        return _without_query(value)
    if key == "logfire.msg" and isinstance(value, str):
        value = _QUERY_IN_TEXT.sub("", value)
        # Logfire builds HTTP span messages as `METHOD path  name='value' ...` (query parameters appended after two
        # spaces) BEFORE the processors run: keep only `METHOD path`.
        return re.split(r"\s{2,}", value, maxsplit=1)[0] if is_http else value
    return value


def safe_request_attributes_mapper(request, attributes):
    """`instrument_fastapi` mapper: records NONE of the validated endpoint arguments or validation errors.

    By default Logfire puts them on the HTTP span (`fastapi.arguments.values` / `.errors`), which exported the whole
    request body (the transcript) in the first real campaign. Returning an empty dict drops both and mutates nothing
    (the received structures belong to FastAPI); the span keeps method, route, status and timing."""
    return {}


class RedactSpanProcessor(SpanProcessor):
    """Last line of defence, applied to every span BEFORE any exporter (Logfire's own and any additional one).

    * Strips message, stacktrace and status description of recorded exceptions (a database error can quote the offending
      SQL parameter and a provider error can quote the prompt); only the exception type survives.
    * Strips the query string and fragment of URL attributes (and of the HTTP span message) and drops `url.query`.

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
            if e.name == "exception"
            else e
            for e in span.events
        )
        span._events = events  # type: ignore[attr-defined]
        if span.status.description:
            span._status = Status(span.status.status_code)  # type: ignore[attr-defined]
        attributes = span.attributes or {}
        is_http = any(k in attributes for k in _HTTP_METHOD_KEYS)
        cleaned = {k: _clean_attribute(k, v, is_http) for k, v in attributes.items() if k not in _URL_QUERY_DROPPED}
        if cleaned != dict(attributes):
            span._attributes = MappingProxyType(cleaned)  # type: ignore[attr-defined]


RedactExceptionsProcessor = RedactSpanProcessor  # previous name, kept for compatibility


# Test seam: processors appended here (e.g. a local in-memory exporter) are registered AFTER the redactor when the
# application configures observability at import time. Empty in production.
EXTRA_SPAN_PROCESSORS: list = []
_configured_export: bool | None = None


def configure_observability(settings: Settings, app: Any | None = None, *, span_processors: Sequence = ()) -> bool:
    """Configura Logfire una sola vez y, si se da `app`, instrumenta FastAPI. Devuelve si hay exportación real.

    Debe llamarse al CREAR la aplicación (antes de que se construya su pila de middleware): instrumentar FastAPI dentro
    del `lifespan` no crea el span HTTP y deja los spans internos como raíces. Es idempotente: una segunda llamada no
    duplica la configuración ni las instrumentaciones. El ciclo de vida de los recursos asíncronos (pool, grafo) sigue
    en el `lifespan`; aquí solo hay configuración síncrona y sin conexiones."""
    global _configured_export
    if _configured_export is not None:
        return _configured_export
    token = settings.logfire_token.get_secret_value() if settings.logfire_token else None
    export = bool(settings.logfire_export_enabled and token)
    logfire.configure(
        service_name="estimador-cag",
        send_to_logfire=export,
        token=token if export else None,
        console=False,
        inspect_arguments=False,
        additional_span_processors=[RedactSpanProcessor(), *span_processors, *EXTRA_SPAN_PROCESSORS],
    )
    if app is not None:
        logfire.instrument_fastapi(app, capture_headers=False, request_attributes_mapper=safe_request_attributes_mapper)
    logfire.instrument_httpx(capture_headers=False, capture_request_body=False, capture_response_body=False)
    logfire.instrument_asyncpg()
    logfire.instrument_psycopg()
    logger.info("observability_configured", export_enabled=export)
    _configured_export = export
    return export
