"""Cancelación y fronteras de escritura con el motor LangGraph (S13 remediation, tarea 5.1; AC09, AC13, AC14, AC22).

Offline: fakes en las fronteras del proveedor, del retrieval, de Redis (fakeredis) y del SQL. Las barreras son
explícitas y cada espera está acotada (`GATE_SECONDS`): si la ruta no observa la desconexión, la barrera se libera y la
solicitud termina, de modo que el comportamiento de la base se registra como desenlace observable y no como bloqueo.
Nada de esto acredita calidad semántica. El arnés Go→Python (`TestS13CancellationThroughPython`) cubre REST y SSE;
aquí se cubren `from-transcript` en ASGI, la ruta de sesiones y la caracterización conversacional.
"""

import asyncio
import json

import fakeredis
import pytest
from structlog.testing import capture_logs

from app.api.sessions import estimate_in_session, get_session_state
from app.dependencies import get_adaptive_conductor, get_grounded_estimator
from app.domain.session_estimation import SessionEstimationService
from app.generation.conversation.anchors import AnchorMatch
from app.generation.conversation.compression import CompressionPolicy
from app.generation.conversation.sessions import SessionStore
from app.generation.rag.idempotency import KEY_PREFIX, IdempotencyStore
from app.main import app
from tests import _agent_scope
from tests._acb import METADATA_MARKER
from tests._acb import ScriptedGenerator as CagGenerator
from tests._adaptive import TRANSCRIPT, agent_harness, settings
from tests._graph import GraphHarness, SelectionGenerator
from tests._grounded import ESTIMATE_KEY, build_estimator, configure_keys
from tests.test_adaptive_integration import FakeGuardrails, request

try:  # T6: la base no tiene observador de intento; sin él el fake no marca el envío
    from app.foundation.llm.attempt import current_attempt
except ImportError:  # pragma: no cover - solo en la sonda retrospectiva
    current_attempt = None

pytestmark = [
    pytest.mark.filterwarnings("ignore:No logs or spans will be created"),
    pytest.mark.filterwarnings("ignore:Failed to introspect calling code"),
]

GATE_SECONDS = 2.0
CANCELLED_DETAIL = {"detail": "La solicitud se canceló."}
IDEMPOTENCY_KEY = "s13r-block5-key"


class Gate:
    """Barrera acotada: anota la entrada y la cancelación; tras `GATE_SECONDS` deja seguir (desenlace de la base)."""

    def __init__(self):
        self.entered = asyncio.Event()
        self.cancelled = False

    async def hold(self):
        self.entered.set()
        try:
            await asyncio.wait_for(asyncio.Event().wait(), GATE_SECONDS)
        except TimeoutError:
            pass
        except asyncio.CancelledError:
            self.cancelled = True
            raise


async def _server_side(disconnected: asyncio.Event, gate: Gate, apply):
    """La operación ya enviada se aplica en el servidor aunque el cliente cancele (confirmación tras desconexión)."""
    server = asyncio.ensure_future(_after(disconnected, apply))
    gate.entered.set()
    try:
        await asyncio.shield(server)
    except asyncio.CancelledError:
        gate.cancelled = True
        raise
    return server


async def _after(disconnected: asyncio.Event, apply):
    try:
        await asyncio.wait_for(disconnected.wait(), GATE_SECONDS)
    except TimeoutError:
        pass
    await asyncio.sleep(0)
    return await apply()


def _terminals(logs):
    names = ("estimate_strategy_cancelled", "estimate_strategy_completed", "estimate_strategy_failed")
    return [e for e in logs if e["event"] in names]


def _observed(case, *, terminals, **values):
    """Registra todas las observaciones antes de afirmar, para clasificar cada aserción por separado."""
    summary = [
        (e["event"], (e.get("usage_by_stage") or {}).get("selection", {}).get("input_tokens")) for e in terminals
    ]
    print("S13R-OBS", case, json.dumps({**values, "terminals": summary}, default=str))


