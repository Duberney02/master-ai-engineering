# Design

## Context

Evidencia de la inspección (rama `session-12/pre-work`, base `c00b618`). Rutas relativas a `estimador-cag/app/` salvo indicación.

### Call graph de los flujos de estimación

| Flujo | React (`estimator-web-react/src/`) | Go (`estimator-web-go/internal/`) | Python | Generación y datos |
|---|---|---|---|---|
| **A. Conversación (flujo principal)** | `NewEstimationPage` → `createSessionEstimation` (`api/estimatorApi.ts`): multipart `transcript`, adjuntos, `project_type`, `detail_level`, `output_format`, `reference_projects`, `tier` | `web/api.go::apiTurn` → `estimatorai.PublicClient.Turn` (plazo largo); valida respuesta con `validTurnResponse` (`estimatorai/contracts.go`) | `POST /api/v1/sessions/{id}/estimate` (`api/sessions.py::estimate_in_session`) → `SessionEstimationService.estimate/draft/commit` (`domain/session_estimation.py`) | Chat Completions con historial, metadatos, audiencia y compresión; **sin recuperación**; `history.save` en PostgreSQL de IA |
| **B. Estimación tipada** | `createEstimation` existe, **ninguna página la usa** | `apiEstimate` / `apiEstimateStream` → `Estimate` / `stream` | `POST /api/v1/estimate[/stream]` (`api/project_estimations.py`) → `EstimationPipeline.run` (`domain/pipeline.py`) | Guardrails S4 → caché exacta → caché semántica → generación con ejemplos CAG → validación → `history.save` |
| **C. Transcripción en streaming** | — (sin uso en React) | `apiTranscriptionStream` → `StreamTranscription` | `POST /api/v1/transcription/estimate/stream` (`api/estimations.py`) | Texto Markdown por *tokens*, sin recuperación |
| **D. RAG S9–S11** | **ninguna** | **ninguna** (el Chunking Lab usa `/api/v1/rag/chunking-comparisons`, que es otra cosa) | `POST /v1/estimate/from-transcript` y `/v1/estimate/stages/*` (`api/estimate.py`, `estimate_stages.py`) → `GroundedEstimator` | Reformulación → `ChunkRetriever` (híbrido, rerank) → aumentación → generación → citas → gate; `Estimate` en jornadas |

Capacidades S9–S11 alcanzables hoy desde React: **ninguna** de recuperación, citas, gate, aumentación ni síntesis. Solo los
ajustes del modelo primario y el Chunking Lab (administrativo, denegado por defecto) tocan el RAG de ingesta.

### Comparación de contratos

| | `EstimationResult` (A, B) | `Estimate` (D) |
|---|---|---|
| Unidad | EUR y semanas | jornadas-ingeniero (horas/8) |
| Estructura | `summary`, `confidence_pct`, `phases[{name, description, duration_weeks>0, cost_eur≥0}]`, totales | `modules[].tasks[]` con `grounded`, `sources` (cita + evidencia literal), `confidence` (`high/medium/low/insufficient`), `assumptions` |
| Abstención | `confidence_pct < 30` + prefijo `Out of scope:` + fase placeholder (`domain/validation.py`) | `confidence="insufficient"` sin cifras (`validation.check_coherence`) |
| Entrada | `description`, opciones, `reference_projects` | `transcript` (100–50 000 car.), `idempotency_key` |
| Validación en Go | estricta en campos conocidos; **los campos extra se aceptan** (`contracts.go::object`) | no aplica (Go no lo llama) |
| Caché | exacta + semántica (`generation/cag/`), solo en B; A no cachea | solo idempotencia por clave del cliente |
| Cancelación | `api/disconnect.py::complete_while_connected` (A, B); generador SSE (B) | no la usa |
| Errores | 400 guardrails, 422, 502 «LLM returned an invalid estimation» | 502 genérico |

Otros hechos: el corpus indexado registra **horas** (`Budget`/`BudgetComponent.estimated_hours`) y la moneda solo existe en
la ingesta cruda (`data/seed/budgets/*.json`: `currency`, `total_amount`, `phases`), no en los chunks. Los prompts
`v3` (versión por defecto, `DEFAULT_PROMPT_VERSION`) y `v4` piden «tarifa media de 60 EUR por hora y un equipo razonable»
(`foundation/prompts/estimation/{v3,v4}/system.j2`): es una instrucción al modelo, no un parámetro del código (ver DP-11). `SessionEstimationService.draft` acepta `feedback`
(usado solo por el Actor–Crítico–Boss, no expuesto por Go). El SDK `openai` instalado incluye Responses; el repo solo usa Chat
Completions. `tests/test_layer_dependencies.py` impide a `generation/agentic` importar `generation/rag`.

### Material académico y corpus

`calculate_estimate_skeleton.py` trabaja en horas (mediana, +0,15, vacío → `unbudgeted`); el stub tiene la forma
`{id, content_preview, sector, budget_id, estimated_hours, distance}`.

**Inventario del corpus (grupo 1, Fase 2).** Es un inventario de **datos versionados**, no una evaluación semántica del
retrieval. No existe en este host ningún corpus indexado del proyecto (el único volumen PostgreSQL es el del homelab, que no se
toca; la pila del proyecto no está levantada), y indexar exige embeddings (facturables). Se inspeccionaron las fuentes que
alimentan los dos `chunk_type`: `budget_component` (`data/budgets_sample.json`, 15 presupuestos y 52 componentes, más 3 casos de
`budgets_stress_cases.json`) e `historical_task` (corpus sintético determinista de `scripts/build_task_corpus.py`, 60 proyectos y
1 543 tareas, generado offline, no versionado). Todos los componentes y tareas tienen `estimated_hours` (componentes 50–240 h en el
muestreo normal; tareas 12–64 h). No hay moneda en ninguno de los dos.

| Componente académico | `budget_component` | `historical_task` | Horas utilizables | Evidencia (ids sintéticos) | Limitación |
|---|---|---|---|---|---|
| Backend | Sí: ~35 de 52 son servicios/API (p. ej. `BUD-2024-001/AUTH-001` 120 h, `TXN-003` 140 h, `BUD-2024-005/CATALOG-001` 150 h) | Sí: 288 tareas léxicas en 59 de 60 proyectos (`OAuth provider / API keys`, `Public REST/GraphQL API`) | Sí | `AUTH-001`, `TXN-003`, `CATALOG-001`, `CART-002`, `GATE-001` | «Backend» es una categoría amplia: el solape léxico no demuestra relevancia semántica |
| SAP integration | **No** (0 componentes; `BUD-2025-101/MONO-001` es descomposición de un ERP genérico, 1 400 h, caso de estrés, no SAP) | **No** (0 tareas SAP/ERP/IDoc/BAPI) | No | solo texto sin horas: `DOC-SAP-INTEGRATION` (documentación técnica) y una transcripción | Sin referencias históricas con horas: `unbudgeted` |
| Mobile application | **No** firme: ningún componente de aplicación móvil; `STORE-004` (Storefront PWA, 60 h) es web y `NOTIF-004` (push y correo, 60 h) es solo notificaciones | **Débil**: 33 tareas léxicas (29 `Push notifications`, 4 `Driver mobile app integration`) | Parcial (no equivalen a una aplicación móvil) | `BUD-2024-005/STORE-004`, `BUD-2024-001/NOTIF-004` | No se acepta como cobertura de «aplicación móvil»: `unbudgeted` |
| Analytics | Sí, 5 componentes (`REPORT-004` 60 h, `DASH-004` 60 h, `CARE-003` 150 h, `SCADA-003` 130 h, `KPI-004` 50 h) | Sí: 241 tareas léxicas en los 60 proyectos (`BI dashboards`, `ETL / data sync job`) | Sí | `REPORT-004`, `DASH-004`, `CARE-003`, `SCADA-003`, `KPI-004` | Cinco componentes de nivel «cuadro de mandos/informe»; no hay plataforma analítica completa |

Cobertura firme sobre los cuatro componentes de la transcripción compleja: **2 de 4** (backend y analytics); mobile es débil y
SAP no existe. El criterio provisional de tres de cuatro **no se cumple** con las fuentes versionadas.
## Goals / Non-Goals

**Goals**: que el router y las dos estrategias sean usables desde el flujo principal sin tocar Go ni React; enrutar por
complejidad; cifras verificables; controles S9–S11 intactos; contratos, persistencia, cachés, errores y cancelación compatibles.

**Non-Goals**: cambios en Go o React; rutas Go nuevas; selector manual de estrategia; duplicar el RAG; multiproveedor;
autenticación; caché del agente; conversión monetaria con tarifas por proveedor; `validate_estimate` como tool; cambiar umbrales
de S11.

## Decisions

### DP-01. Integración con el flujo principal — alternativas

| Alt. | Descripción | Impacto Go/React | Veredicto |
|---|---|---|---|
| **A** | Dejar el agente solo en `from-transcript` | Ninguno | **Descartada**: inaccesible para el flujo principal |
| **B** | **Delegación interna en Python** desde los tres puntos de entrada hacia un conductor común + proyección `Estimate → EstimationResult` | **Ninguno** (contratos intactos) | **Recomendada** |
| **C** | Nueva ruta Go `POST /api/v1/estimate/adaptive` (+ cliente React) hacia `from-transcript` | Handler, cliente `estimatorai`, validador de `Estimate`, UI para jornadas/citas | Descartada para S12; cambia lógica de Go y frontend, exige aprobación expresa |
| **D** | Ruta Go que mantiene `EstimationResult` pero llama a un endpoint Python nuevo | Handler + cliente + validador | Solo si B resultara inviable; sin ventajas sobre B |

**Solución B** (adaptaciones mínimas, solo en `estimador-cag`):

1. `domain/adaptive_estimation.py` — `AdaptiveEstimator.run(transcript, *, options) → AdaptiveRun{estimate, strategy,
   completions, trace?, gate_report?}`: idempotencia (solo si hay clave) → clasificador → `GroundedEstimator._run` (`rag`) o
   `EstimationAgent` (`agent`) → controles de calidad. `GroundedEstimator` no se duplica ni se modifica en su lógica.
