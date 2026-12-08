"""Observación local del SDK, activa solo dentro de una operación instrumentada."""

from contextvars import ContextVar
from dataclasses import dataclass, field


@dataclass(frozen=True)
class AttemptRecord:
    """Un envío del adaptador: destino solicitado y, si el proveedor lo devolvió, su usage."""

    provider: str | None = None
    requested_model: str | None = None
    reported_model: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    reasoning_tokens: int = 0
    cached_tokens: int = 0


@dataclass
class AttemptObserver:
    provider: str | None = None
    requested_model: str | None = None
    reported_model: str | None = None
    dispatched: bool = False
    input_tokens: int | None = None
    output_tokens: int | None = None
    reasoning_tokens: int = 0
    cached_tokens: int = 0
    # Envíos anteriores de la misma operación (p. ej. el primario antes de un fallback): `sending` reinicia los campos
    # del intento en curso, así que se conservan aquí para que quien agrega no pierda envíos ni usage.
    previous: list[AttemptRecord] = field(default_factory=list)

    def sending(self, provider: str, model: str) -> None:
        if self.dispatched:
            self.previous.append(self._current())
        self.provider = provider
        self.requested_model = model
        self.reported_model = None
        self.dispatched = True
        self.input_tokens = self.output_tokens = None
        self.reasoning_tokens = self.cached_tokens = 0

    def observed(self, model: str, input_tokens: int, output_tokens: int, *, reasoning=0, cached=0) -> None:
        self.reported_model = model
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        self.reasoning_tokens = reasoning or 0
        self.cached_tokens = cached or 0

    def _current(self) -> AttemptRecord:
        return AttemptRecord(
            provider=self.provider, requested_model=self.requested_model, reported_model=self.reported_model,
            input_tokens=self.input_tokens, output_tokens=self.output_tokens,
            reasoning_tokens=self.reasoning_tokens, cached_tokens=self.cached_tokens,
        )

    def records(self) -> list[AttemptRecord]:
        """Todos los envíos del adaptador en orden; vacío si no hubo ninguno (p. ej. un acierto local)."""
        return [*self.previous, self._current()] if self.dispatched else []


current_attempt: ContextVar[AttemptObserver | None] = ContextVar("llm_attempt_observer", default=None)