async def _settle():
    for _ in range(5):
        await asyncio.sleep(0.02)


# --- ASGI ------------------------------------------------------------------------------------------------------------


async def _asgi_post(path: str, body: bytes, headers: dict, disconnected: asyncio.Event, timeout: float = 6.0):
    """Llama a la aplicación ASGI real: entrega el cuerpo y después `http.disconnect` cuando la prueba lo indica."""
    sent: list[dict] = []
    delivered = False

    async def receive():
        nonlocal delivered
        if not delivered:
            delivered = True
            return {"type": "http.request", "body": body, "more_body": False}
        await disconnected.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
        "client": ("127.0.0.1", 50000),
        "server": ("test", 80),
    }
    await asyncio.wait_for(app(scope, receive, send), timeout)
    start = next(m for m in sent if m["type"] == "http.response.start")
    payload = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return start["status"], json.loads(payload) if payload else None


class GatedSelection(SelectionGenerator):
    """Proveedor de selección pendiente: marca el envío (T6) y espera en la barrera."""

    def __init__(self, gate: Gate):
        super().__init__()
        self.gate = gate

    async def __call__(self, messages, accept=None, **options):
        self.calls.append(messages)
        if current_attempt is not None and (observer := current_attempt.get()) is not None:
            observer.sending("openai", options.get("model", "gpt-4o-mini"))
        await self.gate.hold()
        self.calls.pop()
        return await super().__call__(messages, accept, **options)


class RedisProbe:
    """Redis efectivo (fakeredis) con barreras en la frontera de `idempotency.set` de la ruta."""

    def __init__(self, mode: str, disconnected: asyncio.Event, selector):
        self.server = fakeredis.FakeServer()
        self.mode = mode
        self.disconnected = disconnected
        self.selector = selector
        self.gate = Gate()
        self.set_calls = 0
        self.after_cancel: list[str] = []
        self.server_task = None

    def independent(self):
        return fakeredis.aioredis.FakeRedis(server=self.server, decode_responses=True)

    def client(self):
        probe = self

        class Client(fakeredis.aioredis.FakeRedis):
            async def __aenter__(self):
                write_phase = bool(probe.selector.calls) and probe.mode == "before"
                if probe.gate.cancelled:
                    probe.after_cancel.append("connect")
                if write_phase and not probe.gate.entered.is_set():
                    await probe.gate.hold()  # la escritura aún no ha empezado
                return await super().__aenter__()

            async def set(self, name, value, *args, **kwargs):
                probe.set_calls += 1
                if probe.gate.cancelled:
                    probe.after_cancel.append("set")
                original = super().set
                if probe.mode == "during":
                    await probe.gate.hold()  # enviada sin confirmar
                    return await original(name, value, *args, **kwargs)
                if probe.mode == "applied-after-disconnect":
                    probe.server_task = await _server_side(
                        probe.disconnected, probe.gate, lambda: original(name, value, *args, **kwargs)
                    )
                    return probe.server_task.result()
                result = await original(name, value, *args, **kwargs)
                if probe.mode == "confirmed":
                    await probe.gate.hold()  # Redis ya confirmó; la ruta aún no ha respondido
                return result

        return Client(server=self.server, decode_responses=True)


@pytest.fixture
def native_active(monkeypatch):
    configure_keys(monkeypatch)
    app.dependency_overrides[get_grounded_estimator] = lambda: build_estimator()

    def build(h):
        app.dependency_overrides[get_adaptive_conductor] = lambda: h.conductor

    yield build
    app.dependency_overrides.clear()


def _gated_search(monkeypatch, gate: Gate):
    original = _agent_scope.Searcher.search

    async def search(self, spec):
        if not gate.entered.is_set():  # solo la primera búsqueda queda pendiente
            await gate.hold()
        return await original(self, spec)

    monkeypatch.setattr(_agent_scope.Searcher, "search", search)


FROM_TRANSCRIPT_CASES = ["provider", "retrieval", "before", "during", "applied-after-disconnect", "confirmed"]