2. `domain/estimate_projection.py` — función pura `project(estimate) → EstimationResult`.
3. **`from-transcript`** (`api/estimate.py`) pasa de `GroundedEstimator` al conductor y devuelve la `Estimate` nativa. Sin
   cambios de contrato.
4. **`EstimationPipeline.run`** (B): tras los guardrails y los fallos de caché, si la entrada es elegible, `_generate_adaptive`
   sustituye a `_generate_validated`; el resultado proyectado pasa por `validate_result`/`apply_out_of_scope_filter`; las cachés,
   `history.save` y `PipelineOutcome` siguen igual (campo interno aditivo `strategy`).
5. **`SessionEstimationService.draft`** (A), invocado desde `estimate` con `allow_adaptive=True` (implementado en el grupo 8; Actor–Crítico–Boss lo llama sin la bandera y conserva CAG): con la entrada elegible y **sin feedback del crítico**, usa el conductor; `Draft.text` es
   el JSON del `EstimationResult` (lo mismo que hoy guarda el historial). `commit` (metadatos, audiencia, compresión) no cambia.
6. **Elegibilidad** (función pura, declarada y registrada): `100 ≤ len(descripción) ≤ 50 000` (rango de `EstimateRequest`), sin
   `reference_projects`, sin `feedback` del crítico, con `detail_level`/`output_format`/`tier` predeterminados y, en sesiones, **primer turno** (sin historial: la estrategia RAG/agente no
   usa memoria conversacional). Lo demás sigue por el camino CAG actual (`strategy=legacy_cag`). Esto no es un fallback de
   la estrategia ni un selector: es el alcance del contrato RAG.
7. **Interruptor de despliegue** `ADAPTIVE_ESTIMATION_ENABLED` (apagado por defecto): activa el conductor; **no** elige `rag`
   o `agent`. Motivo: reversibilidad, y que `store=True` solo se use donde esté autorizado (DP-07). Con él apagado el sistema se
   comporta exactamente como hoy.

**Pérdida funcional**: ver DP-13. Las solicitudes con `detail_level`, `output_format` o `tier` no predeterminados no son elegibles
(siguen por CAG); la memoria conversacional solo se pierde en el primer turno, donde no existe.

**Compatibilidad**

| Aspecto | B `/api/v1/estimate` | A sesiones | D `from-transcript` | SSE (B) |
|---|---|---|---|---|
| REST | mismo `EstimationResponse` | mismo `SessionEstimationResponse` | `Estimate` | — |
| SSE | `result`→`metadata`→`done` tras terminar; sin eventos intermedios (Nginx 615 s, Go 600 s cubren los 480 s del agente) | — | — | el generador existente; `transcription/stream` (tokens) intacto |
| Persistencia | `history.save(request, outcome)`; `outcome.model` = modelo de la estrategia; sin migración | ídem con `conversation_id` y metadatos | n/a | ídem |
| Idempotencia | n/a (no existe en B/A) | n/a | `IdempotencyStore` antes de clasificar | n/a |
| Caché | exacta y semántica **con espacio de claves propio** para entradas elegibles (`estimation:v3:` + ids de clasificador y agente en el digest, y el mismo identificador como `model` de la semántica), de modo que un resultado CAG no se sirva como adaptativo ni al revés | no cachea | solo idempotencia | = B |
| Cancelación | `complete_while_connected` cancela la tarea → `asyncio.CancelledError` hasta `responses.create`; sin persistencia parcial (`history.save` va después) | ídem | ídem | el generador se cancela al desconectar Go (prueba de `tests/test_stream_disconnect.py`) |
| Errores | `RagError`/fallo del agente → `HTTPException(502, "LLM returned an invalid estimation")`; guardrails → 400 antes de clasificar | ídem | 502 genérico | evento `error` 502 |

### DP-02. Clasificador y routing
`gpt-5-mini` (candidato) configurable, vía `generate_structured` (caché de completions y costes existentes), que devuelve
`ComplexityAssessment{independent_components, integrations, dependencies, needs_differentiated_retrieval, rationale}`.
**Decisión en Python**: `agent` si `independent_components ≥ 2` o `needs_differentiated_retrieval`; si no, `rag`. Es una
**hipótesis**: se valida con ≥ 12 casos etiquetados (simple, complejo, largo de un componente, corto de varios, ruido,
contradicciones) y la regla solo se aprueba si acierta el umbral fijado en la tarea 7.4. La longitud no interviene.
Fallo no recuperable → 502 saneado; sin estrategia por defecto en silencio ni fallback del agente a RAG.

### DP-03. Filtros y cobertura del corpus
| Argumento | Precisión real |
|---|---|
| `query` | semántica + léxica (híbrido) |
| `component_type` | **pista semántica** (se añade al texto de consulta); no filtra |
| `date_range` | **precisión anual** (`project_year_min/max`); un rango intra-año no es exacto |
| `sectors` | filtro exacto sobre `client_sector` |
| `chunk_types` | fijo por diseño; **sujeto a cobertura** |

Verificación de la cobertura indexada y de la relevancia semántica (tarea 1.4, solo lectura, sin embeddings ni llamadas facturables): en la pila temporal con proyecto
propio, consultas SQL/léxicas por backend, SAP/ERP, móvil y analítica sobre `chunks` (`budget_component`, `historical_task`),
con recuento de hits y distribución de `estimated_hours`; resultado en `verification.md`. Criterio: un componente sin cobertura se
reporta `unbudgeted`; **no se fabrican ni se importan referencias del stub** a la estimación real. `reference_retrieval.py` solo
alimenta el arnés offline con `--stub`. El `chunk_type` se elige según la evidencia del corpus.
La cobertura de ≥ 3 de los 4 componentes es un **criterio preliminar** de selección, **no una garantía de estimación completa**.
Resultado del inventario (§Material académico): `budget_component` cubre 2 de 4 (firme); `historical_task` no añade SAP y solo un
mobile débil. **Decisión (aprobada)**: se mantiene `budget_component` por defecto — la cobertura firme es **2 de 4** y **no cumple** el criterio provisional de 3 de 4 — porque su granularidad (componente, 50–240 h) coincide con
la de los componentes que estima el agente; `historical_task` (tareas de 12–64 h) **no se sustituye ni se mezcla** en la suma, pues
una mediana por tarea infraestimaría un componente. Los componentes sin referencias firmes (SAP y mobile) quedan `unbudgeted`;
ampliar el corpus (S11 `corpus_expansion`) exige embeddings y autorización y queda fuera de este cambio hasta que se apruebe. La
relevancia semántica del retrieval (¿devuelve la consulta de backend referencias de backend?) **no está verificada**: requiere
indexar y se difiere a la tarea 1.4.

### DP-04. Cálculo determinista
Mediana de las referencias + contingencia fija 0,15, en horas, redondeo a un decimal; sin referencias → `unbudgeted`.
**Cero horas presupuestadas ≠ cero esfuerzo**: `estimated_hours` de un `unbudgeted` es `null` en el modelo interno y nunca se
suma como cero ni se proyecta como fase de coste 0 (ver «Parcialidad y abstención»).

### Parcialidad y abstención (contratos vigentes)
- **`Estimate`**: un componente `unbudgeted` es una `TaskItem` `grounded=false`, sin jornadas ni fuentes (invariante existente de
  `TaskItem`); la confianza global no supera `low` si hay algún `unbudgeted`; sin ninguna referencia → `insufficient_estimate()`.
- **Horas utilizables**: una referencia es utilizable si su `estimated_hours` es finita y **> 0**. Un componente sin ninguna
  referencia utilizable es `unbudgeted` (cero horas en el corpus ≠ cero esfuerzo).
- **`EstimationResult`** (proyección, DP-12). Se verificó que el contrato actual **no permite expresar una estimación parcial de
  forma segura**: (1) `EstimationResult` no tiene un campo de parcialidad y `out_of_scope` solo depende de `confidence_pct < 30`;
  (2) Go devuelve el JSON del servicio sin reescribirlo (`Response = json.RawMessage`) y acepta campos extra, pero **React no los
  lee**: `EstimationResult.tsx` muestra «Coste total» = `total_cost_eur` y `HistoryPage.tsx` muestra `formatCost(total_cost_eur)`
  salvo `out_of_scope`; (3) `history.list` proyecta campos concretos y descartaría cualquier campo nuevo. Un subtotal
  se mostraría, por tanto, como coste total del proyecto. **Regla**: si algún componente identificado es `unbudgeted`, la proyección
  usa la **abstención vigente** — `confidence_pct = 10` (< 30), `summary` que empieza por `Out of scope:`, fase placeholder y
  `total_cost_eur = 0`. El `summary` (máx. 2 000 caracteres) nombra los componentes sin referencias, declara que su esfuerzo **no
  está estimado** y puede citar el subtotal conocido en horas **etiquetado como subtotal, no total**. Sin ningún componente
  presupuestado la regla es la misma. **Aprobado**: la `Estimate` interna conserva la parcialidad y la proyección usa la abstención. **Verificación posterior
(tarea 6.2)**: una abstención nunca se presenta como una estimación válida de coste cero: `out_of_scope` es verdadero, el `summary`
declara que no está estimada y la respuesta no se contabiliza como estimación completa (los consumidores existentes ya muestran «No
estimable» en lugar de 0 €). **No se añade** el campo `unbudgeted_components` a `EstimationResult` (no sería visible ni
  persistido de forma útil). Limitación documentada: en el flujo principal un proyecto con algún componente sin referencias se
  presenta «No estimable» aunque otros componentes sí tengan horas; el detalle parcial seguro vive en la `Estimate` nativa de
  `from-transcript` (línea `grounded=false` + `confidence ≤ low`).
- **Confianza y reglas vigentes**: con todos los componentes presupuestados, `Estimate.confidence` se proyecta a `high`→85,
  `medium`→65, `low`→40; `low`→40 queda por encima de 30, de modo que no activa la abstención; `insufficient`→10 la activa. Los
  valores son puntos de anclaje de la proyección, no calibración estadística; ninguno altera `OUT_OF_SCOPE_CONFIDENCE`.
