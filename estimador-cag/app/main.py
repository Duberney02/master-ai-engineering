# ruff: noqa: E402
from contextlib import asynccontextmanager

from app.foundation.telemetry_policy import ObservabilityPolicyError, check_before_settings, check_environment

_active_before_import = check_before_settings()

import structlog
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from slowapi.errors import RateLimitExceeded

from app.config import Settings, get_settings

logger = structlog.get_logger(__name__)

# OTel puede consumir variables al importarse desde las rutas o sus dependencias.
try:
    _settings_at_creation = get_settings()
except Exception as exc:  # noqa: BLE001
    if _active_before_import:
        raise ObservabilityPolicyError("configuración del servicio") from None
    _settings_at_creation = None
    logger.error("observability_configuration_failed", error_type=type(exc).__name__)
if _settings_at_creation is not None and _settings_at_creation.langgraph_orchestration_enabled:
    check_environment()

from app.api import config as runtime_config_api
from app.api import (
    corpus_index,
    estimate,
    estimate_stages,
    estimate_tasks,
    estimations,
    history,
    ingestion,
    project_estimations,
    prompts,
    retrieval,
    sessions,
)
from app.api.embeddings import router as embeddings_router
from app.api.rate_limiting import limiter, rate_limit_exceeded_handler
from app.api.request_id import request_id_middleware
from app.api.search import router as search_router
from app.dependencies import acquire_process_resources, open_graph_resources, release_process_resources
from app.foundation.guardrails.input import GuardrailViolation
from app.foundation.persistence.cleanup import Cleanup, reverse_acquisition
from app.logging_config import configure_logging


def _log_catalog() -> None:
    """Un catálogo malformado es un problema de despliegue: se registra al arrancar, no en la primera solicitud."""
    try:
        from app.dependencies import get_catalog

        catalog = get_catalog()
        logger.info(
            "catalog_loaded",
            version=catalog.version,
            sources_total=len(catalog.sources),
            sources_included=len(catalog.included_sources()),
        )
    except Exception as exc:
        logger.error("catalog_load_failed", error_type=type(exc).__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = app.state.settings or get_settings()
    configure_logging(settings.app_env, settings.log_level)
    logger.info(
        "application_started",
        environment=settings.app_env,
        provider=settings.llm_provider,
        model=settings.effective_model(),
    )
    _log_catalog()
    # Sesión 13: solo con LANGGRAPH_ORCHESTRATION_ENABLED; apagado no se crea ningún recurso de LangGraph. La
    # observabilidad ya se configuró al crear la aplicación (ver más abajo); aquí solo el ciclo de vida asíncrono.
    cleanup = Cleanup(log_confirmed=settings.langgraph_orchestration_enabled)
    owner = acquire_process_resources()
    runtime = None
    original = None
    try:
        if settings.langgraph_orchestration_enabled:
            runtime = await open_graph_resources(settings, cleanup=cleanup)
            app.state.graph_runtime = runtime
            app.state.estimation_graph = runtime.engine
        yield
    except BaseException as exc:
        original = exc
        raise
    finally:
        app.state.graph_runtime = None
        app.state.estimation_graph = None
        # Orden inverso de la adquisición efectiva: el historial y el motor de retrieval/ingesta suelen crearse en la
        # primera solicitud, después del checkpoint, y se cierran antes que él (H5). La marca del checkpoint es la de la
        # apertura de su pool (antes de `setup()`), no la del retorno de la fábrica. El plazo de 9 s no cambia.
        acquired = (
            [(getattr(runtime.resources, "acquired_at", None), ("checkpoint", runtime.resources.close))]
            if runtime is not None
            else []
        )
        acquired.extend(release_process_resources(owner))
        callbacks = reverse_acquisition(acquired)
        if callbacks:
            await cleanup.run(callbacks, original)


async def guardrail_violation_handler(_request: Request, exc: GuardrailViolation) -> JSONResponse:
    return JSONResponse(status_code=400, content={"reason": exc.reason, "message": exc.message})


async def health(request: Request) -> JSONResponse:
    settings = request.app.state.settings or get_settings()
    return JSONResponse(
        content={
            "status": "healthy",
            "environment": settings.app_env,
            "provider": settings.llm_provider,
            "model": settings.effective_model(),
        }
    )


def create_app(settings: Settings | None = None) -> FastAPI:
    app = FastAPI(
        title="Software Estimation CAG API",
        description=(
            "Genera estimaciones de proyectos de software. `/api/v1/estimate` parte de una "
            "solicitud estructurada y prompts versionados; `/api/v1/transcription/*` parte de "
            "transcripciones de reuniones con ejemplos históricos en el contexto del LLM "
            "(Context-Augmented Generation)."
        ),
        version="2.0.0",
        lifespan=lifespan,
    )
    app.state.settings = settings
    telemetry_settings = settings or _settings_at_creation
    if telemetry_settings is not None and telemetry_settings.langgraph_orchestration_enabled:
        from app.foundation.observability import configure_observability

        configure_observability(telemetry_settings, app)

    app.include_router(project_estimations.router, prefix="/api/v1", tags=["estimations"])
    app.include_router(prompts.router, prefix="/api/v1", tags=["prompts"])
    app.include_router(history.router, prefix="/api/v1", tags=["history"])
    app.include_router(sessions.router, prefix="/api/v1", tags=["sessions"])
    app.include_router(ingestion.router, prefix="/api/v1")
    app.include_router(estimations.router, prefix="/api/v1/transcription", tags=["transcription"])
    app.include_router(embeddings_router, prefix="/embeddings")
    app.include_router(search_router)
    app.include_router(runtime_config_api.router)
    app.include_router(retrieval.router)
    app.include_router(estimate.router)
    app.include_router(estimate_stages.router)
    app.include_router(estimate_tasks.router)
    app.include_router(corpus_index.router)
    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, rate_limit_exceeded_handler)
    app.add_exception_handler(GuardrailViolation, guardrail_violation_handler)
    app.add_api_route("/health", health, methods=["GET"], tags=["ops"])
    app.middleware("http")(request_id_middleware)
    return app


app = create_app()
