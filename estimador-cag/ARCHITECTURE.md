# Arquitectura del estimador

Contrato de arquitectura del servicio `estimador-cag/`. El código nuevo debe respetarlo. Si una pieza no
encaja en ninguna capa, primero se decide dónde vive (y se actualiza este documento); no se crea una carpeta
suelta en `app/`. Las reglas de dependencias las verifica `tests/test_layer_dependencies.py`.

## 1. Las arquitecturas de IA y por qué componen

El estimador apila tres arquitecturas **de forma aditiva** sobre una base común:

- **CAG** (`app/generation/cag/`): responde sin llamar al LLM cuando ya hay una respuesta equivalente
  (acierto exacto por SHA-256 y acierto semántico por similitud vectorial). Los ejemplos históricos también
  se inyectan en el prompt (Context-Augmented Generation, `foundation/prompts/examples.py`).
- **RAG** (`app/generation/rag/`): convierte presupuestos históricos en chunks y embeddings. La Sesión 7 añade
  la comparación de estrategias de chunking; la Sesión 8 persiste los chunks en PostgreSQL + pgvector y expone la
  búsqueda semántica (`POST /search`). La Sesión 9 cierra el ciclo: recuperación filtrada con umbral
  (`POST /v1/retrieval/search`) y estimación fundamentada con citas desde una transcripción
  (`POST /v1/estimate/from-transcript` y sus etapas `/v1/estimate/stages/*`).
- **Agéntica** (`app/generation/agentic/`): bucle Actor–Crítico–Boss que audita la estimación antes de
  aceptarla, apoyado en la conversación multi-turno (`app/generation/conversation/`).

**Tesis**: estas capas no se conocen entre sí. Solo componen en el **conductor** (`app/domain/`).

## 2. Mapa de capas

```
app/
├── config.py · dependencies.py · main.py   # raíz: settings, composition root, factory FastAPI
├── foundation/     # fontanería técnica, sin opinión de arquitectura IA
│   ├── llm/        #   wrapper (LiteLLM/SDK async, caché de completions, fallback), service, structured,
│   │               #   cache (almacén Redis), embeddings (embedder async), runtime_config (modelos en runtime)
│   ├── prompts/    #   loader Jinja2 + plantillas versionadas (estimation v1–v4, auxiliary, sessions) + ejemplos
│   ├── guardrails/ #   input (moderación, inyección, PII)
│   ├── attachments/#   extracción de texto de PDF/DOCX
│   └── persistence/#   engine SQLAlchemy, modelos, repositorios y migraciones de la ingesta
├── domain/         # contrato y conductor
│   ├── schemas/    #   contratos Pydantic que consume el backend Go (única puerta de React hacia la IA)
│   ├── pipeline.py #   conductor de /estimate: guardrails → cag → prompt → llm → validación → cag
│   ├── session_estimation.py · acb.py   # conductores conversacional y Actor–Crítico–Boss
│   └── validation.py · audience.py · history.py · evaluation.py   # reglas de negocio y servicios de dominio
├── generation/     # las arquitecturas que componen
│   ├── cag/        #   exact.py (resultados validados) + semantic.py (redisvl)
│   ├── rag/        #   chunking/ · embedding/ · analysis/ · schemas.py · store/ (S8, índice HNSW halfvec)
│   │               #   S9: retriever · query_reformulator · context_assembler · prompt_builder · validation ·
│   │               #   estimator (orquestador) · idempotency · observability · errors
│   │               #   S10: retrieval/ (collections · fusion · reranker · router · query_transform · temporal ·
│   │               #   advanced_pipeline) · structure · task_hours
│   ├── agentic/    #   boss.py + critic.py
│   └── conversation/ # sesiones en memoria, anclas, compresión y resumen
├── ingestion/      # pipeline batch offline (catálogo, loaders, parsers, limpieza, PII, orquestador)
├── api/            # routers finos: transporte, sin lógica de negocio
```

Fuera de `app/`: `evals/` (evaluación y stress test, hablan HTTP), `scripts/` (CLIs) y `tests/`.

## 3. Reglas de dependencias

