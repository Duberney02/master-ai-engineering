"""Modelos de LLM configurables en tiempo de ejecución, respaldados por Redis.

`Settings` (`.env`) sigue siendo la capa inmutable de *valores por defecto*; este almacén guarda *overrides* como
deltas en un hash de Redis. Se pueden cambiar los modelos sin editar `.env` ni reiniciar: los overrides
sobreviven a reinicios y se comparten entre procesos (Redis es la fuente de verdad y se lee en cada solicitud).

Semántica de fallos:
- La lectura degrada con elegancia: si Redis no responde, se usan los valores por defecto de `Settings`.
- La escritura propaga el fallo (`RuntimeConfigUnavailable`): un cambio que no se aplicó debe verse (HTTP 503).

La Sesión 10 añade `RuntimeRetrievalConfig` (al final del módulo): los parámetros de recuperación, en un hash aparte.
La Sesión 11 suma a ese hash los *toggles* de calidad de la generación (gate, aumentación, síntesis).

El modelo de embeddings queda fuera a propósito: cambiarlo invalidaría todos los vectores guardados.

Cada solicitud resuelve los overrides **una vez** al empezar (`effective_settings`) y trabaja con esa copia hasta el
final: un borrador y su crítica, o una estimación y su caché, nunca mezclan dos modelos. Un cambio aplica a partir
de la siguiente solicitud; las que están en vuelo terminan con el modelo con el que empezaron.
"""

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from typing import Literal

import structlog
from pydantic import BaseModel, ConfigDict, Field
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.config import ReasoningEffortSetting, Settings

logger = structlog.get_logger(__name__)

HASH_KEY = "estimator:runtime_config"

# Knob configurable -> campo de `Settings` que sustituye (el valor por defecto).
MODEL_KNOBS: dict[str, str] = {
    "primary_model": "llm_model",
    "fallback_model": "fallback_model",
    "critic_model": "critic_model",
    "metadata_model": "metadata_model",
    "summary_model": "summary_model",
    "propositional_chunker_model": "propositional_chunker_model",
    "contextual_chunker_model": "contextual_chunker_model",
}

# Knobs cuyo valor por defecto, si no está configurado, es el modelo primario efectivo.
INHERITS_PRIMARY = frozenset({"critic_model", "metadata_model", "summary_model"})

# Proveedor de un modelo por el prefijo de su nombre, y el setting con la clave de cada proveedor.
PROVIDER_KEY_FIELDS = {"openai": "openai_api_key", "anthropic": "anthropic_api_key"}
_OPENAI_PREFIXES = ("gpt", "o1", "o3", "o4", "chatgpt")


class RuntimeConfigUnavailable(Exception):
    """Falló la escritura de un override (Redis inaccesible o sin configurar)."""


def provider_for_model(model: str, default: str) -> str:
    """`anthropic` para `claude*`, `openai` para la familia GPT/o-series y `default` si el nombre no lo indica."""
    name = model.lower()
    if name.startswith("claude"):
        return "anthropic"
    if name.startswith(_OPENAI_PREFIXES):
        return "openai"
    return default


def provider_key_configured(settings: Settings, provider: str) -> bool:
    field = PROVIDER_KEY_FIELDS.get(provider)
    return bool(field and getattr(settings, field))