@pytest.mark.parametrize("case", FROM_TRANSCRIPT_CASES)
async def test_from_transcript_active_disconnect_cancels_and_leaves_only_confirmed_writes(native_active, monkeypatch, case):
    """AC13/AC09/AC22: http.disconnect en proveedor, retrieval y las tres fronteras de `idempotency.set`."""
    disconnected = asyncio.Event()
    provider_gate = Gate()
    selector = GatedSelection(provider_gate) if case == "provider" else SelectionGenerator()
    h = GraphHarness(selector=selector)
    probe = RedisProbe(case if case not in ("provider", "retrieval") else "none", disconnected, selector)
    store = IdempotencyStore(ttl=60, redis_factory=probe.client)
    h.conductor._idempotency = store
    h.idempotency = store
    search_gate = Gate()
    if case == "retrieval":
        _gated_search(monkeypatch, search_gate)
    gate = {"provider": provider_gate, "retrieval": search_gate}.get(case, probe.gate)
    native_active(h)
    body = json.dumps({"transcript": TRANSCRIPT, "idempotency_key": IDEMPOTENCY_KEY}).encode()
    headers = {"content-type": "application/json", "x-api-key": ESTIMATE_KEY}

    with capture_logs() as logs:
        call = asyncio.create_task(_asgi_post("/v1/estimate/from-transcript", body, headers, disconnected))
        await asyncio.wait_for(gate.entered.wait(), 5)
        selection_calls = len(selector.calls)
        disconnected.set()
        status, payload = await call
        await _settle()
        if probe.server_task is not None:
            await asyncio.wait_for(probe.server_task, 5)

    keys = [k async for k in probe.independent().scan_iter(f"{KEY_PREFIX}*")]
    expected_stored = case in ("applied-after-disconnect", "confirmed")
    terminals = _terminals(logs)
    _observed(case, status=status, cancelled=gate.cancelled, sent=selection_calls, after=len(selector.calls),
              stored=bool(keys), sets=probe.set_calls, later=probe.after_cancel, terminals=terminals)
    assert (status, payload) == (499, CANCELLED_DETAIL)  # 499 saneado, sin trazas ni contenido
    assert gate.cancelled  # la llamada pendiente se canceló
    assert selection_calls == (0 if case == "retrieval" else 1)  # acto de envío de la selección
    assert len(selector.calls) == selection_calls  # nada se envía después de la desconexión
    assert bool(keys) is expected_stored  # estado efectivo de Redis por lectura independiente
    assert probe.set_calls == (1 if case in ("during", "applied-after-disconnect", "confirmed") else 0)
    assert probe.after_cancel == []  # sin operaciones posteriores
    assert [e["event"] for e in terminals] == ["estimate_strategy_cancelled"]  # un terminal, cero éxitos
    if case not in ("provider", "retrieval"):
        selection = terminals[0]["usage_by_stage"]["selection"]
        assert selection["calls"] == 1 and selection["input_tokens"] == 300  # consumo observado conservado


# --- Ruta de sesiones con el motor activo (prueba conjunta) -----------------------------------------------------------


class SqlHistory:
    """Historial SQL simulado: `rows` es el estado confirmado, leído por la prueba sin pasar por la ruta."""

    def __init__(self, mode: str, disconnected: asyncio.Event, *, returns: int | None = 11):
        self.mode = mode
        self.disconnected = disconnected
        self.returns = returns
        self.gate = Gate()
        self.rows: dict[int, dict] = {}
        self.calls = 0
        self.server_task = None

    def _commit(self, kwargs):
        if self.returns is not None:
            self.rows[self.returns] = {"conversation_id": kwargs.get("conversation_id")}
        return self.returns

    async def save(self, request, outcome, requested_at, **kwargs):
        self.calls += 1
        if self.mode == "uncommitted":
            await self.gate.hold()
            return self._commit(kwargs)
        if self.mode == "applied-after-disconnect":

            async def apply():
                return self._commit(kwargs)

            self.server_task = await _server_side(self.disconnected, self.gate, apply)
            return self.server_task.result()
        result = self._commit(kwargs)
        if self.mode == "confirmed":
            await self.gate.hold()
        return result