Cada capa solo puede importar de las que tiene por encima. `config.py` no importa nada interno.

| Capa | PUEDE importar | NO PUEDE importar |
|---|---|---|
| `foundation/*` | `config` | `domain`, `generation`, `ingestion`, `api` |
| `domain/schemas/*` | `config`, `foundation` | `generation`, `api` |
| `generation/<x>/*` | `config`, `foundation`, `domain/schemas` | `api`, `dependencies`, **otro hermano de `generation`** |
| `domain/*` (conductor) | `foundation`, `generation/*`, `domain` | `api`, `dependencies` |
| `ingestion/*` | `config`, `foundation`, `domain/schemas`, `generation/rag` | `api`, el conductor |
| `api/*` | `dependencies`, `domain`, `foundation`, `generation`, `ingestion` | lógica de negocio |
| `dependencies.py` | cualquier capa | (solo lo importan `api/`, `main.py`, scripts y pruebas) |

Aristas especiales: `agentic` **puede** importar `conversation` (no al revés), y los hermanos de `generation`
solo se encuentran en el conductor. Si dos capas deben colaborar, el método que las une va en `domain/`.

### Deuda conocida

Siete importaciones de la reorganización incumplen estas reglas y están registradas, con su motivo, en
`KNOWN_VIOLATIONS` de `tests/test_layer_dependencies.py`. La lista solo puede encogerse. Son de dos tipos:
`foundation` que renderiza o valida contratos de `domain/schemas`, y el contrato de sesión que reutiliza tipos
de `domain/audience` y `generation/conversation/sessions`.

## 4. Composition root

`app/dependencies.py` contiene **todas** las fábricas: `get_pipeline`, `get_session_estimation_service`,
`get_actor_critic_boss`, `get_history`/`close_history`, `get_session_store`/`reset_session_store`,
`get_chunker`, `get_embedder` y las de la ingesta (catálogo, cargador, parsers, seudonimizador). Vive por
encima de las capas porque su trabajo es cablearlas. Los routers solo hacen `Depends(...)`, y las pruebas
sustituyen cualquier fábrica con `app.dependency_overrides`.

## 5. Camino de la petición

```
POST /api/v1/estimate
  └─ app/api/project_estimations.py                  (HTTP fino, errores saneados)
       └─ app/domain/pipeline.py::EstimationPipeline
            1. foundation/guardrails/input.py         moderación, inyección, PII
            2. generation/cag/exact.py                acierto exacto
            3. generation/cag/semantic.py             acierto semántico
            4. foundation/prompts/loader.py           prompt versionado
            5. foundation/llm/service.py → wrapper.py generación tipada + re-prompt
            6. domain/validation.py                   reglas de negocio y filtro de fuera de alcance
            7. exact.set() + semantic.store()
```

Las sesiones (`/api/v1/sessions/*`) pasan por `domain/session_estimation.py` (memoria, audiencia, metadatos) y
`/estimate-acb` por `domain/acb.py` (Actor–Crítico–Boss).

La estimación fundamentada de la Sesión 9 no une capas hermanas, así que su orquestador vive dentro de
`generation/rag/` (no en el conductor):

```
POST /v1/estimate/from-transcript                    (X-Request-ID → structlog; X-API-Key; 10/min por clave)
  └─ app/api/estimate.py                              (HTTP fino; cualquier fallo del pipeline → 502 genérico)
       └─ generation/rag/estimator.py::GroundedEstimator
            0. idempotency.py                         Redis asíncrono (o memoria) por idempotency_key
            1. query_reformulator.py                  transcripción → EstimationQuery + texto de búsqueda (en inglés)
            2. retriever.py                           embedding + k-NN halfvec con filtros JSONB y umbral → soft-fail
            3. context_assembler.py                   truncado a max_context_tokens (chunks completos) + <source id=…>
            4. prompt_builder.py → foundation/llm/structured.generate_structured
            5. validation.py                          ids inventados (1 reintento → `low`) y coherencia (1 reparación → 502)
```