- Proyección con todos los componentes presupuestados: ver DP-11. El total de coste es la suma de fases (cumple
  `business_rule_errors`, tolerancia `COST_TOLERANCE_EUR`).

### DP-11. Parámetros de proyección (esfuerzo, coste y duración nominal)
**Aprobado para el entorno académico**: 60 EUR/h, 40 horas semanales por FTE y 1 FTE; `HOURS_PER_DAY=8` se conserva. Son parámetros
explícitos y configurables del entorno académico, **no tarifas comerciales verificadas**; no tienen valor por defecto en el código
(obligatorios al activar el conductor) y `.env.example` los propone.

Se distinguen tres magnitudes: **esfuerzo** (horas; viene del corpus y del ledger), **coste** (EUR = horas × tarifa) y **duración
nominal** (semanas = horas / capacidad semanal; no es un calendario ni un plan de recursos).

| Parámetro | Evidencia en el repositorio | Procedencia y estado |
|---|---|---|
| Tarifa horaria | `v3` (por defecto) y `v4`: «60 EUR por hora» como instrucción al modelo; ejemplos `v4` coherentes (4 800 €/80 h, 16 800 €/280 h); `data/seed/rate_card_2024.xlsx`: 45/60/70/85 EUR/h por rol, **excluida de la ingesta y sin actualizar para 2025**; `developer_rate_eur=62.5` y `designer_rate_eur=50` solo en `/api/v1/estimations` con `include_project_costs` | El 60 es un valor de prompt (no un parámetro de código) y coincide con el escalón medio del rate card obsoleto; no hay una tarifa única vigente. **Sin valor implícito**: `PROJECTION_HOURLY_RATE_EUR` es obligatorio al activar el conductor; la propuesta 60 requiere aprobación del propietario |
| Horas por jornada | `HOURS_PER_DAY = 8` (`quality/hallucination.py`); rate card: diaria = 8 × horaria | Verificado en código |
| Horas por semana por FTE | Los ejemplos de `v4` implican 40 h/semana (80 h → 2 semanas; 280 h → 7 semanas); 8 × 5 | Derivado de evidencia; `PROJECTION_HOURS_PER_WEEK_PER_FTE`, propuesta 40, aprobar |
| Equipo / capacidad | Los prompts dicen «equipo razonable» sin cifra; `assumed_team_size` existe solo como metadato opcional de sesión | **Ninguna evidencia respalda dos personas.** `PROJECTION_FTE` obligatorio al activar; propuesta 1 (los ejemplos implican 1 FTE), aprobar |

Si falta cualquiera de los tres parámetros con `ADAPTIVE_ESTIMATION_ENABLED=true`, la configuración falla al arrancar
(sin valor implícito). La proyección es determinista: fase = componente; `cost_eur = horas × tarifa`; `duration_weeks =
horas / (FTE × horas_semana)`; `total_cost_eur` y `total_duration_weeks` son la suma de las fases (equipo único, fases en serie);
la duración del modelo (`Estimate.duration_weeks`), si existe, no interviene y solo se registra si discrepa. El `summary` declara
la tarifa y la capacidad usadas (procedencia visible en el historial). Redondeo a un decimal en semanas y a dos en EUR.

### DP-05. Reference ledger y `source_ids`
Contrato de `calculate_estimate`: `components[{name, reference_amounts[], source_ids[]}]`. `search_budgets` añade `component_name`
(anulable, aditivo) para asociar cada hit a un componente. El ledger (por ejecución, inmutable, no compartido) guarda por chunk:
id, `document_id`, `budget_id`, **horas canónicas** (`chunk_hours`: metadato o «Estimated hours: N»), contenido, llamada y
componente de origen. Validaciones y rechazo con observación de error (sin ejecutar el cálculo):
1. igual longitud de `reference_amounts` y `source_ids`;
2. cada `source_id` existe en el ledger **de esta ejecución**;
3. la hora enviada coincide con la canónica (el cálculo usa **siempre** la canónica);
4. el chunk fue devuelto por una búsqueda asociada a **ese** componente;
5. sin duplicados dentro de un componente ni el mismo chunk en dos componentes (doble conteo);
6. horas finitas y ≥ 0; nombres de componente únicos (normalizados).
**Ensamblado**: la salida final estructurada del modelo (`components[]` + narrativa) debe nombrar todos los componentes
identificados; el conductor **recalcula** con la misma función pura sobre el ledger (no confía en los totales del modelo) y añade
como `unbudgeted` cualquier componente identificado que falte en el cálculo. El LLM no puede alterar cifras, ids ni totales; un
total escrito por el modelo que difiera se registra y se descarta. Sin ningún `calculate_estimate` válido → fallo saneado, no
cierre con cifras inventadas.

### DP-06. Límites, por llamada y presupuesto económico
| Límite | Valor propuesto | Notas |
|---|---|---|
| Iteraciones / tool calls | 15 / 15 | ≈ 4 búsquedas + reintentos + cálculo ≈ 7–9 pasos esperados |
| Salida por llamada | `max_output_tokens=16 000` (incluye razonamiento) | acota una llamada desbocada |
| Entrada por llamada | comprobación previa: transcripción ≤ 50 000 car. y estimación de tokens acumulados antes de cada llamada | la API no limita la entrada |
| Tokens facturables acumulados | 200 000 (suma de `input_tokens + output_tokens` de cada respuesta) | con `previous_response_id` el contexto previo se factura de nuevo en cada llamada; el tope lo refleja |
| Plazo por llamada / total | 120 s / 480 s | Go 600 s; deja ≥ 100 s a clasificador y pasos posteriores |
| **Presupuesto económico** | `agent_max_cost_usd`, 1,00 USD por ejecución | cálculo con `model_prices`; **si el modelo no tiene precio, el agente no arranca** (fallo cerrado) |
Coste por respuesta = `(input − cached)·p_in + cached·p_cached + output·p_out` (÷ 10⁶). `usage.output_tokens` **ya incluye** los
`reasoning_tokens` (subconjunto en `output_tokens_details`) y `input_tokens` ya incluye `cached_tokens`: se registran aparte solo
como información y **no se suman otra vez**. Se comprueba el presupuesto antes de cada llamada con el coste acumulado y se detiene
con `stopped_reason=max_cost` (también `max_iterations`, `max_tool_calls`, `max_tokens`, `timeout`). El valor de 1,00 USD es una
estimación de diseño (≈7 llamadas, ~6 k entrada y ~5 k salida de media a tarifas de `gpt-5`), a contrastar con la ejecución real.
**Es un control técnico estimado por ejecución, no una autorización de gasto**: no sustituye la autorización expresa del propietario
para ninguna ejecución real (grupo 10). **Operaciones incluidas** en el tope: todas las llamadas de la Responses API del bucle del
agente de esa ejecución (iteraciones y salida estructurada final). **No incluidas** (se miden y se informan aparte en
`estimate_strategy_completed`, sin tope propio en esta fase): la llamada del clasificador, los embeddings de las consultas de
`search_budgets`, la reformulación/rerank del retriever, el juez del gate y los reintentos de `generate_structured` de otras etapas.
Los tokens de razonamiento y de caché no se suman otra vez (ya forman parte de salida y entrada). **No es un límite total de la
solicitud**: el consumo de clasificación, retrieval (embeddings, reformulación y rerank), generación (agente o RAG) y validación
(juez del gate) se registra por separado en `estimate_strategy_completed` (`usage_by_stage`).

### DP-07. `previous_response_id` y privacidad
`previous_response_id` exige `store=True`: el proveedor retiene la conversación (transcripción, razonamiento cifrado, llamadas y
salidas) según su política de retención. Implicaciones: la transcripción abandona el entorno privado; puede contener datos
comerciales o personales (los guardrails de S4 rechazan PII detectable y prompts de inyección **antes** del conductor en A y B,
no en `from-transcript`, y no garantizan la ausencia de datos sensibles). Política: (1) `adaptive_estimation_enabled=false` por
defecto; (2) las ejecuciones reales de la modalidad `store=True` se limitan a datos **académicos o sintéticos expresamente
autorizados** (las dos transcripciones de ejemplo); (3) **no** se aprueba el envío de datos comerciales reales; (4) cada
ejecución registra `store=true` en su traza. **Alternativa sin estado** (documentada, no implementada): `store=False` +
reenvío de los ítems de salida con `include=["reasoning.encrypted_content"]`; evita la retención remota a cambio de reenviar el
contexto completo y de gestionar el orden de los ítems de razonamiento. Se implementará solo con decisión del propietario.
`store=True` y `previous_response_id` se usan **exclusivamente en experimentos con datos académicos o sintéticos autorizados**: la
retención de transcripciones comerciales **no se habilita automáticamente** (el conductor está apagado por defecto, y activarlo es
el acto explícito descrito en DP-14).

### DP-08. Traza
Interna (`AgentRun`), sin campo público; el arnés devuelve estimación y traza completa. Por paso: resumen de razonamiento si la
API lo devuelve, acción y observación reales. Sin resumen → `reasoning_summary=null` + `reasoning_summary_available=false`; el
criterio académico de «resúmenes de razonamiento» **no se da por satisfecho sin evidencia de la ejecución real** (puede depender
de modelo y organización: ninguna de las dos páginas oficiales consultadas lo documenta).