class Connection:
    def __init__(self, disconnected: asyncio.Event):
        self.disconnected = disconnected

    async def receive(self):
        await self.disconnected.wait()
        return {"type": "http.disconnect"}


def _session_call(store, session, service, history, disconnected, current=None, prompt_version="v4"):
    current = current or request()
    return asyncio.create_task(
        estimate_in_session(
            session.session_id,
            Connection(disconnected),
            transcript=current.description,
            attachments=[],
            project_type=current.project_type,
            detail_level=current.detail_level,
            output_format=current.output_format,
            reference_projects=None,
            prompt_version=prompt_version,
            tier=None,
            store=store,
            service=service,
            history=history,
        )
    )


@pytest.mark.parametrize("mode", ["uncommitted", "applied-after-disconnect", "confirmed"])
async def test_session_route_disconnect_during_sql_after_the_engine_returned_emits_one_cancelled_terminal(mode):
    """AC09/G01/AC14: tras el retorno del conductor con uso observado, desconexión durante `history.save`."""
    from fastapi import HTTPException

    disconnected = asyncio.Event()
    h = GraphHarness()
    service = SessionEstimationService(h.cfg, guardrails=FakeGuardrails(), generate=CagGenerator(), adaptive=h.conductor)
    store = SessionStore()
    session = store.create()
    history = SqlHistory(mode, disconnected)

    with capture_logs() as logs:
        task = _session_call(store, session, service, history, disconnected)
        await asyncio.wait_for(history.gate.entered.wait(), 5)
        disconnected.set()
        with pytest.raises(HTTPException) as error:
            await task
        await _settle()
        if history.server_task is not None:
            await asyncio.wait_for(history.server_task, 5)

    terminals = _terminals(logs)
    _observed(mode, status=error.value.status_code, cancelled=history.gate.cancelled, saves=history.calls,
              rows=bool(history.rows), sent=len(h.selector.calls), turns=session.turns_total, terminals=terminals)
    assert error.value.status_code == 499 and error.value.detail == CANCELLED_DETAIL["detail"]
    assert history.gate.cancelled and history.calls == 1  # sin reintento ni operación posterior
    assert bool(history.rows) is (mode != "uncommitted")  # confirmada antes, tras la desconexión o sin confirmar
    assert len(h.selector.calls) == 1 and session.turns_total == 1  # el turno en memoria ya estaba confirmado
    assert [e["event"] for e in terminals] == ["estimate_strategy_cancelled"]
    selection = terminals[0]["usage_by_stage"]["selection"]
    assert selection["calls"] == 1 and selection["input_tokens"] == 300


# --- Caracterización conversacional (GREEN/GREEN, camino histórico) ----------------------------------------------------


class MetadataGenerator(CagGenerator):
    """Metadatos distintos por turno y barrera opcional en la llamada de estimación o de metadatos."""

    def __init__(self, gate: Gate | None = None, gate_on: str = ""):
        super().__init__()
        self.gate = gate
        self.gate_on = gate_on
        self.metadata_calls = 0

    async def __call__(self, messages, accept=None, **options):
        system = messages[0]["content"]
        is_metadata = METADATA_MARKER in system
        if is_metadata:
            self.metadata_calls += 1
        if self.gate is not None and self.gate_on == ("metadata" if is_metadata else "estimation"):
            await self.gate.hold()
        completion = await super().__call__(messages, accept, **options)
        if is_metadata:
            completion.text = json.dumps({"project_name": f"Proyecto {self.metadata_calls}"})
        return completion


class GatedDetector:
    def __init__(self, gate: Gate | None = None, anchor_marker: str | None = None):
        self.gate = gate
        self.anchor_marker = anchor_marker
        self.calls = 0

    async def detect(self, user, assistant):
        self.calls += 1
        if self.gate is not None:
            await self.gate.hold()
        if self.anchor_marker and self.anchor_marker in user:
            return AnchorMatch(rules=("deadline",), source="heuristic")
        return None