`/v1/estimate/stages/{reformulate,retrieve,assemble,generate}` llaman a los mismos métodos de `GroundedEstimator`,
sin estado y sin los reintentos del paso 5. `/v1/retrieval/search` usa solo el paso 2. Cada etapa registra
`rag_stage_started/completed/failed` con `stage`, `duration_ms` y el `request_id`.

La Sesión 10 amplía el paso 2 y añade dos caminos, también dentro de `generation/rag/` (sus piezas no se importan con
otros hermanos; todo se cablea en `dependencies.py`):

```
retriever.py::ChunkRetriever.search(search_mode, rerank)            (POST /v1/retrieval/search, stages/retrieve)
  ├─ rama vectorial (halfvec + filtros + umbral)  ┐
  ├─ rama léxica (content_tsv @@ tsquery OR)      ┴─ retrieval/fusion.py (RRF)      search_mode="hybrid"
  └─ retrieval/reranker.py (cross-encoder, carga diferida, en un hilo)               rerank=true → top-N + relevance_score
     search_mode y rerank: petición → runtime (foundation/llm/runtime_config.py::RuntimeRetrievalConfig) → Settings

POST /v1/retrieval/advanced-search                   (api/retrieval.py → retrieval/advanced_pipeline.py::AdvancedRetriever)
  1. query_transform.py   direct | expand (RRF) | decompose (round-robin); ante un fallo del LLM → direct   ┐ en paralelo
  2. router.py            explicit → rules → classifier (LLM) → fallback (todas); cada decisión con nivel y motivo ┘
  3. collections.py       registro único: modelo ORM, chunk_type, id trazable, fecha y filtros duros por colección
  4. retriever.py::hybrid_search_one   por (colección, subconsulta), cada una en su sesión (abanico paralelo)
  5. fusion.py            RRF entre variantes (expand/direct), round-robin entre temas y entre colecciones
  6. reranker.py          cross-encoder sobre el pool; logits → sigmoide (puntuaciones no negativas)
  7. temporal.py          decay 0.5 ** (edad / vida_media) AL FINAL, sobre los finalistas; sin fecha, sin penalización

POST /v1/estimate/stages/structure                   (GroundedEstimator.structure → structure.py)   módulos → tareas SIN horas
POST /v1/estimate/tasks/hours                        (api/estimate_tasks.py → task_hours.py::TaskHoursEstimator)
  └─ por tarea: ChunkRetriever sobre chunk_type="historical_task" → weighted_consensus (peso 1/max(distancia, ε))
     → horas, fiabilidad (cercanía × acuerdo) y vecinos; sin vecino bajo el umbral → has_match=false
```

Tres tablas de chunks, una por colección (`chunks` = `budget`, `transcript_chunks`, `technical_doc_chunks`), con las mismas
columnas estructurales y una `content_tsv` generada (migraciones `0004` y `0005`). `GET/PUT /api/v1/config/retrieval` lee y
escribe los parámetros de recuperación en un hash de Redis aparte del de los modelos.

La Sesión 11 añade calidad de la generación dentro de `generation/rag/` (`quality/` son funciones puras con el generador
inyectado; el cableado sigue en `dependencies.py`):

```
GroundedEstimator._run  (y stages/*)
  3. context_assembler.py            truncado por tokens …
     quality/augmentation.py         … y DESPUÉS compresión extractiva + reordenación de bordes (toggle: augmentation_enabled)
  4. generate_structured → Estimate  cada tarea: grounded + sources (chunk_id, document_id, evidence)       schemas.TaskItem
  5. validation.py                   ids inventados (globales o por línea) → 1 reintento → `low`; build_citation_report
  6. quality/hallucination.py        ancla numérica (puro) + UN juez LLM por estimación; degraded → confianza `low`
                                     (toggle: hallucination_gate_enabled; un juez caído degrada a solo ancla)

POST /v1/estimate/stages/verify      (GroundedEstimator.verify → run_gate; 15/min; use_judge=false → sin LLM)
POST /v1/estimate/tasks/hours        … → quality/synthesis.py   dispersión > umbral → hours_range (min/max de los vecinos)
                                                                   + motivo redactado por el LLM o de plantilla

POST /embeddings/index/runs          (api/corpus_index.py → BackgroundTask → rag/corpus_expansion.py::CorpusExpansionService)
GET  /embeddings/index/{jobs/{id},stats}   job en la tabla de la ingesta (ingestion_jobs); stats por colección
```

