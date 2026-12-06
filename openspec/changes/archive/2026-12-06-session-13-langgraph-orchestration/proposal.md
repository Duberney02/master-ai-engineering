# Proposal

## Why

La estimación compleja de Session 12 se ejecuta con un bucle de agente manual cuyo flujo es implícito en el prompt y en el estado del bucle. Session 13 incorpora LangGraph como motor de orquestación **secuencial** con estado tipado, checkpoints en PostgreSQL y observabilidad con Logfire, de modo que cada etapa (extracción, clasificación, recuperación, generación, validación) sea un nodo explícito, comprobable con fakes y trazable. El diseño fue aprobado por el propietario (D01–D10); este cambio lo formaliza sin ampliar el alcance.

## What Changes

- Nueva capacidad `estimator/langgraph-orchestration`: grafo `START → extract_requirements → classify_components → search_budgets → generate_estimate → validate_and_consolidate → END` en `estimador-cag/app/domain/graph/` (`state.py`, `nodes.py`, `build.py`, `__init__.py`).
- **D02**: `AdaptiveEstimationConductor` sigue siendo el conductor común. Con `LANGGRAPH_ORCHESTRATION_ENABLED=false` (por defecto) nada cambia. Con el interruptor activo, la autorización stateful presente y una estimación que el Complexity Router clasifica como compleja, el conductor delega en el motor LangGraph. No es un selector manual de estrategia. No hay fallback silencioso entre motores. Selective Agent Task Recovery no se integra.
- **D03**: una única extracción estructurada (`ComplexityRouter.classify()` y su `ComponentManifest`); los dos primeros nodos materializan y validan esa clasificación sin llamadas LLM adicionales.
- **D04**: `status: Literal["validated","needs_review"]` es interno al estado; los contratos REST/SSE (`Estimate`, `EstimationResult`) no cambian y Go/React no se modifican.
- **D05**: selección verificable de evidencia con salida estructurada de IDs; el cálculo sigue siendo exclusivo de `estimate_calculator.calculate()`; el ensamblado se factoriza en una primitiva compartida por S12 y S13 sin fabricar `AgentRunResult`.
- **D06**: `AsyncPostgresSaver` + `AsyncConnectionPool` (Psycopg) sobre el PostgreSQL de IA (`DATABASE_URL`), compilado en el `lifespan`, `thread_id` = UUID nuevo por ejecución efectiva, y espacio de claves de caché que incluye motor y versión.
- **D07**: Logfire como complemento de Structlog, exactamente un span por nodo, sin contenido sensible; la exportación real no está autorizada.
- **D08**: reutiliza `data/complexity_router/transcripts/c02_academic_complex.txt` solo para pruebas offline y demostración.
- **D09**: Nivel 3 (`add_conditional_edges`, `flag_for_review`) pospuesto.
- **D10**: convenciones de idioma de `AGENTS.md`.
- Dependencias nuevas (uv en Docker): `langgraph`, `langgraph-checkpoint-postgres`, `psycopg[binary,pool]`, `logfire` y extras de instrumentación estrictamente necesarios.

## Capabilities

### New Capabilities
- `estimator/langgraph-orchestration`: grafo secuencial LangGraph, estado tipado, nodos, evidencia verificable, checkpoints PostgreSQL, observabilidad Logfire, privacidad y activación controlada.

### Modified Capabilities
- `estimator/adaptive-estimation-flow`: el conductor puede delegar la estimación compleja en el motor LangGraph bajo el interruptor explícito; el espacio de claves de caché incluye motor y versión.
- `estimator/estimation-agent`: aclaración de alcance: el bucle manual de S12 permanece sin frameworks; LangGraph es un motor distinto y coexistente.

## Impact

- Código: `estimador-cag/app/domain/graph/` (nuevo), `domain/adaptive_estimation.py`, `domain/agent_estimate.py` (primitiva compartida), `config.py`, `dependencies.py`, `main.py`, `logging_config.py`, `pyproject.toml`, `uv.lock`, `.env.example`, Compose.
- Sin cambios en Go ni React ni en contratos REST/SSE.
- Infraestructura: tablas de checkpoints en el PostgreSQL de IA existente; sin servicios nuevos.
- Autorizaciones separadas y no implícitas: checkpoints locales, almacenamiento remoto del proveedor, telemetría a Logfire y consumo económico.

## Criterios de aceptación

S13-AC01 … S13-AC15 (ver `tasks.md` y `verification.md`). Las verificaciones offline (AC01–AC11, AC13 parcial, AC15) son independientes de la demostración real (AC12, AC14), que requiere autorización expresa adicional.

## Non-goals

Selector manual de motor, Nivel 3, reanudación automática, endpoints públicos de checkpoints, retries, gestión general de retención, cambios en Go/React, Selective Task Recovery y features F01–F10 del roadmap.
