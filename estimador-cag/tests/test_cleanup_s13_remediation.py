"""Fronteras de limpieza y pertenencia bajo cancelación y altas concurrentes."""

import asyncio
import functools
import os
import types
from contextvars import ContextVar

import pytest
from sqlalchemy import text

from app import dependencies
from app import main as main_module
from app.foundation.persistence import checkpoints, cleanup, database
from app.foundation.persistence.database import SessionLocal, create_engine_from_settings, get_sessionmaker
from app.main import create_app, lifespan
from tests._fakes import patch_settings
from tests._graph import GraphHarness
from tests._logcheck import assert_no_leak, capture_logs, require_event

DATABASE = os.environ.get("TEST_DATABASE_URL")
# Configuración por aplicación al entrar en su lifespan (la base la lee de `get_settings()`; el árbol actual, del estado).
_APP_SETTINGS: ContextVar = ContextVar("s13_app_settings")


def _graph_pool(app):
    runtime = getattr(app.state, "graph_runtime", None)
    return runtime.resources.pool if runtime is not None else None


@pytest.mark.asyncio
async def test_cleanup_budget_starts_at_first_close_and_continues_after_failure():
    order = []
    loop = asyncio.get_running_loop()

    async def failing(quota):
        order.append(("failing", quota))
        raise OSError("CANARIO-CIERRE-S13")

    async def healthy(quota):
        order.append(("healthy", quota))

    operation = cleanup.Cleanup()
    assert operation.deadline is None
    started = loop.time()
    with pytest.raises(cleanup.CleanupError) as result:
        await operation.run((("failing", failing), ("healthy", healthy)))
    assert "CANARIO" not in str(result.value)
    assert operation.deadline - started == pytest.approx(9, abs=0.05)
    assert [name for name, _ in order] == ["failing", "healthy"]
    assert order[0][1] == pytest.approx(3, abs=0.05)
    assert order[1][1] == pytest.approx(4.5, abs=0.05)


@pytest.mark.asyncio
async def test_cleanup_keeps_first_cancellation_and_retains_unconfirmed_work():
    entered, release, later = asyncio.Event(), asyncio.Event(), asyncio.Event()
    original = asyncio.CancelledError("original")
    task = None

    async def sticky(_):
        entered.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            await release.wait()

    async def last(_):
        later.set()

    try:
        operation = cleanup.Cleanup(budget=0.18)
        task = asyncio.create_task(operation.run((("sticky", sticky), ("last", last)), original))
        await entered.wait()
        task.cancel("segunda")
        await asyncio.sleep(0)
        task.cancel("tercera")
        with pytest.raises(asyncio.CancelledError) as result:
            await task
        assert result.value is original and later.is_set()
        assert any(pending.get_name() == "s13-close-sticky" and not pending.done() for pending in cleanup._pending)
    finally:
        release.set()
        await asyncio.sleep(0)
        await asyncio.sleep(0)
    assert not cleanup._pending


@pytest.mark.asyncio
async def test_partial_checkpoint_setup_preserves_exception_and_original_deadline(monkeypatch):
    original = RuntimeError("fixture setup")
    closed = []

    class Pool:
        max_size = 2

        def __init__(self, **kwargs):
            assert kwargs["open"] is False

        async def open(self, **kwargs):
            assert kwargs["wait"] is True

        async def close(self, timeout):
            closed.append(timeout)

    class Saver:
        def __init__(self, pool):
            pass

        async def setup(self):
            raise original

    monkeypatch.setattr(checkpoints, "AsyncConnectionPool", Pool)
    monkeypatch.setattr(checkpoints, "AsyncPostgresSaver", Saver)
    operation = cleanup.Cleanup()
    with pytest.raises(RuntimeError) as result:
        await checkpoints.open_checkpointer("postgresql+asyncpg://synthetic@localhost/test", cleanup=operation)
    assert result.value is original and 0 < closed[0] <= 4.5
    deadline = operation.deadline
    with pytest.raises(RuntimeError, match="fixture setup"):
        await operation.run((("outer", Pool(open=False).close),), original)
    assert operation.deadline == deadline and len(closed) == 2


