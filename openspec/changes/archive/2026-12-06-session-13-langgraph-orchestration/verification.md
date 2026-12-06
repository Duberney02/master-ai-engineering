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
| H5 | Media (reabierto en el preflight) | **`store`**: la mera ausencia del parámetro no acredita que el proveedor no almacene la respuesta (el valor por defecto documentado difiere entre la referencia de Chat Completions y la guía de migración). | `store=False` explícito en cada llamada OpenAI del motor (clasificación, selección, juez) mediante `without_provider_storage`; payload comprobado en el SDK (§7.1). El agente manual S12 conserva `store=True` autorizado aparte. CORREGIDO |
| H6 | Info | La caché de respuestas del generador (misma que usa el clasificador) puede guardar localmente el prompt de selección. | Local (Redis propio), sin envío externo; documentado como limitación. ACEPTADO |
| H7 | Baja | `ReferenceSelector` reintenta una vez ante salida inválida (`generate_structured`), como el router. | Contabilizado en el techo de tokens/coste (suma todas las completions). ACEPTADO |

Comprobaciones sin hallazgo: no se duplica la clasificación (`test_ac04…`: 1 llamada del clasificador); `RunContext` y ledger se crean por ejecución (`GraphExecution`/`RunContext` nuevos; `test_ac10…`); nodos sin mutación (`test_ac03…`); reducers reciben solo elementos nuevos (8 coincidencias por hilo, sin duplicación); validación de referencias, alias históricos, filtros, cálculo determinista y controles S11 reutilizados (`test_ac06_shared_primitive_equals_the_manual_assembly`); namespace de caché con identidad de motor solo con el interruptor activo (`test_ac13_cache_namespace_…`); un acierto de idempotencia no crea hilo (`test_ac10_idempotent_hit_creates_no_thread`); la cancelación no cachea ni confirma nada (`test_cancellation_propagates_and_leaves_no_business_result`; el historial de negocio se escribe después de `conductor.run`, que no retorna); exportación deshabilitada con token en el entorno: `send_to_logfire=False` en la configuración efectiva (sonda).

## 2. Autorizaciones (separadas; ninguna implica otra)

| Autorización | Mecanismo | Estado |
|---|---|---|
| Checkpoints locales en el PostgreSQL de IA | `LANGGRAPH_ORCHESTRATION_ENABLED` (+ `DATABASE_URL`, `ADAPTIVE_STATEFUL_DATA_CONTEXT` académico) | Solo pruebas offline |
| Almacenamiento remoto del proveedor | `store=True` (Responses API del agente manual); el motor LangGraph envía `store=False` explícito | NO requerida por LangGraph; no concedida |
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
| AC15 | `api-test` 3023 passed / 8 skipped; `api-lint` limpio; Go y React verdes; `openspec validate --all --strict` | PASS |

## 4. Resultados de las pruebas (comandos reales)

Proyecto Compose propio `s13-uv`, una carga pesada cada vez.

| Comando | Resultado |
|---|---|
| `docker compose -p s13-uv -f docker-compose.verify.yml run --rm api-test -q -rs` | **3023 passed, 8 skipped** (103 s; tras el preflight) |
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


## 7. Preflight final de campaña (sobre `87b9950`)

### 7.1 `store=False` explícito (AC13)
- `_call_openai(..., store=None)` añade `store` al payload solo si se pide; `generate_from_messages(..., store=)` lo propaga; `without_provider_storage(generate)` fuerza `store=False`. Se aplica a la selección y al juez (`AdaptiveEstimationConductor._run_graph`) y al router (`get_complexity_router`) **solo** con `LANGGRAPH_ORCHESTRATION_ENABLED`. Anthropic ignora el parámetro; los demás flujos y el agente manual no cambian.
- Pruebas (`tests/test_graph_preflight_s13.py`) sobre el payload recibido por el SDK simulado: `test_store_false_is_sent_explicitly_to_the_sdk` (`store is False` presente), `test_other_flows_keep_their_payload_unchanged` (ausente), `test_wrapper_forces_store_false_through_the_real_generator`, `test_anthropic_ignores_the_flag`, `test_every_openai_call_of_the_graph_run_is_store_false` (selección y juez), `test_classification_is_store_false_when_the_campaign_is_enabled` (y sin `store` con el interruptor apagado), `test_the_manual_agent_keeps_its_own_documented_store_true`.
- **`store=False` NO equivale a Zero Data Retention**: el proveedor puede conservar registros de monitorización de abuso según su política; solo evita el almacenamiento de la respuesta para recuperación. No se solicitó ni se tiene ZDR.

### 7.2 Privacidad en el exportador (AC13)
La sonda (`tests/_observability_probe.py`, proceso aparte) registra **dos** exportadores en memoria tras el `RedactExceptionsProcessor` y provoca: una petición httpx con cuerpo y cabeceras secretas, una petición FastAPI, una conexión Psycopg rechazada con contraseña secreta y una sentencia SQL fallida que cita su parámetro, con `LOGFIRE_TOKEN` presente en el entorno. `test_instrumentations_do_not_export_bodies_headers_or_sql_parameters` comprueba, en ambos exportadores y de forma idéntica: el redactor es el primer procesador; ningún valor secreto, `Bearer`, `sid=` ni `$1 =`; los eventos de excepción solo conservan `exception.type`/`escaped` (sin mensaje ni traza); ninguna descripción de estado; `send_to_logfire=False`. `test_ac12_offline_…` añade que los spans del grafo no contienen la transcripción, el prompt de selección, la respuesta del proveedor ni texto de referencias.
**Limitación técnica localizada:** el redactor asigna los atributos privados `ReadableSpan._events` y `_status` (no hay API pública para modificar un span terminado). Una actualización mayor de OpenTelemetry puede romperlo; la prueba de regresión lo detecta y el alcance se limita a esa clase. Además depende de que Logfire ejecute los procesadores adicionales en orden y antes de su exportador (comprobado en logfire 4.41.0).

### 7.3 Fallo preexistente de S12 (AC15)
`tests/test_s12_campaign.py::test_the_harness_steps_that_resume_always_pass_the_carried_ledger` (línea 1271): en un export limpio de `d706443baf9e811a7878b1c4d7a1626db3b8b2a1` (`git archive` a un directorio temporal, sin tocar la rama ni el árbol) con la imagen `estimador-cag:test` y la raíz montada → **1 failed, 113 passed**; en S13 (mismo entorno) → **1 failed, 113 passed**, con el mismo `assert '--carry-ledger' in …`. Fallos **equivalentes**: deuda preexistente, no corregida (fuera de alcance, sin autorización).

### 7.4 Límites económicos (AC07/AC13)
Pruebas en `test_graph_preflight_s13.py` (reutilizan `pricing.resolve_price/token_cost_usd` y `estimation_agent.estimate_tokens`; no se crea infraestructura general ni F04):
- Antes de la llamada: `test_worst_case_is_checked_before_the_call_and_no_call_is_made` (coste y tokens del peor caso de ambos intentos; el selector no recibe ninguna llamada) y `test_unknown_price_fails_closed_before_the_call`.
- Después: `test_measured_cost_is_checked_after_the_call`, `test_unknown_consumption_is_refused` (coste no medible), `test_retries_are_counted_in_the_token_ceiling` (un intento cabe en el techo; respuesta inválida + reintento no).
- Contabilidad: `test_agent_budget_is_not_the_campaign_budget_and_usage_is_reported_by_stage` (clasificación, selección y embeddings por etapa; embeddings `measured=False`).
- **Presupuesto del agente ≠ presupuesto de campaña.** `AGENT_MAX_COST_USD`/`AGENT_MAX_TOTAL_TOKENS` acotan la etapa de selección del grafo. Clasificación, embeddings de consulta, ingesta y juez quedan fuera de ese techo; el tope total (USD 0,50) lo controla el operador sumando `usage_by_stage` tras cada ejecución. Limitaciones: los reintentos internos del SDK/`LLM_RETRIES` no son visibles en las completions, y el consumo de una selección fallida no entra en el techo (sí en `usage_by_stage`).