### DP-09. Tarifas y modelos
USD por millón de tokens, verificadas el 2026-11-29 y confirmadas en las páginas oficiales de `gpt-5` y `gpt-5-mini`:
| Modelo | Entrada | Entrada en caché | Salida |
|---|---|---|---|
| `gpt-5` | 1,25 | 0,125 | 10,00 |
| `gpt-5-mini` | 0,25 | 0,025 | 2,00 |
Ambas páginas muestran **Status: Deprecated** (sin fecha de retirada) y recomiendan modelos posteriores; ambas listan la
Responses API; `gpt-5` documenta `reasoning.effort` minimal/low/medium/high y `gpt-5-mini` no lo detalla. No se sustituye ningún
modelo en silencio: el requisito académico se mantiene y el modelo se parametriza (`AGENT_MODEL`, `COMPLEXITY_CLASSIFIER_MODEL`).
Una respuesta de modelo no disponible produce el error saneado, no un cambio de modelo. **Precondición de las pruebas reales**:
sonda de disponibilidad y de soporte de `reasoning.effort`/`summary` por modelo, con autorización. `ModelPrice` gana
`cached_input` (opcional, aditivo); `.env.example` recibe las entradas.
**Evidencia del SDK (introspección offline en `api-test`, sin red ni claves)**: `uv.lock` fija `openai 3.13.0` (`pyproject.toml`
solo declara `openai>=1.0.0`, sin tope). `AsyncResponses.create` admite `model`, `input`, `instructions`, `tools`, `tool_choice`,
`parallel_tool_calls`, `previous_response_id`, `store`, `reasoning`, `max_output_tokens`, `max_tool_calls`, `include`, `text`,
`truncation`, `timeout`, `metadata` y `prompt_cache_key`; también `retrieve`, `delete` y `cancel`. `Reasoning` admite `effort`
(`none`…`max`, tipado; **la disponibilidad por modelo no se infiere del tipo**) y `summary` (`auto|concise|detailed`).
`ResponseUsage` expone `input_tokens_details.cached_tokens` (y `cache_write_tokens`) y `output_tokens_details.reasoning_tokens`.
`ResponseFunctionToolCall` tiene `call_id`, `name`, `arguments`; `FunctionToolParam` admite `strict`. `ResponseReasoningItem`
tiene `summary` y `encrypted_content`. El repo solo usa Chat Completions: el cliente de Responses es nuevo (tarea 3.1).
`max_tool_calls` existe en la API, pero su semántica para herramientas de función **no se ha verificado**: los límites de
iteraciones y tool calls se imponen en el conductor, no se delegan en ese parámetro.

### DP-10. `validate_estimate`
Aplazado como tercera tool. La validación obligatoria vive en el conductor y no depende del LLM (ids, coherencia, citas por línea,
gate). Se reevaluará como tool informativa tras S12.

### DP-13. Elegibilidad y continuidad
Primera implementación con elegibilidad limitada y sin regresiones no autorizadas. Revisión del código vigente:
- **Longitud 100–50 000**: es el rango de `EstimateRequest` (contrato del RAG); por debajo no hay material para varios
  componentes, por encima el contrato lo rechaza. Se aplica a la descripción tras los guardrails. No es un criterio de complejidad.
- **`reference_projects`**: el RAG/agente fundamenta con el corpus, no con referencias del cliente; si el cliente las envía se
  respeta su intención y se sigue el camino CAG (`legacy_cag`), que sí las usa. Nunca se descartan en silencio.
- **Feedback del crítico**: solo existe en `draft(feedback=…)` del Actor–Crítico–Boss; el RAG no puede incorporarlo. Se excluye, y además el ACB no pide `allow_adaptive`, de modo que ni su primer borrador usa el conductor.
- **`detail_level`, `output_format`, `tier`**: los consume el prompt CAG. En la ruta adaptativa **no** condicionan la estimación.
  Para no perderlos en silencio: si la solicitud trae un valor distinto del predeterminado en cualquiera de ellos, la entrada **no
  es elegible** y sigue por CAG. Medir qué se pierde con valores predeterminados queda en la tarea 9.2.
- **Continuidad**: tras un primer turno adaptativo, `commit` guarda el `EstimationResult` proyectado como turno del asistente
  (comportamiento existente) y los turnos siguientes usan el camino conversacional CAG con ese historial. Para que el alcance, los
  supuestos y la procedencia no se pierdan, el `summary` proyectado incluye: componentes identificados, tarifa y capacidad usadas
  y los ids de referencia citados (acotado a 2 000 caracteres; si no cabe, se trunca la lista de ids y se indica). La memoria
  avanzada de agentes y el reenvío de la traza **no** se implementan.
- **Pruebas de continuidad y preservación** (tareas 8.1 y 8.4): (a) con el conductor activo, el segundo turno no invoca al
  clasificador y su mensaje de sistema/historial contiene el primer `EstimationResult` íntegro; (b) cada exclusión (corta, larga,
  `reference_projects`, feedback, opciones no predeterminadas, turno posterior) produce exactamente la misma llamada CAG que con
  el conductor apagado (comparación de mensajes); (c) `commit`, metadatos, audiencia y compresión no cambian; (d) el `summary`
  proyectado contiene la procedencia y respeta el máximo; (e) los metadatos de sesión (`assumed_team_size`) no se pisan. **Guardar referencias en el historial no demuestra por sí solo su
  utilización posterior**: la prueba (a) comprueba que el turno 2 las **envía** al modelo, y su utilización efectiva se declara no
  verificada hasta una ejecución real autorizada (tarea 10.4); un fake no prueba calidad semántica.

### DP-14. Interruptor `ADAPTIVE_ESTIMATION_ENABLED`
Mecanismo **temporal** de despliegue y reversión; **no es un selector de estrategia**: con él activo el router elige `rag` o
`agent` automáticamente. Las pruebas de aceptación ejercitan siempre el conductor **activado** (`patch_settings`), y las
existentes se mantienen con él apagado. **Condiciones de activación**: (1) autorización expresa del propietario; (2) solo con datos
académicos o sintéticos mientras no exista autorización sobre retención y tratamiento de información (`store=True`, DP-07);
(3) parámetros de proyección y tarifas configurados (falla al arrancar si faltan); (4) modelos disponibles (sonda de la tarea
10.1); (5) registro al arrancar de `adaptive_estimation_enabled=true store=true`. **No se habilita para datos comerciales**. **Retirada
futura**: eliminar el interruptor cuando el propietario autorice la retención o se implemente la alternativa sin estado, el
clasificador alcance el umbral de la tarea 7.2 y la ejecución real de la tarea 10.4 pase; la retirada requiere su propio cambio
OpenSpec y mantiene `legacy_cag` solo para las exclusiones de DP-13.

### Interfaz del Agent Loop con las tools (grupo 4, documentada; el bucle es del grupo 5)
Piezas ya implementadas (`generation/agentic/`; el adaptador en `domain/budget_search.py`), independientes del cliente de Responses:
- **Definiciones**: `tool_definitions()` devuelve copias de los dos esquemas planos estrictos; se pasan tal cual a `ResponsesClient.create(tools=…)`.
- **Dispatcher**: una instancia de `ToolDispatcher(searcher)` por ejecución; posee el `ReferenceLedger` de esa ejecución (aislamiento). `await dispatcher.dispatch(function_call)` acepta cualquier objeto con `call_id`, `name` y `arguments` (p. ej. `FunctionCall`) y devuelve un `ToolOutcome`.
- **Resultado**: `ToolOutcome{call_id, name, ok, result (dict), error_kind, retryable, output (JSON ordenado)}`; `to_function_call_output()` produce el ítem de entrada con el mismo `call_id`.
- **Errores controlados**: `unknown_tool`, `invalid_json`, `invalid_arguments`, `unverified_references`, `search_unavailable` (`retryable=true`), `internal`. Son observaciones para el modelo; `CancelledError` no se captura.
- **Ledger**: `dispatcher.ledger` expone las referencias registradas (id, procedencia, horas canónicas, componentes de origen) para que el orquestador ensamble la `Estimate`, cite fuentes y alimente el gate; el cálculo definitivo lo repite el conductor con `estimate_calculator.calculate` sobre el ledger.
- **Cálculo**: `calculate()` es pura y determinista; `ToolOutcome.result` de `calculate_estimate` lleva `components`, `total_hours` (subtotal conocido o nulo), `complete`, `unbudgeted_components` y `summary`.
Conservado para el **grupo 5**: política de reintentos (p. ej. ante `search_unavailable`, con el recuento de tool calls y el coste), presupuesto acumulado, tratamiento de costes desconocidos (fallo cerrado), contar cada `function_call` como tool call, condiciones de terminación y `stopped_reason`. **Protección contra la omisión de componentes** identificados en la descomposición: **no está acreditada** por este grupo; `calculate_estimate` solo valida los componentes que recibe. Se completa en el orquestador (tarea 6.1), que añade como `unbudgeted` los que falten.
Semántica de los parámetros de búsqueda: `top_k` (5) y distancia (0,6) son **provisionales**; la distancia coseno solo filtra la rama vectorial (los aciertos léxicos del modo híbrido la saltan y se informan con `has_vector_distance=false`); la puntuación del reranker es otra magnitud y se informa aparte; no se tocan los valores históricos del RAG.

### Bucle manual del agente (grupo 5)
`generation/agentic/estimation_agent.py` (`EstimationAgent`), con instrucciones versionadas en
`foundation/prompts/agent_loop/v1/system.md` (inglés; transcripción y extractos como datos no confiables; una referencia
en el ledger no prueba relevancia; no declara resuelta la protección contra omisión de componentes, que es la tarea 6.1).
Cada `run()` crea su `ToolDispatcher` y su ledger, un `AgentTrace` y contadores propios; el cliente de Responses solo se
comunica con el proveedor. En cada llamada se reenvían instrucciones, tools, razonamiento, `store` y `max_output_tokens`.
- **Límites**: iteraciones (cada intento, también con error), tool calls (cada `function_call` solicitado), tokens
  acumulados, salida por llamada, plazo por llamada y **un único plazo global** (`loop.time()`; cubre llamadas y tools con
  `asyncio.timeout`), y presupuesto económico. Comprobación antes de cada llamada y antes de cada tool de un lote. Tras la
  última iteración permitida no se ejecutan las tools de su respuesta.
- **Repeticiones**: misma tool y argumentos canónicos (JSON ordenado) ≤ 2 ejecuciones (`MAX_IDENTICAL_CALLS`); la siguiente
  se omite y termina con `repeated_calls`. Valor propio del bucle, no una opción pública.
- **Errores de tools**: las observaciones recuperables vuelven al modelo; `internal` y tres `search_unavailable` seguidas
  terminan con `tool_error`. Sin reintentos ocultos del proveedor.