Las tres tablas de chunks tienen HNSW halfvec (migración `0006` para las dos nuevas; la de `chunks` es la `0003`).
`alembic check` no sabe comparar índices de expresión: los cuatro viven solo en las migraciones y se excluyen en
`alembic/env.py::MIGRATION_ONLY_INDEXES`.

## 5b. Estimación adaptativa y agente (Sesión 12)

```
adaptive_estimation (domain/)   idempotencia → elegibilidad → ComplexityRouter (clasificador + regla determinista)
  ├─ strategy=rag    → GroundedEstimator (S9–S11, intacto)
  └─ strategy=agent  → EstimationAgent (generation/agentic/): Responses API, bucle manual, ToolDispatcher
                         ├─ search_budgets      → retriever híbrido + reranking (adaptador, con validación de sectores)
                         └─ calculate_estimate  → determinista sobre el ledger de referencias de la ejecución
                       → assemble_estimate (recálculo, alcance del manifiesto) → estimate_projection (EUR y semanas)
```

Apagado por defecto (`ADAPTIVE_ESTIMATION_ENABLED=false`): sin activarlo rige el camino CAG anterior. Las estimaciones incompletas
(componentes `unbudgeted`) se proyectan con la abstención vigente. `foundation/llm/responses.py` y `pricing.py` son las primitivas
compartidas; `foundation/llm/campaign.py` es el guardián económico de las ejecuciones reales (autorización local, ledger por actividad).
Estado de validación: contratos y flujos verificados **offline**; **real** solo el agente aislado (simple y compleja), el router y la sonda
estructurada. Sin validación real extremo a extremo ni evaluación semántica general (ver `ROADMAP.md`).


## 5c. Orquestación LangGraph (Sesión 13)

Motor **opcional y coexistente** para la estimación compleja. `LANGGRAPH_ORCHESTRATION_ENABLED=false` por defecto; no es un selector de estrategia: el Complexity Router sigue decidiendo, y con el interruptor activo, la autorización stateful presente y una estimación clasificada como `agent`, el `AdaptiveEstimationConductor` delega en el grafo en lugar de en el bucle manual de S12 (que se conserva sin frameworks). No hay fallback entre motores: un fallo del grafo es el `AdaptiveEstimationError` genérico (502) con su `kind` en el log.

```
START → extract_requirements → classify_components → search_budgets → generate_estimate → validate_and_consolidate → END
```

```mermaid
flowchart LR
  C[Cliente: POST /v1/estimate/from-transcript] --> H[span HTTP]
  H --> K[AdaptiveEstimationConductor]
  K --> R[ComplexityRouter: una extracción]
  R -->|rag| RAG[GroundedEstimator]
  R -->|agent, LANGGRAPH desactivado| M[Agente manual S12]
  R -->|agent, LANGGRAPH activo| E[LangGraphEstimationEngine]
  E --> GR[span graph.run]
  GR --> N1[extract_requirements] --> N2[classify_components] --> N3[search_budgets] --> N4[generate_estimate] --> N5[validate_and_consolidate]
  N3 -.-> PG[(pgvector: budget_component)]
  GR -.checkpoints por thread_id.-> CP[(PostgreSQL: AsyncPostgresSaver)]
  N5 --> K
  K --> P[Proyección determinista] --> RESP[Estimate / EstimationResult]
```

