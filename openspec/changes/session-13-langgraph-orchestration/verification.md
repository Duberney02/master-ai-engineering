# Verificación · session-13-langgraph-orchestration

Alcance: **fase offline consolidada**. AC12 (traza real en Logfire) y AC14 (demostración real) están **PENDING**: no se ha hecho ninguna llamada facturable, ninguna exportación de telemetría ni uso de almacenamiento remoto del proveedor. Las pruebas usan fakes, el checkpointer en memoria o el PostgreSQL efímero de `api-db`, y exportadores locales.

Línea base: `origin/master` = `d706443baf9e811a7878b1c4d7a1626db3b8b2a1`; rama `session-13/pre-work`.

## 1. Revisión técnica (hallazgos y correcciones)

| # | Severidad | Hallazgo | Corrección / estado |
|---|---|---|---|
| H1 | Alta | **Fuga por excepciones en la telemetría.** Un error de PostgreSQL instrumentado citaba el parámetro SQL (`invalid input syntax … "<valor>"`) en el evento `exception` y la descripción de estado; Logfire no redacta mensajes de excepción. Descubierto con la sonda ampliada. | `RedactExceptionsProcessor` (primer procesador adicional; elimina mensaje, traza y descripción de estado, conserva el tipo). El span de nodo ya no deja que el `with` registre la excepción (solo `failure_kind`). Pruebas: `test_instrumentations_do_not_export_…` (ahora incluye eventos y estado), `test_review_exception_text_never_reaches_spans`. CORREGIDO |
| H2 | Alta | Compose sobrescribía `LOGFIRE_TOKEN` con vacío (`environment` > `env_file`). | Eliminada la redeclaración; fuente única `estimador-cag/.env` (env_file) y precedencia documentada en `.env.example`. `test_compose_does_not_redeclare_the_token`. CORREGIDO |
| H3 | Media | El checkpoint no conservaba procedencia (solo id, horas, distancias). | `BudgetMatch` añade `budget_id`, `document_id`, `sector`, `project_year` (sin texto). `test_review_checkpoint_keeps_ids_hours_provenance_and_citations`. CORREGIDO |
| H4 | Media | Los techos del agente (`AGENT_MAX_TOOL_CALLS`, tokens, coste) no se aplicaban al grafo (un manifiesto de hasta 30 componentes habría hecho 30 búsquedas). | `GraphDeps.max_searches/max_total_tokens/max_cost_usd`, errores `graph_search_limit_exceeded` y `graph_budget_limit_exceeded`. `test_review_technical_ceilings_are_enforced`. CORREGIDO |
| H5 | Info | **`store`**: el motor LangGraph NO usa `store=True` ni la Responses API. Selección y juez van por `generate_from_messages` → `client.chat.completions.create` (`service.py:669`), sin parámetro `store` (por defecto el proveedor no lo retiene para chat completions). La persistencia local de LangGraph no exige almacenamiento remoto. | Exigir `ADAPTIVE_STATEFUL_DATA_CONTEXT` es una condición de gobernanza académica aprobada, no una necesidad técnica; queda documentado en el spec. SIN CAMBIO DE CÓDIGO |
| H6 | Info | La caché de respuestas del generador (misma que usa el clasificador) puede guardar localmente el prompt de selección. | Local (Redis propio), sin envío externo; documentado como limitación. ACEPTADO |
| H7 | Baja | `ReferenceSelector` reintenta una vez ante salida inválida (`generate_structured`), como el router. | Contabilizado en el techo de tokens/coste (suma todas las completions). ACEPTADO |

Comprobaciones sin hallazgo: no se duplica la clasificación (`test_ac04…`: 1 llamada del clasificador); `RunContext` y ledger se crean por ejecución (`GraphExecution`/`RunContext` nuevos; `test_ac10…`); nodos sin mutación (`test_ac03…`); reducers reciben solo elementos nuevos (8 coincidencias por hilo, sin duplicación); validación de referencias, alias históricos, filtros, cálculo determinista y controles S11 reutilizados (`test_ac06_shared_primitive_equals_the_manual_assembly`); namespace de caché con identidad de motor solo con el interruptor activo (`test_ac13_cache_namespace_…`); un acierto de idempotencia no crea hilo (`test_ac10_idempotent_hit_creates_no_thread`); la cancelación no cachea ni confirma nada (`test_cancellation_propagates_and_leaves_no_business_result`; el historial de negocio se escribe después de `conductor.run`, que no retorna); exportación deshabilitada con token en el entorno: `send_to_logfire=False` en la configuración efectiva (sonda).

## 2. Autorizaciones (separadas; ninguna implica otra)

