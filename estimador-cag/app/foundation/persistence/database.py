"""Motor asíncrono, fábrica de sesiones y dependencia de FastAPI para la persistencia de la ingesta.

Reutiliza `DATABASE_URL` (driver `asyncpg`), el mismo ajuste que usa el historial. El motor se crea
de forma perezosa: sin `DATABASE_URL` la aplicación arranca igualmente y solo la API de ingesta
responde 503.
"""

from collections.abc import AsyncIterator
from functools import lru_cache

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from app.config import get_settings
from app.foundation.persistence.cleanup import acquisition_mark

NOT_CONFIGURED = "Ingestion tracking is not configured"
_engine_acquired: int | None = None


@lru_cache
def create_engine_from_settings() -> AsyncEngine:
    """Motor global (singleton) construido con `Settings.database_url`."""
    url = get_settings().database_url
    if not url:
        raise RuntimeError("DATABASE_URL is not configured")
    engine = create_async_engine(url, pool_pre_ping=True)
    global _engine_acquired
    _engine_acquired = acquisition_mark()
    return engine


@lru_cache
def get_sessionmaker() -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(create_engine_from_settings(), expire_on_commit=False, autoflush=False)


def SessionLocal() -> AsyncSession:  # noqa: N802 - nombre de la referencia
    """Sesión nueva; el llamante la cierra. La usan las tareas en segundo plano."""
    return get_sessionmaker()()


async def get_session() -> AsyncIterator[AsyncSession]:
    """Dependencia de FastAPI: una sesión por solicitud, cerrada al terminar."""
    if not get_settings().database_url:
        raise HTTPException(503, NOT_CONFIGURED)
    async with SessionLocal() as session:
        yield session


async def close_engine() -> None:
    """Libera el pool al apagar la aplicación (sin efecto si nunca se creó)."""
    engine = detach_engine()
    if engine is not None:
        await engine.dispose()


def detach_engine() -> AsyncEngine | None:
    """Retira la generación actual antes de esperar la disposición de su pool."""
    return detach_engine_with_mark()[0]


def detach_engine_with_mark() -> tuple[AsyncEngine | None, int | None]:
    """Como `detach_engine`, con la marca de adquisición efectiva de esa generación (orden de cierre)."""
    global _engine_acquired
    engine = create_engine_from_settings() if create_engine_from_settings.cache_info().currsize else None
    mark, _engine_acquired = (_engine_acquired if engine is not None else None), None
    get_sessionmaker.cache_clear()
    create_engine_from_settings.cache_clear()
    return engine, mark