class RuntimeModelConfig:
    """Almacén de overrides de los knobs de modelo. No guarda estado: cada operación abre su conexión."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def _client(self) -> Redis:
        return Redis.from_url(
            self.settings.redis_url,
            decode_responses=True,
            socket_timeout=self.settings.cache_timeout,
            socket_connect_timeout=self.settings.cache_timeout,
        )

    async def overrides(self) -> dict[str, str]:
        """Overrides vigentes; vacío si no hay Redis o no responde."""
        if not self.settings.redis_url:
            return {}
        try:
            async with self._client() as client:
                stored = await client.hgetall(HASH_KEY)
        except (RedisError, OSError):
            logger.warning("runtime_config_read_failed")
            return {}
        return {key: value for key, value in stored.items() if key in MODEL_KNOBS and value}

    async def set_many(self, changes: dict[str, str | None]) -> None:
        """Aplica todos los cambios de golpe (transacción de Redis); `None` borra el override del knob."""
        if not self.settings.redis_url:
            raise RuntimeConfigUnavailable("redis_url is not configured")
        try:
            async with self._client() as client:
                async with client.pipeline(transaction=True) as pipe:
                    for knob, value in changes.items():
                        if value is None:
                            pipe.hdel(HASH_KEY, knob)
                        else:
                            pipe.hset(HASH_KEY, knob, value)
                    await pipe.execute()
        except (RedisError, OSError) as exc:
            raise RuntimeConfigUnavailable(type(exc).__name__) from exc

    def default(self, knob: str) -> str | None:
        """Valor de `Settings` para el knob; los de tarea sin modelo propio heredan el primario."""
        value = getattr(self.settings, MODEL_KNOBS[knob])
        if knob == "primary_model":
            return self.settings.effective_model()
        if value is None and knob in INHERITS_PRIMARY:
            return self.settings.effective_model()
        return value

    async def snapshot(self) -> dict[str, dict[str, str | bool | None]]:
        """Por knob: `effective`, `default` y si hay `overridden`."""
        overrides = await self.overrides()
        return {
            knob: {
                "effective": overrides.get(knob) or self.default(knob),
                "default": self.default(knob),
                "overridden": knob in overrides,
            }
            for knob in MODEL_KNOBS
        }


# Configuración resuelta de la solicitud en curso (ver `request_settings`). Vacía fuera de una solicitud fijada.
_pinned: ContextVar[Settings | None] = ContextVar("pinned_settings", default=None)


@asynccontextmanager
async def request_settings(settings: Settings, resolved: Settings | None = None) -> AsyncIterator[Settings]:
    """Resuelve los overrides UNA vez y los fija hasta el final del bloque.

    Dentro del bloque, `effective_settings` y `task_model` devuelven siempre esa copia, aunque Redis cambie entre fases
    (reintentos, borrador y crítica, reformulación y generación). El cambio aplica a la siguiente solicitud. Un bloque
    anidado reutiliza la resolución del exterior. `resolved` permite al llamador hacer la lectura de Redis por su cuenta
    (por ejemplo, dentro de un plazo ya iniciado) y fijar ese resultado."""
    current = _pinned.get()
    if current is not None:
        yield current
        return
    resolved = resolved or await _resolve_effective(settings)
    token = _pinned.set(resolved)
    try:
        yield resolved
    finally:
        _pinned.reset(token)


async def effective_settings(settings: Settings) -> Settings:
    pinned = _pinned.get()
    return pinned if pinned is not None else await _resolve_effective(settings)


async def _resolve_effective(settings: Settings) -> Settings:
    """Copia de `settings` con los overrides vigentes aplicados (la misma instancia si no hay ninguno).

    Un override cuyo proveedor ya no tiene clave configurada se ignora con un aviso en lugar de romper la solicitud.
    """
    overrides = await RuntimeModelConfig(settings).overrides()
    if not overrides:
        return settings
    update: dict[str, str | None] = {}
    for knob, model in overrides.items():
        provider = provider_for_model(model, settings.llm_provider)
        if not provider_key_configured(settings, provider):
            logger.warning("runtime_config_override_ignored", key=knob, reason="provider_key_missing")
            continue
        update[MODEL_KNOBS[knob]] = model
        if knob == "primary_model":
            # Cambiar el primario cambia también el proveedor y suplanta al modelo de estimación fijado en `.env`.
            update["llm_provider"] = provider
            update["estimator_model"] = None
        elif knob == "fallback_model":
            update["fallback_provider"] = provider
    return settings.model_copy(update=update) if update else settings


class GenerationTarget(BaseModel):
    """Destino efectivo de generación CONGELADO (Session 13 – Refined, A01-R2 H05). Serializable para un checkpoint.

    Fija lo que decide a qué destino va una llamada y con qué opciones: proveedor, modelo (también cuando la tarea no
    tiene modelo propio y hereda el primario efectivo), temperatura, esfuerzo de razonamiento y fallback. Reanudar un
    flujo tras un override de runtime, otro proceso u otro `.env` conserva este destino; la compatibilidad F10 se sigue
    comprobando en cada llamada antes de la caché o del SDK. Los flujos históricos no lo usan.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    provider: Literal["openai", "anthropic"]
    model: str = Field(min_length=1, max_length=100)
    send_temperature: bool
    reasoning_effort: ReasoningEffortSetting | None = None
    fallback_provider: Literal["openai", "anthropic"] | None = None
    fallback_model: str | None = Field(default=None, min_length=1, max_length=100)

    @classmethod
    def resolve(cls, settings: Settings, model: str | None) -> "GenerationTarget":
        """Destino de una tarea con `model` propio, o del primario efectivo si es `None`, sobre settings efectivos."""
        chosen = model or settings.effective_model()
        return cls(
            provider=provider_for_model(chosen, settings.llm_provider),
            model=chosen,
            send_temperature=settings.llm_send_temperature,
            reasoning_effort=settings.llm_reasoning_effort,
            fallback_provider=settings.fallback_provider,
            fallback_model=settings.fallback_model if settings.fallback_provider else None,
        )

    def apply(self, settings: Settings) -> Settings:
        """Copia de `settings` con este destino: los overrides vigentes no lo cambian."""
        return settings.model_copy(
            update={
                "llm_provider": self.provider,
                "llm_model": self.model,
                "llm_send_temperature": self.send_temperature,
                "llm_reasoning_effort": self.reasoning_effort,
                "fallback_provider": self.fallback_provider,
                "fallback_model": self.fallback_model,
            }
        )