@pytest.mark.skipif(not DATABASE, reason="requiere PostgreSQL efímero")
@pytest.mark.parametrize("other_active", [False, True])
@pytest.mark.asyncio
async def test_overlapping_apps_keep_history_retrieval_and_their_own_graph(mocker, other_active):
    active = GraphHarness(database_url=DATABASE).cfg
    patch_settings(mocker, active)
    mocker.patch("app.foundation.persistence.database.get_settings", return_value=active)
    # La suite comparte providers OTel de tests anteriores; este caso verifica propiedad SQL/GraphRuntime, no telemetría.
    mocker.patch("app.foundation.observability.configure_observability", return_value=False)
    configs = (active, active.model_copy(update={"langgraph_orchestration_enabled": other_active}))
    apps = [create_app(cfg) for cfg in configs]
    together, leave, pools = asyncio.Barrier(3), (asyncio.Event(), asyncio.Event()), {}

    async def hold(index):
        _APP_SETTINGS.set(configs[index])
        async with lifespan(apps[index]):
            pools[index] = _graph_pool(apps[index])  # sin espera intermedia: el pool que abrió esta aplicación
            await together.wait()
            await leave[index].wait()

    tasks = [asyncio.create_task(hold(index)) for index in (0, 1)]
    try:
        await asyncio.wait_for(together.wait(), 10)  # las dos aplicaciones están activas a la vez
        history = dependencies.get_history()
        await history.list_recent(1)
        history_closes = mocker.spy(history, "close")
        engine = create_engine_from_settings()
        async with SessionLocal() as session:
            assert await session.scalar(text("select 1")) == 1
        first_pool, second_pool = pools[0], pools[1]
        assert first_pool is not None and not first_pool.closed
        assert (second_pool is not None) == other_active
        if second_pool is not None:
            assert second_pool is not first_pool and not second_pool.closed
        leave[0].set()
        await asyncio.wait_for(tasks[0], 10)
        # La disposición solo afecta al dueño saliente.
        assert first_pool.closed
        assert second_pool is None or not second_pool.closed
        assert dependencies.get_history() is history and history_closes.call_count == 0
        assert await history.list_recent(1) is not None
        assert create_engine_from_settings() is engine
        async with SessionLocal() as session:
            assert await session.scalar(text("select 1")) == 1
    finally:
        for event in leave:
            event.set()
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.skipif(not DATABASE, reason="requiere PostgreSQL efímero")
@pytest.mark.asyncio
async def test_new_lifespan_detaches_history_and_retrieval_while_last_owner_is_closing(mocker):
    cfg = GraphHarness(database_url=DATABASE).cfg.model_copy(update={"langgraph_orchestration_enabled": False})
    patch_settings(mocker, cfg)
    mocker.patch("app.foundation.persistence.database.get_settings", return_value=cfg)
    mocker.patch("app.foundation.observability.configure_observability", return_value=False)
    _APP_SETTINGS.set(cfg)
    original_app, newcomer = create_app(cfg), create_app(cfg)
    old = lifespan(original_app)
    await old.__aenter__()
    first_history = dependencies.get_history()
    await first_history.list_recent(1)
    first_engine = create_engine_from_settings()
    first_engine_pool = first_engine.sync_engine.pool
    first_factory = get_sessionmaker()
    entered, release, first_closed = asyncio.Event(), asyncio.Event(), []
    dispose = first_history.close

    async def gated_close():
        entered.set()
        await release.wait()
        await dispose()
        first_closed.append(True)

    mocker.patch.object(first_history, "close", side_effect=gated_close)
    ending = asyncio.create_task(old.__aexit__(None, None, None))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        async with lifespan(newcomer):
            later_history = dependencies.get_history()
            assert later_history is not first_history and get_sessionmaker() is not first_factory
            later_engine = create_engine_from_settings()
            assert later_engine is not first_engine
            later_engine_pool = later_engine.sync_engine.pool
            later_closes = mocker.spy(later_history, "close")
            release.set()
            await ending
            # El cierre anterior dispuso solo sus referencias separadas.
            assert first_closed == [True] and first_engine.sync_engine.pool is not first_engine_pool
            assert later_closes.call_count == 0 and later_engine.sync_engine.pool is later_engine_pool
            assert dependencies.get_history() is later_history and create_engine_from_settings() is later_engine
            assert await later_history.list_recent(1) is not None
            async with SessionLocal() as session:
                assert await session.scalar(text("select 1")) == 1
    finally:
        release.set()
        await ending


