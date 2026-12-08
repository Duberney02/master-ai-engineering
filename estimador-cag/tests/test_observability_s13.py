"""Session 13 · observability privacy (S13-AC13, D07), offline.

The automatic instrumentations are global, so they run in a subprocess with an in-memory exporter. Export to Logfire
is a separate authorization and stays off: a token alone sends nothing.
"""

import asyncio
import json
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

import httpx
import pytest
from openai import AsyncOpenAI as RealAsyncOpenAI
from structlog.testing import capture_logs

from app.config import ModelPrice, Settings
from app.domain.adaptive_estimation import AdaptiveEstimationError
from app.foundation.llm import lifecycle
from app.foundation.llm.attempt import current_attempt
from app.foundation.llm.service import generate_from_messages
from app.foundation.llm.wrapper import Completion
from app.generation.agentic.reference_selection import SELECTION_ATTEMPTS
from tests._fakes import patch_settings
from tests._graph import TRANSCRIPT, GraphHarness, SelectionGenerator

PROBE = Path(__file__).parent / "_observability_probe.py"
SECRET = "TOP-SECRET-CLIENT-NAME"
pytestmark = [
    pytest.mark.filterwarnings("ignore:No logs or spans will be created"),
    pytest.mark.filterwarnings("ignore:Failed to introspect calling code"),  # Logfire sin configurar en estas pruebas
]