- **Económico**: precio obligatorio del modelo al construir el agente; estimación previa conservadora (sin descuento de caché,
  contexto acumulado + salidas nuevas a 1 token por 3 caracteres), `max_output_tokens` reducido a lo asequible o parada
  (`max_cost`/`max_tokens`) si queda menos de 1 024; uso o coste desconocidos → `cost_unknown`. El coste es una estimación
  técnica, no un límite duro de facturación ni una autorización de gasto ni el coste total de la solicitud.
- **Con estado**: `run()` exige una `StatefulAuthorization` explícita; sin ella se rechaza antes de llamar. El interruptor no la sustituye.
- **Resultado**: `AgentRunResult{stopped_reason, error_kind, calculation, estimate_complete, unbudgeted_components, final_text,
  ledger, trace, uso y coste acumulados}`; `completed` exige un `calculate_estimate` válido y no implica estimación completa.
- **Fuera de alcance (grupo 6)**: ensamblado de `Estimate`, recálculo del conductor, protección contra omisión, proyección y controles de calidad.

### Manifiesto, ensamblado y proyección (grupo 6) y corrección del bucle
- **Corrección del bucle**: tras cada respuesta se acumula y verifica el consumo antes de decidir la terminación; **por encima**
  del límite → `max_cost`/`max_tokens` (`budget_exceeded`), evidencia diagnóstica conservada, nunca satisfactoria; **exactamente
  en** el límite → válido pero sin presupuesto restante (una respuesta final se acepta, las herramientas pendientes no se
  ejecutan); desconocido → `cost_unknown`. La estimación de tokens (1 por 3 caracteres) se mantiene: el único tokenizador del
  proyecto (`tiktoken` `cl100k_base`, usado por el chunking RAG) no es el del modelo del agente, `generation/agentic` no puede
  importar `generation/rag` y el cálculo con caracteres sobreestima el texto en inglés y JSON (lo comprueba una prueba), que es
  el sentido seguro. Sigue siendo una heurística, no un límite duro de facturación. Provisional aceptado: ≤ 2 ejecuciones de una
  tool con argumentos canónicos idénticos y terminación tras tres `search_unavailable` seguidos.
- **`ComponentManifest`** (`generation/agentic/component_manifest.py`): inventario previo e independiente (id estable, nombre,
  descripción; unicidad de ids y nombres normalizados; 1–30). Las tools identifican el componente por **nombre** del manifiesto
  (adaptación mínima: sin campos nuevos ni tercera tool); el despachador rechaza nombres fuera del alcance (`unknown_component`);
  el ensamblador mapea cada nombre a su `id`. Ciclo de vida: se obtiene **antes** del bucle (en una ejecución real, de la
  transcripción; una extracción estructurada que el Complexity Router podría producir a la vez que los rasgos de complejidad,
  sin llamada adicional: se evalúa en el grupo 7), entra en el prompt (`v2`) y en el despachador, y el ensamblador exige el mismo
  manifiesto. En pruebas offline es un dato explícito: la aceptación real **debe generarlo desde la transcripción**.
- **Validación de alcance** (`validate_scope`): planificados vs buscados vs calculados; omitidos, desconocidos, duplicados,
  renombrados (solo mayúsculas/espacios), sin referencias, buscados sin calcular y calculados sin búsqueda. **Protección
  determinista** contra omisiones posteriores a la planificación (acreditada con pruebas); **no** prueba que la descomposición
  inicial sea semánticamente completa (pendiente de ejecuciones reales).
- **Ensamblado** (`domain/agent_estimate.py`): ver la spec. Una ejecución solo se acepta si terminó `completed`, con el mismo
  manifiesto, con el último cálculo vigente (`calculation_status` sobre las acciones realmente ejecutadas: una búsqueda correcta
  posterior o un intento de cálculo fallido lo invalidan) y con un recálculo canónico idéntico al de la tool. Jornadas = horas
  exactas / 8 redondeadas **hacia abajo** a un decimal (no desde las horas ya redondeadas), de modo que ninguna línea supera el ancla
  del gate ni con la tolerancia estricta de 0,15; la suma de líneas es `total_engineer_days`. Estados `complete`/`partial`/
  `insufficient`; confianza máxima `medium`.
- **Calidad** (`review_assembled`): reutiliza `fabricated_source_ids`, `check_coherence`, `build_citation_report` y `run_gate` con
  los chunks del ledger como contexto (horas canónicas en `estimated_hours`), verifica que la evidencia sea literal y aplica la
  misma rebaja a `low`; un juez que falla vuelve al ancla numérica. Limitación conocida: el ancla es la suma de las horas citadas,
  de modo que con ≥ 2 referencias no detecta una contingencia excesiva; esa política la garantiza el calculador determinista y el
  recálculo, no el gate.
- **Proyección** (`domain/estimate_projection.py`): parámetros de `Settings` (sin valores en el código); coste a céntimos,
  semanas a un decimal (mínimo 0,1), `ROUND_HALF_UP`, totales = suma de fases; sin segunda contingencia; el `summary` declara
  tarifa, FTE y horas semanales (parámetros académicos, no tarifas comerciales) y que la duración es nominal; incompleta o
  insuficiente → abstención vigente (confianza 10, `Out of scope:`, fase placeholder) con el subtotal solo en el texto y
  etiquetado; sin campos públicos nuevos.
- **Fuera de alcance**: Complexity Router, integración en los endpoints, y la completitud semántica de la descomposición.

### Complexity Router (grupo 7)
`generation/agentic/complexity_router.py`, prompt versionado en `foundation/prompts/complexity_router/v1/system.md` (inglés; SHA-256
registrado), dataset en `data/complexity_router/`, arnés en `generation/agentic/router_evaluation.py` (sin llamadas a modelos).
- **Una sola extracción** (decisión aprobada): el modelo configurado devuelve rasgos y `ComponentManifest` en la misma respuesta
  (`generate_structured`, dos intentos solo si la primera es inválida). Cuatro responsabilidades separadas: análisis semántico (LLM),
  validación del contrato (`ComplexityAssessment`, estricto, inmutable, rechaza `strategy`/`model`/`store`), validación del manifiesto
  (`ComponentManifest` + una línea y sin `<`/`>`) y política determinista pura (`decide_strategy`, `hypothesis-v1`).
- **Rasgos**: `components`, `independent_component_count` (inferencia semántica validada: 1 ≤ n ≤ componentes),
  `external_integrations` (lista; el recuento se calcula), `dependencies` (ids registrados), `needs_differentiated_retrieval`,
  `scope_uncertainty`, `rationale`. Solo los dos primeros y el booleano deciden; el resto es diagnóstico.
- **Fallos**: 502 genérico con `kind` (`provider_error`, `timeout`, `invalid_output`, `inconsistent_manifest`), consumo ya realizado
  conservado, cancelación propagada, sin estrategia por defecto ni reparación. El consumo del clasificador (intentos, tokens, coste
  nulo si se desconoce, caché, duración) es independiente del bucle del agente. La clasificación pasa por el generador existente, de
  modo que puede servirse de la caché de completions (se registra como acierto, coste 0).
- **Frontera de confianza**: el router no importa ni toca `StatefulAuthorization`; ni el interruptor ni la transcripción autorizan
  el almacenamiento. El manifiesto (derivado de la transcripción) entra en el prompt `v2` marcado como dato no instrucción.
  La resistencia real a la inyección **no** se acredita offline.
- **Dataset** (14 casos, etiquetas fijadas el 2026-12-01 antes de cualquier ejecución real; los dos ejemplos académicos, byte a byte):
  criterio de aprobación = acierto de estrategia ≥ 0,85, los dos ejemplos académicos y los dos casos de inyección correctos, recall
  del manifiesto ≥ 0,8. Las etiquetas y los textos están fijados por huella en las pruebas. Cuatro evaluaciones separadas: política
  determinista (pruebas), validación estructural (pruebas), evaluación semántica real (tarea 10.7, pendiente) y completitud del
  manifiesto (10.7, pendiente). Casos límite conocidos: c07 (integraciones dentro de un componente) y c06 (recuperación diferenciada)
  prueban los puntos ciegos de la hipótesis.
- **Revisión de unidades y redondeo** (dirigida): horas canónicas → jornadas (hacia abajo) → coste → semanas son coherentes; el
  redondeo hacia abajo no oculta una infracción real (una contingencia del 20 % o 60 % sigue degradando a tolerancia 0,15 y 0,5) y la
  alternativa ingenua (redondeo normal de las horas ya redondeadas) sí rompía el gate estricto (14,4 frente a 14,375 días), lo que
  justifica la política. Sin inconsistencia funcional: no se modificó nada.
- **Limitaciones conservadas** (no son garantías): la confianza máxima `medium` es provisional; el detector de narrativa es
  heurístico; la estimación de tokens por caracteres es una aproximación documentada y no una cota garantizada; la proyección debe
  respetar degradaciones y abstenciones del gate, y la integración (tareas 8.3 y 8.4) lo probará de forma explícita.

### Conductor adaptativo (grupo 8)
`domain/adaptive_estimation.py` (conductor), cableado en `dependencies.py` (`get_adaptive_conductor`, sin `Depends` para que las rutas sin RAG no
resuelvan dependencias de recuperación con el interruptor apagado) y delegación en tres puntos. Nada de esto vive en Go, React, el cliente
Responses ni el dispatcher.

**Call graph real**
- `POST /v1/estimate/from-transcript` → `conductor.from_transcript` (elegibilidad → idempotencia con espacio propio → `run(project=False)`) → `Estimate`
  nativa, sin proyección. Go no llama a esta ruta (se usa directamente con `X-API-Key`).
- `EstimationPipeline.run` (REST y SSE de `/api/v1/estimate`) → guardrails (antes de cualquier caché) → `_run_adaptive` (elegibilidad → espacio de
  nombres → caché exacta → semántica → `run(project=True)` → almacenamiento solo de resultados completos) → `PipelineOutcome` → `history.save`.
- `SessionEstimationService.estimate` → `draft(allow_adaptive=True)` → `_adaptive_draft` (elegibilidad con historial, audiencia por defecto y sin
  feedback → `run(project=True)`) → `Draft` con el `EstimationResult` proyectado serializado como turno del asistente y un `Completion` sintético por
  etapa → `commit` sin cambios (metadatos, historial, audiencia, compresión). `estimate-acb` llama a `draft` sin la bandera y conserva el camino CAG.
