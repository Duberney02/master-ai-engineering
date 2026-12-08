"""Estimación con memoria conversacional.

Orquesta un turno de una sesión: guardrails de entrada, mensajes del LLM con la ventana de la
sesión (`Session.to_messages_list`), generación con validación y corrección automática —reutilizando
las reglas de `app.domain.validation`—, actualización de los metadatos con una llamada adicional al
LLM y, solo si todo ha ido bien, confirmación del turno en la sesión.

La caché exacta y la semántica del pipeline sin sesión no se usan aquí: su resultado depende del
historial. La caché de completions del wrapper sí aplica, con el historial completo en su clave.
"""

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import structlog
from fastapi import HTTPException
from pydantic import ValidationError

from app.config import Settings, Task
from app.domain.adaptive_estimation import AdaptiveEstimationConductor, ensure_connected, within_deadline
from app.domain.audience import Audience, AudienceResolution, resolve_audience
from app.domain.pipeline import EstimationPipeline, PipelineOutcome
from app.domain.schemas import EstimationRequest, EstimationResult
from app.domain.validation import (
    ResultValidationError,
    apply_out_of_scope_filter,
    correction_message,
    extract_json,
    validate_text,
)
from app.foundation.guardrails.input import InputGuardrails
from app.foundation.llm.runtime_config import effective_settings, request_settings, task_model
from app.foundation.llm.service import generate_from_messages
from app.foundation.llm.wrapper import Completion
from app.foundation.prompts.loader import (
    render_metadata_extraction_prompt,
    render_system_prompt,
    render_user_prompt,
)
from app.generation.conversation.anchors import build_anchor_detector
from app.generation.conversation.compression import CompressionPolicy, CompressionReport
from app.generation.conversation.sessions import Message, ProjectMetadata, Session, TurnObservation
from app.generation.conversation.summarizer import LLMSummarizer

logger = structlog.get_logger(__name__)

# Respuesta inválida que se devuelve al modelo al pedir la corrección (como en el pipeline).
_PREVIOUS_ANSWER_LIMIT = 6000
# Texto del usuario y de la estimación que ve la llamada de extracción de metadatos.
_METADATA_INPUT_CHARS = 20_000
_METADATA_SUMMARY_CHARS = 2000
# La salida es un JSON pequeño.
_METADATA_MAX_TOKENS = 800

Generator = Callable[..., Awaitable[Completion]]


def _is_valid_estimation(text: str) -> bool:
    try:
        validate_text(text)
    except ResultValidationError:
        return False
    return True


def parse_metadata(text: str) -> ProjectMetadata:
    """Metadatos de la respuesta del modelo; lanza `ResultValidationError` si no son válidos."""
    try:
        return ProjectMetadata.model_validate(extract_json(text))
    except ValidationError:
        raise ResultValidationError("El JSON no cumple el esquema de metadatos.") from None


def _is_valid_metadata(text: str) -> bool:
    try:
        parse_metadata(text)
    except ResultValidationError:
        return False
    return True


@dataclass
class Draft:
    """Estimación generada y validada, todavía sin confirmar en la sesión."""

    result: EstimationResult
    text: str
    user: str
    completions: list[Completion]
    # Absolute event-loop deadline of the adaptive request that produced it (None for the CAG path).
    deadline_at: float | None = None


@dataclass
class Feedback:
    """Revisión del crítico para la regeneración: respuesta anterior del actor y mensaje con los defectos."""

    previous_text: str
    message: str


@dataclass
class SessionOutcome:
    outcome: PipelineOutcome
    metadata: ProjectMetadata
    turn_count: int
    audience: Audience = Audience.DEFAULT
    audience_rule: str = "no_match"