| Autorización | Mecanismo | Estado |
|---|---|---|
| Checkpoints locales en el PostgreSQL de IA | `LANGGRAPH_ORCHESTRATION_ENABLED` (+ `DATABASE_URL`, `ADAPTIVE_STATEFUL_DATA_CONTEXT` académico) | Solo pruebas offline |
| Almacenamiento remoto del proveedor | `store=True` (Responses API del agente manual); el motor LangGraph no lo usa | NO requerida por LangGraph; no concedida |
| Telemetría externa | `LOGFIRE_EXPORT_ENABLED=true` **y** `LOGFIRE_TOKEN` | NO concedida |
| Consumo económico | Presupuesto del propietario (§5) | NO concedida |

## 3. Matriz oficial S13-AC01–AC15

Prefijos: `G` = `tests/test_graph_s13.py`, `P` = `tests/test_graph_postgres_s13.py`, `O` = `tests/test_observability_s13.py`.

| ID | Evidencia (prueba) | Resultado |
|---|---|---|
| AC01 | G `test_ac01_graph_has_five_sequential_nodes` | PASS |
| AC02 | G `test_ac02_state_is_typed_with_accumulating_reducers`, `…final_state_is_serializable_and_free_of_infrastructure`, `test_review_checkpoint_keeps_ids_hours_provenance_and_citations` | PASS |
| AC03 | G `test_ac03_nodes_do_not_mutate_and_return_partial_updates` | PASS |
| AC04 | G `test_ac04_single_classification_and_manifest_preserved` | PASS |
| AC05 | G `test_ac05_retrieval_is_sequential_per_component`, `test_review_technical_ceilings_are_enforced` | PASS |
| AC06 | G `test_ac06_figures_come_from_the_calculator_and_invented_ids_are_dropped`, `…selection_may_discard_insufficient_references`, `…shared_primitive_equals_the_manual_assembly` (estimate idéntico al ensamblado manual; rechaza fuente compartida y componente sin búsqueda) | PASS |
| AC07 | G `test_ac07_status_validated_and_needs_review`, `…no_evidence_is_an_honest_abstention_needs_review`, `…invalid_selector_output_is_a_sanitized_error_not_a_valid_estimate` | PASS |
| AC08 | G `test_ac08_projection_and_estimate_contract_unchanged`; `git diff` vacío en `estimator-web-go/` y `estimator-web-react/`; Go `web-test` y React `react-test`/`react-build` verdes; `test_adaptive_go_fixtures.py` dentro de `api-test` | PASS |
| AC09 | P `test_ac09_tables_idempotent_setup_and_recoverable_state` (PostgreSQL real) | PASS |
| AC10 | G `test_ac10_each_execution_gets_a_new_thread_…`, `test_ac10_idempotent_hit_creates_no_thread`; P `test_ac10_two_executions_are_isolated_in_postgres` | PASS |
| AC11 | P `test_ac11_pool_is_bounded_and_closes`, `…initialization_failure_closes_the_pool_and_propagates`, `…nothing_is_created_with_the_switch_off`, `…lifecycle_through_dependencies`, `test_persistence_error_is_sanitized_and_has_no_fallback`, `test_dsn_adaptation_…` | PASS |
| AC12 | Offline: G `test_ac12_offline_one_span_per_node_and_no_sensitive_content` (5 spans en orden). **Traza real en Logfire: no ejecutada** | **PENDING** (real) |
| AC13 | G `test_ac13_*`, `test_review_exception_text_never_reaches_spans`; O (4 pruebas); `Settings` por defecto `false` y validado | PASS |
| AC14 | Requiere endpoint, proveedor real y autorizaciones de §2 | **PENDING** |
| AC15 | `api-test` 3010 passed / 8 skipped; `api-lint` limpio; Go y React verdes; `openspec validate --all --strict` | PASS |

## 4. Resultados de las pruebas (comandos reales)

Proyecto Compose propio `s13-uv`, una carga pesada cada vez.

| Comando | Resultado |
|---|---|
| `docker compose -p s13-uv -f docker-compose.verify.yml run --rm api-test -q -rs` | **3010 passed, 8 skipped** (103 s) |
| `… run --rm api-lint check .` (y `ruff format` solo en archivos nuevos) | All checks passed |
| `… run --rm web-test` (`go test -p 1 ./...`) | EXIT 0 (8 paquetes `ok`) |
| `… run --rm web-lint` | EXIT 0 |
| `… run --rm react-test` | 11 archivos, **175 passed** |
| `… run --rm react-build` | OK (`tsc` + `vite build`) |
| `openspec validate --all --strict` | 69 passed, 0 failed |
| Pruebas nuevas: `tests/test_graph_s13.py tests/test_graph_postgres_s13.py tests/test_observability_s13.py` | 24 + 9 + 4 (G incluye 4 de revisión) |