# --- 6.1 · Lifespan: salida, presupuesto, cancelación y propiedad, con reloj aislado y sin PostgreSQL ---------------


class _IsolatedClock:
    """Reloj monotónico aislado para `cleanup`: corre `scale` veces más rápido que el real y admite saltos.

    Las esperas acotadas del supervisor se escalan igual, de modo que el plazo de 9 s se observa en unidades del reloj
    aislado sin esperar nueve segundos reales."""

    def __init__(self, scale: float = 60.0):
        self._real = asyncio.get_running_loop()
        self._origin = self._real.time()
        self.scale = scale
        self.offset = 0.0

    def time(self) -> float:
        return (self._real.time() - self._origin) * self.scale + self.offset

    def install(self, monkeypatch) -> "_IsolatedClock":
        async def wait(tasks, timeout=None):
            return await asyncio.wait(tasks, timeout=None if timeout is None else max(timeout, 0) / self.scale)

        shim = types.SimpleNamespace(
            get_running_loop=lambda: self,
            create_task=asyncio.create_task,
            wait=wait,
            CancelledError=asyncio.CancelledError,
            Task=asyncio.Task,
        )
        monkeypatch.setattr(cleanup, "asyncio", shim)
        return self


class _Close:
    """Cierre observable: registra inicio, cuota y desenlace. `block` no coopera con la cancelación."""

    def __init__(self, name, journal, clock, mode="ok", jump=0.0):
        self.name, self.journal, self.clock, self.mode, self.jump = name, journal, clock, mode, jump
        self.entered, self.release = asyncio.Event(), asyncio.Event()
        self.started_at = self.quota = None
        self.closed = False

    async def __call__(self, timeout=None):
        self.started_at, self.quota = self.clock.time(), timeout
        self.journal.append(self.name)
        self.clock.offset += self.jump
        self.entered.set()
        if self.mode == "fail":
            raise OSError(f"CANARIO-CIERRE-{self.name}")
        while self.mode == "block" and not self.release.is_set():
            try:
                await self.release.wait()
            except asyncio.CancelledError:
                continue
        self.closed = True


class _Process:
    """Recursos de proceso sintéticos de una aplicación activa: checkpoint, historial y motor de retrieval/ingesta."""

    def __init__(self, monkeypatch, mocker, clock, *, graph=True):
        self.cfg = GraphHarness().cfg.model_copy(update={"langgraph_orchestration_enabled": graph})
        patch_settings(mocker, self.cfg)
        mocker.patch("app.main.configure_logging")
        mocker.patch("app.foundation.observability.configure_observability", return_value=False)
        self.clock, self.journal = clock, []
        self.checkpoint = _Close("checkpoint", self.journal, clock)
        self.history = _Close("history", self.journal, clock)
        self.engine = _Close("retrieval_ingestion", self.journal, clock)
        self.history_object = types.SimpleNamespace(close=self.history)
        monkeypatch.setattr(dependencies, "_history_instances", {DATABASE or "synthetic": self.history_object})
        monkeypatch.setattr(dependencies, "_lifespan_owners", set(), raising=False)
        engine = types.SimpleNamespace(dispose=self.engine)

        @functools.lru_cache
        def engine_factory():
            return engine

        engine_factory()
        monkeypatch.setattr(database, "create_engine_from_settings", engine_factory)
        resources = types.SimpleNamespace(close=self.checkpoint, pool=types.SimpleNamespace(closed=False))

        async def open_graph(settings=None, *, cleanup=None):
            return dependencies.GraphRuntime(object(), resources)

        monkeypatch.setattr(main_module, "open_graph_resources", open_graph)
        _APP_SETTINGS.set(self.cfg)
        self.app = create_app(self.cfg)

    def statuses(self, logs):
        return {
            entry["resource"]: entry["cleanup_status"]
            for entry in logs
            if str(entry.get("event", "")).startswith("resource_cleanup")
        }


