from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_OPENAI_DEFAULT = "gpt-4o-mini"
# Valores admitidos de `reasoning_effort` (`LLM_REASONING_EFFORT` y el esfuerzo por llamada de Refined).
ReasoningEffortSetting = Literal["none", "minimal", "low", "medium", "high", "xhigh", "max"]
_ANTHROPIC_DEFAULT = "claude-haiku-4-5"


Task = Literal["estimator", "metadata", "summary", "critic"]


class ModelPrice(BaseModel):
    input: float = Field(ge=0, allow_inf_nan=False)
    output: float = Field(ge=0, allow_inf_nan=False)
    # USD per million cached input tokens. Optional and additive: when absent, cached tokens are billed at `input`
    # (no discount is assumed), so entries that only define input/output keep their historical behavior.
    cached_input: float | None = Field(default=None, ge=0, allow_inf_nan=False)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    openai_api_key: str | None = None
    anthropic_api_key: str | None = None
    llm_provider: Literal["openai", "anthropic"] = "openai"
    llm_model: str = _OPENAI_DEFAULT
    app_env: Literal["development", "test", "staging", "production"] = "development"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "DEBUG"
    # Lista separada por comas de modelos que las solicitudes pueden pedir con el
    # campo `model`. Vacía = sin restricción (solo se valida el formato del nombre).
    allowed_models: str = ""
    llm_timeout: float = Field(default=60, gt=0, le=600)
    llm_retries: int = Field(default=2, ge=0, le=5)
    # Solo para solicitudes a OpenAI (Anthropic no las usa). `LLM_SEND_TEMPERATURE=false` omite `temperature`:
    # algunos modelos (p. ej. gpt-6-luna) solo admiten el valor de fábrica y rechazan 0,3 con un 400
    # `unsupported_value`. El valor por defecto conserva el comportamiento histórico (temperature=0,3).
    # `LLM_REASONING_EFFORT` sin definir (o vacío) no envía `reasoning_effort`; con valor, se envía tal cual a Chat
    # Completions (p. ej. `none` evita que los tokens de razonamiento consuman `max_completion_tokens`).
    # No hay detección por nombre de modelo: es configuración explícita.
    llm_send_temperature: bool = True
    llm_reasoning_effort: ReasoningEffortSetting | None = None
    fallback_provider: Literal["openai", "anthropic"] | None = None
    fallback_model: str | None = None
    redis_url: str | None = None
    cache_ttl: int = Field(default=86400, gt=0)
    cache_timeout: float = Field(default=0.5, gt=0, le=10)
    model_prices: dict[str, ModelPrice] = Field(default_factory=dict)
    # Guardrails de entrada: la moderación usa OpenAI y se omite sin OPENAI_API_KEY.
    moderation_enabled: bool = True
    moderation_model: str = "omni-moderation-latest"
    moderation_fail_open: bool = True
    # Embeddings (OpenAI) y caché semántica sobre Redis Stack. El umbral es una
    # similitud coseno (1 = idéntico); log_only consulta y registra sin devolver aciertos.
    embedding_model: str = "text-embedding-3-small"
    embedding_dimensions: int = Field(default=1536, gt=0, le=8192)
    semantic_cache_mode: Literal["off", "log_only", "active"] = "active"
    semantic_cache_threshold: float = Field(default=0.92, ge=0, le=1)
    semantic_cache_ttl: int = Field(default=86400, gt=0)
    # Por encima de esta longitud (caracteres) la caché semántica se omite: los embeddings
    # tienen un límite de tokens y truncar produciría aciertos falsos entre transcripciones.
    semantic_cache_max_chars: int = Field(default=8000, gt=0)
    # PostgreSQL del historial (postgresql+asyncpg://...). Sin valor, el historial se desactiva.
    database_url: str | None = None
    # Candidatos que explora el índice HNSW por consulta (`SET LOCAL hnsw.ef_search`): más alto = más recall y
    # más latencia. Valor elegido con el barrido de `scripts/sweep_ef_search_s08.py` (ver docs/session-08-ef-search.md).
    hnsw_ef_search: int = Field(default=40, ge=1, le=1000)
    # Intentos totales para obtener un resultado que cumpla las reglas de negocio.
    validation_max_attempts: int = Field(default=3, ge=1, le=5)
    # Sesiones conversacionales en memoria del proceso (ver app.generation.conversation.sessions): turnos
    # (pares usuario+asistente) que conserva cada sesión —6 es app.generation.conversation.sessions.MAX_TURNS—,
    # inactividad tras la que caduca y número máximo de sesiones simultáneas.
    session_max_turns: int = Field(default=6, ge=1, le=50)
    session_ttl_seconds: float = Field(default=6 * 3600, gt=0)
    session_max_count: int = Field(default=200, ge=1)
    # Modelo por tarea del LLM; sin valor, la tarea usa `effective_model()`. El del crítico lo consume
    # el orquestador Actor–Critic–Boss.
    estimator_model: str | None = Field(default=None, min_length=1, max_length=100)
    metadata_model: str | None = Field(default=None, min_length=1, max_length=100)
    summary_model: str | None = Field(default=None, min_length=1, max_length=100)
    critic_model: str | None = Field(default=None, min_length=1, max_length=100)
    # Modelos de las estrategias de chunking que llaman a un LLM (Sesión 7). Proposicional: modelo de OpenAI;
    # contextual retrieval: modelo de Anthropic (usa prompt caching).
    propositional_chunker_model: str = Field(default="gpt-4o-mini", min_length=1, max_length=100)
    contextual_chunker_model: str = Field(default="claude-sonnet-4-5", min_length=1, max_length=100)
    # Catálogo de modelos seleccionables en runtime (PUT /api/v1/config/models), separado por comas. La API lo filtra
    # por las claves configuradas. Distinto de `allowed_models`, que restringe el campo `model` de cada solicitud.
    available_models: str = "gpt-4o-mini,gpt-4o,claude-haiku-4-5,claude-sonnet-4-5"
    # Detección de anclas de memoria: reglas locales o una llamada al LLM (con las reglas como respaldo).
    anchor_detection_mode: Literal["heuristic", "llm"] = "heuristic"
    # Versión del prompt de estimación que usan las sesiones cuando la solicitud no indica `prompt_version`.
    conversation_prompt_version: str = Field(default="v4", pattern=r"^v\d+$")
    # Máximo de generaciones del actor en el flujo Actor–Critic–Boss, contando la primera.
    boss_max_iterations: int = Field(default=3, ge=1, le=5)
    # Tope de caracteres que se conservan del texto extraído de cada adjunto (protege la ventana de contexto).
    max_attachment_chars: int = Field(default=60_000, gt=0)
    # Ingesta (sesión 6). Las rutas relativas se resuelven desde el directorio de trabajo (`/app` en Docker).
    catalog_path: Path = Path("data/catalog/catalog.yaml")
    ingestion_data_root: Path = Path("data/seed")
    # Modelo de spaCy que carga Presidio; debe ser el español (`es_core_news_md`).
    presidio_spacy_model: str = "es_core_news_md"
    # Locale de Faker para los seudónimos y sal del HMAC (cámbiala fuera de desarrollo).
    pseudonym_faker_locale: str = "es_ES"
    pseudonym_hash_salt: str = "change-me-in-prod"
    # RAG de estimación fundamentada (Sesión 9). Modelos de reformulación y generación; sin valor, usan el modelo
    # primario efectivo (incluido su override en runtime).
    reformulation_model: str | None = Field(default=None, min_length=1, max_length=100)
    generation_model: str | None = Field(default=None, min_length=1, max_length=100)
    # Recuperación: chunks por consulta y umbral de distancia coseno (0 = idéntico, 2 = opuesto; menor es mejor).
    retrieval_top_k: int = Field(default=10, ge=1, le=30)
    retrieval_distance_threshold: float = Field(default=0.6, ge=0, le=2)
    # Presupuesto de tokens (tiktoken cl100k_base) del bloque de fuentes que recibe el generador.
    max_context_tokens: int = Field(default=16384, ge=256, le=128_000)
    # Segundos que se conserva una estimación por `idempotency_key` (Redis o memoria).
    idempotency_ttl: int = Field(default=86400, gt=0)
    # Claves de los routers `/v1/retrieval/*` y `/v1/estimate/*`. Sin valor, el router responde 401 a todo.
    retrieval_api_key: str | None = None
    estimate_api_key: str | None = None
    # Recuperación avanzada (Sesión 10). Modo por defecto: `vector` reproduce la Sesión 9; `hybrid` fusiona la rama
    # vectorial y la léxica con RRF. Se puede cambiar por petición y en runtime (`/api/v1/config/retrieval`).
    retrieval_search_mode: Literal["vector", "hybrid"] = "vector"
    # Reranking con cross-encoder: apagado por defecto (la línea base es barata). Modelo multilingüe pequeño (CPU).
    reranker_enabled: bool = False
    reranker_model: str = Field(default="cross-encoder/mmarco-mMiniLMv2-L12-H384-v1", min_length=1, max_length=200)
    # Recall-then-rerank: candidatos que se recuperan de forma barata y mejores que devuelve el cross-encoder.
    retrieval_recall_top_k: int = Field(default=50, ge=1, le=200)
    rerank_top_n: int = Field(default=5, ge=1, le=30)
    # Constante de suavizado de RRF (Cormack et al.): alta = un documento debe puntuar bien en AMBAS ramas.
    rrf_k: int = Field(default=60, ge=1, le=1000)
    # Etapas de la búsqueda avanzada, conmutables por separado para medirlas aisladas.
    retrieval_routing_enabled: bool = True
    query_transform_enabled: bool = True
    # Reponderación blanda por antigüedad; apagada por defecto: actívala solo con evidencia.
    temporal_decay_enabled: bool = False
    # Modelos del clasificador del router y del transformador de consulta; sin valor, el modelo primario efectivo.
    router_model: str | None = Field(default=None, min_length=1, max_length=100)
    query_transform_model: str | None = Field(default=None, min_length=1, max_length=100)
    # Vida media (días) del decay: peso = 0.5 ** (edad / vida_media). ≈2,5 años: los presupuestos envejecen despacio.
    temporal_decay_half_life_days: int = Field(default=900, ge=1, le=36_500)
    query_max_subqueries: int = Field(default=4, ge=1, le=4)
    router_max_targets: int = Field(default=3, ge=1, le=3)
    # Horas por tarea: vecinos históricos que se consultan y distancia coseno máxima; sin vecino por debajo del
    # umbral la tarea no recibe horas (`has_match=false`).
    task_hours_top_k: int = Field(default=5, ge=1, le=30)
    task_hours_distance_threshold: float = Field(default=0.45, ge=0, le=2)
    # Calidad de la generación (Sesión 11). Todo apagado por defecto: cuesta latencia (juez) o altera el contexto
    # (aumentación); actívalo con evidencia (`/api/v1/config/retrieval` lo conmuta sin reiniciar).
    # Gate de alucinaciones: ancla numérica + juez LLM. Tolerancia RELATIVA sobre el ancla (0,5 = hasta un 50 % más).
    hallucination_gate_enabled: bool = False
    hallucination_judge_model: str | None = Field(default=None, min_length=1, max_length=100)
    hallucination_numeric_tolerance: float = Field(default=0.5, ge=0, le=10, allow_inf_nan=False)
    # Aumentación del contexto: la compresión extractiva y la reordenación de bordes solo actúan con el interruptor
    # general encendido (sin LLM, no hay modelo que configurar).
    augmentation_enabled: bool = False
    augmentation_compress: bool = True
    augmentation_reorder: bool = True
    # Síntesis de rangos: dispersión (coeficiente de variación) a partir de la cual se añade `hours_range`.
    synthesis_enabled: bool = False
    synthesis_contradiction_threshold: float = Field(default=0.35, ge=0, le=5, allow_inf_nan=False)
    synthesis_model: str | None = Field(default=None, min_length=1, max_length=100)
    # Adaptive estimation (Session 12). Temporary deployment switch, off by default: when on, the complexity router
    # picks RAG or the agent automatically (there is no manual strategy selector). The agent keeps provider-side
    # conversation state (`store=True`), so enabling it is NOT an authorization to retain commercial data: use it
    # only with authorized academic or synthetic data. With it on, the models and the projection parameters below
    # must be set explicitly; nothing is substituted silently.
    adaptive_estimation_enabled: bool = False
    complexity_classifier_model: str | None = Field(default=None, min_length=1, max_length=100)
    agent_model: str | None = Field(default=None, min_length=1, max_length=100)
    agent_reasoning_effort: Literal["minimal", "low", "medium", "high"] = "medium"
    # Execution limits of the agent loop. The cost cap is an estimated technical control per run, not a spending
    # authorization and not a limit on the whole request (classification, retrieval and validation are recorded apart).
    agent_max_iterations: int = Field(default=15, ge=1, le=30)
    agent_max_tool_calls: int = Field(default=15, ge=1, le=30)
    agent_max_output_tokens_per_call: int = Field(default=16_000, ge=256, le=128_000)
    agent_max_total_tokens: int = Field(default=200_000, ge=1_000)
    agent_call_timeout_seconds: float = Field(default=120, gt=0, allow_inf_nan=False)
    # Below the 600 s long-operation deadline of the Go service.
    agent_max_seconds: float = Field(default=480, gt=0, le=540, allow_inf_nan=False)
    agent_max_cost_usd: float = Field(default=1.0, gt=0, le=1000, allow_inf_nan=False)
    agent_search_top_k: int = Field(default=5, ge=1, le=30)
    agent_search_distance_threshold: float = Field(default=0.6, ge=0, le=2, allow_inf_nan=False)
    # ONE absolute deadline per adaptive request (classification, retrieval, agent loop or RAG, assembly, quality
    # gate and projection). Below the 600 s long-operation deadline of Go and the 615 s of Nginx;
    # `AGENT_MAX_SECONDS` can only shorten what is left of it and never restarts it.
    adaptive_request_deadline_seconds: float = Field(default=570, gt=0, le=590, allow_inf_nan=False)
    # Trusted, server-side context that authorizes provider-side retention (`store=True`) for the agent. It is NEVER
    # derived from the transcript, the classifier, the agent or any request parameter. Without it a request routed to
    # the agent stops before any stateful call (no silent fallback to RAG).
    adaptive_stateful_data_context: Literal["academic", "synthetic"] | None = None
    adaptive_stateful_authorization_reference: str | None = Field(default=None, min_length=1, max_length=200)
    # LangGraph orchestration (Session 13). Academic switch, off by default. It does NOT select a strategy: the router
    # still decides; with it on, a complex estimation is delegated to the LangGraph engine (no silent fallback between
    # engines). Checkpoints go to the AI PostgreSQL (`DATABASE_URL`) with a small pool of its own.
    langgraph_orchestration_enabled: bool = False
    langgraph_checkpoint_pool_max_size: int = Field(default=2, ge=1, le=2)
    # Logfire (Session 13). The token is a secret and sending telemetry is a SEPARATE authorization: without
    # `LOGFIRE_EXPORT_ENABLED=true` nothing leaves the process even if a token is present.
    logfire_token: SecretStr | None = None
    logfire_export_enabled: bool = False
    # Projection of hours into EUR and nominal weeks (Estimate -> EstimationResult). No defaults in code: they are
    # explicit parameters of the academic environment (proposed 60 EUR/h, 1 FTE, 40 h/week), not verified
    # commercial rates. Required only when the adaptive conductor is enabled.
    projection_hourly_rate_eur: float | None = Field(default=None, gt=0, le=10_000, allow_inf_nan=False)
    projection_fte: float | None = Field(default=None, gt=0, le=1000, allow_inf_nan=False)
    projection_hours_per_week_per_fte: float | None = Field(default=None, gt=0, le=168, allow_inf_nan=False)

    @field_validator("app_env", mode="before")
    @classmethod
    def _normalize_app_env(cls, value: object) -> object:
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator("llm_reasoning_effort", mode="before")
    @classmethod
    def _normalize_reasoning_effort(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().lower() or None  # vacío = sin definir
        return value

    @field_validator("log_level", mode="before")
    @classmethod
    def _normalize_log_level(cls, value: object) -> object:
        return value.strip().upper() if isinstance(value, str) else value

    @model_validator(mode="after")
    def validate_provider_key(self) -> "Settings":
        if self.llm_provider == "openai" and not self.openai_api_key:
            raise ValueError("OPENAI_API_KEY is required when LLM_PROVIDER=openai")
        if self.llm_provider == "anthropic" and not self.anthropic_api_key:
            raise ValueError("ANTHROPIC_API_KEY is required when LLM_PROVIDER=anthropic")
        if bool(self.fallback_provider) != bool(self.fallback_model):
            raise ValueError("FALLBACK_PROVIDER and FALLBACK_MODEL must be configured together")
        if self.fallback_provider and not getattr(self, f"{self.fallback_provider}_api_key"):
            raise ValueError("API key for FALLBACK_PROVIDER is required")
        return self

    @model_validator(mode="after")
    def validate_adaptive_estimation(self) -> "Settings":
        if self.agent_call_timeout_seconds >= self.agent_max_seconds:
            raise ValueError("AGENT_CALL_TIMEOUT_SECONDS must be lower than AGENT_MAX_SECONDS")
        if self.agent_max_seconds >= self.adaptive_request_deadline_seconds:
            raise ValueError("AGENT_MAX_SECONDS must be lower than ADAPTIVE_REQUEST_DEADLINE_SECONDS")
        if bool(self.adaptive_stateful_data_context) != bool(self.adaptive_stateful_authorization_reference):
            raise ValueError(
                "ADAPTIVE_STATEFUL_DATA_CONTEXT and ADAPTIVE_STATEFUL_AUTHORIZATION_REFERENCE must be set together"
            )
        if self.langgraph_orchestration_enabled:
            graph_required = {
                "ADAPTIVE_ESTIMATION_ENABLED": self.adaptive_estimation_enabled or None,
                "DATABASE_URL": self.database_url,
                "ADAPTIVE_STATEFUL_DATA_CONTEXT": self.adaptive_stateful_data_context,
            }
            missing_graph = [name for name, value in graph_required.items() if not value]
            if missing_graph:
                raise ValueError(f"LANGGRAPH_ORCHESTRATION_ENABLED requires: {', '.join(missing_graph)}")
        if not self.adaptive_estimation_enabled:
            return self
        required = {
            "COMPLEXITY_CLASSIFIER_MODEL": self.complexity_classifier_model,
            "AGENT_MODEL": self.agent_model,
            "PROJECTION_HOURLY_RATE_EUR": self.projection_hourly_rate_eur,
            "PROJECTION_FTE": self.projection_fte,
            "PROJECTION_HOURS_PER_WEEK_PER_FTE": self.projection_hours_per_week_per_fte,
        }
        missing = [name for name, value in required.items() if value is None]
        if missing:
            raise ValueError(f"ADAPTIVE_ESTIMATION_ENABLED requires: {', '.join(missing)}")
        return self

    def available_models_list(self) -> list[str]:
        return [m.strip() for m in self.available_models.split(",") if m.strip()]

    def allowed_models_list(self) -> list[str]:
        return [m.strip() for m in self.allowed_models.split(",") if m.strip()]

    def model_for(self, task: Task) -> str:
        """Modelo de una tarea: el configurado para ella o, si no hay, el modelo efectivo global."""
        return getattr(self, f"{task}_model") or self.effective_model()

    def effective_model(self) -> str:
        """Return the model to use, applying per-provider defaults when needed."""
        if self.llm_provider == "anthropic" and self.llm_model == _OPENAI_DEFAULT:
            return _ANTHROPIC_DEFAULT
        return self.llm_model


@lru_cache
def get_settings() -> Settings:
    return Settings()