**Los 8 skipped son los 8 históricos** (ninguna prueba nueva se omite: `TEST_DATABASE_URL` está definida): 5 de `test_project_structure.py:103` («Compose raíz no disponible»), 1 de `:183` («Compose secundario»), 1 de `:196` («estimator-web-go no disponible») y 1 de `test_s12_campaign.py:1267` («arnés de verificación no montado»). El contenedor de pruebas solo monta `estimador-cag/`. Para no dejarlos sin cubrir se ejecutaron con la raíz montada (`docker run -v "$PWD":/work -w /work/estimador-cag --entrypoint pytest estimador-cag:test tests/test_project_structure.py tests/test_s12_campaign.py`): **123 passed, 1 failed**. El fallo es `test_s12_campaign.py:1271` (`--carry-ledger` en `verification/verify-*.sh`), **preexistente y ajeno** a este cambio (no se tocó `verification/`; se registra como deuda, no se corrige aquí).

La verificación Go–Python de contrato es offline: fixtures `test_adaptive_go_fixtures.py` (Python) y `validTurnResponse` en `internal/web` (Go), ambos verdes. Los arneses con pila real (`verification/verify-integration.sh`, e2e) no se ejecutaron: exigen pila Compose con proveedor simulado y no hay cambios en Go ni en React.

### Versiones resueltas (`uv.lock`)

langgraph 1.2.24 · langgraph-checkpoint 4.3.2 · langgraph-checkpoint-postgres 3.2.1 · langgraph-prebuilt 1.1.3 · psycopg 3.3.9 (+binary) · psycopg-pool 3.3.3 · logfire 4.41.0 · opentelemetry-sdk 1.44.0 · instrumentaciones fastapi/httpx/asyncpg/psycopg 0.65b0 · asyncpg 0.31.0 · openai 3.13.0 · ragas 0.3.1 (sin cambios) · langchain-core 1.8.4 · pydantic 2.13.5. El diff de `uv.lock` solo añade paquetes (ninguna eliminación ni degradación).

### Evidencia de PostgreSQL (solo metadatos y recuentos; ejecución real contra `api-db`)

- Tablas creadas: `checkpoint_blobs`, `checkpoint_migrations`, `checkpoint_writes`, `checkpoints`.
- Dos ejecuciones independientes, thread IDs: `63eee0d1-62b2-4c85-8e13-da441f6fb3f6` y `254afe5f-49d1-4c0f-ba88-80e97bdde487` (cada ejecución genera UUID nuevos).
- Por hilo: 7 checkpoints (pasos 0–5); por origen: 2 `input`, 12 `loop`; 32 filas en `checkpoint_writes`; claves de metadatos: `parents`, `source`, `step` (ni contexto de ejecución ni ledger).
- Estado recuperable de cada hilo: `status=validated`, 4 componentes, 8 coincidencias, selección de 2 ids por componente, 0 errores (sin duplicación ni acumulación entre hilos).
- Cinco spans locales por ejecución, en orden: `extract_requirements`, `classify_components`, `search_budgets`, `generate_estimate`, `validate_and_consolidate`.
- Las tablas de la evidencia se eliminan al terminar (base efímera).

## 5. Plan de campaña real (NO ejecutado)

### 5.1 Disponibilidad y tarifas (documentación pública oficial; sin sondas autenticadas)