@pytest.mark.asyncio
async def test_lifespan_exceptional_exit_closes_everything_and_keeps_the_original_error(monkeypatch, mocker):
    process = _Process(monkeypatch, mocker, _IsolatedClock().install(monkeypatch))
    process.history.mode = "fail"
    original = RuntimeError("salida excepcional")
    with capture_logs() as logs:
        with pytest.raises(RuntimeError) as result:
            async with lifespan(process.app):
                raise original
    assert result.value is original
    assert process.journal == ["checkpoint", "history", "retrieval_ingestion"]
    assert process.checkpoint.closed and process.engine.closed and not process.history.closed
    require_event(logs, "resource_cleanup_unconfirmed")
    assert process.statuses(logs) == {"checkpoint": "closed", "history": "failed", "retrieval_ingestion": "closed"}
    assert_no_leak(logs, "CANARIO")


@pytest.mark.asyncio
async def test_lifespan_failed_close_continues_and_raises_only_the_sanitized_cleanup_error(monkeypatch, mocker):
    process = _Process(monkeypatch, mocker, _IsolatedClock().install(monkeypatch))
    process.checkpoint.mode = "fail"
    with capture_logs() as logs:
        with pytest.raises(cleanup.CleanupError) as result:
            async with lifespan(process.app):
                pass
    assert "CANARIO" not in str(result.value) and result.value.__cause__ is None
    assert process.journal == ["checkpoint", "history", "retrieval_ingestion"]
    assert process.history.closed and process.engine.closed
    assert process.statuses(logs) == {"checkpoint": "failed", "history": "closed", "retrieval_ingestion": "closed"}
    assert_no_leak(logs, "CANARIO")


@pytest.mark.asyncio
async def test_lifespan_blocked_close_expires_inside_the_isolated_budget_and_keeps_its_owner(monkeypatch, mocker):
    clock = _IsolatedClock().install(monkeypatch)
    process = _Process(monkeypatch, mocker, clock)
    process.history.mode = "block"
    newer = _Close("history-new", process.journal, clock)
    monkeypatch.setattr(dependencies, "EstimationHistory", lambda settings: types.SimpleNamespace(close=newer))
    try:
        context = lifespan(process.app)
        await context.__aenter__()
        start = clock.time()
        with capture_logs() as logs:
            ending = asyncio.create_task(context.__aexit__(None, None, None))
            done, _ = await asyncio.wait((ending,), timeout=3)
            assert done, "la salida no respetó el presupuesto acotado"
            with pytest.raises(cleanup.CleanupError):
                await ending
        elapsed = clock.time() - start
        # Presupuesto total desde el inicio, cuota por cierre restante (más coordinación) e intentos restantes.
        assert process.checkpoint.quota == pytest.approx(9 / 4, abs=0.3)
        assert process.engine.started_at - start == pytest.approx(3, abs=0.5)  # el historial agotó su cuota 9/3
        assert elapsed <= 9
        assert process.journal == ["checkpoint", "history", "retrieval_ingestion"] and process.engine.closed
        assert process.statuses(logs) == {"checkpoint": "closed", "history": "pending", "retrieval_ingestion": "closed"}
        pending = [task for task in cleanup._pending if task.get_name() == "s13-close-history"]
        assert pending and not pending[0].done()
        # Una generación nueva no recibe el trabajo pendiente ni sus referencias.
        newcomer = create_app(process.cfg.model_copy(update={"langgraph_orchestration_enabled": False}))
        async with lifespan(newcomer):
            current = dependencies.get_history()
            assert current is not process.history_object and current.close is newer
            process.history.release.set()
            for _ in range(5):
                await asyncio.sleep(0)
            assert process.history.closed and not newer.closed
        assert newer.closed and process.journal.count("history") == 1
    finally:
        process.history.release.set()
        for _ in range(5):
            await asyncio.sleep(0)
    assert not cleanup._pending