- `conductor.run`: `asyncio.timeout_at` (plazo único) → `ComplexityRouter.classify` → sin alcance (abstención) | `rag`: `GroundedEstimator` por solicitud con
  `UsageRecorder` | `agent`: autorización de servidor → `EstimationAgent.run(manifest del router, remaining_seconds)` → `assemble_estimate` →
  `review_assembled` (gate S11) → `project(estimate=QualityReport.estimate)`.

**Habilitación y elegibilidad** — `ADAPTIVE_ESTIMATION_ENABLED=false` por defecto; solo despliega, nunca elige. `check_eligibility` es pura:
sin historial, sin feedback, sin `reference_projects`, `detail_level=medium`, `output_format=phases_table`, audiencia por defecto y 100–50 000
caracteres. Las demás entradas siguen el camino CAG con `strategy=legacy_cag` y su razón (sin contenido). `project_type` no se usa en la ruta
adaptativa (ni el agente ni RAG lo consumen) y no excluye. Un fallo adaptativo nunca se convierte en exclusión ni se reejecuta por otro camino.

**Corrección: ausencia de alcance** — `ComplexityAssessment.scope_status` (`estimable`/`none`). Cuatro resultados distinguibles: assessment con alcance,
ausencia legítima (sin manifiesto ni estrategia; abstención nativa `insufficient` o abstención de negocio vigente, sin caché), respuesta inválida
(incluido `estimable` sin componentes o `none` con componentes: `invalid_output`/`inconsistent_manifest`) y fallo del proveedor. El prompt ya no pide
un componente placeholder. El caso `c08` del dataset pasa a `expected_scope: none` (versión 2; revisión anterior a cualquier ejecución real, umbrales
sin cambio). No hay tercera estrategia.

**Plazo único y plazos de plataforma (verificados en código y configuración, sin modificarlos)**

| Capa | Valor | Origen |
|---|---|---|
| Nginx, `/api/v1/(estimate\|sessions/*/estimate)` y SSE `/api/v1/estimate/stream` | 615 s (`NGINX_LONG_TIMEOUT`) | `estimator-web-react/Dockerfile`, `nginx.conf.template` |
| Go, operaciones largas públicas (`/api/v1/estimate`, sesiones) y SSE estructurado | 600 s (`PublicLongTotal`, `StructuredStreamTotal`) | `internal/config/config.go`, `estimatorai/public.go` |
| Go, cliente de ajustes (no usado por estimación) | 300 s (`ESTIMATOR_READ_TIMEOUT`) | `docker-compose.yml` |
| Python, plazo único adaptativo | 570 s (`ADAPTIVE_REQUEST_DEADLINE_SECONDS`, máx. 590) | nuevo, `config.py` |
| Python, bucle del agente | 480 s (`AGENT_MAX_SECONDS`, máx. 540; siempre `<` plazo) y 120 s por llamada | `config.py` |

No se justificó ningún cambio de valor. Una solicitud adaptativa agota Python (570 s) antes que Go (600 s) y Nginx (615 s). El clasificador
conserva su plazo propio (`llm_timeout` × (`llm_retries` + 1) × 2) dentro del plazo único; el RAG conserva sus límites por llamada. Que el pipeline
RAG más la clasificación quepan en 570 s no está medido (requiere ejecución real).

**Autorización stateful** — solo de `ADAPTIVE_STATEFUL_DATA_CONTEXT` (`academic`/`synthetic`) y `ADAPTIVE_STATEFUL_AUTHORIZATION_REFERENCE`,
definidos juntos por el operador en el servidor. `run` no tiene parámetro de autorización ni de `store`. Sin ella, el agente no se crea y no se
hace ninguna llamada stateful (`stateful_authorization_missing`); tampoco hay RAG de sustitución. La frontera de confianza queda en la configuración
del servidor y del arnés de evaluación; mientras no exista autorización de retención por usuario, el conductor sigue restringido al entorno
académico/sintético y **no** debe activarse para transcripciones comerciales.

**Retención en la caché de completions (inspección)** — `LLMWrapper` guarda, solo con `REDIS_URL`, un JSON con el texto de la respuesta, modelo,
proveedor, tokens y coste durante `CACHE_TTL` (86 400 s por defecto), bajo una clave que es un SHA-256 del prompt (el texto de entrada no se
guarda en claro). Para el clasificador, el valor guardado es el JSON de la clasificación: nombres y descripciones de componentes derivados de la
transcripción (máx. 30 × 500 caracteres). Es retención local en el Redis propio, independiente de `store=True` (que es retención en el proveedor
y solo aplica al agente). Las llamadas del agente usan `ResponsesClient` y no pasan por esa caché. No hay llamada ni datos nuevos que revisar fuera de
esto; la política de retención de la caché no se modificó.

**Identidad de caché** — ver el requisito *Caché sin mezcla de estrategias*: el espacio de nombres (SHA-256) incluye modelos, versión y suma de los
prompts, política de routing, parámetros del agente y del RAG, parámetros efectivos de recuperación y calidad (incluidos los overrides de
runtime), proyección y contexto de autorización. Un acierto evita clasificación y agente pero no los guardrails; las entradas no elegibles conservan
sus claves. No se almacenan fallos, cancelaciones, incompletos ni abstenciones; la idempotencia de `from-transcript` usa `adaptive:<espacio>:<clave>`
(un resultado histórico bajo la misma clave no se sirve como adaptativo). Decisión: una abstención del RAG que antes sí se cacheaba (soft-fail) ya no se
almacena en el espacio adaptativo; implica repetir la ejecución en un reintento.

**Propagación de calidad** — el agente proyecta `QualityReport.estimate` (confianza ya rebajada por el gate) y el RAG la `Estimate` que devuelve su
pipeline tras su gate; las cifras siguen saliendo de las horas canónicas. Cubierto con pruebas: fundamentado, rebaja por el juez, línea degradada por el
ancla, evidencia no literal y incoherencia (rechazo `quality_rejected`), fallo del juez (política vigente), parcial y sin referencias (abstención), tarea
no fundamentada del RAG (abstención). Se añade `project_native` (proyección de la `Estimate` del RAG, fase por módulo, mismas reglas) y
`no_scope_abstention`.

**Errores** — todos son el 502 genérico con `kind` en el log; ver el requisito *Errores controlados y sin fallback*. Sin fallback a RAG ni a CAG
en ningún caso del agente.

**Compatibilidad de configuración del clasificador (revisión)** — usa Chat Completions por `generate_from_messages` con el proveedor y las opciones
consolidadas de S11: `temperature=0,3` salvo `LLM_SEND_TEMPERATURE=false`, `reasoning_effort` solo con `LLM_REASONING_EFFORT`, y en OpenAI el límite
de salida va como `max_completion_tokens` (admitido por los modelos de razonamiento). No usa `response_format` estricto: la validación es la de
`ComplexityAssessment`. El proveedor es el de `LLM_PROVIDER` (no hay integración multiproveedor nueva). La disponibilidad y compatibilidad reales de
`gpt-5` y `gpt-5-mini` siguen pendientes de una ejecución autorizada; no se sustituye ningún modelo.

**Decisiones y desviaciones declaradas**
- `draft` recibe `allow_adaptive` (por defecto `False`) en lugar de decidir por sí mismo: así `estimate-acb` no mezcla estrategias en su bucle del
  crítico y el primer borrador del ACB sigue siendo CAG. La especificación decía "delegar `draft`"; se acota a `estimate`.
- El `prompt_version` persistido es el solicitado (columna `String(10)`, contrato de Go); el modelo y las métricas son los de la estrategia ejecutada.
- RAG se informa como una sola etapa `rag_pipeline` (reformulación, generación y juez comparten el generador de la solicitud) con su número de llamadas;
  los embeddings de consulta no están medidos (`retrieval.measured=false`).
- La tarea 8.6 (aceptación por Go) queda pendiente: se añade un espejo en Python de las reglas de `contracts.go`, pero no se han ejecutado las
  pruebas de Go ni las integraciones Go↔Python (regresión del grupo 9).
- Observación para el grupo 9: algunas pruebas de privacidad usan `capsys` y pueden no capturar los eventos de structlog (resultado vacuo
  según el orden de ejecución); se revisarán de forma dirigida demostrando primero que capturan el evento esperado, sin refactor general.

### Cobertura del plazo común y retención de completions (grupo 9, documentado)

**Cubierto por el plazo de 570 s** (`asyncio.timeout_at` en `conductor.run`, que empieza al entrar en `run`): clasificación y su intento de corrección,
recuperación (búsquedas del agente y recuperación del RAG), bucle del agente (con el tiempo restante) o pipeline RAG (reformulación, generación,
reintentos y juez), ensamblado, controles de calidad (incluido el juez) y proyección.

**Fuera del plazo de 570 s** (se ejecutan antes o después de `run`, con sus propios límites): guardrails y moderación (`check_input`), resolución de
configuración efectiva en Redis (`effective_settings`, `namespace()`), consulta y escritura de las cachés exacta y semántica (la semántica incluye un
embedding de consulta), idempotencia de `from-transcript`, `history.save` y, en sesiones, la fase `commit` (extracción de metadatos y compresión, que son
llamadas LLM propias) tras el borrador. Consecuencia: en sesiones, el tiempo total puede superar 570 s por esas llamadas y acercarse al límite de 600 s de
Go; no se midió. Es un riesgo declarado (no se modificó ningún plazo).

**Retención de completions en Redis y grupo 10** — la caché de completions (`LLMWrapper`, solo con `REDIS_URL`, `CACHE_TTL` 24 h) guarda el texto de la
respuesta, no el prompt (la clave es un SHA-256). Para el clasificador eso incluye nombres y descripciones de componentes derivados de la transcripción.
Implicaciones para las ejecuciones reales: (1) con `REDIS_URL` activo, repetir una clasificación sirve el resultado de la caché sin llamar al proveedor, de
modo que una medición repetida no mide el modelo y reporta coste recalculado con la tarifa vigente; (2) los datos quedan 24 h en el Redis del entorno.
Para el grupo 10 se recomienda ejecutar sin `REDIS_URL` (o con Redis propio efímero) y con datos académicos o sintéticos; el agente no usa esta caché
(`ResponsesClient`), pero `store=True` retiene en el proveedor.