- OpenAI, [Pricing](https://developers.openai.com/api/docs/pricing.md) y modelos [gpt-5](https://platform.openai.com/docs/models/gpt-5), [gpt-5-mini](https://developers.openai.com/api/docs/models/gpt-5-mini): gpt-5 USD 1,25 entrada / 10,00 salida por millón; gpt-5-mini 0,25 / 2,00 (caché 0,025). Ambos figuran como *Deprecated*.
- [Deprecations](https://developers.openai.com/api/docs/deprecations): **gpt-5 y gpt-5-mini (y sus snapshots) se retiran el 11 de diciembre de 2026 (5 días después de esta fecha, 2026-12-06)**. Las páginas consultadas se contradicen sobre el sustituto (gpt-6.1-sol / gpt-6.2-sol para gpt-5; gpt-6.1-terra / gpt-5.6-terra para mini): **no se fija ninguno** y las tarifas de los sustitutos no están verificadas (el `MODEL_PRICES` del repositorio no coincide con esos nombres).
- `text-embedding-3-small`: USD 0,02 por millón es la constante del repositorio (`campaign.py`), **no reverificada** en la página oficial en esta sesión; el propietario debe confirmarla. Un aviso de retirada fue corregido por OpenAI según un foro; verificar en Deprecations.
- Antecedente F10 (`llm-model-lifecycle-management`, ROADMAP): retirada de GPT-5 el 11-dic-2026; **no se implementa ni se cambian modelos globales**. `APPROVED_MODELS` de `campaign.py` solo contiene la familia gpt-5 y `text-embedding-3-small`: la campaña deberá ejecutarse **antes del 11-dic** con esa familia, o el propietario deberá aprobar un modelo vigente y su tarifa verificada (cambio previo, fuera de este alcance).

### 5.2 Etapas, llamadas y costo por ejecución del endpoint

Estimaciones con la heurística 1 token ≈ 4 caracteres (no medidas): transcripción 2 994 caracteres, prompt del router 3 744, prompt de selección 1 099. `c02_academic_complex.txt` (SHA-256 `cc8cd536…303c35`).

| Etapa | Proveedor / modelo configurado | Llamadas est. / máx. | Tokens est. (ent/sal) · máx. salida | Tarifa ent/sal (USD/M) | Costo est. | Costo máx. | Almacén remoto |
|---|---|---|---|---|---|---|---|
| Clasificación | OpenAI · `COMPLEXITY_CLASSIFIER_MODEL` (ej. gpt-5-mini) | 1 / 2 | 1 700 / 2 500 · 6 000 por intento | 0,25 / 2,00 | 0,0054 | 0,0249 | No (`store` no se envía) |
| Embeddings de consulta | OpenAI · `text-embedding-3-small` | 4 / 4 (una por componente; techo `AGENT_MAX_TOOL_CALLS`=15) | ~400 · cota 32 768 | 0,02 / – | 0,000008 | 0,00066 | No |
| Selección de referencias | OpenAI · `generation_model` o `LLM_MODEL` efectivo (ej. gpt-5-mini) | 1 / 2 | 2 500 / 1 500 · 4 000 por intento | 0,25 / 2,00 | 0,0036 | 0,0180 | No |
| Validación (juez S11) | `HALLUCINATION_JUDGE_MODEL` | 0 / 1 (solo con `HALLUCINATION_GATE_ENABLED=true`; por defecto apagado) | 0 (≈3 000 / 500 si se activa) | 0,25 / 2,00 | 0 | ~0,002 | No |
| Resto (CAG, RAG, agente manual) | – | 0 | – | – | 0 | 0 | – |
| **Total por ejecución, ambos modelos gpt-5-mini** | | | | | **≈ 0,009** | **≈ 0,046** | |
| Variante gpt-5 en ambas etapas (1,25 / 10,00) | | | | | ≈ 0,045 | ≈ 0,215 | |
| Variante mixta (clasificador mini, selección gpt-5) | | | | | ≈ 0,024 | ≈ 0,115 | |

**Corpus:** se requiere la colección `budget_component` ya indexada (con embeddings) en el PostgreSQL de IA. Si existe, **no hay ingesta facturable**. Comprobación previa de solo lectura (no facturable): `select count(*) from document_chunks where chunk_type='budget_component'` (ajustar al nombre real de la tabla). Si estuviera vacía habría que ingerir y embeber (facturable, fuera de este presupuesto) y se pediría autorización aparte.

### 5.3 Cota económica propuesta

**USD 0,50 en total** para como máximo **2 ejecuciones** (la de AC14 y una segunda para demostrar hilos independientes), con `AGENT_MAX_COST_USD=0,25` como techo técnico por ejecución del grafo. Cubre el peor caso (0,215 × 2 = 0,43, variante gpt-5 con todos los reintentos) con margen del 16 %; el caso esperado con gpt-5-mini es ≈ USD 0,02. Es un control técnico estimado, no una autorización: el propietario debe aprobar la cifra y los modelos.

### 5.4 Comando reproducible (desde Ubuntu, pila de integración propia, no ejecutar sin autorización)

```sh
# 1. Configuración (estimador-cag/.env, nunca versionado; sin valores reales en el repositorio)
#    ADAPTIVE_ESTIMATION_ENABLED=true  LANGGRAPH_ORCHESTRATION_ENABLED=true
#    COMPLEXITY_CLASSIFIER_MODEL=<modelo aprobado>  AGENT_MODEL=<modelo aprobado>  MODEL_PRICES=<tarifas verificadas>
#    ADAPTIVE_STATEFUL_DATA_CONTEXT=academic  ADAPTIVE_STATEFUL_AUTHORIZATION_REFERENCE=owner-authorization-<id>
#    PROJECTION_*  ESTIMATE_API_KEY  AGENT_MAX_COST_USD=0.25
#    LOGFIRE_EXPORT_ENABLED=true  LOGFIRE_TOKEN=<token del propietario>   # solo si se autoriza la telemetría (AC12)
docker compose -p s13-real up --build -d
# 2. Petición (desde el contenedor de IA; Go/React no participan)
docker compose -p s13-real exec -T estimador-cag python - <<'PY'
import json, os, urllib.request
t = open("data/complexity_router/transcripts/c02_academic_complex.txt", encoding="utf-8").read()
req = urllib.request.Request("http://127.0.0.1:8000/v1/estimate/from-transcript",
    data=json.dumps({"transcript": t}).encode(), method="POST",
    headers={"Content-Type": "application/json", "X-API-Key": os.environ["ESTIMATE_API_KEY"]})
r = urllib.request.urlopen(req, timeout=600); print(r.status, r.headers["X-Request-ID"]); print(json.dumps(json.load(r))[:400])
PY
```

Consultas para verificar los checkpoints (solo metadatos y recuentos; nunca `checkpoint`/`channel_values`):

```sql
select thread_id, count(*) checkpoints, min((metadata->>'step')::int) first_step, max((metadata->>'step')::int) last_step
  from checkpoints group by thread_id order by max(checkpoint_id) desc limit 3;
select thread_id, count(*) writes from checkpoint_writes group by thread_id order by 1;
select count(*) blobs from checkpoint_blobs;
```

El estado final (`status`, nº de componentes, coincidencias y selección) se lee con `graph.aget_state` desde un script de verificación, volcando solo recuentos.

### 5.5 Logfire, privacidad, retención, parada y evidencia

- **Configuración**: `LOGFIRE_EXPORT_ENABLED=true` + `LOGFIRE_TOKEN` en `estimador-cag/.env` (única fuente); sin ambos nada sale. La salida a Internet existe solo para `estimador-cag` (`ai-egress-net`).
- **Datos exportados**: spans `graph.node` (thread ID, request ID, nodo, duración, nº de componentes y referencias, estado de validación) y spans automáticos de FastAPI, httpx, asyncpg y psycopg (método, ruta, estado, duración, texto de la sentencia SQL con marcadores). **No** se exportan transcripciones, nombres de clientes, prompts, respuestas, cuerpos, cabeceras, parámetros SQL ni mensajes/trazas de excepciones.
- **Privacidad y retención**: solo datos académicos o sintéticos. Los checkpoints locales contienen la transcripción de entrada y la estimación; borrar un campo del estado actual no elimina checkpoints anteriores. Retención académica propuesta: eliminar los hilos de la campaña tras archivar la evidencia (`delete from checkpoint_writes/blobs/checkpoints where thread_id in (…)`) y retirar el proyecto Compose; la retención en Logfire se rige por el plan del proyecto del propietario (a confirmar).
- **Condiciones de parada**: coste acumulado medido ≥ USD 0,50; una ejecución supera `AGENT_MAX_COST_USD`; error 502 repetido; modelo no disponible; contenido sensible detectado en spans; cualquier autorización retirada.
- **Evidencia AC12**: captura de la traza en Logfire con los cinco spans `graph.node` bajo un mismo `thread_id` y la traza del request, sin contenido sensible. **Evidencia AC14**: respuesta HTTP 200 con el esquema `Estimate` intacto; uso medido por etapa del log `estimate_strategy_completed` (`usage_by_stage`, coste medido frente a la cota); thread ID y recuentos de checkpoints; `graph_status` registrado; la lectura honesta de si la estimación es completa o `needs_review` (una estimación incompleta no acredita calidad semántica; AC13 de S12 sigue FAIL).

## 6. Limitaciones y riesgos restantes

- `validated` no es certificación semántica; la completitud del manifiesto y la pertinencia de las referencias no se acreditan sin la ejecución real.
- Las estimaciones de tokens y costos son heurísticas (no medidas); la tarifa de embeddings y los modelos sustitutos de gpt-5 no están verificados.
- La redacción de excepciones usa un atributo privado de `ReadableSpan` (`_events`/`_status`); está cubierta por una prueba de regresión, pero una actualización mayor de OpenTelemetry podría requerir ajuste.
- Los spans de las instrumentaciones de base de datos incluyen el texto de la sentencia (sin parámetros).
- La caché de respuestas del generador puede guardar localmente el prompt de selección.
- Prueba preexistente fallida fuera del alcance: `test_s12_campaign.py:1271`.
- Sin reanudación, sin endpoints de checkpoints, sin Nivel 3 y sin gestión general de retención (por diseño).