@pytest.mark.asyncio
async def test_cleanup_without_balance_does_not_start_the_remaining_closes(monkeypatch, mocker):
    clock = _IsolatedClock().install(monkeypatch)
    process = _Process(monkeypatch, mocker, clock)
    process.checkpoint.jump = 20.0  # el primer cierre consume más que el presupuesto entero
    with capture_logs() as logs:
        with pytest.raises(cleanup.CleanupError):
            async with lifespan(process.app):
                pass
    assert process.journal == ["checkpoint"]
    assert process.history.started_at is None and process.engine.started_at is None
    assert process.statuses(logs) == {
        "checkpoint": "closed",
        "history": "not_started",
        "retrieval_ingestion": "not_started",
    }


@pytest.mark.parametrize("exit_kind", ["cancelled", "error"])
@pytest.mark.asyncio
async def test_lifespan_cancellation_has_priority_and_survives_additional_cancellations(monkeypatch, mocker, exit_kind):
    clock = _IsolatedClock().install(monkeypatch)
    process = _Process(monkeypatch, mocker, clock)
    process.history.mode = "block"
    original = asyncio.CancelledError("original") if exit_kind == "cancelled" else RuntimeError("error original")

    async def run():
        async with lifespan(process.app):
            raise original

    try:
        with capture_logs() as logs:
            task = asyncio.create_task(run())
            await asyncio.wait_for(process.history.entered.wait(), 2)
            for message in ("primera", "segunda"):
                task.cancel(message)
                await asyncio.sleep(0)
            done, _ = await asyncio.wait((task,), timeout=3)
            assert done, "las cancelaciones adicionales prolongaron la espera"
            with pytest.raises(asyncio.CancelledError) as result:
                await task
        if exit_kind == "cancelled":
            assert result.value is original  # la cancelación original prevalece sobre las adicionales
        else:
            assert result.value.args == ("primera",)  # la primera recibida prevalece sobre la excepción original
        assert process.journal == ["checkpoint", "history", "retrieval_ingestion"] and process.engine.closed
        assert process.statuses(logs) == {"checkpoint": "closed", "history": "pending", "retrieval_ingestion": "closed"}
        assert any(item.get_name() == "s13-close-history" and not item.done() for item in cleanup._pending)
    finally:
        process.history.release.set()
        for _ in range(5):
            await asyncio.sleep(0)
    assert process.history.closed and not cleanup._pending


@pytest.mark.parametrize("failure", ["setup", "cancelled"])
@pytest.mark.asyncio
async def test_partial_acquisition_in_lifespan_shares_the_deadline_and_keeps_priority(monkeypatch, mocker, failure):
    clock = _IsolatedClock().install(monkeypatch)
    process = _Process(monkeypatch, mocker, clock)
    monkeypatch.setattr(main_module, "open_graph_resources", dependencies.open_graph_resources)
    pool_close = _Close("checkpoint", process.journal, clock, mode="block")
    opening = asyncio.Event()
    original = RuntimeError("setup parcial")

    class Pool:
        max_size = 2

        def __init__(self, **kwargs):
            assert kwargs["open"] is False and kwargs["max_size"] <= 2

        async def open(self, **kwargs):
            opening.set()
            if failure == "cancelled":
                await asyncio.Event().wait()

        close = staticmethod(pool_close)

    class Saver:
        def __init__(self, pool):
            pass

        async def setup(self):
            raise original

    monkeypatch.setattr(checkpoints, "AsyncConnectionPool", Pool)
    monkeypatch.setattr(checkpoints, "AsyncPostgresSaver", Saver)

    async def start():
        async with lifespan(process.app):
            pytest.fail("el arranque parcial no debe ceder el control")

    try:
        with capture_logs() as logs:
            task = asyncio.create_task(start())
            await asyncio.wait_for(opening.wait(), 2)
            if failure == "cancelled":
                await asyncio.sleep(0)
                task.cancel("original")
            await asyncio.wait_for(pool_close.entered.wait(), 2)
            if failure == "cancelled":
                task.cancel("adicional")  # sin cancelación previa, el error original no debe sustituirse
            done, _ = await asyncio.wait((task,), timeout=3)
            assert done, "la adquisición parcial no respetó el plazo común"
            expected = asyncio.CancelledError if failure == "cancelled" else RuntimeError
            with pytest.raises(expected) as result:
                await task
        if failure == "cancelled":
            assert result.value.args == ("original",)
        else:
            assert result.value is original
        # Mismo plazo absoluto: el cierre de la fábrica divide 9 s y la limpieza exterior hereda el saldo.
        assert pool_close.quota == pytest.approx(9 / 2, abs=0.3)
        assert process.history.started_at - pool_close.started_at == pytest.approx(4.5, abs=0.5)
        assert process.engine.closed and process.engine.started_at - pool_close.started_at <= 9
        assert process.journal == ["checkpoint", "history", "retrieval_ingestion"]
        assert process.statuses(logs) == {"checkpoint": "pending", "history": "closed", "retrieval_ingestion": "closed"}
    finally:
        pool_close.release.set()
        for _ in range(5):
            await asyncio.sleep(0)
    assert pool_close.closed and not cleanup._pending