class GatedSummarizer:
    def __init__(self, gate: Gate | None = None):
        self.gate = gate
        self.calls = 0

    async def summarize(self, previous, turns):
        self.calls += 1
        if self.gate is not None:
            await self.gate.hold()
        return f"Resumen de {len(turns)} turnos.", []


def _historical_service(generator, detector, summarizer):
    cfg = settings(adaptive_estimation_enabled=False)
    return SessionEstimationService(
        cfg, guardrails=FakeGuardrails(), generate=generator, compression=CompressionPolicy(detector, summarizer)
    )


async def _state(store, session):
    """La consulta siguiente (`GET /sessions/{id}?include_memory=true`) más la cola interna de retirados."""
    public = await get_session_state(session.session_id, include_memory=True, store=store)
    return public.model_dump(mode="json"), list(session.history._retired)


CONVERSATION_CASES = [
    "before_record_turn",
    "after_record_turn_sql_uncommitted",
    "after_record_turn_sql_confirmed",
    "inside_detector",
    "inside_summary_with_anchor_kept",
]


@pytest.mark.parametrize("case", CONVERSATION_CASES)
async def test_conversation_state_at_each_historical_cancellation_boundary(case):
    """AC14 GG: par, metadatos, retirados, anclas, resumen y `last_turn` vistos por la consulta siguiente."""
    from fastapi import HTTPException

    gate = Gate()
    compressing = case.startswith("inside")
    generator = MetadataGenerator(gate if case == "before_record_turn" else None, "estimation")
    detector = GatedDetector(gate if case == "inside_detector" else None, anchor_marker="ANCLA")
    summarizer = GatedSummarizer(gate if case == "inside_summary_with_anchor_kept" else None)
    service = _historical_service(generator, detector, summarizer)
    store = SessionStore()
    session = store.create()
    session.history.max_turns = 1 if compressing else 6
    # turno previo confirmado por la propia ruta, conectado
    first = SqlHistory("plain", asyncio.Event(), returns=1)
    previous = request(description=TRANSCRIPT + " ANCLA: fecha límite el 30 de junio.")
    await _session_call(store, session, service, first, asyncio.Event(), current=previous)
    if case == "inside_summary_with_anchor_kept":
        session.history.add_turn("turno intermedio sin compromiso", "{}")  # dos retirados para el siguiente turno
        session.turns_total += 1
    before, retired_before = await _state(store, session)
    turns_before = session.turns_total
    assert before["last_turn"] is not None

    disconnected = asyncio.Event()
    sql_mode = "confirmed" if case == "after_record_turn_sql_confirmed" else "uncommitted"
    second_history = SqlHistory(sql_mode, disconnected, returns=2)
    if case.startswith("after_record_turn"):
        gate = second_history.gate
    task = _session_call(store, session, service, second_history, disconnected)
    await asyncio.wait_for(gate.entered.wait(), 5)
    disconnected.set()
    with pytest.raises(HTTPException) as error:
        await task
    await _settle()
    after, retired_after = await _state(store, session)

    assert error.value.status_code == 499 and gate.cancelled and not session.lock.locked()
    if case == "before_record_turn":
        assert after == before and retired_after == retired_before  # nada confirmado
        assert second_history.calls == 0
        return
    assert session.turns_total == turns_before + 1  # par y contador publicados
    assert after["project_metadata"]["project_name"] == f"Proyecto {generator.metadata_calls}"
    if case.startswith("after_record_turn"):
        assert after["recent_message_count"] == before["recent_message_count"] + 2
        assert after["last_turn"]["turn_index"] == session.turns_total  # `_observe_turn` precede al SQL
        assert (after["anchors"], after["summary"]) == (before["anchors"], before["summary"])
        # `history.save=None` no es SQL confirmado: aquí distinguimos confirmado y no confirmado por lectura directa
        assert bool(second_history.rows) is (sql_mode == "confirmed") and second_history.calls == 1
        return
    # dentro de la compresión: la cola ya se drenó, el resumen no se publicó y `last_turn` sigue siendo el anterior
    assert retired_after == [] and after["last_turn"] == before["last_turn"] and second_history.calls == 0
    assert after["summary"] == before["summary"]
    if case == "inside_detector":
        assert after["anchors"] == before["anchors"] and summarizer.calls == 0
    else:
        added = after["anchors"][len(before["anchors"]):]
        assert after["anchors"][: len(before["anchors"])] == before["anchors"]
        assert len(added) == 1 and "ANCLA" in added[0]  # el ancla añadida durante la compresión se conserva
        assert summarizer.calls == 1


