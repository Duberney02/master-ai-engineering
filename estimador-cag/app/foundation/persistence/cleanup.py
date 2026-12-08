"""Limpieza acotada de los pools adquiridos por el lifespan."""

import asyncio
import itertools
from collections.abc import Awaitable, Callable, Iterable

import structlog

logger = structlog.get_logger(__name__)
CLEANUP_SECONDS = 9.0
Close = tuple[str, Callable[[float], Awaitable[None]]]
_pending: set[asyncio.Task] = set()
_acquisitions = itertools.count(1)


def acquisition_mark() -> int:
    """Marca monotónica del proceso: se toma cuando un pool se adquiere de forma efectiva."""
    return next(_acquisitions)


def reverse_acquisition(callbacks: Iterable[tuple[int | None, Close]]) -> list[Close]:
    """Orden inverso de adquisición. Sin marca (nada adquirido) se cierra al final; los empates conservan el orden."""
    ordered = sorted(enumerate(callbacks), key=lambda item: (-(item[1][0] or 0), item[0]))
    return [close for _, (_, close) in ordered]


class CleanupError(RuntimeError):
    def __init__(self) -> None:
        super().__init__("No se pudo confirmar la limpieza de recursos")


def _retain(task: asyncio.Task) -> None:
    """La tarea conserva las referencias de su generación hasta que acabe."""
    _pending.add(task)

    def finished(done: asyncio.Task):
        _pending.discard(done)
        if not done.cancelled():
            done.exception()

    task.add_done_callback(finished)


class Cleanup:
    """`log_confirmed=False` (motor apagado) conserva el logger histórico (AC21): solo se registran los cierres
    fallidos, pendientes o sin confirmar; el cierre confirmado no añade eventos."""

    def __init__(self, budget: float = CLEANUP_SECONDS, *, log_confirmed: bool = True):
        self.budget = budget
        self.log_confirmed = log_confirmed
        self.deadline: float | None = None

    async def run(self, callbacks: Iterable[Close], original: BaseException | None = None) -> None:
        loop = asyncio.get_running_loop()
        if self.deadline is None:
            self.deadline = loop.time() + self.budget
        deadline = self.deadline
        cancellation = original if isinstance(original, asyncio.CancelledError) else None
        callbacks = tuple(callbacks)

        async def supervise() -> bool:
            failed = False
            for remaining, (resource, close) in zip(range(len(callbacks), 0, -1), callbacks, strict=True):
                quota = (deadline - loop.time()) / (remaining + 1)
                if quota <= 0:
                    failed = True
                    logger.warning("resource_cleanup_unconfirmed", resource=resource, cleanup_status="not_started")
                    continue

                async def closing(close=close, quota=quota):
                    await close(quota)

                task = asyncio.create_task(closing(), name=f"s13-close-{resource}")
                completed, _ = await asyncio.wait((task,), timeout=quota)
                if not completed:
                    failed = True
                    task.cancel()
                    _retain(task)
                    logger.warning("resource_cleanup_unconfirmed", resource=resource, cleanup_status="pending")
                elif task.cancelled() or task.exception() is not None:
                    failed = True
                    logger.warning("resource_cleanup_unconfirmed", resource=resource, cleanup_status="failed")
                elif self.log_confirmed:
                    logger.info("resource_cleanup_confirmed", resource=resource, cleanup_status="closed")
            return failed

        supervisor = asyncio.create_task(supervise(), name="s13-cleanup")
        while not supervisor.done() and (remaining := deadline - loop.time()) > 0:
            try:
                await asyncio.wait((supervisor,), timeout=remaining)
            except asyncio.CancelledError as exc:
                if cancellation is None:
                    cancellation = exc
        failed = not supervisor.done()
        if failed:
            _retain(supervisor)
            logger.warning("resource_cleanup_unconfirmed", resource="supervisor", cleanup_status="pending")
        else:
            failed = supervisor.result()
        if cancellation is not None:
            raise cancellation
        if original is not None:
            raise original
        if failed:
            raise CleanupError
