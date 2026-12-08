"""Configuración común para structlog y registros de la biblioteca estándar."""

import logging

import structlog

# Solo metadatos operativos: nunca prompts, credenciales ni excepciones crudas.
SAFE_FIELDS = frozenset(
    {
        "event",
        "timestamp",
        "level",
        "logger",
        "environment",
        "provider",
        "model",
        "input_tokens",
        "output_tokens",
        "total_tokens",
        "cost_usd",
        "latency_ms",
        "finish_reason",
        "cache_hit",
        "error_type",
        "preprocessing",
        "example_format",
        "num_examples",
        "use_examples",
        "max_tokens",
        "transcription_chars",
        "request_id",
        "anchor_rules",
        "source",
        "summarized_turns",
        "audience",
        "audience_rule",
        "iteration",
        "verdict",
        "decision",
        "attempt",
        "max_attempts",
        "turn_index",
        "session_id",
        "enriched_transcript_chars",
        "attachments_total_chars",
        "messages_in_window",
        "anchors_count",
        "summary_chars",
        "tokens_in",
        "tokens_out",
        "cache_hit_kind",
        "last_resolved_tier",
        # Ingesta (sesión 6): identificadores operativos, nunca contenido de los documentos.
        "job_id",
        "source_name",
        "format",
        "documents_count",
        "version",
        "sources_total",
        "sources_included",
        # Pipeline de embeddings: cantidades y coste, nunca textos ni vectores.
        "chunks_count",
        "total_budgets",
        "total_chunks",
        "estimated_cost_usd",
        # Chunking (sesión 7): estrategia, cantidades y coste de la ingesta; nunca texto de los documentos.
        "strategy",
        "n_chunks",
        "n_input_documents",
        "extra_api_calls",
        "extra_cost_usd",
        "strategies_count",
        "queries_count",
        "reason",
        # Modelos en runtime: knob y modelos (nombres públicos), nunca claves.
        "key",
        "old_effective",
        "new_value",
        "reset",
        # Adjuntos: páginas ilegibles y recortes (sin nombres de archivo ni texto).
        "page",
        "original_chars",
        "kept_chars",
        # RAG de la Sesión 9: etapa, duración y cardinalidades; nunca transcripciones, prompts ni chunks.
        "stage",
        "duration_ms",
        "sector_filtered",
        "fabricated_count",
        "results_count",
        "candidates_evaluated",
        "top_k",
        "distance_threshold",
        # Orquestación LangGraph (Sesión 13): motor, hilo, nodo y estado; nunca contenido.
        "engine",
        "thread_id",
        "graph_status",
        "node",
        "server_request_id",
        "cache_layer",
        "eligibility_reason",
        "kind",
        "status",
        "classifier_model",
        "cached_tokens",
        "reasoning_tokens",
        "usage_by_stage",
        "iterations",
        "tool_calls",
        "stopped_reason",
        "store",
        "resource",
        "cleanup_status",
    }
)


def _operational_fields(logger, method_name, event_dict):
    return {key: value for key, value in event_dict.items() if key in SAFE_FIELDS}


def configure_logging(environment: str, level: str) -> None:
    shared = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
    ]
    renderer = (
        structlog.processors.JSONRenderer(ensure_ascii=False)
        if environment == "production"
        else structlog.dev.ConsoleRenderer(colors=False)
    )
    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=[
            structlog.stdlib.ExtraAdder(allow=SAFE_FIELDS),
            *shared,
        ],
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            _operational_fields,
            renderer,
        ],
    )
    handler = logging.StreamHandler()
    handler.setFormatter(formatter)
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        handlers=[handler],
        force=True,
    )
    structlog.configure(
        processors=[
            structlog.stdlib.filter_by_level,
            *shared,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        wrapper_class=structlog.stdlib.BoundLogger,
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=False,
    )
    # Los mensajes de transporte/SDK pueden contener datos de solicitudes.
    for name in ("openai", "anthropic", "httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
