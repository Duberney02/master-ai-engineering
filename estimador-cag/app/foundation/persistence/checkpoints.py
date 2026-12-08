"""Checkpoints técnicos de LangGraph en el PostgreSQL de IA (Sesión 13).

`AsyncPostgresSaver` sobre un `AsyncConnectionPool` de Psycopg pequeño (1–2 conexiones) hacia la MISMA base que
`DATABASE_URL` (sin base ni servicio nuevos). Requisitos del checkpointer: `autocommit=True` (las escrituras de
`setup()` y de los checkpoints deben confirmarse), `row_factory=dict_row` y sin sentencias preparadas
(`prepare_threshold=0`, compatible con pools y con pgbouncer). El pool se abre de forma explícita
(`open=False` + `await pool.open()`), `setup()` es idempotente y el cierre es seguro también ante un fallo de
inicialización.

Contenido persistido: el estado del grafo (transcripción de entrada incluida), no credenciales ni embeddings. Borrar
un campo del estado actual NO elimina sus valores de los checkpoints anteriores; no hay gestión general de retención.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import structlog
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from sqlalchemy.engine import make_url

from app.foundation.persistence.cleanup import Cleanup, acquisition_mark

logger = structlog.get_logger(__name__)

_SQLALCHEMY_DRIVER = "postgresql+asyncpg"


class CheckpointConfigurationError(Exception):
    """`DATABASE_URL` no sirve para el checkpointer. Sin credenciales ni URL en el mensaje."""


def psycopg_dsn(database_url: str | None) -> str:
    """DSN de Psycopg derivado de la URL de SQLAlchemy: mismo destino, solo cambia el esquema del driver."""
    if not database_url:
        raise CheckpointConfigurationError("DATABASE_URL is required for the LangGraph checkpointer")
    try:
        url = make_url(database_url)
    except Exception:  # noqa: BLE001  (never echo the URL: it carries credentials)
        raise CheckpointConfigurationError("DATABASE_URL is not a valid database URL") from None
    if url.drivername not in (_SQLALCHEMY_DRIVER, "postgresql", "postgresql+psycopg", "postgres"):
        raise CheckpointConfigurationError("DATABASE_URL must be a PostgreSQL URL")
    return url.set(drivername="postgresql").render_as_string(hide_password=False)


@dataclass
class CheckpointResources:
    pool: AsyncConnectionPool
    saver: AsyncPostgresSaver
    # Marca de la adquisición efectiva: la apertura del pool, anterior a `saver.setup()` (orden de cierre, H5).
    acquired_at: int | None = field(default=None, compare=False)

    async def close(self, timeout: float = 5.0) -> None:
        await self.pool.close(timeout=timeout)


async def open_checkpointer(
    database_url: str | None, *, max_size: int = 2, open_timeout: float = 10, cleanup: Cleanup | None = None
) -> CheckpointResources:
    pool = AsyncConnectionPool(
        conninfo=psycopg_dsn(database_url),
        min_size=1,
        max_size=max(1, min(max_size, 2)),
        open=False,
        kwargs={"autocommit": True, "row_factory": dict_row, "prepare_threshold": 0},
    )
    acquired_at = acquisition_mark()  # antes de abrir: lo adquirido durante `setup()` es posterior y se cierra antes
    try:
        await pool.open(wait=True, timeout=open_timeout)
        saver = AsyncPostgresSaver(pool)  # type: ignore[arg-type]
        await saver.setup()
    except BaseException as exc:
        await (cleanup or Cleanup()).run((("checkpoint", pool.close),), exc)
        raise
    logger.info("langgraph_checkpointer_ready", max_pool_size=pool.max_size)
    return CheckpointResources(pool, saver, acquired_at)