@pytest.mark.parametrize("returns", [None, 7])
async def test_connected_turn_distinguishes_history_disabled_from_confirmed_sql(returns):
    """GG: `history.save=None` (persistencia desactivada) frente a SQL confirmado, con la conexión abierta."""
    service = _historical_service(MetadataGenerator(), GatedDetector(), GatedSummarizer())
    store = SessionStore()
    session = store.create()
    history = SqlHistory("plain", asyncio.Event(), returns=returns)
    response = await _session_call(store, session, service, history, asyncio.Event())
    assert response.estimation_id == returns and history.calls == 1
    assert bool(history.rows) is (returns is not None) and session.last_turn is not None


async def test_connected_adaptive_turn_with_internal_compression_exhaustion_is_saved():
    """GG: el agotamiento interno del plazo degrada la compresión y permite el guardado si la conexión sigue abierta."""

    class Endless:
        calls = 0

        async def apply(self, history):
            Endless.calls += 1
            await asyncio.sleep(30)

    h = agent_harness(adaptive_request_deadline_seconds=1.5, agent_max_seconds=1.0, agent_call_timeout_seconds=0.5)
    service = SessionEstimationService(
        h.cfg, guardrails=FakeGuardrails(), generate=CagGenerator(), adaptive=h.conductor, compression=Endless()
    )
    store = SessionStore()
    session = store.create()
    history = SqlHistory("plain", asyncio.Event(), returns=3)
    with capture_logs() as logs:
        response = await asyncio.wait_for(_session_call(store, session, service, history, asyncio.Event()), 10)
    assert Endless.calls == 1 and any(e["event"] == "compression_deadline_exceeded" for e in logs)
    assert response.estimation_id == 3 and history.rows and session.last_turn is not None


async def test_from_transcript_with_the_engine_off_keeps_the_historical_route_without_499(monkeypatch):
    """GG: con el interruptor apagado `from-transcript` no observa la desconexión y conserva su desenlace."""
    gate = Gate()

    from tests._grounded import BRIEF, ScriptedGenerator, estimate_payload

    class GatedRag(ScriptedGenerator):
        async def __call__(self, messages, accept=None, **options):
            if not gate.entered.is_set():
                await gate.hold()
            return await super().__call__(messages, accept, **options)

    configure_keys(monkeypatch)
    store = IdempotencyStore(ttl=60)
    app.dependency_overrides[get_grounded_estimator] = lambda: build_estimator(generator=GatedRag(BRIEF, estimate_payload()), store=store)
    app.dependency_overrides[get_adaptive_conductor] = lambda: None
    disconnected = asyncio.Event()
    body = json.dumps({"transcript": TRANSCRIPT, "idempotency_key": IDEMPOTENCY_KEY}).encode()
    try:
        call = asyncio.create_task(
            _asgi_post(
                "/v1/estimate/from-transcript",
                body,
                {"content-type": "application/json", "x-api-key": ESTIMATE_KEY},
                disconnected,
            )
        )
        await asyncio.wait_for(gate.entered.wait(), 5)
        disconnected.set()
        status, payload = await call
    finally:
        app.dependency_overrides.clear()
    assert status == 200 and not gate.cancelled and "modules" in payload
    assert await store.get(IDEMPOTENCY_KEY) is not None
