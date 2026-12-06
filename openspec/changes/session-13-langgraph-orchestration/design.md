# Design

## Context

Session 12 dejó el `AdaptiveEstimationConductor` (`domain/adaptive_estimation.py`) como conductor común: clasifica con el `ComplexityRouter` (una sola extracción, manifiesto validado), delega en RAG o en el Agent Loop manual, ensambla con `assemble_estimate`, aplica `review_assembled` y proyecta. La recuperación sobre `budget_component` vive en `BudgetReferenceSearcher`, la evidencia en `ReferenceLedger` y el cálculo en `estimate_calculator.calculate`. `assemble_estimate` exige hoy un `AgentRunResult` (trazas, estado de terminación), lo que impide reutilizarlo sin fabricarlo. Las decisiones D01–D10 están aprobadas; este documento las concreta.

## Goals / Non-Goals

**Goals:**
- Motor LangGraph secuencial de cinco nodos, estado tipado, checkpoints PostgreSQL y un span Logfire por nodo.
- Cero cambios en contratos REST/SSE, Go y React; interruptor apagado por defecto.

**Non-Goals:**
- Nivel 3 (`add_conditional_edges`, `flag_for_review`), reanudación, endpoints de checkpoints, reintentos, selector manual, Selective Task Recovery, retención general.

## Decisions

1. **Ubicación (D01).** `app/domain/graph/{state,nodes,build,__init__}.py`. Los nodos reciben sus dependencias en una dataclass `GraphDeps` (searcher, generador de selección, ajustes, parámetros de calidad) creada por `build_graph(checkpointer, deps)`; la fábrica vive en `app/dependencies.py`. El dominio no importa `app.dependencies` ni `app.main`. `domain` puede importar `foundation`, `generation` y `config`, por lo que no se añaden excepciones.
2. **Coexistencia (D02).** `AdaptiveEstimationConductor` recibe un `graph_engine` opcional. `_run_agent` delega en él solo si existe (interruptor activo y recursos válidos); si no, ejecuta el bucle manual. No hay fallback entre motores: un fallo del grafo es `AdaptiveEstimationError`.
3. **Extracción única (D03).** El conductor entrega el `RouterOutcome` en el `configurable`/contexto de ejecución (no en el estado persistido). `extract_requirements` materializa `requirements` (rasgos y rationale acotados, sin transcripción literal más allá de `transcript`) y `classify_components` materializa `components` desde el manifiesto del router y verifica identidad con él. Ninguno llama al LLM. El consumo real se registra como etapa `classification`.
4. **Contratos (D04).** `status` solo existe en el estado. El conductor traduce el resultado a `Estimate` y `AdaptiveOutcome`; `needs_review` se refleja en `AdaptiveOutcome.status` (`partial`/`insufficient`) y en logs, no en HTTP. El router HTTP no cambia.
5. **Evidencia (D05).** `search_budgets` ejecuta una búsqueda por componente en orden, registra en un `ReferenceLedger` por ejecución y produce `BudgetMatch` (id, componente, horas canónicas, distancia, relevancia; sin contenido ni embeddings salvo el fragmento acotado necesario para la evidencia literal). `generate_estimate` hace UNA llamada estructurada que devuelve, por componente, IDs seleccionados; se verifican con `verify_request()`; lo no verificable se descarta y se anota en `errors`. El cálculo y el ensamblado usan una nueva primitiva compartida `assemble_from_selection(manifest, selection, ledger, narrative)` extraída de `assemble_estimate`, que S12 sigue usando con las mismas garantías (se prueba la equivalencia). No se crea ninguna tool de validación.
6. **Persistencia (D06).** `AsyncConnectionPool(conninfo, min_size=1, max_size=2, open=False, kwargs={"autocommit": True, "row_factory": dict_row, "prepare_threshold": 0})`, `await pool.open()`, `AsyncPostgresSaver(pool)`, `await saver.setup()`. DSN derivado de `DATABASE_URL` sustituyendo `postgresql+asyncpg` por `postgresql`. Cierre en `finally` ante fallo. Grafo en `app.state.estimation_graph` solo con interruptor activo. `thread_id=str(uuid4())` por ejecución. La caché incluye `{"engine":"langgraph","version":...}` solo con el interruptor activo.
7. **Observabilidad (D07).** `logfire.configure(send_to_logfire=False|"if-token-present")` según autorización; las instrumentaciones se activan solo con el interruptor y sin captura de cuerpos ni parámetros SQL (se verifica contra la documentación de las versiones resueltas). Un span `with logfire.span("graph.node", node=...)` por nodo mediante un decorador único, de modo que el número de spans es exactamente el de nodos ejecutados.
8. **Transcripción (D08).** Solo pruebas offline y demostración, con verificación de hash contra fixtures.

9. **Revisión (consolidación offline).** `BudgetMatch` conserva procedencia (`budget_id`, `document_id`, sector, año) además de id, horas canónicas y distancias, nunca el texto; las citas literales viven en `estimate`. Se aplican los techos `AGENT_MAX_TOOL_CALLS`, `AGENT_MAX_TOTAL_TOKENS` y `AGENT_MAX_COST_USD`. Un `RedactExceptionsProcessor` (primer procesador adicional de Logfire) elimina mensaje, traza y descripción de estado de las excepciones antes de exportar. `LOGFIRE_TOKEN` se lee solo de `estimador-cag/.env` (env_file); el Compose no lo redeclara porque `environment` tiene precedencia sobre `env_file`.

## Risks / Trade-offs

- `psycopg` y `asyncpg` conviven; la caché de prepared statements de psycopg se desactiva (`prepare_threshold=0`) para evitar incompatibilidades con pools.
- El estado de checkpoints persiste datos de la transcripción: limitado a contextos académicos/sintéticos; borrar un campo no purga checkpoints anteriores; no hay gestión general de retención.
- `validated` no es certificación semántica; la completitud del manifiesto sigue abierta.
- Una dependencia nueva (`logfire`) puede traer OpenTelemetry; se verifica compatibilidad con RAGAS y el resto en `uv lock`.
- La demostración real (AC12, AC14) requiere autorización expresa de consumo, almacenamiento remoto y telemetría; no se ejecuta en esta fase offline.