- Código en `app/domain/graph/` (`state.py`, `nodes.py`, `build.py`, `context.py`, `engine.py`). Las fábricas viven en `app/dependencies.py`; cada aplicación conserva su `GraphRuntime` (motor y pool/checkpointer propios) en `app.state.graph_runtime`. La coordinación del proceso comparte únicamente la propiedad de recursos PostgreSQL de historial/retrieval; el alta y la última salida se coordinan para que un cierre no disponga recursos de otra aplicación. `Cleanup` usa un presupuesto total propio de nueve segundos desde el inicio de la limpieza y conserva la propiedad de cierres pendientes. Ese plazo no es el shutdown completo de Uvicorn/Docker y una parada forzosa puede impedir terminar un cierre. Apagado no crea recursos LangGraph.
- **Una sola extracción**: la clasificación del router (y su `ComponentManifest`) llega por el `RunContext` de la ejecución; los dos primeros nodos la materializan y validan sin llamadas LLM. `search_budgets` busca componente a componente sobre `budget_component` (mismo retrieval y configuración). `generate_estimate` pide UNA salida estructurada con IDs (`ReferenceSelector`); los IDs se verifican contra el `ReferenceLedger` y las cifras las calcula solo `estimate_calculator` mediante `assemble_from_selection` (primitiva compartida con S12, sin `AgentRunResult` ficticio). `validate_and_consolidate` aplica `review_assembled` y fija `status` (`validated` | `needs_review`), **interno**: ningún contrato REST/SSE lo incluye. `validated` no es certificación semántica.
- **Persistencia**: `AsyncPostgresSaver` sobre `AsyncConnectionPool` (1–2 conexiones, `autocommit=True`, `dict_row`, `prepare_threshold=0`) en el PostgreSQL de IA (`DATABASE_URL`, esquema `postgresql+asyncpg` adaptado a Psycopg). `thread_id` = UUID nuevo por ejecución efectiva (nunca sesión, idempotency key ni request ID); un acierto de caché no crea hilo. El espacio de nombres de caché incorpora motor y versión solo con el interruptor activo.
- **Qué se persiste y durante cuánto**: el estado del grafo en cada checkpoint (transcripción de entrada, resumen de requisitos, componentes, coincidencias —ids, horas, distancias—, selección, estimación y `status`). Nunca credenciales, clientes, el ledger, respuestas crudas ni embeddings. No hay endpoints de checkpoints, reanudación ni reintentos; los checkpoints de una ejecución fallida o cancelada pueden quedar como diagnóstico. **Borrar un campo del estado actual no elimina sus valores de checkpoints anteriores** y no existe gestión general de retención: solo datos académicos o sintéticos autorizados.
- **Observabilidad**: Logfire complementa a Structlog. En el arranque activo, la política se evalúa antes de cargar/configurar sus dependencias; restringe fuentes ambientales, selectores, archivos de configuración/credenciales y transportes no aprobados. La configuración reutilizada debe pertenecer al servicio y ser compatible. La autorización de exportación exige `LOGFIRE_EXPORT_ENABLED=true` y `LOGFIRE_TOKEN`; el token es validado por el transporte nativo controlado. Métricas operativas permanecen desactivadas. El transporte no confía en proxies ambientales ni sigue redirecciones; la instrumentación ASGI aplica el filtro por aplicación antes de extraer la petición y conserva el contrato HTTP. Se preserva la identidad del propagador global y la propagación legítima. La política del arranque apagado conserva el comportamiento histórico. La evidencia sintética de política, correlación y privacidad está en `tests/test_observability_policy_s13.py`, `tests/test_trace_correlation_s13.py` y `tests/test_privacy_s13.py`; `verification.md` registra comandos, versiones y límites.
- **Autorizaciones separadas** (ninguna implica las demás): la delegación local de LangGraph (`LANGGRAPH_ORCHESTRATION_ENABLED`), los checkpoints locales de IA (`DATABASE_URL` y pool de 1–2 conexiones), el envío remoto de datos del proveedor (`ADAPTIVE_STATEFUL_*`), la exportación de telemetría (`LOGFIRE_EXPORT_ENABLED` y `LOGFIRE_TOKEN`) y el consumo económico tienen controles independientes. `store=False` se aplica a las llamadas OpenAI del recorrido LangGraph y no cambia los demás recorridos; Anthropic no recibe ese parámetro. Los checkpoints locales son independientes de ese ajuste del proveedor. Los permisos económicos agotados impiden llamadas posteriores, pero no revocan permisos ni autorizaciones históricas. La verificación S13 aquí es offline y sintética; no acredita exportación real a Logfire, calidad semántica ni producción.
- **Selección y procedencia de caché**: la clave `s13-v2` se usa solo con LangGraph habilitado; las claves históricas apagadas y las entradas `s13-v1` no se migran ni se borran. Antes de servir un acierto adaptativo se valida el destino actual de su estrategia; un origen retirado con destino actual válido es un miss, un destino actual no utilizable se rechaza sin clasificación/generación y un replay interpretable sin procedencia utilizable se rechaza sin reescritura. Una entrada corrupta conserva el tratamiento histórico de ausencia. Un acierto RAG no se invalida por una selección LangGraph que no intervino. El modelo efectivo, sus opciones y la procedencia se conservan por acierto.
- **Base económica de selección**: solo existe una `BoundBasis` para OpenAI `gpt-4o-mini`, basada en la codificación `o200k_base`, bytes UTF-8 como techo documentado para contenido, roles y framing por mensaje/petición, correctivo acotado y salida efectiva. La tarifa se obtiene de `model_prices` mediante `resolve_price` en USD por millón de tokens; no se incorpora una tarifa por defecto. Es una estimación conservadora documentada, no una cota universal ni una garantía de facturación. El registro versionado prevé retirar ese alias el 2027-01-14; después de esa fecha se rechaza si no existe otro destino vigente con base y tarifa. Anthropic no tiene base justificable y la selección no lo usa; RAG y recorridos ajenos conservan sus propios destinos.