async def task_model(settings: Settings, knob: str) -> str | None:
    """Modelo propio de una tarea (override o `Settings`); `None` si usa el modelo primario."""
    pinned = _pinned.get()
    if pinned is not None:
        return getattr(pinned, MODEL_KNOBS[knob]) or None
    overrides = await RuntimeModelConfig(settings).overrides()
    override = overrides.get(knob)
    if override and provider_key_configured(settings, provider_for_model(override, settings.llm_provider)):
        return override
    return getattr(settings, MODEL_KNOBS[knob]) or None


# ---------------------------------------------------------------------------------------------------------------
# Sesión 10: parámetros de recuperación en runtime.
#
# Mismo patrón que los modelos (overrides como deltas en un hash de Redis, `Settings` como valores por defecto), pero
# en un hash SEPARADO: restablecer los modelos no borra los *toggles* de recuperación ni al revés. Lectura tolerante
# (si Redis no responde, se usan los valores de `Settings`) y escritura que propaga el fallo (HTTP 503).
# ---------------------------------------------------------------------------------------------------------------

RETRIEVAL_HASH_KEY = "estimator:runtime_retrieval"

SEARCH_MODES = ("vector", "hybrid")


@dataclass(frozen=True)
class RetrievalKnob:
    """Un parámetro de recuperación: campo de `Settings` que sustituye y cómo se (de)serializa en Redis."""

    setting: str
    kind: Literal["choice", "bool", "int", "float"]


# Nombre público (el de la API) -> parámetro.
RETRIEVAL_KNOBS: dict[str, RetrievalKnob] = {
    "search_mode": RetrievalKnob("retrieval_search_mode", "choice"),
    "rerank": RetrievalKnob("reranker_enabled", "bool"),
    "routing_enabled": RetrievalKnob("retrieval_routing_enabled", "bool"),
    "query_transform_enabled": RetrievalKnob("query_transform_enabled", "bool"),
    "temporal_decay_enabled": RetrievalKnob("temporal_decay_enabled", "bool"),
    "task_hours_top_k": RetrievalKnob("task_hours_top_k", "int"),
    "task_hours_distance_threshold": RetrievalKnob("task_hours_distance_threshold", "float"),
    # Sesión 11: calidad de la generación.
    "hallucination_gate_enabled": RetrievalKnob("hallucination_gate_enabled", "bool"),
    "hallucination_numeric_tolerance": RetrievalKnob("hallucination_numeric_tolerance", "float"),
    "augmentation_enabled": RetrievalKnob("augmentation_enabled", "bool"),
    "augmentation_compress": RetrievalKnob("augmentation_compress", "bool"),
    "augmentation_reorder": RetrievalKnob("augmentation_reorder", "bool"),
    "synthesis_enabled": RetrievalKnob("synthesis_enabled", "bool"),
    "synthesis_contradiction_threshold": RetrievalKnob("synthesis_contradiction_threshold", "float"),
}


def _serialize(value: object) -> str:
    return str(value).lower() if isinstance(value, bool) else str(value)


def _parse(knob: RetrievalKnob, raw: str) -> object | None:
    """Valor tipado de un override guardado, o `None` si está corrupto (se ignora y manda `Settings`)."""
    try:
        if knob.kind == "bool":
            return {"true": True, "false": False}[raw.lower()]
        if knob.kind == "int":
            return int(raw)
        if knob.kind == "float":
            return float(raw)
    except (KeyError, ValueError):
        return None
    return raw if raw in SEARCH_MODES else None


