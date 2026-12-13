"""Registro local y acotado del ciclo de vida de los modelos de generación relevantes para F10.

Complementa (no sustituye) a `available_models`, a la allowlist de petición y a `MODEL_PRICES`: solo decide si un
ID EXACTO está retirado o es incompatible con el uso que se le va a dar. Un ID sin entrada conserva la validación
vigente (no es evidencia de nada) y un prefijo no se interpreta: `gpt-4o-mini-x` no hereda el estado de `gpt-4o-mini`.

Todo es local: sin red, sin sondas al proveedor, sin catálogos remotos. La fecha de retirada se evalúa con la fecha UTC
(la fecha efectiva ya cuenta como retirado); las pruebas fijan `utc_today`.

Usos (`use`): `text` (Chat Completions / Messages), `structured_output` (Structured Outputs nativo del chunker
proposicional) y `responses` (Responses API del agente). `responses_local_continuation` (Session 13 – Refined) es la
continuación local de la Responses API (`store=False`, sin `previous_response_id`, con `reasoning.encrypted_content`):
exige soporte POSITIVO (`supports`), no la mera ausencia de objeciones. Ningún modelo real lo tiene acreditado.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Literal

import structlog
from fastapi import HTTPException

logger = structlog.get_logger(__name__)

Status = Literal["unknown", "active", "deprecated", "retired"]


@dataclass(frozen=True)
class ModelEntry:
    """Un ID exacto: alias o snapshot, fuente y fecha de verificación, retirada anunciada y compatibilidad conocida."""

    provider: str
    model: str
    kind: Literal["alias", "snapshot"]
    source: str
    verified_on: date
    retires_on: date | None = None
    alias_of: str | None = None
    # Candidatos a sustitución: combinaciones (tarea/endpoint) verificadas. Vacío = nada acreditado.
    verified_uses: frozenset[str] = frozenset()
    # Restricciones conocidas: usos no admitidos y parámetros de payload que el endpoint rechaza para este ID.
    unsupported_uses: frozenset[str] = frozenset()
    rejected_params: frozenset[str] = frozenset()
    # Valores documentados como no admitidos para un parámetro: pares (parámetro, valor).
    rejected_values: frozenset[tuple[str, str]] = frozenset()


_OPENAI_ANNOUNCEMENT = "developers.openai.com/api/docs/deprecations"
_ANTHROPIC_ANNOUNCEMENT = "platform.claude.com/docs/en/about-claude/model-deprecations"
_VERIFIED = date(2026, 12, 7)
# Restricción documentada por OpenAI (guía de modelos, «Parameter compatibility»): la familia GPT-5 rechaza
# `temperature` explícita. El adaptador la envía por defecto (0,3): sin `LLM_SEND_TEMPERATURE=false` fallaría con 400.
_NO_TEMPERATURE = frozenset({"temperature"})
# Ficha oficial de GPT-5: `reasoning_effort` admite minimal, low, medium y high. `none`, `xhigh` y `max` son de otras
# familias y OpenAI los rechazaría con un 400.
_GPT5_EFFORT = frozenset({("reasoning_effort", value) for value in ("none", "xhigh", "max")})

# Un único anuncio puede agrupar IDs con el mismo calendario.
_ENTRIES: tuple[ModelEntry, ...] = (
    # GPT-5 y GPT-5 mini: retirada 2026-12-11 (aviso 2026-06-11).
    *(
        ModelEntry(
            "openai",
            model,
            "alias",
            _OPENAI_ANNOUNCEMENT,
            _VERIFIED,
            date(2026, 12, 11),
            rejected_params=_NO_TEMPERATURE,
            rejected_values=_GPT5_EFFORT,
        )
        for model in ("gpt-5", "gpt-5-mini")
    ),
    ModelEntry(
        "openai",
        "gpt-5-2025-08-07",
        "snapshot",
        _OPENAI_ANNOUNCEMENT,
        _VERIFIED,
        date(2026, 12, 11),
        "gpt-5",
        rejected_params=_NO_TEMPERATURE,
        rejected_values=_GPT5_EFFORT,
    ),
    ModelEntry(
        "openai",
        "gpt-5-mini-2025-08-07",
        "snapshot",
        _OPENAI_ANNOUNCEMENT,
        _VERIFIED,
        date(2026, 12, 11),
        "gpt-5-mini",
        rejected_params=_NO_TEMPERATURE,
        rejected_values=_GPT5_EFFORT,
    ),
    # GPT-4o y GPT-4o mini: retirada 2027-01-14 (aviso 2026-10-14).
    *(
        ModelEntry("openai", model, "alias", _OPENAI_ANNOUNCEMENT, _VERIFIED, date(2027, 1, 14))
        for model in ("gpt-4o", "gpt-4o-mini")
    ),
    ModelEntry("openai", "gpt-4o-2024-08-06", "snapshot", _OPENAI_ANNOUNCEMENT, _VERIFIED, date(2027, 1, 14), "gpt-4o"),
    ModelEntry("openai", "gpt-4o-2024-11-20", "snapshot", _OPENAI_ANNOUNCEMENT, _VERIFIED, date(2027, 1, 14), "gpt-4o"),
    ModelEntry(
        "openai",
        "gpt-4o-mini-2024-07-18",
        "snapshot",
        _OPENAI_ANNOUNCEMENT,
        _VERIFIED,
        date(2027, 1, 14),
        "gpt-4o-mini",
    ),
    # Snapshot de GPT-4o retirado antes (2026-10-23): un override o un acierto con este ID ya no es utilizable.
    ModelEntry(
        "openai", "gpt-4o-2024-05-13", "snapshot", _OPENAI_ANNOUNCEMENT, _VERIFIED, date(2026, 10, 23), "gpt-4o"
    ),
    # GPT-6 Luna: candidato F10 sin retirada anunciada. Solo admite la temperatura de fábrica (400 `unsupported_value`
    # ante 0,3, observado en S11): el primario, el crítico y el resto de Chat Completions exigen
    # `LLM_SEND_TEMPERATURE=false`. El chunker proposicional no envía temperatura y sigue siendo elegible. Usos con
    # compatibilidad real acreditada en F10.7 (A2/A5 Chat Completions, A4 Structured Outputs); la calidad va aparte.
    ModelEntry(
        "openai",
        "gpt-6-luna",
        "alias",
        "developers.openai.com/api/docs/models/gpt-6-luna",
        _VERIFIED,
        verified_uses=frozenset({"text", "structured_output"}),
        rejected_params=_NO_TEMPERATURE,
    ),
    # Claude Sonnet 4.5 (API de Claude): retirada 2026-11-30 (aviso 2026-09-30).
    ModelEntry("anthropic", "claude-sonnet-4-5", "alias", _ANTHROPIC_ANNOUNCEMENT, _VERIFIED, date(2026, 11, 30)),
    ModelEntry(
        "anthropic",
        "claude-sonnet-4-5-20250929",
        "snapshot",
        _ANTHROPIC_ANNOUNCEMENT,
        _VERIFIED,
        date(2026, 11, 30),
        "claude-sonnet-4-5",
    ),
)

REGISTRY: dict[tuple[str, str], ModelEntry] = {(entry.provider, entry.model): entry for entry in _ENTRIES}


def utc_today() -> date:
    return datetime.now(timezone.utc).date()  # las pruebas controlan `datetime`, no esta función


def lookup(provider: str, model: str | None, registry: dict | None = None) -> ModelEntry | None:
    """Entrada del ID EXACTO; sin coincidencia por prefijo."""
    return (REGISTRY if registry is None else registry).get((provider, model or ""))


def status(provider: str, model: str | None, *, today: date | None = None, registry: dict | None = None) -> Status:
    entry = lookup(provider, model, registry)
    if entry is None:
        return "unknown"
    if entry.retires_on is None:
        return "active"
    return "retired" if (today or utc_today()) >= entry.retires_on else "deprecated"


def is_retired(provider: str, model: str | None, *, today: date | None = None, registry: dict | None = None) -> bool:
    return status(provider, model, today=today, registry=registry) == "retired"


def problem(
    provider: str,
    model: str | None,
    use: str,
    params: Iterable[str] | Mapping[str, object] = (),
    *,
    today: date | None = None,
    registry: dict | None = None,
) -> str | None:
    """Motivo saneado por el que `model` no sirve para `use` con esos parámetros, o `None` si no hay objeción local."""
    entry = lookup(provider, model, registry)
    if entry is None:
        return None
    if status(provider, model, today=today, registry=registry) == "retired":
        return f"El modelo '{model}' fue retirado el {entry.retires_on.isoformat()}."
    if use in entry.unsupported_uses:
        return f"El modelo '{model}' no admite el uso '{use}'."
    values = dict(params) if isinstance(params, Mapping) else {}
    for name, value in sorted(entry.rejected_values):
        if values.get(name) is not None and str(values[name]) == value:
            return f"El modelo '{model}' no admite {name}='{value}'."
    rejected = sorted(set(params) & entry.rejected_params)
    if rejected:
        hint = " (configura LLM_SEND_TEMPERATURE=false)" if rejected[0] == "temperature" else ""
        return f"El modelo '{model}' no admite el parámetro '{rejected[0]}'{hint}."
    return None


# Continuación local de la Responses API (A01-R2 H04). Solo una entrada con este uso en `verified_uses`, acreditado con
# el proveedor real, la habilita: las pruebas con fakes registran IDs ficticios y nunca acreditan modelos reales.
LOCAL_CONTINUATION = "responses_local_continuation"


def supports(
    provider: str,
    model: str | None,
    use: str,
    params: Iterable[str] | Mapping[str, object] = (),
    *,
    today: date | None = None,
    registry: dict | None = None,
) -> bool:
    """Soporte POSITIVO: el ID exacto tiene entrada, `use` está acreditado y no hay objeción local con esos parámetros.

    A diferencia de `problem`, un ID sin entrada o sin el uso acreditado NO es compatible."""
    entry = lookup(provider, model, registry)
    if entry is None or use not in entry.verified_uses:
        return False
    return problem(provider, model, use, params, today=today, registry=registry) is None


class ModelUnavailable(HTTPException):
    """Modelo retirado o incompatible: error saneado de la ruta, sin fallback ni sustitución de IDs."""

    def __init__(self, detail: str, status_code: int = 503) -> None:
        super().__init__(status_code=status_code, detail=detail)


def ensure_usable(
    provider: str,
    model: str | None,
    use: str,
    params: Iterable[str] | Mapping[str, object] = (),
    *,
    status_code: int = 503,
    today: date | None = None,
    registry: dict | None = None,
) -> None:
    reason = problem(provider, model, use, params, today=today, registry=registry)
    if reason is not None:
        logger.warning("model_unavailable", provider=provider, model=model, use=use)
        raise ModelUnavailable(f"{reason} Cambia la configuración de modelos.", status_code)


def deprecation_notice(provider: str, model: str | None, *, today: date | None = None) -> str | None:
    """Aviso saneado con la fecha si el modelo sigue disponible pero tiene retirada anunciada."""
    if status(provider, model, today=today) != "deprecated":
        return None
    return f"El modelo '{model}' se retira el {lookup(provider, model).retires_on.isoformat()}."


def log_deprecations(entries: dict[str, tuple[str, str | None]], *, today: date | None = None) -> None:
    """Registra un aviso por knob; `entries`: knob -> (proveedor, modelo). No consulta al proveedor."""
    for knob, (provider, model) in entries.items():
        if notice := deprecation_notice(provider, model, today=today):
            logger.warning("model_deprecation_notice", key=knob, model=model, notice=notice)