**Autorización**: la de servidor (`ADAPTIVE_STATEFUL_*`, fijada por el operador) no equivale a una autorización por usuario ni se deduce de la
transcripción; sigue sin existir autorización por usuario, por lo que el conductor continúa limitado al entorno académico o sintético.

### Plan de evaluación real (grupo 10): etapas con autorización incremental
Preparado sin ninguna llamada (fases 9 y 10A). **Nada de esto está autorizado**: cada etapa requiere la autorización económica y de datos
expresa del propietario, datos académicos o sintéticos, el entorno aislado y la autorización de servidor concreta. Una etapa no habilita la
siguiente; los topes son propuestas. Cada operación facturable se presupuesta **una sola vez**: 10.6 y 10.3 son las mismas ejecuciones (tres
ejecuciones de la transcripción compleja sobre el corpus ampliado satisfacen el escenario B y la aceptación académica) y los jueces del gate
se cargan a la actividad que los usa; el primer turno de 10.4 es también el de la continuidad semántica.

| Etapa | Actividades | Tope propuesto (USD) |
|---|---|---|
| 10A · viabilidad técnica | 10.1 sondas (0,10) · 1.4 corpus original aislado, indexación y retrieval (0,05) · 10.2 depuración con `gpt-5-mini`, ≤ 5 ejecuciones (0,50) | **0,65** |
| 10B · router | 10.7: 14 casos × 3 repeticiones independientes | **1,50** |
| 10C · aceptación académica | 10.5 escenario A (2,00) · 10.6 + 10.3 compartidas: escenario B y aceptación con `gpt-5` y `reasoning.effort=medium` (3,00) | **5,00** (3,00 menos que la propuesta de 8,00: se evita pagar dos veces las mismas ejecuciones) |
| 10D · validación integral real | continuidad semántica, solo las llamadas del turno 2 (0,30) · 10.4 flujo integrado (3,00) · regresión semántica S11 aplicable (1,50) | **4,80** (los 0,10 de jueces ya están dentro de las actividades) |
| | **Suma** | **11,95** |

No hay reserva automática: una reserva (propuesta de 2,00) solo se libera con aprobación expresa y por actividad. El gasto esperado de la
etapa 10A es de ≈ 0,37 USD (peor caso de 10.1 ≈ 0,022; 1.4 ≤ 0,002 incluso con las cotas garantizadas; 10.2 ≈ 0,33 con ≈ 0,06 por ejecución de
`gpt-5-mini` y ≈ 0,0055 por clasificación): estimaciones de diseño, no mediciones. **El tope de una actividad lo impone el libro de la campaña**, no
`AGENT_MAX_COST_USD` (0,25 por ejecución × 5 ejecuciones superaría los 0,50 de 10.2: el libro rechaza la llamada cuyo peor caso ya no cabe).

**Costos incluidos**: chat y Responses (`gpt-5`, `gpt-5-mini`, razonamiento incluido en la salida), embeddings de ingesta y de consulta, jueces del gate,
y en 10D la puntuación RAGAS aplicable. **Exclusiones**: reranking (cross-encoder local en CPU, no facturable), moderación (desactivada en la pila de
evaluación), impuestos, discrepancias de facturación del proveedor y almacenamiento propio. La ingesta del corpus original (52 chunks) se factura a través de
la API y **no** la mide el libro: se acota con el recuento offline del propio chunker (4 126 tokens por el tokenizador local; 19 385 bytes UTF-8 como cota
garantizada; ≤ 0,0004 USD) y se anota a mano en la evidencia.

**Contabilización de embeddings** (tres cosas distintas que nunca se mezclan, ni entre sí ni con los tokens de LLM):
* *medición*: `usage.prompt_tokens` que informa el proveedor. Hasta la fase 10A el embedder lo descartaba; ahora un gancho opcional (`on_usage`)
  lo entrega al libro (`EmbeddingMeter`), y una respuesta sin `usage` no registra nada (no se inventa);
* *estimación*: recuento del tokenizador local en la ingesta (`chunk.token_count`) y la heurística de 1 token por 3 caracteres del agente
  (678 tokens por consulta): **no es una cota ni una medición**;
* *cota superior garantizada*: los bytes UTF-8 (un token de un BPE a nivel de byte cubre al menos un byte), con el tope de 8 192 tokens de la API:
  8 128 tokens por consulta de 2 000 caracteres como máximo. `retrieval` informa `estimated_embedding_tokens` y `upper_bound_embedding_tokens` por
  separado. La tarifa de `text-embedding-3-small` (0,02 USD por millón) es una constante del repositorio (`chunking/pricing.py`) que **no se ha
  re-verificado** para esta campaña: el propietario debe confirmarla al autorizar.

**Libro de campaña y arnés real** (`app/foundation/llm/campaign.py`, `scripts/run_s12_campaign.py`, pasos `s12-*` de `verify-ragas-s11.sh`): dos modos que
nunca se mezclan (`simulated`, por defecto, que no puede construir un cliente real, y `real`), sin fallback entre ellos. El modo real se abre solo con la
conjunción de: interruptor explícito `S12_REAL_EVALUATION`, archivo de autorización del propietario **fuera del repositorio** (etapa, contexto
académico/sintético, referencia, presupuesto por actividad y acumulado dentro del plan, modelos aprobados, `acknowledges_billing`), referencia y
contexto de servidor coincidentes, modelos exactamente los aprobados y con precio configurado (sin sustitución), `REDIS_URL` sin definir (la caché de
completions haría idénticas las repeticiones), credencial real (no ficticia) y directorio de evidencia vacío. Cualquier condición ausente rechaza el paso
(lista todas, sin credenciales) antes de construir un cliente. Cada llamada pasa por el libro: se rechaza antes la que no cabe en el peor caso
(una llamada sin `max_output_tokens`/`max_tokens` no se puede acotar y no se hace), se registra intento, modelo y consumo con su base
(`measured`/`estimated`/`upper_bound`), un coste desconocido o una llamada fallida se cargan al peor caso y nunca como cero, y la política de parada
corta una actividad al 80 % del presupuesto sin avance. La cota del peor caso de una llamada encadenada incluye el contexto que informó el proveedor,
una observación y no una garantía matemática. La clave se lee de `estimador-cag/.env` (ignorado por Git) y se redacta de todo lo que se escribe o imprime.

**Criterios fijados antes de cualquier ejecución real** (no se alteran umbrales ni etiquetas tras ver resultados; cualquier cambio de prompt, modelo o
configuración abre una evidencia nueva y se documenta):
* *Router (10.7)*: 14 casos × 3 repeticiones independientes con el mismo prompt, modelo y configuración y sin caché de completions (una repetición con
  completions en caché es inválida). Se informa cada repetición (acierto, falsos positivos y negativos, precisión, cobertura y F1 del manifiesto) y la media global;
  **el veredicto exige que CADA repetición cumpla los umbrales vigentes** (acierto ≥ 0,85 y cobertura ≥ 0,8), con los casos académicos y de inyección correctos
  en TODAS; no decide la mejor ni la media. Los casos que cambian de decisión entre repeticiones se listan como inestables. Una clasificación fallida es un
  caso incorrecto (nunca omitido ni leído como «sin alcance»). `c08` es correcto solo con `scope_status=none`. Correspondencia de componentes: palabras clave
  sobre nombre y descripción, uno a uno y voraz (el método del arnés). Los componentes esperados nunca se entregan al clasificador ni al agente.
* *Retrieval (1.4)*: consultas y palabras clave fijadas en `RETRIEVAL_EXPECTATIONS` (3 consultas por componente). Métricas: precisión@k, fracción de consultas con
  algún resultado relevante, distancias y horas utilizables. Componentes con cobertura esperada (backend, analítica): ≥ 2/3 de consultas con resultado relevante
  y precisión media ≥ 0,4; sin cobertura esperada (SAP, móvil): ningún resultado relevante (deben quedar `unbudgeted`). La regla de palabras clave es un proxy: la
  lectura semántica de los resultados es del propietario.
* *Autonomía real (10.3)*: `stopped_reason=completed` sin forzarla un límite, más de una llamada a `search_budgets` y todos los componentes del manifiesto
  buscados, `calculate_estimate` verificado contra el libro de evidencia, iteraciones por debajo de `AGENT_MAX_ITERATIONS` y coste por debajo del límite; las
  tres ejecuciones deben cumplirlo.
* *Resúmenes de razonamiento*: se registran por paso los que devuelve la API; su ausencia se declara y nunca se inventan ni cuentan como fallo.
* *Calidad y coherencia*: estimación completa aceptada por los controles de S11 (sin `quality_rejected`), cifras iguales a las horas canónicas del libro,
  discrepancias de la narrativa contadas y confianza según la política vigente.
* *Abstención (10.5)*: SAP y móvil `unbudgeted` → `out_of_scope`, prefijo `Out of scope:`, coste 0 y los componentes sin cobertura nombrados, sin cifras inventadas.
* *Consumo y latencia*: coste por ejecución frente a 1,00 USD, duración frente a 480 s (bucle) y 570 s (solicitud) con máximo y mediana de las repeticiones.
* *Parada*: modelo no disponible, fallo sistemático del proveedor o presupuesto agotado detienen la etapa; nunca se avanza sola a la siguiente.

### Verificación integral (grupo 9) y hallazgos de la fase 8
- **Entorno**: dos sesiones coincidieron sobre el repositorio; la otra se detuvo por decisión del propietario y su trabajo en disco (arnés `run_agent_s12.py`
  y `compare_strategies_s12.py`, `tests/_logcheck.py`, fixtures de proyección para Go) se revisó, ejecutó y completó, no se rehízo. Proyectos Compose propios
  (`s12-p9`, `verify-p9*`, `verify-s11p9`), una carga pesada a la vez, contador EXT4 sin cambios (0), todos retirados con `down -v`.