@pytest.mark.asyncio
@pytest.mark.parametrize("graph", [False, True], ids=["engine-off", "engine-on"])
async def test_s13r_ac21_confirmed_close_is_logged_only_with_the_engine_active(monkeypatch, mocker, graph):
    """AC21/T11: apagado, el cierre normal no añade eventos al logger histórico; activo, se registra cada cierre."""
    process = _Process(monkeypatch, mocker, _IsolatedClock().install(monkeypatch), graph=graph)
    with capture_logs() as logs:
        async with lifespan(process.app):
            pass
    assert process.history.closed and process.engine.closed
    expected = {"history": "closed", "retrieval_ingestion": "closed"}
    if graph:
        assert process.statuses(logs) == {"checkpoint": "closed", **expected}
    else:
        assert process.journal == ["history", "retrieval_ingestion"]
        assert process.statuses(logs) == {}


@pytest.mark.asyncio
async def test_s13r_ac21_engine_off_still_logs_an_unconfirmed_close(monkeypatch, mocker):
    """T11 con el motor apagado: el fallo de un cierre se registra saneado y el resto se intenta."""
    process = _Process(monkeypatch, mocker, _IsolatedClock().install(monkeypatch), graph=False)
    process.history.mode = "fail"
    with capture_logs() as logs:
        with pytest.raises(cleanup.CleanupError):
            async with lifespan(process.app):
                pass
    assert process.journal == ["history", "retrieval_ingestion"] and process.engine.closed
    assert process.statuses(logs) == {"history": "failed"}
    assert_no_leak(logs, "CANARIO")


@pytest.mark.asyncio
@pytest.mark.parametrize("lazy", [("history", "retrieval_ingestion"), ("retrieval_ingestion", "history")])
async def test_s13r_h5_close_order_follows_the_effective_acquisition(monkeypatch, mocker, lazy):
    """H5: el checkpoint se adquiere al arrancar y el historial y el motor de retrieval/ingesta, de forma perezosa en la
    primera solicitud. Los cierres siguen el orden inverso de esa adquisición efectiva con el mismo plazo de 9 s."""
    from sqlalchemy.ext.asyncio import AsyncEngine

    clock = _IsolatedClock().install(monkeypatch)
    process = _Process(monkeypatch, mocker, clock)
    monkeypatch.setattr(dependencies, "_history_instances", {})
    monkeypatch.setattr(database, "create_engine_from_settings", create_engine_from_settings)
    mocker.patch("app.foundation.persistence.database.get_settings", return_value=process.cfg)
    create_engine_from_settings.cache_clear()
    disposals = {}

    async def dispose(self, close=True):
        await disposals[id(self)]()

    monkeypatch.setattr(AsyncEngine, "dispose", dispose)

    def acquire(resource):  # rutas de producción que crean cada pool en la primera solicitud
        if resource == "history":
            history = dependencies.get_history()
            history._sessions()
            disposals[id(history._engine)] = process.history
        else:
            disposals[id(database.create_engine_from_settings())] = process.engine

    with capture_logs() as logs:
        async with lifespan(process.app):
            for resource in lazy:
                acquire(resource)
    assert process.journal == [*reversed(lazy), "checkpoint"]
    assert process.statuses(logs) == {"checkpoint": "closed", "history": "closed", "retrieval_ingestion": "closed"}
    # Mismo plazo absoluto: el último cierre (checkpoint, el único que recibe la cuota) dispone de la mitad del saldo.
    assert process.checkpoint.quota == pytest.approx(9 / 2, abs=0.3)
    assert process.checkpoint.started_at - process.history.started_at < 9