def _probe() -> dict:
    root = Path(__file__).parent.parent
    # A token present in the environment (as with a real deployment) must not enable any export by itself.
    env = {
        **os.environ,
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


def test_safe_request_attributes_mapper_keeps_only_the_route_template():
    from types import SimpleNamespace

    from app.foundation.observability import safe_request_attributes_mapper

    received = {"values": {"body": {"transcript": "secret"}}, "errors": [{"input": "secret"}]}
    snapshot = json.dumps(received)
    request = SimpleNamespace(scope={"route": SimpleNamespace(path="/api/v1/items/{item_id}")})
    assert safe_request_attributes_mapper(request, received) == {"http.route": "/api/v1/items/{item_id}"}
    assert safe_request_attributes_mapper(object(), received) == {}
    assert json.dumps(received) == snapshot  # the structures belong to FastAPI


def test_url_attributes_and_http_messages_lose_their_query_string():
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from app.foundation.observability import RedactSpanProcessor

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(RedactSpanProcessor())
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    with provider.get_tracer(__name__).start_as_current_span(
        "POST /v1/secret",
        attributes={"http.method": "POST", "http.route": "/v1/{id}", "http.target": "/v1/secret?token=secret"},
    ):
        pass
    span = exporter.get_finished_spans()[0]
    assert span.name == span.attributes["logfire.msg"] == "POST /v1/{id}"
    assert "secret" not in span.to_json()
    provider.shutdown()


# --- T15 · atributos seguros por nodo (S13R 7.1, AC20) ------------------------------------------------------------------
# Proveedores fake en la frontera del adaptador: cada intento marca el envío y, si procede, el usage observado en el
# observador de T6 (selección) o en el observador independiente del juez (validación). Sin llamadas reales.

CANARY = "S13R-AC20-CANARY-7f3a"
MODEL = "gpt-4o-mini"
SELECTION_UNIT_USD = (300 * 0.25 + 80 * 2.0) / 1_000_000  # tarifa de `GraphHarness`
JUDGE_UNIT_USD = (123 * 0.25 + 45 * 2.0) / 1_000_000
T15_SELECTION = {
    "selection_provider", "selection_model", "selection_reported_model", "selection_attempts_sent",
    "selection_local_hits", "selection_input_tokens", "selection_output_tokens", "selection_usage_state",
    "selection_cost_usd", "selection_cost_observed_usd",
}
T15_JUDGE = {
    "judge_status", "judge_model", "judge_attempts_sent", "judge_input_tokens", "judge_output_tokens",
    "judge_usage_state", "judge_cost_observed_usd",
}


class _CacheWriteFailed(Exception):
    """Fallo de la caché de completions posterior a la observación del usage (T6)."""


class _ScriptedSelection:
    """Selector fake: cada paso es `(observa_usage, resultado)`; el resultado es texto o una excepción."""

    def __init__(self, *steps):
        self.steps = list(steps)
        self.calls = 0

    async def __call__(self, messages, accept=None, **options) -> Completion:
        observe, outcome = self.steps[min(self.calls, len(self.steps) - 1)]
        self.calls += 1
        model = options.get("model", MODEL)
        if (observer := current_attempt.get()) is not None:
            observer.sending("openai", model)
            if observe:
                observer.observed(model, 300, 80)
        if isinstance(outcome, BaseException):
            raise outcome
        return Completion(text=outcome, model=model, provider="openai", input_tokens=300, output_tokens=80)


class _Judge:
    """Juez fake: `executed` responde; `before` falla tras el envío sin usage; `after` falla con usage observado."""

    def __init__(self, mode: str):
        self.mode = mode
        self.calls = 0

    async def __call__(self, messages, accept=None, **options) -> Completion:
        self.calls += 1
        model = options.get("model", MODEL)
        if (observer := current_attempt.get()) is not None:
            observer.sending("openai", model)
            if self.mode in ("executed", "after"):
                observer.observed(model, 123, 45)
        if self.mode != "executed":
            raise RuntimeError(CANARY)
        body = {"lines": [{"index": i, "supported": True, "reason": ""} for i in range(32)]}
        return Completion(text=json.dumps(body), model=model, provider="openai", input_tokens=123, output_tokens=45)


def _node(capfire, name: str) -> dict:
    spans = [
        s["attributes"]
        for s in capfire.exporter.exported_spans_as_dict()
        if s["name"].startswith("graph.node") and s["attributes"].get("node") == name
    ]
    assert len(spans) == 1, name
    return spans[0]


def _assert_redaction_keeps(attrs: dict) -> None:
    """El procesador de redacción conserva los atributos T15 y descarta cualquier otro (canario incluido)."""
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from app.foundation.observability import RedactSpanProcessor

    kept = {k: v for k, v in attrs.items() if k in T15_SELECTION | T15_JUDGE}
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(RedactSpanProcessor())
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    with provider.get_tracer(__name__).start_as_current_span(
        "graph.node {node}", attributes={**kept, "node": attrs["node"], "error.message": CANARY}
    ):
        pass
    exported = dict(exporter.get_finished_spans()[0].attributes)
    provider.shutdown()
    assert {k: exported.get(k) for k in kept} == kept
    assert CANARY not in json.dumps(exported)


def _stage(outcome, name: str) -> dict:
    return {stage.stage: stage.as_log() for stage in outcome.usage_by_stage}[name]


def _dump(capfire) -> str:
    return json.dumps(capfire.exporter.exported_spans_as_dict(), default=str)


async def test_s13r_selection_destination_and_consumption_on_the_generate_estimate_span(capfire):
    h = GraphHarness()
    await h.conductor.run(TRANSCRIPT, project=False)
    attrs = _node(capfire, "generate_estimate")
    assert attrs["selection_provider"] == "openai" and attrs["selection_model"] == MODEL
    assert attrs["selection_reported_model"] == MODEL
    assert attrs["selection_attempts_sent"] == 1 and attrs["selection_local_hits"] == 0
    assert attrs["selection_input_tokens"] == 300 and attrs["selection_output_tokens"] == 80
    assert attrs["selection_usage_state"] == "known"
    assert attrs["selection_cost_usd"] == pytest.approx(SELECTION_UNIT_USD)
    assert "selection_cost_observed_usd" not in attrs
    _assert_redaction_keeps(attrs)


@pytest.mark.parametrize(
    ("case", "steps", "raised"),
    [
        ("validation", [(True, "not json")], AdaptiveEstimationError),
        ("cache", [(True, _CacheWriteFailed(CANARY))], (AdaptiveEstimationError, _CacheWriteFailed)),
    ],
)
async def test_s13r_observed_selection_usage_survives_a_later_failure(capfire, case, steps, raised):
    selector = _ScriptedSelection(*steps)
    h = GraphHarness(selector=selector)
    with pytest.raises(raised):
        await h.conductor.run(TRANSCRIPT, project=False)
    attempts = SELECTION_ATTEMPTS if case == "validation" else 1
    _assert_observed_selection(capfire, selector, attempts)


async def test_s13r_observed_selection_usage_survives_a_later_cancellation(capfire):
    # Cancelación real de la ejecución mientras el proveedor sigue pendiente tras devolver el usage (barrera).
    observed, release = asyncio.Event(), asyncio.Event()

    class Pending(_ScriptedSelection):
        async def __call__(self, messages, accept=None, **options):
            self.calls += 1
            if (observer := current_attempt.get()) is not None:
                observer.sending("openai", MODEL)
                observer.observed(MODEL, 300, 80)
            observed.set()
            await release.wait()
            raise AssertionError("la barrera no se libera")

    selector = Pending()
    h = GraphHarness(selector=selector)
    task = asyncio.create_task(h.conductor.run(TRANSCRIPT, project=False))
    await asyncio.wait_for(observed.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    _assert_observed_selection(capfire, selector, 1)


def _assert_observed_selection(capfire, selector, attempts: int) -> None:
    assert selector.calls == attempts
    attrs = _node(capfire, "generate_estimate")
    assert attrs["failure_kind"]
    assert attrs["selection_provider"] == "openai" and attrs["selection_model"] == MODEL
    assert attrs["selection_attempts_sent"] == attempts
    assert attrs["selection_input_tokens"] == 300 * attempts and attrs["selection_output_tokens"] == 80 * attempts
    assert attrs["selection_usage_state"] == "known"
    assert attrs["selection_cost_usd"] == pytest.approx(SELECTION_UNIT_USD * attempts)
    assert CANARY not in _dump(capfire)
    _assert_redaction_keeps(attrs)


async def test_s13r_partial_selection_usage_is_never_reported_as_zero_cost(capfire):
    selector = _ScriptedSelection((True, "not json"), (False, "not json"))  # medido y después enviado sin usage
    h = GraphHarness(selector=selector)
    with pytest.raises(AdaptiveEstimationError):
        await h.conductor.run(TRANSCRIPT, project=False)
    attrs = _node(capfire, "generate_estimate")
    assert attrs["selection_attempts_sent"] == 2 and attrs["selection_usage_state"] == "partial"
    assert attrs["selection_input_tokens"] == 300 and attrs["selection_output_tokens"] == 80
    assert "selection_cost_usd" not in attrs
    assert attrs["selection_cost_observed_usd"] == pytest.approx(SELECTION_UNIT_USD)
    assert attrs["selection_cost_observed_usd"] > 0
    _assert_redaction_keeps(attrs)


async def test_s13r_judge_skipped_when_the_gate_is_off(capfire):
    h = GraphHarness(selector=SelectionGenerator())
    await h.conductor.run(TRANSCRIPT, project=False)
    attrs = _node(capfire, "validate_and_consolidate")
    assert attrs["judge_status"] == "skipped"
    assert not ({"judge_model", "judge_attempts_sent", "judge_usage_state"} & attrs.keys())


async def test_s13r_judge_executed_reports_model_invocation_and_observed_usage(capfire):
    h = GraphHarness(hallucination_gate_enabled=True, hallucination_judge_model=MODEL)
    h.rag_generator = judge = _Judge("executed")
    outcome = await h.conductor.run(TRANSCRIPT, project=False)
    assert judge.calls == 1
    attrs = _node(capfire, "validate_and_consolidate")
    assert attrs["judge_status"] == "executed" and attrs["judge_model"] == MODEL
    assert attrs["judge_attempts_sent"] == 1 and attrs["judge_usage_state"] == "known"
    assert attrs["judge_input_tokens"] == 123 and attrs["judge_output_tokens"] == 45
    assert attrs["judge_cost_observed_usd"] == pytest.approx(JUDGE_UNIT_USD)
    validation = _stage(outcome, "validation")
    assert validation["input_tokens"] == 123 and validation["output_tokens"] == 45
    _assert_redaction_keeps(attrs)


@pytest.mark.parametrize("mode", ["before", "after"])
async def test_s13r_failed_judge_keeps_its_attempt_and_the_gate_falls_back_to_the_anchors(capfire, mode):
    h = GraphHarness(hallucination_gate_enabled=True, hallucination_judge_model=MODEL)
    h.rag_generator = judge = _Judge(mode)
    with capture_logs() as logs:
        outcome = await h.conductor.run(TRANSCRIPT, project=False)
    assert judge.calls == 1  # sin reintentos ni límites de la selección aplicados al juez
    # El gate vuelve al control por anclas: aviso histórico del logger, solo con el tipo de error.
    fallback = [e for e in logs if e["event"] == "agent_gate_judge_failed"]
    assert fallback == [{"event": "agent_gate_judge_failed", "error_type": "RuntimeError", "log_level": "warning"}]
    assert outcome.agent["graph_status"] == "validated"
    attrs = _node(capfire, "validate_and_consolidate")
    assert attrs["judge_status"] == "failed" and attrs["judge_model"] == MODEL
    assert attrs["judge_attempts_sent"] == 1
    validation = _stage(outcome, "validation")
    if mode == "after":
        assert attrs["judge_usage_state"] == "known"
        assert attrs["judge_input_tokens"] == 123 and attrs["judge_output_tokens"] == 45
        assert attrs["judge_cost_observed_usd"] == pytest.approx(JUDGE_UNIT_USD)
        assert validation["input_tokens"] == 123 and validation["known_subtotal_usd"] == pytest.approx(JUDGE_UNIT_USD)
    else:
        assert attrs["judge_usage_state"] == "unknown"
        assert attrs["judge_input_tokens"] == 0 and attrs["judge_output_tokens"] == 0
        assert "judge_cost_observed_usd" not in attrs
        assert validation["input_tokens"] == 0 and validation["known_subtotal_usd"] is None
    assert CANARY not in _dump(capfire) and CANARY not in json.dumps(logs, default=str)
    _assert_redaction_keeps(attrs)


# --- R3 · consumo del juez con fallback (H4 de la auditoría, AC09 y AC20) -----------------------------------------------
# SDK de OpenAI REAL con `httpx.MockTransport`: nada sale a la red ni se factura. Solo el juez pasa por el adaptador
# (`generate_from_messages`, con fallback configurado); clasificador y selector siguen siendo fakes.

FALLBACK_MODEL = "gpt-4o"
FALLBACK_UNIT_USD = (123 * 2.5 + 45 * 10.0) / 1_000_000


def _judge_transport(mocker, *steps) -> list[str]:
    """Cada paso es `(estado HTTP, usage)` para el n-ésimo envío del juez; devuelve los modelos enviados."""
    sent: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content)["model"])
        status, usage = steps[len(sent) - 1]
        if status != 200:
            return httpx.Response(status, json={"error": {"message": CANARY, "type": "server_error"}})
        verdict = {"lines": [{"index": i, "supported": True, "reason": ""} for i in range(32)]}
        body = {
            "id": "chatcmpl-s13r-r3", "object": "chat.completion", "created": 0, "model": sent[-1],
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": json.dumps(verdict)}}],
        }
        if usage is not None:
            body["usage"] = {"prompt_tokens": usage[0], "completion_tokens": usage[1], "total_tokens": sum(usage)}
        return httpx.Response(200, json=body)

    def client(**kwargs):
        return RealAsyncOpenAI(**kwargs, http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))

    mocker.patch("app.foundation.llm.service.AsyncOpenAI", side_effect=client)
    return sent