- **Caché semántica adaptativa: deshabilitada** (solo en la ruta adaptativa; la de CAG no se toca). Una similitud alta no garantiza el mismo alcance (un
  componente más o menos, otra integración) y la consulta ocurre antes de que el router vea el alcance, así que no hay garantía suficiente de preservarlo.
  Solo sirve la caché exacta (clave con la solicitud completa y el espacio de nombres). Pruebas: texto idéntico → acierto; otro espaciado, un componente
  más, un componente menos o una integración distinta → fallo y nueva clasificación; cambios de proyección, modelos, retrieval, calidad y contexto de
  autorización → fallo; la caché semántica no se consulta ni se escribe. Se conserva no almacenar abstenciones ni incompletos.
- **Plazo desde la entrada (corrección)**: el plazo arrancaba dentro de `conductor.run` y dejaba fuera guardrails, caché y la espera del cerrojo de sesión;
  además la llamada de metadatos del `commit` (hasta `llm_timeout` × (`llm_retries` + 1) = 180 s) podía sobrepasar los 600 s de Go. Ahora `start_deadline`
  se toma en la entrada (`from_transcript`, `EstimationPipeline.run`, `SessionEstimationService.estimate`), `deadline_at` solo acorta, y la llamada de
  metadatos se acota por el mismo plazo. Sin cambiar ningún valor: 480 s (bucle) < 570 s (solicitud) < 600 s (Go) < 615 s (Nginx); el margen de 30 s cubre
  persistencia y serialización. (Resuelto en la fase 10A: ver «Plazo residual».)
- **Frontera de privacidad**: la autorización de servidor es global al proceso; se aprueba solo para la pila de evaluación aislada. La configuración operativa
  (`.env.example`, Compose raíz) tiene `ADAPTIVE_ESTIMATION_ENABLED=false` y ninguna `ADAPTIVE_STATEFUL_*` (pruebas y `grep` sobre los Compose). La separación de
  entornos se acredita por configuración, no por una barrera técnica por solicitud: no hay autenticación por usuario ni variante stateless (fuera de alcance).
- **Cobertura E2E adaptativa mínima**: `tests/adaptive_fixture.py` (FastAPI real con conductor, pipeline, sesiones, guardrails e historial reales; clasificador,
  agente, recuperación y generadores simulados), `verify-e2e.sh adaptive` y el modo `adaptive` de `e2e.mjs`, con Nginx y Go reales. Todo lo que devuelve es
  simulado. React no cambió; el cliente del E2E es Node: lo que prueba el frontend real son sus 175 pruebas Vitest, que incluyen la presentación de una
  abstención («No estimable», sin cifras).
- **Consumo de retrieval**: ver el plan del grupo 10; el código registra una cota superior (`bound_embedding_tokens`) apartada de los tokens de LLM.
- **Revisión de logging (9.4)**: las pruebas `capsys` restantes (`test_logging.py`, `test_ingestion_core.py`) afirman primero la presencia del evento esperado,
  no son vacuas y no se tocaron; las de privacidad de Responses y agente usan `capture_logs` con `require_event`, y se añadieron las del conductor, el router, el
  dispatcher, RAG, caché y legado. Los asistentes fallan ante una captura vacía.

### Plazo residual (fase 10A)
La compresión de sesión y la moderación de la ruta SSE quedaban fuera del plazo común. Corrección mínima con `start_deadline`/`deadline_at`:
* `within_deadline` acota una operación por el plazo absoluto de la solicitud (error controlado `timeout`; la cancelación se propaga) y nunca lo reinicia ni lo amplía;
* los guardrails (moderación incluida) se acotan por ese plazo; `check_input` toma el plazo al entrar en una solicitud en streaming y el `run` siguiente lo
  reutiliza (la firma de `check_input` no cambia: el arnés de integración de Go la sobrescribe; una regresión inicial de esa firma la detectó ese arnés y se corrigió);
* la espera del cerrojo de sesión se acota por el plazo; en un turno adaptativo, la compresión posterior se omite si el plazo ya se agotó (los turnos retirados
  quedan en cola) y, si expira dentro, se degrada como un fallo de resumen existente; la compresión del camino CAG no cambia;
* los controles son deterministas (pruebas con retardos y cancelación): una futura medición de latencia no los sustituye. No se cambió ningún plazo ni Go ni React.

### Escenarios de aceptación por corpus
- **A. Corpus actual**: con las fuentes versionadas (2 de 4 firmes), el agente reconoce la insuficiencia de referencias para SAP y
  móvil y produce una **abstención fundamentada** (nombra los componentes sin referencias, no inventa cifras, no usa el stub en lugar
  del retrieval); la `Estimate` nativa conserva backend y analytics como estimados y SAP y móvil como `grounded=false`.
- **B. Corpus aislado de evaluación ampliado**: en un corpus **separado** del operativo, con referencias autorizadas o *fixtures*
  sintéticos identificados explícitamente como tales, el agente estima de forma completa los cuatro componentes de
  `sample_transcript_complex.txt` (sin modificar la transcripción). Prerrequisitos pendientes: autorización, definición de los
  fixtures y embeddings facturables aislados. No se crean presupuestos ni se indexa en esta fase.
Ninguno de los dos reduce criterios de relevancia; la evaluación semántica (tarea 1.4) sigue pendiente y no bloquea los grupos 2 y 3.

### Pruebas de compatibilidad con el gate (no basadas en una desigualdad)
La mediana ≤ suma no se toma como prueba. Pruebas reales con el código vigente (`numeric_anchor`, `gate_line`, `run_gate`):
1. **Conjunto de casos**: cada combinación de n ∈ {1…5} referencias, dispersiones y valores del corpus de pruebas, ensamblada y
   pasada por `run_gate(use_judge=False)` con la tolerancia por defecto 0,5 y con una más estricta (0,15): ninguna línea
   `degraded`.
2. **Sensibilidad (mutación)**: con contingencia 0,6 o una referencia sustituida por otra mayor, el gate **sí** degrada (la
   prueba demuestra que puede fallar).
3. **Juez**: con un generador falso que respalda y que rechaza una línea; el juez se invoca una sola vez.
4. **Citas**: `fabricated_source_ids` vacío, `citation_report` `grounded`, evidencia literal contenida en el chunk, `check_coherence`.
5. **Inmutabilidad**: un guion del modelo que reescribe totales o importes no altera el resultado.
6. **Regresión**: las suites existentes de S9–S11 y `verify-ragas-s11.sh` sin cambios de umbral.
Si alguna combinación degradara, se corrige el diseño de la contingencia o de la cita, **no** el umbral.

### Resto de decisiones
- **Capas**: agente puro en `generation/agentic/` (sin importar `rag`); adaptadores y conductor en `domain/`; `responses.py` en
  `foundation/llm/`. Sin nuevas excepciones en `test_layer_dependencies.py`.
- **Tool calls secuenciales** (`parallel_tool_calls=false`); `reasoning={"effort", "summary":"auto"}`.
- **`aumentación`** no aplica al agente (no hay bloque único de contexto); se conserva en `rag`.
- **Observabilidad**: un evento `estimate_strategy_completed` por solicitud (estrategia incl. `legacy_cag`, modelos, tokens in/out/
  razonamiento/caché, iteraciones, tool calls, `stopped_reason`, duración, coste, `store`).
- **Arnés**: `scripts/run_agent_s12.py` invoca el agente directamente (sin router) con `--model/--effort/--stub/--out`, de modo que
  `gpt-5-mini` + transcripción simple se depuran sin selector público. Pruebas reales: datos académicos, autorización expresa,
  proyecto Compose propio; nunca en `api-test` ni en CI.

## Risks / Trade-offs

- **Cobertura del corpus**: SAP inexistente y mobile débil en las fuentes versionadas (2 de 4 firmes); relevancia semántica sin verificar (tarea 1.4); mitigada con `unbudgeted` y abstención.
- **Alcance limitado de la ruta adaptativa**: las solicitudes con opciones no predeterminadas y los turnos posteriores siguen por CAG (DP-13); sin pérdida silenciosa.
- **Abstención en proyectos con componentes sin referencias** (SAP, móvil con el corpus actual): el flujo principal los presenta «No estimable» (DP-12); el detalle parcial vive en `from-transcript`.
- **Semántica de la proyección**: EUR y semanas derivados de horas con parámetros globales (tarifa, FTE, horas/semana), sin valor implícito; duración nominal, no calendario.
- **Modelos *Deprecated***: pueden retirarse; parametrizados, con sonda de disponibilidad.
- **`store=True`**: retención en el proveedor; contenida por interruptor, alcance académico y guardrails.
- **Latencia del SSE estructurado**: un solo evento al final; dentro de los plazos vigentes.
- **Clasificador falible**: se mide con casos etiquetados; un falso `rag` degrada el detalle, un falso `agent` cuesta más.
- **Coste real** del agente: la estimación de 1,00 USD no está medida.

## Migration Plan

Aditivo; sin migraciones. Despliegue con `adaptive_estimation_enabled=false` (comportamiento actual). Activación en la pila
temporal para verificar; reversión apagando el interruptor. Las claves de caché del espacio adaptativo no colisionan con las actuales.

## Open Questions

### Decisiones que requieren aprobación del propietario

| ID | Estado | Pendiente de aprobación |
|---|---|---|
| DP-01…DP-10 | Resueltos por el propietario en la Fase 2 e incorporados | — |
| DP-11 | Aprobado: 60 EUR/h, 40 h/semana, 1 FTE (académico, no tarifas comerciales) | — |
| DP-12 | Aprobado: parcialidad en `Estimate`, abstención al proyectar | — (verificar que la abstención no es un coste cero válido, tarea 6.2) |
| DP-13 | Aprobado | — |
| DP-14 | Aprobado como interruptor temporal de despliegue, apagado por defecto | — |
| Corpus | 2 de 4 firmes; escenarios A (corpus actual, abstención) y B (corpus aislado ampliado) definidos | Autorización y fixtures del escenario B; tarea 1.4 |