class SessionEstimationService:
    def __init__(
        self,
        settings: Settings,
        *,
        guardrails: InputGuardrails | None = None,
        generate: Generator = generate_from_messages,
        compression: CompressionPolicy | None = None,
        adaptive: AdaptiveEstimationConductor | None = None,
    ):
        self.settings = settings
        self._adaptive = adaptive
        self.guardrails = guardrails or InputGuardrails(settings)
        self._generate = generate
        self.compression = compression or CompressionPolicy(
            build_anchor_detector(settings, generate), LLMSummarizer(settings, generate=generate)
        )

    async def _model_options(self, task: Task) -> dict[str, str]:
        """`model=` solo cuando la tarea tiene un modelo propio; si no, el generador usa el global.

        La estimación usa `estimator_model` (`.env`) salvo que haya un override en runtime del modelo primario, que
        la suplanta: el generador resuelve entonces el primario efectivo."""
        if task == "estimator":
            # Con un override del primario, `effective_settings` anula `estimator_model` (el generador usa el global).
            model = (await effective_settings(self.settings)).estimator_model
        else:
            model = await task_model(self.settings, f"{task}_model")
        return {"model": model} if model else {}

    async def check_input(self, request: EstimationRequest, prompt_version: str) -> None:
        EstimationPipeline.validate_version(prompt_version)
        await self.guardrails.check(request)

    @staticmethod
    def audience_transcript(session: Session, request: EstimationRequest) -> str:
        """Texto sobre el que se resuelve la audiencia: el turno actual y lo que la sesión recuerda
        (resumen, anclas y mensajes de usuario recientes)."""
        history = session.history
        remembered = [history.summary, *(a.user for a in history.anchors), *(user for user, _ in history.turns)]
        return "\n".join([request.description, *filter(None, remembered)])

    def resolve_audience(
        self, session: Session, request: EstimationRequest, tier: Audience | None
    ) -> AudienceResolution:
        resolution = resolve_audience(self.audience_transcript(session, request), session.metadata, tier)
        logger.info("audience_resolved", audience=resolution.audience.value, audience_rule=resolution.rule)
        return resolution

    async def estimate(
        self, session: Session, request: EstimationRequest, prompt_version: str, tier: Audience | None = None
    ) -> SessionOutcome:
        # One budget from the entry of the request (adaptive path): the Redis read, the guardrails and the wait for the
        # session lock all count, so the deadline is taken BEFORE resolving the configuration.
        deadline_at = self._adaptive.start_deadline() if self._adaptive is not None else None
        resolved = await within_deadline(effective_settings(self.settings), deadline_at)
        async with request_settings(self.settings, resolved):  # misma configuración en todas las fases del turno
            return await self._estimate(session, request, prompt_version, tier, deadline_at)

    async def _estimate(
        self,
        session: Session,
        request: EstimationRequest,
        prompt_version: str,
        tier: Audience | None,
        deadline_at: float | None,
    ) -> SessionOutcome:
        await within_deadline(self.check_input(request, prompt_version), deadline_at)
        # Un turno por sesión a la vez: el siguiente ve el historial y los metadatos ya actualizados.
        await within_deadline(session.lock.acquire(), deadline_at)  # waiting for another turn counts too
        try:
            started = time.monotonic()
            resolution = self.resolve_audience(session, request, tier)
            draft = await self.draft(
                session, request, prompt_version, resolution, allow_adaptive=True, deadline_at=deadline_at
            )
            return await self.commit(session, request, prompt_version, draft, resolution, started)
        finally:
            session.lock.release()

    async def draft(
        self,
        session: Session,
        request: EstimationRequest,
        prompt_version: str,
        resolution: AudienceResolution,
        feedback: Feedback | None = None,
        *,
        allow_adaptive: bool = False,
        deadline_at: float | None = None,
    ) -> Draft:
        """Genera y valida una estimación sin modificar la sesión (el llamador debe tener su cerrojo).

        `allow_adaptive` (solo `estimate`, el flujo de `/sessions/{id}/estimate`) permite al conductor adaptativo
        atender el PRIMER turno elegible sin feedback; Actor–Critic–Boss no lo pide y conserva el camino CAG.

        `feedback` añade la respuesta anterior del actor y el mensaje de revisión del crítico solo a esta
        llamada; nunca llegan al historial. La corrección automática por validación funciona igual."""
        user = render_user_prompt(request, prompt_version)
        if allow_adaptive and self._adaptive is not None and feedback is None:
            adaptive_draft = await self._adaptive_draft(session, request, resolution, user, deadline_at)
            if adaptive_draft is not None:
                return adaptive_draft
        base_messages = session.to_messages_list(
            lambda metadata: render_system_prompt(request, prompt_version, metadata, resolution.audience.value),
            user,
        )
        if feedback is not None:
            base_messages = [
                *base_messages,
                {"role": "assistant", "content": feedback.previous_text[:_PREVIOUS_ANSWER_LIMIT]},
                {"role": "user", "content": feedback.message},
            ]
        messages = base_messages
        completions: list[Completion] = []
        result = None
        for attempt in range(1, self.settings.validation_max_attempts + 1):
            model_options = await self._model_options("estimator")
            completion = await self._generate(messages, accept=_is_valid_estimation, **model_options)
            completions.append(completion)
            try:
                result = apply_out_of_scope_filter(validate_text(completion.text))
            except ResultValidationError as exc:
                logger.warning(
                    "session_validation_failed",
                    attempt=attempt,
                    max_attempts=self.settings.validation_max_attempts,
                    error=str(exc),
                )
                # La corrección va solo en esta llamada: el historial guarda únicamente turnos válidos.
                messages = [
                    *base_messages,
                    {"role": "assistant", "content": completion.text[:_PREVIOUS_ANSWER_LIMIT]},
                    {"role": "user", "content": correction_message(str(exc))},
                ]
                continue
            break
        if result is None:
            logger.error("session_validation_exhausted", attempts=len(completions))
            raise HTTPException(status_code=502, detail="LLM returned an invalid estimation")
        return Draft(result=result, text=completions[-1].text, user=user, completions=completions)

    async def _adaptive_draft(
        self,
        session: Session,
        request: EstimationRequest,
        resolution: AudienceResolution,
        user: str,
        deadline_at: float | None = None,
    ) -> Draft | None:
        """First eligible turn through the adaptive conductor; `None` means "use the conversational CAG path".

        The projected `EstimationResult` is what the session stores as the assistant turn (its summary carries the
        projection assumptions and the cited reference ids), so later turns use the existing conversational path with
        the whole history. The trace is never resent and there is no agent memory. A failure propagates (502): it is not
        converted into the CAG path."""
        conductor = self._adaptive
        eligibility = conductor.check_eligibility(
            description_chars=len(request.description),
            has_reference_projects=bool(request.reference_projects),
            detail_level=request.detail_level,
            output_format=request.output_format,
            default_audience=resolution.audience == Audience.DEFAULT,
            has_history=session.turns_total > 0 or len(session.history) > 0,
        )
        if not eligibility.eligible:
            conductor.record_legacy(eligibility.reason)
            return None
        run = await conductor.run(request.description, project=True, deadline_at=deadline_at)
        text = json.dumps(run.result.model_dump(mode="json", exclude={"out_of_scope"}), ensure_ascii=False)
        return Draft(
            result=run.result, text=text, user=user, completions=run.stage_completions(), deadline_at=deadline_at
        )

    async def commit(
        self,
        session: Session,
        request: EstimationRequest,
        prompt_version: str,
        draft: Draft,
        resolution: AudienceResolution,
        started: float,
        extra_completions: list[Completion] | None = None,
    ) -> SessionOutcome:
        """Confirma el borrador como turno de la sesión: metadatos, historial, audiencia y compresión.

        `extra_completions` (borradores previos, revisiones del crítico) suman a las métricas del turno."""
        metadata, metadata_completions = await self._updated_metadata(
            session, request, draft.result.summary, draft.deadline_at
        )
        ensure_connected()
        session.record_turn(draft.user, draft.text, metadata)
        self._remember_audience(session, resolution)
        # Política de compresión tras cada turno: anclas y resumen de lo que sale de la ventana.
        compression = await self._bounded_compression(session, draft.deadline_at)
        ensure_connected()
        outcome = EstimationPipeline._outcome(
            draft.result,
            prompt_version,
            [*metadata_completions, *compression.completions, *(extra_completions or []), *draft.completions],
            started,
        )
        outcome.attempts = len(draft.completions)
        logger.info(
            "session_estimation_completed",
            prompt_version=prompt_version,
            turns=len(session.history),
            attempts=outcome.attempts,
            metadata_updated=bool(metadata_completions),
            anchors=len(session.history.anchors),
            summary_chars=len(session.history.summary),
        )
        self._observe_turn(session, request, resolution, outcome)
        return SessionOutcome(
            outcome=outcome,
            metadata=metadata,
            turn_count=len(session.history),
            audience=resolution.audience,
            audience_rule=resolution.rule,
        )

    async def _bounded_compression(self, session: Session, deadline_at: float | None) -> CompressionReport:
        """Compression after an ADAPTIVE turn never outlives the request deadline.

        If the budget is already spent it is skipped (the retired turns stay queued for the next turn); if it expires
        inside, it degrades like an existing summary failure (the turns being compressed are not summarized). It
        does not
        restart or extend the budget; cancellation propagates."""
        if deadline_at is None:
            return await self.compression.apply(session.history)
        if asyncio.get_running_loop().time() >= deadline_at:
            logger.warning("compression_skipped_deadline")
            return CompressionReport()
        try:
            async with asyncio.timeout_at(deadline_at):
                return await self.compression.apply(session.history)
        except TimeoutError:
            logger.warning("compression_deadline_exceeded")
            return CompressionReport(summary_failed=True)

    @staticmethod
    def _observe_turn(
        session: Session, request: EstimationRequest, resolution: AudienceResolution, outcome: PipelineOutcome
    ) -> None:
        """Registra `turn_observed` y lo guarda como `session.last_turn`, con datos que ya existen."""
        history = session.history
        if outcome.cache_source == "semantic":
            cache_hit_kind = "semantic"
        elif outcome.cached or outcome.completion_cache_hit:
            cache_hit_kind = "exact"
        else:
            cache_hit_kind = "none"
        observation = TurnObservation(
            turn_index=session.turns_total,
            session_id=session.session_id,
            enriched_transcript_chars=len(request.description),
            attachments_total_chars=request.attachments_chars,
            messages_in_window=2 * len(history),
            anchors_count=len(history.anchors),
            summary_chars=len(history.summary),
            tokens_in=outcome.input_tokens,
            tokens_out=outcome.output_tokens,
            cost_usd=outcome.estimated_cost_usd,
            latency_ms=outcome.latency_ms,
            cache_hit_kind=cache_hit_kind,
            last_resolved_tier=resolution.audience.value,
        )
        session.last_turn = observation
        logger.info("turn_observed", **observation.model_dump())

    @staticmethod
    def _remember_audience(session: Session, resolution: AudienceResolution) -> None:
        session.audience = resolution.audience.value
        session.audience_rule = resolution.rule

    async def _updated_metadata(
        self,
        session: Session,
        request: EstimationRequest,
        estimation_summary: str,
        deadline_at: float | None = None,
    ) -> tuple[ProjectMetadata, list[Completion]]:
        """Llamada adicional al LLM que devuelve los metadatos actualizados (JSON validado).

        Nunca falla la estimación: ante cualquier error se conservan los metadatos anteriores. Con `deadline_at` (turno
        adaptativo) la llamada no puede sobrepasar el plazo de la solicitud: al agotarse se conservan los metadatos."""
        current = session.metadata
        system, user = render_metadata_extraction_prompt(
            current, request.description[:_METADATA_INPUT_CHARS], estimation_summary[:_METADATA_SUMMARY_CHARS]
        )
        messages: list[Message] = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        try:
            async with asyncio.timeout_at(deadline_at):
                completion = await self._generate(
                    messages,
                    accept=_is_valid_metadata,
                    max_tokens=_METADATA_MAX_TOKENS,
                    **await self._model_options("metadata"),
                )
        except Exception as exc:
            logger.warning("metadata_extraction_failed", error_type=type(exc).__name__)
            return current, []
        try:
            return current.merge(parse_metadata(completion.text)), [completion]
        except ResultValidationError as exc:
            logger.warning("metadata_extraction_invalid", error=str(exc))
            return current, [completion]


__all__ = [
    "SessionEstimationService",
    "SessionOutcome",
    "parse_metadata",
]