@pytest.mark.asyncio
@pytest.mark.parametrize("lazy", [("history", "retrieval_ingestion"), ("retrieval_ingestion", "history")])
async def test_s13r_h5_overlapping_lifespans_acquire_during_checkpoint_setup(monkeypatch, mocker, lazy):
    """H5 (candidata 205): el pool del checkpoint se abre antes de `saver.setup()`. Con lifespans solapados, otra
    aplicación activa adquiere historial y retrieval mientras dura ese `setup()`; la adquisición efectiva del checkpoint
    es anterior y debe cerrarse en último lugar, aunque la fábrica retorne después."""
    from sqlalchemy.ext.asyncio import AsyncEngine

    clock = _IsolatedClock().install(monkeypatch)
    process = _Process(monkeypatch, mocker, clock)
    monkeypatch.setattr(dependencies, "_history_instances", {})
    monkeypatch.setattr(database, "create_engine_from_settings", create_engine_from_settings)
    mocker.patch("app.foundation.persistence.database.get_settings", return_value=process.cfg)
    create_engine_from_settings.cache_clear()
    disposals = {}

    async def dispose(self, close=True):
        await disposals[id(self)]()

    monkeypatch.setattr(AsyncEngine, "dispose", dispose)
    pool_opened, in_setup, finish_setup = asyncio.Event(), asyncio.Event(), asyncio.Event()

    class Pool:  # mismo contrato que usa `open_checkpointer`; su cierre es el observable del checkpoint
        max_size = 2

        def __init__(self, **kwargs):
            self.closed = False

        async def open(self, wait, timeout):
            pool_opened.set()

        async def close(self, timeout):
            await process.checkpoint(timeout)
            self.closed = True

    class Saver:
        def __init__(self, pool):
            pass

        async def setup(self):
            in_setup.set()
            await finish_setup.wait()

    monkeypatch.setattr(checkpoints, "AsyncConnectionPool", Pool)
    monkeypatch.setattr(checkpoints, "AsyncPostgresSaver", Saver)

    async def open_graph(settings=None, *, cleanup=None):  # fábrica real del checkpoint; grafo sintético
        resources = await checkpoints.open_checkpointer(
            "postgresql+asyncpg://synthetic@localhost/test", cleanup=cleanup
        )
        return dependencies.GraphRuntime(object(), resources)

    monkeypatch.setattr(main_module, "open_graph_resources", open_graph)
    other = create_app(process.cfg.model_copy(update={"langgraph_orchestration_enabled": False}))
    other_ready, leave_other, leave_graph = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def hold_other():
        async with lifespan(other):
            other_ready.set()
            await leave_other.wait()

    async def hold_graph():
        async with lifespan(process.app):
            await leave_graph.wait()

    def acquire(resource):  # rutas de producción de la primera solicitud servida por la otra aplicación
        if resource == "history":
            history = dependencies.get_history()
            history._sessions()
            disposals[id(history._engine)] = process.history
        else:
            disposals[id(database.create_engine_from_settings())] = process.engine

    with capture_logs() as logs:
        other_task = asyncio.create_task(hold_other())
        await asyncio.wait_for(other_ready.wait(), 10)
        graph_task = asyncio.create_task(hold_graph())
        try:
            await asyncio.wait_for(in_setup.wait(), 10)
            assert pool_opened.is_set()
            for resource in lazy:  # intervalo entre `pool.open()` y el retorno de la fábrica
                acquire(resource)
            finish_setup.set()
            leave_other.set()
            await asyncio.wait_for(other_task, 10)
            assert process.journal == []  # la otra salida no es la última: no cierra nada
            leave_graph.set()
            await asyncio.wait_for(graph_task, 10)
        finally:
            finish_setup.set()
            leave_other.set()
            leave_graph.set()
            await asyncio.gather(other_task, graph_task, return_exceptions=True)
    assert process.journal == [*reversed(lazy), "checkpoint"]
    assert process.statuses(logs) == {"checkpoint": "closed", "history": "closed", "retrieval_ingestion": "closed"}
    assert process.checkpoint.quota == pytest.approx(9 / 2, abs=0.3)