### 7.5 Tarifas verificadas (documentación pública oficial, leída 2026-12-06; sin fecha de actualización en las páginas)
Fuentes: [modelo gpt-5-mini](https://developers.openai.com/api/docs/models/gpt-5-mini), [Pricing](https://developers.openai.com/api/docs/pricing), [modelo text-embedding-3-small](https://developers.openai.com/api/docs/models/text-embedding-3-small), [Deprecations](https://developers.openai.com/api/docs/deprecations).

| Modelo | Modalidad | Entrada | Caché | Salida (USD/M) |
|---|---|---|---|---|
| gpt-5-mini | **Standard** (la usada: no se envía `service_tier`) | 0,25 | 0,025 | 2,00 |
| gpt-5-mini | Batch / Flex | 0,125 | 0,0125 | 1,00 |
| gpt-5-mini | **Fast** (antes Priority, renombrado el 30-jul-2026) | **0,45** | 0,045 | **3,60** |
| gpt-5 | Standard / Fast | 1,25 / 2,50 | 0,125 / 0,25 | 10,00 / 20,00 |
| text-embedding-3-small | Standard | 0,02 | – | – |

**Reconciliación:** los USD 0,45 / 3,60 de gpt-5-mini son la modalidad **Fast** (1,8× Standard), no la tarifa de la campaña; la campaña usa Standard (0,25 / 2,00). La tarifa de embeddings USD 0,02 queda confirmada. El recargo de residencia de datos (10 %) se aplica a modelos publicados desde el 5-mar-2026 y la página no lista fila regional para gpt-5/mini. gpt-5 y gpt-5-mini: **Deprecated, retirada el 11-dic-2026** (sustitutos que indica la página: gpt-6.2-sol y gpt-6.1-terra; no se adoptan). El `MODEL_PRICES` del repositorio (Standard) coincide; no se modifica ningún precio global ni registro histórico.
**Mecanismo mínimo para tarifas de campaña:** ninguno nuevo: `MODEL_PRICES` ya es configurable por entorno. Se propone fijar en el `.env` **de la campaña** (no versionado) gpt-5-mini a la tarifa Fast `{"gpt-5-mini":{"input":0.45,"cached_input":0.045,"output":3.60}}` como cota conservadora: el preflight del grafo, el coste medido y los techos usan entonces el peor caso de ambas modalidades.

### 7.6 Presupuesto recalculado (por ejecución; heurística de tokens 1/4 de carácter, no medida)
| Concepto | Standard 0,25/2,00 | Cota conservadora Fast 0,45/3,60 |
|---|---|---|
| Clasificación (est. / máx. 2 intentos) | 0,0054 / 0,0249 | 0,0098 / 0,0448 |
| Selección (est. / máx. 2 intentos) | 0,0036 / 0,0180 | 0,0065 / 0,0324 |
| Embeddings de consulta (est. / máx.) | 0,000008 / 0,00066 | igual |
| Juez S11 | 0 (apagado) | 0 |
| **Total por ejecución (est. / máx.)** | **0,009 / 0,044** | **0,016 / 0,078** |
| Ingesta única del corpus (5 186 tokens est.; cota 4 por carácter) | 0,0001 / 0,0004 | igual |

**Campaña:** 1 ejecución + 1 reserva técnica = máx. 2 × 0,078 + 0,0004 ≈ **USD 0,157** en la cota conservadora (Standard: 0,089). El tope propuesto de **USD 0,50** se mantiene (margen ×3,2), con `AGENT_MAX_COST_USD=0,25` por ejecución para la selección. La reserva solo se justifica si la primera ejecución falla por causa técnica no facturable-repetible (p. ej. fallo de persistencia) y con autorización del propietario. Con gpt-5 (no recomendado) el tope de USD 0,50 admitiría solo una ejecución.

### 7.7 Preparación reproducible (solo lectura local; sin llamadas autenticadas)
- **Corpus:** no existe ningún volumen de base de datos del proyecto en este host (solo `postgresql_data`, del homelab, que **no se toca**: DA-07/DA-22; `estimador-cag/.env` no define `DATABASE_URL`). Por tanto el recuento de `budget_component` en una base de IA **no es verificable ahora** y la campaña debe partir de un proyecto Compose propio y **nuevo**, con **ingesta nueva** (facturable, ≈ USD 0,0001–0,0004) del corpus original `data/budgets_sample.json`: SHA-256 `64c2a2372a3cf30c…` (coincide con la evidencia de S12), 15 presupuestos, 52 componentes → 52 chunks `budget_component`.
- **Embeddings del índice:** `EMBEDDING_MODEL=text-embedding-3-small`, `EMBEDDING_DIMENSIONS=1536` (entorno local); el índice HNSW `halfvec(1536)` de S12 usa esas 1 536 dimensiones. Compatibles; una base nueva se crea ya con esa identidad (ningún espacio de embeddings se mezcla).
- **Retrieval y gate efectivos (por defecto):** búsqueda `vector`, sin reranker, `AGENT_SEARCH_TOP_K=5`, `AGENT_SEARCH_DISTANCE_THRESHOLD=0,6`, `HALLUCINATION_GATE_ENABLED=false` (sin juez), tolerancia 0,5. La comprobación definitiva se hará con `RuntimeRetrievalConfig` en la pila de campaña (lectura, sin coste).
- **No cache hit:** pila nueva (Redis y PostgreSQL vacíos); la petición va **sin `idempotency_key`**; se comprueba `cache_hit=False` en `estimate_strategy_completed`, los cinco spans y un `thread_id` nuevo. La reserva (si se autoriza) repetiría la petición: el generador podría servir clasificación/selección desde su caché local de respuestas (coste 0, `cache_hit=True` a nivel LLM) y aun así crear un hilo nuevo; sirve para demostrar aislamiento de hilos, no gasto nuevo.

**Manifiesto previsto de la campaña (no ejecutada):**
```json
{
  "change": "session-13-langgraph-orchestration", "checkpoint": "87b99502b66f2fb6569844797e0eaebca9a478ae",
  "transcript": {"file": "data/complexity_router/transcripts/c02_academic_complex.txt", "sha256": "cc8cd536db246b2d5b189e746c990927c8c4d71abab2eee91fe2dc8ef5303c35"},
  "corpus": {"file": "data/budgets_sample.json", "sha256_prefix": "64c2a2372a3cf30c", "documents": 15, "chunks": 52, "dimensions": 1536},
  "models": {"classifier": "gpt-5-mini", "selector": "gpt-5-mini", "embeddings": "text-embedding-3-small", "judge": null},
  "provider_storage": "store=False (explicit)", "service_tier": "standard (priced at the Fast rate as a conservative bound)",
  "budget_usd": {"campaign_cap": 0.50, "per_execution_selection_cap": 0.25, "expected": 0.016, "conservative_max_two_runs": 0.157},
  "executions": {"initial": 1, "technical_reserve": 1},
  "flags": {"ADAPTIVE_ESTIMATION_ENABLED": true, "LANGGRAPH_ORCHESTRATION_ENABLED": true, "HALLUCINATION_GATE_ENABLED": false,
            "LOGFIRE_EXPORT_ENABLED": "true only if the owner authorizes telemetry"},
  "stop": ["measured cost >= 0.50", "an execution exceeds AGENT_MAX_COST_USD", "repeated 502", "model unavailable (retirement 2026-12-11)", "sensitive content in a span", "authorization withdrawn"]
}
```

**Comandos exactos** (en `s13-real`, proyecto propio; no ejecutar sin autorización):
```sh
# 0. estimador-cag/.env (no versionado): ver flags del manifiesto, COMPLEXITY_CLASSIFIER_MODEL=gpt-5-mini, AGENT_MODEL=gpt-5-mini,
#    MODEL_PRICES con gpt-5-mini a la tarifa Fast (§7.5), ADAPTIVE_STATEFUL_DATA_CONTEXT=academic,
#    ADAPTIVE_STATEFUL_AUTHORIZATION_REFERENCE=owner-authorization-<id>, ESTIMATE_API_KEY, PROJECTION_*, AGENT_MAX_COST_USD=0.25
docker compose -p s13-real up --build -d
docker compose -p s13-real exec -T estimador-cag python scripts/ingest_corpus.py --api http://127.0.0.1:8000   # única ingesta facturable
docker compose -p s13-real exec -T postgres psql -U estimator -d estimator -Atc \
  "select count(*), count(distinct document_id), min(vector_dims(embedding)), max(vector_dims(embedding)) from chunks"   # 52|15|1536|1536
# ejecución (§5.4 del plan): POST /v1/estimate/from-transcript con c02_academic_complex.txt, sin idempotency_key
```
Consultas de checkpoints: las de §5.4 (solo metadatos y recuentos).

**Logfire (proyecto del propietario):** crear el proyecto y un *write token* propio; confirmar el plan y la **retención** del proyecto (no verificable desde el repositorio); exportación únicamente de los metadatos saneados descritos en §5.5 con `LOGFIRE_EXPORT_ENABLED=true`. No se solicitó ni se imprimió ningún token ni clave.

### 7.8 Estado final de la matriz
AC01–AC11, AC13 y AC15: **PASS**. AC12 y AC14: **PENDING** (AC12: corrección y regresión offline hechas, §8; falta la traza real). Bloqueos para pasar a la campaña real: (1) decisión sobre los modelos antes del 11-dic-2026 (retirada de gpt-5/gpt-5-mini); (2) autorizaciones de §2; (3) confirmar tarifa de embeddings y retención de Logfire; (4) aprobar la ingesta nueva (≈ USD 0,0004 como máximo).


## 8. Corrección de trazabilidad (AC12) — antes de la campaña real

**SHA anterior:** `fa5c84ee9f11bad8ac071f7cf6d3e12e0de1cfaa`. **Consumo acumulado: USD 0,00** (0 ingestas, 0 ejecuciones reales, exportación Logfire apagada durante todo el trabajo).

### 8.1 Defecto y causa raíz
Al preparar la campaña se comprobó que los cinco spans `graph.node` no formarían una traza: salían como **cinco trazas distintas**, sin span HTTP. **Causa raíz:** `logfire.instrument_fastapi(app)` se llamaba dentro del `lifespan`; con ASGI la pila de middleware ya está construida cuando arranca el `lifespan`, así que el middleware de OpenTelemetry no se aplica y no existe span HTTP; además los spans de nodo no tenían un padre común. Las pruebas offline previas comprobaban nombres, orden y atributos, no la jerarquía (hueco de prueba).
**Reproducción conservada:** sonda aislada (misma estructura: `lifespan` que configura e instrumenta; una ruta con un span interno) → `200`, un único span `child` **sin padre** y ningún span HTTP. Además, las nuevas pruebas TRACE ejecutadas con las versiones defectuosas: sin `graph.run` → **6 fallos** (TRACE-01, 02, 04, 05, 06, 09); con la instrumentación otra vez en el `lifespan` (`app/main.py` anterior, arranque por el protocolo ASGI real) → **3 fallos** (TRACE-01, 04, 06). Con la corrección: **11 pasan**.

### 8.2 Correcciones (autorizadas C01–C03)
- **C01** `LangGraphEstimationEngine.run`: span padre `graph.run` abierto durante todo `await ainvoke` (atributos: motor, versión, thread ID, request ID, estado final, duración, `failure_kind`; sin contenido). La excepción se captura dentro del span y se re-lanza fuera (no se registra su mensaje; cancelación incluida). Un acierto de caché no llega al motor, así que no crea `graph.run` ni hilo.
- **C02** `app/main.py` + `app/foundation/observability.py`: Logfire se configura y FastAPI se instrumenta **al crear la aplicación** (solo con `LANGGRAPH_ORCHESTRATION_ENABLED`), antes de que se construya el middleware; el pool y el grafo siguen abriéndose en el `lifespan`. `configure_observability` es idempotente (sin instrumentación duplicada) y mantiene `RedactExceptionsProcessor` como primer procesador. Se añadió `EXTRA_SPAN_PROCESSORS` como costura de prueba (vacía en producción).
- **C03** `tests/test_trace_correlation_s13.py` + `tests/_trace_probe.py`: la **aplicación real** (`app.main.app`), el ciclo de vida ASGI real (pool y checkpointer reales sobre el PostgreSQL de pruebas), el endpoint real `POST /v1/estimate/from-transcript`, proveedores falsos y un exportador local en memoria. La jerarquía se comprueba con los `span_id`/`parent_span_id` reales.
- Documentación: requisito «Correlación de la traza con la petición» en el spec (aclara AC12 sin ampliar su alcance), diagrama de spans en `ARCHITECTURE.md`.

### 8.3 Matriz TRACE-01–TRACE-10 (offline)
| ID | Prueba | Resultado |
|---|---|---|
| TRACE-01 | `test_trace01_there_is_an_http_span` | PASS |
| TRACE-02 | `test_trace02_exactly_one_graph_run_per_effective_execution` (5 ejecuciones efectivas → 5 `graph.run` y 5 threads distintos) | PASS |
| TRACE-03 | `test_trace03_five_explicit_node_spans_in_a_complete_run` (los spans automáticos no cuentan) | PASS |
| TRACE-04 | `test_trace04_all_share_one_trace_id` (HTTP, `graph.run`, 5 nodos) | PASS |
| TRACE-05 | `test_trace05_nodes_are_children_of_graph_run_by_span_id` | PASS |
| TRACE-06 | `test_trace06_graph_run_descends_from_the_http_span` (cadena de padres reales) | PASS |
| TRACE-07 | `test_trace07_independent_requests_do_not_mix` | PASS |
| TRACE-08 | `test_trace08_a_cache_hit_creates_no_execution` (la segunda petición idempotente no crea `graph.*` ni hilo) | PASS |
| TRACE-09 | `test_trace09_errors_and_cancellations_expose_nothing_sensitive` (502 y cancelación: solo `failure_kind`, sin eventos de excepción, sin secretos) | PASS |
| TRACE-10 | `test_trace10_disabled_export_sends_nothing_even_with_a_token` (`send_to_logfire=False` con token presente) | PASS |

Evidencia offline saneada de una petición (identificadores reales de la prueba, truncados):
```
HTTP   POST /v1/estimate/from-transcript trace 01a24bd9… span 18e235e4… parent None
RUN    graph.run trace 01a24bd9… span 54c2fc6a… parent 18e235e4… {'engine': 'langgraph', 'engine_version': 's13-v1', 'graph_status': 'validated'}
NODE   extract_requirements       trace 01a24bd9… span 28f24200… parent 54c2fc6a… ok
NODE   classify_components        trace 01a24bd9… span d18bf984… parent 54c2fc6a… ok
NODE   search_budgets             trace 01a24bd9… span f330e5d7… parent 54c2fc6a… ok
NODE   generate_estimate          trace 01a24bd9… span ede13c62… parent 54c2fc6a… ok
NODE   validate_and_consolidate   trace 01a24bd9… span 9455ca57… parent 54c2fc6a… ok
```
Es evidencia **offline** (exportador en memoria); **no** sustituye a la traza real en Logfire (AC12 sigue PENDING).

### 8.4 Regresión
`api-test` completo: **3034 passed, 8 skipped** (los 8 históricos); `api-lint` limpio; `openspec validate --all --strict` y `git diff --check` limpios. Limitación: la prueba TRACE usa un exportador en memoria; la correlación en el servicio real depende de la configuración de Logfire y se verifica en la campaña.


## 9. Campaña real — ejecución 1 (2026-12-06, UTC) y parada por fuga de privacidad

**Resultado: la campaña se detuvo tras la primera ejecución real.** La verificación de privacidad de la telemetría detectó una fuga (ver 9.4); según las condiciones de parada se deshabilitó la exportación y se detuvo el servicio a las 14:58:42 UTC. No se hizo la segunda ejecución ni se corrigió código. Ejecuciones reales del endpoint: **1 de 2**. Ingestas: **1**.

### 9.1 Ingesta (única, facturable)
`data/budgets_sample.json` (SHA-256 `64c2a2372a3cf30c55fcc8d7aaf04c73b9caea64dcb474348eeb6d5253970392`): 15 presupuestos → **52 chunks `budget_component`**, 15 documentos `historical_budget`, 1 536 dimensiones, 0 `historical_task`/transcripciones; `text-embedding-3-small`; 15 llamadas a embeddings, **4 126 tokens medidos** (≈ USD 0,0000825 a USD 0,02/M). Comando: `docker compose -p s13-campaign … exec -T estimador-cag python scripts/ingest_corpus.py --api http://127.0.0.1:8000`.

### 9.2 Ejecución HTTP (transcripción `c02_academic_complex.txt`, SHA-256 `cc8cd536…303c35`)
`POST /v1/estimate/from-transcript` sin `idempotency_key` → **HTTP 200** en 26,5 s (request ID `s13-campaign-run1`). El router eligió `strategy=agent` (sin forzarlo) y el motor fue `langgraph` (thread `860c576a-50e0-465e-a87b-f65599784bef`, `cache_hit=False`, modelo efectivo `gpt-5-mini-2025-08-07`, `store=False` explícito, `LLM_RETRIES=0`). Estado interno: **`needs_review`**; respuesta con el contrato vigente (`confidence=low`, `total_engineer_days=45,9` = subtotal conocido, no total).
Resultado semántico (honesto, **no** certificación): 4 componentes detectados por el router (backend/API, integración SAP ERP, app móvil de repartidores, analítica/dashboards); **2 con referencias** (backend 24,4 d con 3 referencias; analítica 21,5 d con 3) y **2 sin presupuesto** (SAP y móvil: esfuerzo desconocido, no cero; el selector descartó todas las referencias recuperadas por no ser pertinentes). Búsquedas por componente: 5, 0, 3 y 3 resultados. Cobertura histórica insuficiente para SAP y móvil: el éxito de la orquestación no implica calidad de estimación ni suficiencia de evidencia.

### 9.3 PostgreSQL (solo recuentos y metadatos)
Hilo `860c576a…`: **7 checkpoints** (pasos −1…5; 1 `input`, 6 `loop`), **16 escrituras**, claves de metadatos `parents/source/step`; estado final recuperable: `status=needs_review`, resumen de requisitos presente, 4 componentes, **11 coincidencias (11 con procedencia)**, 6 referencias seleccionadas (3/0/0/3), 0 errores, 2 tareas con base y 2 sin ella, 6 citas. Un solo hilo en la base.

### 9.4 Telemetría real y **fuga detectada**
Con `LOGFIRE_EXPORT_ENABLED=true` y el token existente (sin errores de exportación en el log), la jerarquía real, capturada también en un sumidero OTLP local, fue: `POST /v1/estimate/from-transcript` (span `9167bbe8…`) ▸ `graph.run` (`4872d738…`) ▸ cinco `graph.node` (`extract_requirements`, `classify_components`, `search_budgets` 4 200 ms, `generate_estimate` 7 481 ms, `validate_and_consolidate`), **Trace ID `01a24bdbbea922ef3529cb3f08f7eb7f`**, todos hijos de `graph.run` (comprobado por `parent_id`). Copia saneada: `.verification/s13/real-run1-trace.sanitized.json` (ignorada por Git).
**FUGA:** el span HTTP de FastAPI lleva el atributo `fastapi.arguments.values` con **el cuerpo de la petición completo (la transcripción)**, que se exportó a Logfire. El resto del análisis (credenciales, cabeceras, prompts, respuestas, texto de referencias, mensajes de excepción) salió limpio. **Causa:** `instrument_fastapi` registra por defecto los argumentos validados del endpoint; no se había configurado `request_attributes_mapper`. **Laguna de pruebas:** TRACE-09 y la sonda de observabilidad no comprobaban `fastapi.arguments.*` en el span HTTP de la aplicación real (reproducido offline después con la sonda TRACE: el atributo contiene el texto de la petición). Datos afectados: la transcripción **académica aprobada** (corpus sintético), en el proyecto Logfire `master-ai-engineering` del propietario, retención 30 días. **No se borró nada externo** (requiere autorización del propietario; el token es de escritura). Propuesta de corrección (pendiente de autorización): `instrument_fastapi(app, request_attributes_mapper=…)` que elimine `values`/`errors`, más una prueba que falle si el span HTTP contiene el cuerpo.

### 9.5 Consumo (heurístico, calculado desde los tokens medidos; no es facturación del proveedor)
| Etapa | Llamadas | Modelo | Tokens ent./sal. | Costo Standard (0,25/2,00) | Costo conservador (0,45/3,60) |
|---|---|---|---|---|---|
| Ingesta | 15 (embeddings) | text-embedding-3-small | 4 126 | 0,0000825 | 0,0000825 |
| Clasificación | 1 | gpt-5-mini-2025-08-07 | 1 628 / 1 435 | 0,003277 | 0,005899 |
| Embeddings de consulta | 4 | text-embedding-3-small | no medidos (≈ 400 est.) | ≈ 0,000008 | ≈ 0,000008 |
| Selección | 1 | gpt-5-mini-2025-08-07 | 1 286 / 731 | 0,001784 | 0,003210 |
| Juez / validación | 0 (gate apagado) | – | – | 0 | 0 |
| **Total acumulado** | | | | **≈ 0,0051** | **≈ 0,0092** |
Presupuesto autorizado USD 0,50 → saldo estimado ≈ USD 0,49. Cache hits: 0; reintentos: 0 (`LLM_RETRIES=0`). El nivel de servicio efectivo no aparece en los metadatos registrados (se envió Standard por omisión). Consumo desconocido: los tokens de los 4 embeddings de consulta (acotado).

### 9.6 Estado de la matriz tras la campaña
| ID | Estado | Nota |
|---|---|---|
| AC12 | **PENDING** | Jerarquía real verificada en el sumidero local; **falta verificar en el dashboard de Logfire** (token de escritura: no se puede consultar) y la traza exportada contiene la fuga de 9.4 |
| AC13 | **FAIL** (antes PASS) | La telemetría real exportó el cuerpo de la petición (transcripción); se registra sin ocultarlo |
| AC14 | **PENDING (revisión del propietario)** | Evidencia técnica obtenida (proveedor real, corpus indexado, endpoint, ruta compleja automática, grafo, checkpoints, consumo); no se declara PASS mientras exista la fuga de privacidad que contradice un requisito vigente |
| AC01–AC11, AC15 | PASS (sin cambios) | La regresión offline no se alteró |

### 9.7 Estado operativo
Servicios `s13-campaign` detenidos con `stop` (volúmenes `s13-campaign_postgres_data` y `s13-campaign_redis_data` preservados, con el corpus y el hilo de checkpoints); exportación Logfire deshabilitada en el entorno de campaña; ningún proceso activo de campaña; `estimador-cag/.env` no se modificó (`LANGGRAPH_ORCHESTRATION_ENABLED=false`, `LOGFIRE_EXPORT_ENABLED=false`); imagen `estimador-cag:s13-campaign` aparte de `estimador-cag:latest`.


## 10. Remediación de la fuga de privacidad (sobre `5c13612`)

**Incidente:** en la primera ejecución real (Trace ID `01a24bdbbea922ef3529cb3f08f7eb7f`, 2026-12-06) el span HTTP exportó `fastapi.arguments.values` con la transcripción académica completa (§9.4). **Causa raíz:** `instrument_fastapi` registra por defecto los argumentos validados y los errores de validación como atributos del span; no se había configurado `request_attributes_mapper`, y ninguna prueba buscaba datos de la petición en todo el contenido exportado. El resultado original de AC13 (FAIL) y la fuga **se conservan como historial**.

**Decisión del propietario sobre la primera traza (2026-12-06):** la transcripción exportada contiene exclusivamente datos académicos (sin información personal, comercial, confidencial ni datos reales de terceros). Se autoriza **conservar la traza hasta su expiración natural** (plan Personal, retención de 30 días: exportada el 6-dic-2026, expiración estimada 5-ene-2027). No se solicita su eliminación anticipada, ni cambio de plan, ni eliminar el proyecto. **Esta decisión no es una excepción al requisito de privacidad ni convierte AC13 en PASS.**

**Corrección (`app/foundation/observability.py`):**
- `safe_request_attributes_mapper` devuelve `{}` (descarta `values` y `errors`; no muta lo recibido) y se pasa a `instrument_fastapi` junto a `capture_headers=False`. Verificado con Logfire 4.41.0 (`FastAPIInstrumentation.solve_dependencies`: un resultado vacío del mapper no registra atributos).
- `RedactSpanProcessor` (antes `RedactExceptionsProcessor`, alias conservado; siempre el primer procesador): además de redactar excepciones, elimina la cadena de consulta y el fragmento de los atributos de URL (`http.url`, `http.target`, `url.full`…), descarta `url.query` y limpia el mensaje de los spans HTTP (`METHOD path  nombre='valor'`, que Logfire construye antes de los procesadores). Limitación: escribe atributos privados de `ReadableSpan` (`_events`, `_status`, `_attributes`); hay pruebas de regresión.
- Conservado: instrumentación temprana, span HTTP, `graph.run`, cinco spans de nodo, propagación de contexto, thread/request ID, ciclo de vida de recursos, exportación apagada por defecto.

**Pruebas (`tests/test_privacy_s13.py`, `tests/_priv_probe.py`):** la aplicación real (lifespan ASGI real, endpoint real, proveedores falsos), 14 canarios sintéticos únicos (nunca la transcripción real), buscados en **todos** los spans finalizados (`to_json()` completo: atributos, eventos, estado, recurso) y en la **carga OTLP serializada** recibida por un sumidero local (segundo exportador habilitado con `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT`, registrado tras el redactor). Exportación a Logfire apagada, cero llamadas facturables.
| ID | Cobertura | Corregida | Código anterior (`aee46dc`) |
|---|---|---|---|
| PRIV-01 | transcripción en petición válida | PASS | FAIL |
| PRIV-02 | petición inválida y 422 (valor inválido con canario) | PASS | FAIL |
| PRIV-03 | errores de validación | PASS | FAIL |
| PRIV-04 | cabeceras y credenciales (Authorization, Cookie, X-API-Key, cabecera propia) | PASS | PASS |
| PRIV-05 | consulta de URL (propia y de httpx) y credenciales en URL | PASS | FAIL |
| PRIV-06 | prompts, respuesta del proveedor y excepción del proveedor | PASS | PASS |
| PRIV-07 | texto de referencias | PASS | PASS |
| PRIV-08 | parámetros SQL (psycopg y asyncpg) y excepciones | PASS | PASS |
| PRIV-09 | todos los atributos/mensajes/eventos/estados de todos los spans | PASS | FAIL |
| PRIV-10 | carga OTLP serializada | PASS | FAIL |
Además: `test_endpoint_arguments_are_not_recorded_but_safe_information_remains` (sin `fastapi.arguments.*`, con método, ruta y estado), y pruebas unitarias del mapper y de la limpieza de URLs/mensajes en `test_observability_s13.py`. Corregido: **12 pasan**; con el código anterior fallan **7**. TRACE-01–10 siguen pasando (11 pruebas).
**Regresión:** `api-test` **3048 passed, 8 skipped** (los 8 históricos), `api-lint` limpio, `openspec validate --all --strict` y `git diff --check` limpios; `test_s12_campaign.py:1271` sigue siendo la deuda preexistente acreditada.

**Inventario de datos locales con la transcripción (sin imprimir contenido):** `…/scratchpad/campaign/otel/spans.jsonl` (600, 223 KB; atributo `fastapi.arguments.values` del span HTTP de la ejecución 1), directorio `campaign/` (700) y `campaign/otel/` (700); los volúmenes Docker `s13-campaign_postgres_data` (≈ 49 MB; el estado de los checkpoints incluye la transcripción de entrada) y `s13-campaign_redis_data` (la caché de respuestas del generador puede guardar prompts). `campaign.env` (600) contiene solo una clave local de acceso. Todos fuera del repositorio. **No se ha eliminado nada ni se afirma que los datos originales se hayan borrado**; se propone una política de eliminación específica (borrar `spans.jsonl`, y los hilos/claves de campaña al cerrar la revisión) para decidir aparte.


## 11. Campaña real — ejecución 2 (última autorizada), 2026-12-06 15:50 UTC, sobre `e5f0425`

**Gate previo superado:** rama `session-13/pre-work`, SHA `e5f04258d236485528ed078025dfda5c76550c21`, árbol limpio; imagen de campaña reconstruida aparte (`estimador-cag:s13-campaign`); stack `s13-campaign` sano y sin puertos publicados; **52 chunks `budget_component`** (15 documentos, 1 536 dim, índices HNSW `chunks_embedding_idx` y `chunks_embedding_halfvec_idx`), una única ingesta, 7 checkpoints del hilo de la ejecución 1 intactos; `gpt-5-mini` disponible (lo acreditó la propia llamada de negocio); cota conservadora de la ejecución ≈ USD 0,08 frente a un saldo ≈ 0,49. **Estrategia de caché:** `REDIS_URL` a la base lógica 1 (vacía), sin `FLUSH*` ni borrado de la base 0; `cache_hit=False` en las dos llamadas al proveedor y ninguna sirvió desde caché.

### 11.1 Ejecución
`POST /v1/estimate/from-transcript` (`c02_academic_complex.txt`, sin `idempotency_key`) → **HTTP 200**, 34,1 s, request ID `s13-campaign-run2`; el router eligió `agent` y el motor fue `langgraph` (thread **`e56f2172-0f46-40c0-9940-3172013bc7ac`**), `gpt-5-mini-2025-08-07`, `store=False`, `LLM_RETRIES=0`. Estado interno `needs_review`, `confidence=low`, subtotal conocido 24,4 d. Llamadas reales al proveedor: 2 de chat + 4 de embeddings (ninguna desde caché).

### 11.2 Comparación objetiva de ambas ejecuciones (misma transcripción, corpus y configuración; el resultado distinto se conserva sin elegir el mejor)
| | Ejecución 1 | Ejecución 2 |
|---|---|---|
| Thread / request | `860c576a…` / `s13-campaign-run1` | `e56f2172…` / `s13-campaign-run2` |
| HTTP, duración | 200, 26,5 s | 200, 34,1 s |
| Componentes detectados | 4 | 4 (nombres distintos: la clasificación no es determinista) |
| Con referencias / sin presupuesto | 2 / 2 (backend y analítica) | **1 / 3** (solo backend) |
| Resultados por búsqueda | 5, 0, 3, 3 | 5, 0, 2, 0 |
| Referencias seleccionadas / coincidencias | 6 / 11 | 3 / 7 |
| Subtotal conocido | 45,9 d | 24,4 d |
| Estado / confianza | `needs_review` / low | `needs_review` / low |
| Checkpoints / escrituras | 7 / 16 | 7 / 16 |
| Tokens clasificación (ent./sal.) | 1 628 / 1 435 | 1 628 / 1 603 |
| Tokens selección | 1 286 / 731 | 1 000 / 729 |
La variación entre ejecuciones (el selector descartó más referencias y la recuperación devolvió menos resultados en el componente de analítica) muestra que el resultado semántico **no es estable**; no se acredita calidad de estimación ni suficiencia de evidencia. El éxito de la orquestación (grafo, checkpoints, trazabilidad, privacidad) es independiente de la calidad semántica.

### 11.3 PostgreSQL (solo recuentos y metadatos)
Hilo `e56f2172…`: 7 checkpoints (pasos −1…5), 16 escrituras, metadatos `parents/source/step`, estado final recuperable (`needs_review`, 4 componentes, **7 coincidencias con procedencia**, 3 referencias seleccionadas, 0 errores, 1 tarea con base y 3 sin ella). Dos hilos en la base (ejecuciones 1 y 2), independientes.

### 11.4 Telemetría real (AC12) y privacidad del contenido exportado
- **Jerarquía real** (sumidero OTLP local, misma cadena de procesadores que el exportador de Logfire): **Trace ID `01a24c0c56b4071e2ab349ef59949520`**; HTTP `POST /v1/estimate/from-transcript` (span `1ab3464bd481e151`, 34 125 ms) ▸ `graph.run` (`40edc1de17d7be72`, padre = HTTP, 12 959 ms) ▸ cinco nodos con padre `graph.run` (comprobado por `parent_id`): `extract_requirements` (`c3a68443…`, ~0 ms), `classify_components` (`4f8d0e95…`, ~0 ms), `search_budgets` (`5f5e505b…`, 2 033 ms), `generate_estimate` (`7bc3f87c…`, 10 888 ms), `validate_and_consolidate` (`b7ea9d05…`, 1 ms); 63 spans automáticos en la misma traza. Atributos de nodo: componentes, referencias y estado. Copia saneada duradera: `.verification/s13/real-run2-trace.sanitized.json` (ignorada por Git).
- **Privacidad del contenido exportado** (79 spans del sumidero, todos los atributos y eventos): la transcripción real (68 fragmentos de 5 palabras sondeados), prompts, respuestas del proveedor, texto de referencias (68 fragmentos del corpus y marcadores), claves y token, cabeceras, `fastapi.arguments.*`, cuerpos, mensajes y trazas de excepción y parámetros SQL: **no aparece ninguno**. El span HTTP conserva `http.method`, `http.route`, `http.status_code` y `fastapi.route.name`; sin cadena de consulta.
- **Logfire real:** la exportación estuvo habilitada solo durante la ejecución (apagada después); el log no registra errores de exportación, pero **no puedo consultar la traza remota (token de escritura) y la ausencia de errores no confirma la recepción**. Enlace: no disponible (se desconoce la URL de la organización). **El propietario debe verificar visualmente en el dashboard del proyecto `master-ai-engineering` la traza `01a24c0c56b4071e2ab349ef59949520` (≈ 2026-12-06 15:50 UTC; caduca ≈ 2027-01-05).** La traza de la ejecución 1 (`01a24bdb…`, con la fuga) se conserva hasta su expiración natural por decisión del propietario.

### 11.5 Consumo acumulado (heurístico a partir de tokens medidos; no es facturación del proveedor)
| Etapa | Llamadas | Standard (USD) | Conservador (USD) |
|---|---|---|---|
| Ingesta (embeddings) | 15 | 0,0000825 | 0,0000825 |
| Ejecución 1: clasificación + selección | 2 | 0,00506 | 0,00911 |
| Ejecución 2: clasificación (1 628/1 603) | 1 | 0,00361 | 0,00650 |
| Ejecución 2: selección (1 000/729) | 1 | 0,00171 | 0,00307 |
| Embeddings de consulta (8 llamadas en total; tokens no medidos, ≈ 400 por ejecución) | 8 | ≈ 0,00002 | ≈ 0,00002 |
| Validación / juez | 0 | 0 | 0 |
| **Acumulado** | | **≈ 0,0105** | **≈ 0,0188** |
Presupuesto USD 0,50 → saldo ≈ 0,48. Ejecuciones reales del endpoint: **2 de 2 (agotadas)**; ingestas: 1. Cache hits: 0; reintentos: 0. Consumo desconocido: tokens de los embeddings de consulta (acotados).

### 11.6 Matriz tras la campaña (el FAIL histórico de AC13 se conserva)
| ID | Estado vigente | Historial / nota |
|---|---|---|
| AC12 | **PENDING** | Jerarquía y correlación reales verificadas localmente; falta la verificación visual del dashboard de Logfire (token de escritura) |
| AC13 | **PENDIENTE DE REVISIÓN (remediación acreditada offline y en el sumidero local)** | **Historial: FAIL en la ejecución 1** (la transcripción se exportó a Logfire). Remediación: PRIV-01–10 PASS y contenido real de la ejecución 2 limpio; no se pasa a PASS por la incertidumbre sobre el contenido recibido remotamente |
| AC14 | **PASS (orquestación)**, calidad semántica **no** acreditada | Proveedor real, corpus indexado, endpoint real, transcripción compleja aprobada, ruta compleja elegida por el router, grafo y cinco nodos reales, respuesta conforme al contrato, checkpoints reales, consumo registrado, evidencia correlacionada (2 ejecuciones); ambas `needs_review`/`low` con cobertura parcial |
| AC01–AC11, AC15 | PASS | Regresión: 3048 passed / 8 skipped (históricos), Ruff y OpenSpec limpios |

### 11.7 Estado operativo final
Exportación Logfire deshabilitada (`LOGFIRE_EXPORT_ENABLED=false` en el entorno de campaña; `estimador-cag/.env` sin cambios); servicios `s13-campaign` detenidos con `stop`, sumidero eliminado; volúmenes `s13-campaign_postgres_data` y `s13-campaign_redis_data` preservados (corpus y 2 hilos de checkpoints); sin procesos de campaña activos. Datos locales: `scratchpad/campaign/otel/spans.jsonl` (ejecución 1, **contiene la transcripción**, 600) y `otel2/spans.jsonl` (ejecución 2, saneado por el redactor, 700/600), `run*.out` (respuestas), todos fuera del repositorio; no se ha eliminado nada. Limitación: la clasificación no es determinista, el redactor usa atributos privados de OpenTelemetry y los embeddings de consulta no tienen consumo medido.


## 12. Aceptación del propietario y cierre (AI-05/AI-06/AI-07)

Fecha de cierre: 2026-12-06. El propietario revisó el informe de implementación mediante AI-05 y AI-06, **aceptó los niveles obligatorios 1 y 2** y autorizó el cierre (AI-07). Decisiones: **D11** nivel 3 pospuesto (no se implementan ramas condicionales, `flag_for_review`, HITL, reanudación ni otras capacidades opcionales; queda voluntariamente fuera del alcance); **D12** eliminar el archivo OTLP crudo local de la ejecución 1; **D13** eliminar los checkpoints de los dos hilos de campaña; **D14** limpiar el Redis del proyecto `s13-campaign`; **D15** conservar el corpus académico; **D16** sincronizar, archivar, publicar la rama y abrir el Pull Request (sin merge). Las trazas remotas de Logfire se conservan hasta su expiración natural (retención de 30 días; estimada el 2027-01-05).

### 12.1 Procedencia de la evidencia
- **Obtenida por herramientas de prueba** (en este repositorio): suites, sondas PRIV/TRACE, sumidero OTLP local, consultas de recuentos de PostgreSQL, registros de la aplicación, hashes.
- **Proporcionada por el propietario** (no reproducible desde el repositorio; sin capturas ni enlaces fabricados): la inspección en el dashboard de Logfire de la traza de la ejecución 2 (listado de spans y atributos del span HTTP, abajo).

### 12.2 Verificación remota de la traza (ejecución 2, Trace ID `01a24c0c56b4071e2ab349ef59949520`)
Listado confirmado por el propietario en Logfire: `POST /v1/estimate/from-transcript` — HTTP 200, 34,1 s; `graph.run` 13,0 s; `graph.node extract_requirements` 209 µs; `classify_components` 253 µs; `search_budgets` 2,03 s; `generate_estimate` 10,9 s; `validate_and_consolidate` 896 µs; la interfaz mostraba **68 spans** en la traza. La jerarquía padre-hijo (HTTP ▸ `graph.run` ▸ nodos) se acredita con los `parent_span_id` del sumidero local (§11.4). **AC12: PASS.**
**Atributos del span HTTP remoto** (según el propietario): `fastapi.arguments.end_timestamp`, `fastapi.arguments.start_timestamp`, `fastapi.endpoint_function.end_timestamp`, `fastapi.endpoint_function.start_timestamp`, `fastapi.route.name`, `fastapi.route.operation_id`, `http.flavor`, `http.host`, `http.method`, `http.route`, `http.scheme`, `http.server_name`, `http.status_code`, `http.target`, `http.url`, `http.user_agent`, `net.host.port`, `net.peer.ip`, `net.peer.port`. Confirmado: **ausencia** de `fastapi.arguments.values`, `fastapi.arguments.errors`, transcripción, cuerpo HTTP, credenciales y cabeceras sensibles y parámetros de consulta; se conservan los metadatos HTTP y temporales (`start_timestamp`/`end_timestamp` son metadatos temporales, no argumentos). Junto con PRIV-01–10, TRACE-01–10 y la inspección local del payload, queda **acreditada la remediación** para el alcance académico. **No** es una certificación general de seguridad para producción.

### 12.3 Reconciliación de recuentos de spans (solo con la evidencia local existente, sin llamadas nuevas)
| Cifra | Origen | Qué cuenta |
|---|---|---|
| 68 | Interfaz de Logfire (propietario) | spans de la traza `01a24c0c…` vistos en el dashboard |
| 69 | Sumidero local, mismo Trace ID | 1 HTTP + 1 `graph.run` + 5 `graph.node` + 62 automáticos (6 httpx, 21 psycopg, 35 asyncpg) |
| 63 | Informe anterior | **automáticos incluyendo el span HTTP** (62 de base de datos/httpx + 1 HTTP), sin `graph.*`: 63 + 6 = 69 |
| 79 → 81 | Sumidero local completo | los 69 de la traza + 10 → 12 spans de **otras 12 trazas** (peticiones `GET /health` y consultas de arranque/cierre del servicio); el recuento creció de 79 a 81 por las comprobaciones de salud posteriores al análisis |
Resuelto: 63, 69 y 79/81 corresponden a conjuntos distintos (con/sin spans `graph.*`, y traza concreta frente a todo el sumidero). **Discrepancia residual:** el dashboard muestra **1 span menos (68)** que el sumidero local (69) para la misma traza. No se pudo verificar la causa (la API de lectura de Logfire no está disponible con el token de escritura); no se afirma ninguna explicación. Ningún criterio depende de ese span: los cinco nodos, `graph.run` y el span HTTP están en la lista remota confirmada.

### 12.4 Matriz definitiva (revisión del propietario; el FAIL histórico de AC13 se conserva)
| ID | Resultado | Evidencia principal |
|---|---|---|
| S13-AC01…AC11, AC15 | **PASS** | §3, §4 y §8–§11: suites offline, PostgreSQL real, regresión 3048 passed / 8 skipped históricos; Go y React verdes |
| S13-AC12 | **PASS** | Trazas real y local (§11.4, §12.2): span HTTP, `graph.run`, cinco nodos, mismo Trace ID, verificación remota del propietario |
| S13-AC13 | **PASS — remediación acreditada** | **Historial: FAIL en la ejecución 1** (transcripción exportada en `fastapi.arguments.values`; exportación detenida a las 14:58:42 UTC); PRIV-01–10 (12 pruebas), contenido real de la ejecución 2 limpio y verificación remota del propietario |
| S13-AC14 | **PASS — orquestación** | Dos ejecuciones reales con el contrato vigente, checkpoints y consumo; **no** acredita calidad semántica ni suficiencia de evidencia: ambas `needs_review`, confianza baja, cobertura parcial |
Los subtotales conocidos (45,9 y 24,4 días-persona) no son la estimación total del proyecto. La variabilidad entre ejecuciones (2 frente a 1 de 4 componentes con referencias; nombres de componentes distintos) se conserva sin elegir la mejor.

### 12.5 Evidencia local conservada (hashes SHA-256; fuera de Git salvo indicación)
| Artefacto | SHA-256 | Tamaño |
|---|---|---|
| `data/budgets_sample.json` (corpus) | `64c2a2372a3cf30c55fcc8d7aaf04c73b9caea64dcb474348eeb6d5253970392` | 25 020 B |
| `data/complexity_router/transcripts/c02_academic_complex.txt` | `cc8cd536db246b2d5b189e746c990927c8c4d71abab2eee91fe2dc8ef5303c35` | 2 994 B |
| OTLP crudo de la ejecución 1 (`otel/spans.jsonl`, 600; **contiene la transcripción académica**) | `c12b358362dcdec7d0854ea72b6a68bb4340a27c348cd19a7ffe78e65cc5d4dc` | 223 084 B |
| OTLP saneado de la ejecución 2 (`otel2/spans.jsonl`) | `f584e204ca1158c2e91ba7aeb783194fd2cc716f064146e400900429d5441508` | 62 559 B |
| Traza saneada ejecución 1 (`.verification/s13/real-run1-trace.sanitized.json`) | `2a0a713528cf3f78d9e8f3fa7ae4b14e48533cb84fcdb434db8310f995be46a2` | 18 875 B |
| Traza saneada ejecución 2 (`.verification/s13/real-run2-trace.sanitized.json`) | `8576d95ae0128015b63642a3b15b749f2bd375476268be77541290fcd3970046` | 18 474 B |
| Respuestas de las ejecuciones 1 y 2 (`run1.out`, `run2.out`) | `b2856a36…618ca3`, `ea98961a…8d04c7` | 4 084 B, 3 912 B |
| Evidencia de PostgreSQL 1 y 2 | `30d67ddc…b1fa`, `c2f06cff…4b15` | 772 B, 653 B |
| Ingesta (salida y consumo) | `b8e885da…c0ea`, `0ae20fdf…ed03` | 878 B, 75 B |
Identificadores: ejecución 1 — Trace `01a24bdbbea922ef3529cb3f08f7eb7f`, thread `860c576a-50e0-465e-a87b-f65599784bef`, request `s13-campaign-run1`; ejecución 2 — Trace `01a24c0c56b4071e2ab349ef59949520`, thread `e56f2172-0f46-40c0-9940-3172013bc7ac`, request `s13-campaign-run2`. Configuración efectiva no sensible: ver §9.2 y §11 (gpt-5-mini-2025-08-07, text-embedding-3-small 1 536 dim., retrieval vectorial, top-k 5, umbral 0,6, sin reranker, gate apagado, `LLM_RETRIES=0`, `store=False`, tarifa conservadora 0,45/3,60 en el entorno de campaña). Resultados de pruebas: §10 y §4 (3048 passed / 8 skipped históricos; PRIV 12; TRACE 11; fallo histórico S12 reproducido en la línea base). **Esta evidencia no se repitió durante el cierre** (cero ejecuciones nuevas).

### 12.6 Consumo (sin cambios en el cierre)
Ingestas 1, ejecuciones reales 2, presupuesto USD 0,50; **Standard ≈ 0,0105 y conservador ≈ 0,0188** USD calculados a partir de tokens medidos (no es facturación del proveedor; los embeddings de consulta no tienen consumo medido); saldo conservador ≈ 0,4812; ejecuciones restantes autorizadas: 0. Durante el cierre: 0 llamadas facturables y 0 exportaciones externas.


## 13. Archivado y limpieza dirigida (D11–D16), 2026-12-06

### 13.1 Sincronización y archivado OpenSpec
Comando: `openspec archive session-13-langgraph-orchestration --yes` (el CLI canónico sincroniza los deltas con las especificaciones principales y archiva en un solo paso; no se usó `--skip-specs` ni `--no-validate`). Resultado: `+21 añadidos, 0 modificados, 0 eliminados` — `estimator/langgraph-orchestration` (nueva, 18 requisitos), `estimator/adaptive-estimation-flow` (+2: delegación opcional e identidad del motor en la caché) y `estimator/estimation-agent` (+1: alcance del agente manual frente a LangGraph). Comparación posterior (script sobre el texto de los requisitos): el texto de cada requisito del delta es idéntico en la especificación principal; los requisitos anteriores se conservan (en `estimation-agent` el CLI solo normalizó dos líneas en blanco); `después = antes + delta` en las tres capacidades; sin duplicados. Se sustituyó el `Purpose` placeholder de la nueva especificación principal por su descripción real. Ruta archivada: `openspec/changes/archive/2026-12-06-session-13-langgraph-orchestration/` (`.openspec.yaml`, `proposal.md`, `design.md`, `tasks.md` 21/21, `specs/` y este `verification.md`). Cambios activos restantes: ninguno. `openspec validate --all --strict`: **69 passed, 0 failed** (el recuento se mantuvo en 69 por coincidencia: −1 cambio, +1 especificación). Sin referencias activas al cambio archivado fuera del archivo.

### 13.2 D13 — checkpoints (PostgreSQL aislado de `s13-campaign`, base `estimator`)
Operación oficial del checkpointer instalado, `AsyncPostgresSaver.adelete_thread(thread_id)` (borra `checkpoints`, `checkpoint_blobs` y `checkpoint_writes` de ese hilo), aplicada solo a los dos hilos autorizados (`860c576a-50e0-465e-a87b-f65599784bef`, `e56f2172-0f46-40c0-9940-3172013bc7ac`) con un script de precondición (aborta si existiera algún hilo ajeno). Antes: `checkpoints` 7 + 7, `checkpoint_writes` 16 + 16, `checkpoint_blobs` 10 + 10, sin hilos ajenos. Después: **0 filas** en las tres tablas (sin huérfanos). Preservado: 15 documentos, 52 chunks `budget_component` (52 chunks en total), `checkpoint_migrations` (10), tablas y esquema, índices `chunks_embedding_idx` y `chunks_embedding_halfvec_idx`, volumen `s13-campaign_postgres_data`. Es un borrado lógico: no se afirma el borrado físico irreversible de páginas, WAL ni copias; no se hizo `VACUUM`, truncado, `DROP` ni reinicialización del esquema.

### 13.3 D14 — Redis del proyecto `s13-campaign`
Instancia dedicada (`s13-campaign-redis-1`, volumen `s13-campaign_redis_data`; la ejecución 1 usó la base lógica 0 y la 2 la base 1). Recuento antes de limpiar: **0 claves en las 16 bases lógicas**; claves eliminadas: **0** (ninguna existía: la caché de respuestas no sobrevivió a los reinicios del servicio); restantes atribuibles a S13: 0. No se ejecutó `FLUSHALL`, `FLUSHDB` ni ninguna operación sobre otros Redis.

### 13.4 D12 — archivo OTLP crudo de la ejecución 1
Eliminado **únicamente** `…/scratchpad/campaign/otel/spans.jsonl` (ruta absoluta fuera del repositorio; 223 084 B; modo 600; mtime 2026-12-06 14:58:37; SHA-256 `c12b358362dcdec7d0854ea72b6a68bb4340a27c348cd19a7ffe78e65cc5d4dc`, comprobado idéntico al registrado antes de borrar; sin contenedores ni procesos escribiendo en él). Después: el archivo ya no existe; el directorio `otel/` (vacío) y el resto de archivos (incluido `otel2/spans.jsonl`, saneado) se conservan; las trazas saneadas de `.verification/s13/` mantienen sus hashes (`2a0a7135…`, `8576d95a…`). Es un borrado lógico del sistema de archivos, no un borrado físico irreversible. **Las dos trazas remotas de Logfire se conservan hasta su expiración natural** (retención de 30 días; estimada 2027-01-05); no se eliminó ningún registro externo, ni se cambió el plan ni el proyecto.

### 13.5 D15 y estado operativo
Corpus académico conservado (15 documentos, 52 chunks `budget_component`, `text-embedding-3-small`, 1 536 dimensiones, índices HNSW). Condiciones de reutilización: mismo modelo y dimensión de embeddings, no mezclarlo con `historical_task`, no re-ingerir ni regenerar embeddings sin autorización, y sembrar los checkpoints desde cero (los hilos de campaña ya no existen). Servicios `s13-campaign` detenidos con `stop` (volúmenes preservados; no se usó `down -v`, `prune` ni `system prune`); el servicio de IA no se arrancó durante la limpieza (solo PostgreSQL, Redis y un contenedor efímero para el borrado por hilo); `LOGFIRE_EXPORT_ENABLED=false` y `LANGGRAPH_ORCHESTRATION_ENABLED=false` en el entorno habitual (`estimador-cag/.env` sin modificar); credenciales sin tocar. Durante el cierre: 0 llamadas facturables y 0 exportaciones externas.