@dataclass(frozen=True)
class RetrievalToggles:
    """Valores EFECTIVOS (override o `Settings`) que una solicitud resuelve una sola vez al empezar."""

    search_mode: str
    rerank: bool
    routing_enabled: bool
    query_transform_enabled: bool
    temporal_decay_enabled: bool
    task_hours_top_k: int
    task_hours_distance_threshold: float
    hallucination_gate_enabled: bool
    hallucination_numeric_tolerance: float
    augmentation_enabled: bool
    augmentation_compress: bool
    augmentation_reorder: bool
    synthesis_enabled: bool
    synthesis_contradiction_threshold: float

    @classmethod
    def from_settings(cls, settings: Settings) -> "RetrievalToggles":
        return cls(**{name: getattr(settings, knob.setting) for name, knob in RETRIEVAL_KNOBS.items()})


_pinned_retrieval: ContextVar[RetrievalToggles | None] = ContextVar("pinned_retrieval", default=None)


async def effective_retrieval(
    settings: Settings, runtime: "RuntimeRetrievalConfig | None"
) -> RetrievalToggles:
    pinned = _pinned_retrieval.get()
    if pinned is not None:
        return pinned
    if runtime is None:
        return RetrievalToggles.from_settings(settings)
    return await runtime.effective()


@asynccontextmanager
async def request_retrieval(resolve: Callable[[], Awaitable[RetrievalToggles]]) -> AsyncIterator[None]:
    """Fija recuperación y calidad para todas las fases del recorrido adaptativo activo."""
    if _pinned_retrieval.get() is not None:
        yield
        return
    token = _pinned_retrieval.set(await resolve())
    try:
        yield
    finally:
        _pinned_retrieval.reset(token)


class RuntimeRetrievalConfig:
    """Almacén de overrides de los parámetros de recuperación. No guarda estado: cada operación abre su conexión."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def _client(self) -> Redis:
        return Redis.from_url(
            self.settings.redis_url,
            decode_responses=True,
            socket_timeout=self.settings.cache_timeout,
            socket_connect_timeout=self.settings.cache_timeout,
        )

    async def overrides(self) -> dict[str, object]:
        """Overrides vigentes y tipados; vacío si no hay Redis o no responde (se sirve con `Settings`)."""
        if not self.settings.redis_url:
            return {}
        try:
            async with self._client() as client:
                stored = await client.hgetall(RETRIEVAL_HASH_KEY)
        except (RedisError, OSError):
            logger.warning("runtime_retrieval_read_failed")
            return {}
        parsed = {name: _parse(RETRIEVAL_KNOBS[name], raw) for name, raw in stored.items() if name in RETRIEVAL_KNOBS}
        return {name: value for name, value in parsed.items() if value is not None}

    async def set_many(self, changes: dict[str, object | None]) -> None:
        """Aplica todos los cambios de golpe (transacción de Redis); `None` borra el override del parámetro."""
        if not self.settings.redis_url:
            raise RuntimeConfigUnavailable("redis_url is not configured")
        try:
            async with self._client() as client:
                async with client.pipeline(transaction=True) as pipe:
                    for name, value in changes.items():
                        if value is None:
                            pipe.hdel(RETRIEVAL_HASH_KEY, name)
                        else:
                            pipe.hset(RETRIEVAL_HASH_KEY, name, _serialize(value))
                    await pipe.execute()
        except (RedisError, OSError) as exc:
            raise RuntimeConfigUnavailable(type(exc).__name__) from exc

    def default(self, name: str) -> object:
        return getattr(self.settings, RETRIEVAL_KNOBS[name].setting)

    async def effective(self) -> RetrievalToggles:
        overrides = await self.overrides()
        defaults = RetrievalToggles.from_settings(self.settings)
        return replace(defaults, **overrides)

    async def snapshot(self) -> dict[str, dict[str, object]]:
        """Por parámetro: `effective`, `default` y si hay `overridden`."""
        overrides = await self.overrides()
        return {
            name: {
                "effective": overrides.get(name, self.default(name)),
                "default": self.default(name),
                "overridden": name in overrides,
            }
            for name in RETRIEVAL_KNOBS
        }