@pytest.mark.parametrize(("case", "steps"), [
    ("primary-only", [(200, (123, 45))]),
    ("fallback-partial", [(500, None), (200, (123, 45))]),
    ("fallback-unknown", [(500, None), (200, None)]),
])
async def test_s13r_r3_judge_fallback_keeps_every_adapter_dispatch(mocker, monkeypatch, capfire, case, steps):
    monkeypatch.setattr(lifecycle, "utc_today", lambda: date(2026, 12, 8))
    h = GraphHarness(
        hallucination_gate_enabled=True, hallucination_judge_model=MODEL, llm_retries=0,
        fallback_provider="openai", fallback_model=FALLBACK_MODEL,
        model_prices={MODEL: ModelPrice(input=0.25, output=2.0), FALLBACK_MODEL: ModelPrice(input=2.5, output=10.0)},
    )
    patch_settings(mocker, h.cfg)
    h.rag_generator = generate_from_messages
    sent = _judge_transport(mocker, *steps)
    outcome = await h.conductor.run(TRANSCRIPT, project=False)

    assert sent == [MODEL, FALLBACK_MODEL][: len(steps)]  # cada envío del adaptador llega al transporte una vez
    attrs = _node(capfire, "validate_and_consolidate")
    validation = _stage(outcome, "validation")
    assert attrs["judge_status"] == "executed" and attrs["judge_model"] == sent[-1]
    assert attrs["judge_attempts_sent"] == validation["attempts_sent"] == len(steps)
    assert validation["calls"] == 1  # una invocación del juez, aunque el adaptador envíe dos veces
    if case == "primary-only":  # control histórico: un envío medido
        assert attrs["judge_usage_state"] == "known" and validation["unknown_calls"] == 0
        assert attrs["judge_input_tokens"] == 123 and attrs["judge_output_tokens"] == 45
        assert attrs["judge_cost_observed_usd"] == pytest.approx(JUDGE_UNIT_USD)
        assert validation["measured"] is True and validation["cost_usd"] == pytest.approx(JUDGE_UNIT_USD)
    elif case == "fallback-partial":  # primario enviado sin usage + fallback medido: subtotal parcial, nunca total
        assert attrs["judge_usage_state"] == "partial" and validation["unknown_calls"] == 1
        assert attrs["judge_input_tokens"] == 123 and attrs["judge_output_tokens"] == 45
        assert attrs["judge_cost_observed_usd"] == pytest.approx(FALLBACK_UNIT_USD)
        assert validation["measured"] is False and validation["cost_usd"] is None
        assert validation["known_subtotal_usd"] == pytest.approx(FALLBACK_UNIT_USD)
    else:  # ambos envíos sin usage: desconocido, nunca coste cero
        assert attrs["judge_usage_state"] == "unknown" and validation["unknown_calls"] == 2
        assert attrs["judge_input_tokens"] == 0 and attrs["judge_output_tokens"] == 0
        assert "judge_cost_observed_usd" not in attrs
        assert validation["measured"] is False and validation["cost_usd"] is None
        assert validation["known_subtotal_usd"] is None
    assert CANARY not in _dump(capfire)
    _assert_redaction_keeps(attrs)
