"""`POST /api/v1/estimate[/stream]`: estimación estructurada a partir de una solicitud tipada.

El router solo traduce HTTP: la orquestación (guardrails, cachés, generación y validación)
vive en `EstimationPipeline`, inyectado con `Depends`.
"""

import json
from datetime import datetime, timezone

import structlog
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from app.api.disconnect import complete_while_connected
from app.dependencies import get_history, get_pipeline
from app.domain.adaptive_estimation import ensure_connected, strategy_terminal
from app.domain.history import EstimationHistory
from app.domain.pipeline import EstimationPipeline, PipelineOutcome
from app.domain.schemas import (
    EstimationRequest,
    EstimationResponse,
    EstimationStreamMetadata,
)
from app.foundation.prompts.loader import DEFAULT_PROMPT_VERSION

logger = structlog.get_logger(__name__)

router = APIRouter()

PromptVersionQuery = Query(
    DEFAULT_PROMPT_VERSION,
    max_length=10,
    description="Versión de las plantillas de prompt (directorio app/foundation/prompts/estimation/<versión>).",
)


def _log_completed(outcome: PipelineOutcome, streamed: bool) -> None:
    logger.info(
        "structured_estimation_completed",
        prompt_version=outcome.prompt_version,
        provider=outcome.provider,
        model=outcome.model,
        cached=outcome.cached,
        attempts=outcome.attempts,
        out_of_scope=outcome.result.out_of_scope,
        streamed=streamed,
    )


def _adaptive_terminal_enabled(pipeline) -> bool:
    """Los dobles históricos pueden no exponer `settings`; en ese caso mantienen el camino apagado."""
    return bool(getattr(getattr(pipeline, "settings", None), "langgraph_orchestration_enabled", False))


@router.post(
    "/estimate",
    response_model=EstimationResponse,
    responses={400: {"description": "Entrada rechazada por los guardrails: `{reason, message}`."}},
)
async def estimate(
    request: EstimationRequest,
    connection: Request,
    prompt_version: str = PromptVersionQuery,
    pipeline: EstimationPipeline = Depends(get_pipeline),
    history: EstimationHistory = Depends(get_history),
) -> EstimationResponse:
    async def complete() -> EstimationResponse:
        requested_at = datetime.now(timezone.utc)
        outcome = await pipeline.run(request, prompt_version)
        ensure_connected()
        estimation_id = await history.save(request, outcome, requested_at)
        ensure_connected()
        _log_completed(outcome, streamed=False)
        return EstimationResponse(
            result=outcome.result,
            prompt_version=outcome.prompt_version,
            cached=outcome.cached,
            cache_source=outcome.cache_source,
            estimation_id=estimation_id,
            metrics=outcome.metrics(),
        )

    with strategy_terminal(_adaptive_terminal_enabled(pipeline)):
        return await complete_while_connected(connection, complete())


def _event(name: str, data: dict) -> str:
    return f"event: {name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _metadata(outcome: PipelineOutcome, estimation_id: int | None) -> EstimationStreamMetadata:
    return EstimationStreamMetadata(
        **outcome.metrics().model_dump(),
        prompt_version=outcome.prompt_version,
        cache_source=outcome.cache_source,
        estimation_id=estimation_id,
    )


@router.post(
    "/estimate/stream",
    response_class=StreamingResponse,
    responses={400: {"description": "Entrada rechazada por los guardrails: `{reason, message}`."}},
)
async def estimate_stream(
    request: EstimationRequest,
    prompt_version: str = PromptVersionQuery,
    pipeline: EstimationPipeline = Depends(get_pipeline),
    history: EstimationHistory = Depends(get_history),
) -> StreamingResponse:
    # Versión y guardrails antes de abrir el stream: son un 422/400, no un evento.
    await pipeline.check_input(request, prompt_version)

    async def events():
        try:
            with strategy_terminal(_adaptive_terminal_enabled(pipeline)):
                requested_at = datetime.now(timezone.utc)
                outcome = await pipeline.run(request, prompt_version, input_checked=True)
                ensure_connected()
                estimation_id = await history.save(request, outcome, requested_at)
                ensure_connected()
                _log_completed(outcome, streamed=True)
                result_event = _event("result", outcome.result.model_dump(mode="json"))
                metadata_event = _event("metadata", _metadata(outcome, estimation_id).model_dump(mode="json"))
            yield result_event
            yield metadata_event
            yield _event("done", {"status": "complete"})
        except HTTPException as exc:
            # Los detalles provienen del mapeo saneado de errores del proveedor.
            yield _event("error", {"status_code": exc.status_code, "message": exc.detail})
        except Exception as exc:
            logger.error("structured_stream_failed", error_type=type(exc).__name__)
            yield _event("error", {"status_code": 502, "message": "Estimation stream failed"})

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