### Autorizaciones, evidencia y vigencia

| Capacidad / autorización | Finalidad y estado actual | Vigencia / consumo | Evidencia y límites |
|---|---|---|---|
| LangGraph y checkpoints locales | Apagado en operación habitual; habilitado solo en los proyectos efímeros de pruebas autorizados. | La campaña S13 anterior autorizó dos ejecuciones y generó checkpoints de esos dos hilos; se eliminaron de forma lógica según D13. No hay ejecuciones reales restantes autorizadas. | Informe archivado S13 §12–13; esta remediación usa proveedores fake y PostgreSQL efímero. No acredita producción ni reanudación. |
| Almacenamiento remoto de OpenAI | LangGraph envía `store=False` explícito también para clasificación cuando acaba en RAG. La autorización histórica `store=True` del agente manual S12 queda separada y no se amplía. | Sin autorización nueva para llamadas reales; los tests usan transporte y credenciales sintéticos. | `tests/test_graph_preflight_s13.py`; pruebas offline. El flag se comprueba en el payload del SDK. |
| Exportación externa a Logfire | Deshabilitada para esta remediación. Una autorización histórica cubrió únicamente conservar dos trazas académicas hasta su expiración natural; no autorizó envíos de prueba nuevos ni borrado externo. | Retención histórica estimada hasta 2027-01-05. | Informe archivado S13 §12.4–13.4. Se conservan las trazas históricas según decisión del propietario; pruebas actuales usan sumideros locales y token sintético. |
| Consumo económico de la campaña S13 anterior | La autorización histórica fue USD 0,50 para hasta dos ejecuciones; se agotó el número de ejecuciones, no se afirma que el importe calculado sea facturación. | Dos ejecuciones realizadas; coste conservador medido en el informe ≈ USD 0,0188 y saldo estimado ≈ USD 0,4812. Saldo operativo autorizado para nuevas ejecuciones: cero. | Informe archivado S13 §12.6. Esta remediación no realiza llamadas facturables. Los techos de runtime no constituyen autorización. |
| Evidencia semántica y producción | No acreditadas por esta implementación. | Requieren autorización y evaluación independiente propias. | Los fakes verifican contratos de software, no calidad semántica. `validated` y una suite verde no equivalen a certificación. |

**Estado y límites de S13:** nivel 3 pospuesto; no apto para certificación de producción. Resultado académico parcial en las dos ejecuciones reales (`needs_review`, confianza baja). Retención de Logfire de 30 días (trazas `01a24bdbbea922ef3529cb3f08f7eb7f` y `01a24c0c56b4071e2ab349ef59949520`, expiración estimada 2027-01-05). El redactor de spans depende de atributos privados de OpenTelemetry (limitación localizada, con pruebas de regresión). El corpus académico (15 documentos, 52 chunks `budget_component`, `text-embedding-3-small`, 1 536 dimensiones) se conserva en el volumen de campaña; para reutilizarlo hay que mantener ese modelo y dimensión, no mezclarlo con `historical_task` y no re-ingerir.

## 6. ¿Dónde va mi código nuevo?

| Si añades… | Va en… |
|---|---|
| Backend LLM, plantilla de prompt, guardrail, adjunto, persistencia | `foundation/` |
| Modelo seleccionable en runtime (knob nuevo) | `foundation/llm/runtime_config.py` (`MODEL_KNOBS`) y su ruta en `api/config.py` |
| Estrategia de chunking, embeddings, comparación | `generation/rag/` |
| Vector store (Sesión 8) o retriever | `generation/rag/store/` (`DocumentStore`) y `generation/rag/retriever.py` (`ChunkRetriever`) |
| Etapa del pipeline RAG de estimación (Sesión 9) | `generation/rag/` (método de `GroundedEstimator`) + plantilla en `foundation/prompts/rag/` |
| Etapa de recuperación avanzada (fusión, rerank, routing, transformación, decay) (Sesión 10) | `generation/rag/retrieval/` (pura o con colaboradores inyectados) y su cableado en `dependencies.py` |
| Comprobación o mejora de la calidad de la generación (Sesión 11) | `generation/rag/quality/` (funciones puras; el LLM se inyecta) y su cableado en `GroundedEstimator`/`task_hours.py` |
| Ampliación del corpus en segundo plano | `generation/rag/corpus_expansion.py` + router fino en `api/corpus_index.py`; jobs en `ingestion_jobs` |
| Colección nueva del multi-índice | tabla en `foundation/persistence/models.py` + migración + entrada en `generation/rag/retrieval/collections.py` (lo demás es agnóstico) |
| Parámetro de recuperación configurable en runtime | `RETRIEVAL_KNOBS` en `foundation/llm/runtime_config.py`, el campo en `Settings` y `api/config.py` |
| Seguridad, rate limiting o middleware HTTP | `api/` (`security.py`, `rate_limiting.py`, `request_id.py`) |
| Estrategia de caché | `generation/cag/` |
| Rol de agente | `generation/agentic/` |
| Memoria conversacional | `generation/conversation/` |
| Contrato con los clientes | `domain/schemas/` |
| Paso de orquestación que une capas | `domain/` (nunca un import cruzado) |
| Endpoint HTTP | `api/` (fino) + fábrica en `dependencies.py` |
| Fuente de datos, parser, limpieza offline | `ingestion/` |
| Evaluación o stress test | `evals/` |

## 7. Contratos que no se rompen

- **Rutas HTTP**: `/api/v1/estimate`, `/api/v1/transcription/*`, `/api/v1/sessions/*`, `/api/v1/estimations`,
  `/api/v1/prompts/*`, `/api/v1/ingestion/*`. (`/embeddings/ingest` cambió de contrato en la Sesión 8 —ahora persiste— tras
  comprobar que ningún cliente lo usaba.) El backend Go (única puerta de React)
  depende de ellas. Los cambios son **aditivos**: rutas nuevas (`/embeddings/compare`, `/search`, `/api/v1/config/models`,
  `/v1/retrieval/*`, `/v1/estimate/*`, `/api/v1/config/retrieval`), nunca cambios de forma de las existentes.
  `POST /search` (Sesión 8) se conserva sin cambios; `POST /embeddings/ingest` solo gana el campo opcional `chunk_type`.
  La Sesión 10 es aditiva: `/v1/retrieval/search` solo gana `search_mode` y `rerank` opcionales (y `RetrievedChunk` campos
  con valor por defecto), y la tabla `chunks` **conserva su nombre** (es la colección `budget`).
  La Sesión 11 es aditiva: rutas nuevas (`/v1/estimate/stages/verify`, `/embeddings/index/*`), campos nuevos con valor por
  defecto (`citation_report`, `hours_range`) y, en la tarea de la estimación fundamentada, `grounded` y `sources` por línea
  (`engineer_days` puede ser `null` en una línea sin respaldo; sin consumidores externos previos de ese campo).
- **`EstimationResult`** (`domain/schemas/`): el orden de campos importa para la salida estructurada y sus
  validadores disparan el re-prompt.
- **Errores saneados**: ninguna respuesta incluye trazas, claves ni URLs internas; el detalle va al log.
- **SDK asíncronos**: ninguna llamada bloqueante en el event loop.
- **Pruebas sin claves reales**: fakes, `fakeredis`, mocks.

## 8. Huecos reservados

- `generation/rag/store/` y `generation/rag/retriever.py`: persisten y buscan con índice HNSW halfvec; la Sesión 9
  añade filtros por metadatos (JSONB) y umbral de distancia, y la Sesión 10 la búsqueda híbrida (RRF), el *reranking* y
  el multi-índice. La Sesión 11 añade el índice HNSW en las tablas `transcript_chunks` y `technical_doc_chunks`, la síntesis
  de rangos ante vecinos contradictorios y la expansión incremental del corpus.

### Índice vectorial: regla de alineación expresión/operator class

`chunks.embedding` es `vector(1536)` (full precision); la migración `0003` crea `chunks_embedding_halfvec_idx`, un
HNSW sobre la *expresión* `embedding::halfvec(1536)` con `halfvec_cosine_ops` (≈ 50 % del tamaño del índice `vector`,
que se conserva como `chunks_embedding_idx` solo para comparar). Para que Postgres use el índice, el `ORDER BY` de la
consulta debe repetir **exactamente** esa expresión con el operador `<=>`: `CAST(embedding AS HALFVEC(1536)) <=> :q`.
Si no coincide (otro cast, otro operador, otra dimensión) Postgres cae a *Seq Scan* sin avisar. La expresión vive en un
único sitio (`halfvec_embedding()` en `foundation/persistence/models.py`, con `EMBEDDING_DIMENSIONS`) y la usa
`generation/rag/store/documents.py::search_statement`; `tests/test_vector_store.py` comprueba con `EXPLAIN` que el plan
usa el índice. La búsqueda fija `hnsw.ef_search` (`HNSW_EF_SEARCH`) con `SET LOCAL` en su transacción. La búsqueda
filtrada de la Sesión 9 (`generation/rag/retriever.py::filtered_search_statement`) reutiliza la misma expresión y
añade los filtros en el `WHERE` de la misma consulta; `tests/test_rag_retrieval_store.py` lo comprueba con `EXPLAIN`.

## Apéndice: mapa de migración (ruta antigua → nueva)

| Antes | Ahora |
|---|---|
| `app/services/llm_wrapper.py`, `llm_service.py`, `structured.py`, `embeddings.py` | `app/foundation/llm/{wrapper,service,structured,embeddings}.py` |
| `app/services/cache.py` | `app/foundation/llm/cache.py` (almacén) + `app/generation/cag/exact.py` |
| `app/services/semantic_cache.py` | `app/generation/cag/semantic.py` |
| `app/services/guardrails.py` | `app/foundation/guardrails/input.py` |
| `app/services/attachments.py` | `app/foundation/attachments/extractor.py` |
| `app/services/{pipeline,session_estimation,acb,audience,history,evaluation,validation}.py` | `app/domain/` |
| `app/services/{boss,critic}.py` | `app/generation/agentic/` |
| `app/services/{sessions,anchors,compression,summarizer,context}.py` | `app/generation/conversation/` |
| `app/schemas/*` | `app/domain/schemas/*` |
| `app/prompts/*`, `app/context/examples.py` | `app/foundation/prompts/*` |
| `app/persistence/*` | `app/foundation/persistence/*` |
| `app/routers/*` | `app/api/*` |
| `app/embedding_pipeline/{schemas,chunker,embedder,router}.py` | `app/generation/rag/{schemas,chunking/structural,embedding/embedder}.py`, `app/api/embeddings.py` |
