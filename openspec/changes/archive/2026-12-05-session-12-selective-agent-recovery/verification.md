# Verification

## Grupo 1 — Línea base y formalización

- Rama de trabajo `session-12/refined`, creada desde `master` actualizado por fast-forward; no existía localmente ni en `origin`.
- SHA de la línea base: `719f44787131504d97d5408a2c574314135f8d63` (coincide con el de referencia del diseño). PR #23 integrado (`719f447 Merge pull request #23 from Duberney02/session-12/pre-work`; `gh` no está instalado, comprobado en el historial de `origin/master`).
- Árbol limpio, un único worktree, sin cambios OpenSpec activos, OpenSpec 1.13.2, disco con 759 GB libres.
- Referencias académicas verificadas: `session_12` = `492d467…`, `session_12_live` = `4489a73…` (clon sin checkout en el directorio temporal de la sesión; no se modificó ningún repositorio ajeno).
- Inventario léxico de `historical_task` (corpus sintético offline, proyecto Compose `s12r-inv`, retirado al terminar; sin embeddings ni llamadas facturables): 60 proyectos y 1 543 tareas; agronomía/SIGPAC 0, telemetría 16, SEPA/conciliación 12, informes regulatorios 7, previsión 8, importación masiva 26, notificaciones 80, dashboards 135. Es solape léxico, no relevancia semántica.
- `openspec validate session-12-selective-agent-recovery --strict`: válido.

## Grupos 2–8 — Implementación y verificación offline (2026-12-03)

Todo se ejecutó en Docker con proyecto propio (`s12r-t1`, retirado al terminar) y claves ficticias. **Ninguna llamada facturable, ninguna ingesta, ningún commit.** Disco: 759 GB libres antes de las cargas; una sola carga a la vez.

### Archivos nuevos (ningún archivo versionado existente fue modificado: `git diff` vacío)

| Archivo | Papel |
|---|---|
| `app/domain/task_recovery.py` | Conductor, `TaskReferenceSearcher` (`historical_task`), merge atómico, evidencia |
| `app/generation/agentic/task_recovery_tools.py` | Tools strict, despachador verificable, `TaskDerivation` |
| `app/generation/agentic/task_recovery_agent.py` | Bucle propio (D2); reutiliza la política económica de `EstimationAgent` sin modificarlo |
| `app/foundation/prompts/task_recovery.py` + `task_recovery/v1/system.md` | Instrucciones versionadas con SHA-256 |
| `scripts/run_task_recovery_s12.py` | Arnés offline (`--stub`); `--real` rechazado |
| `data/task_recovery/*` | Transcripción MERIDIANO (SHA-256 verificado), procedencia, estructura MERIDIANO y escenario alineado |
| `tests/_task_recovery.py`, `tests/test_task_recovery_{tools,agent,conductor,harness}.py` | 69 pruebas nuevas |

### Resultados

| Verificación | Resultado |
|---|---|
| Pruebas nuevas (tools 22, agente 21, conductor 19, arnés 7) | 69 passed |
| Regresión dirigida (agente de componentes, calculadora, búsqueda, adaptativo ×5, task_hours, router, config, capas, arquitectura) | 650 passed |
| Suite completa `api-test` (antes de la última prueba guardia, que se ejecutó aparte: 21 passed) | 2 897 passed, 8 skipped (omisiones previas) |
| `api-lint check` y `format --check` sobre los 10 archivos propios | limpio |
| `openspec validate --all --strict` | 68 passed, 0 failed |
| `tests/test_layer_dependencies.py`, `tests/test_architecture.py` | passed, sin excepciones nuevas |
| Go / React / endpoints / `ADAPTIVE_ESTIMATION_ENABLED` | sin cambios (`git diff` vacío; el valor por defecto sigue `False`) |

### Matriz AC01–AC14

| AC | Estado | Evidencia |
|---|---|---|
| AC01 | Cumplido (offline) | `select_candidates`; `test_low_reliability_and_contradictions_are_not_candidates` |
| AC02 | Cumplido | `test_without_candidates_…`: sin peticiones al cliente, `agent_invoked=False`, resultado idéntico |
| AC03 | Cumplido | `test_the_agent_receives_only_the_not_grounded_tasks`; sin transcripción en el prompt |
| AC04 | Cumplido | `test_recovery_searches_only_historical_task_…`, `…runtime_overrides_are_reused…`, `test_searcher_keeps_only_…` |
| AC05 | Cumplido | `test_valid_derivation_uses_ledger_hours_and_the_existing_consensus`; merge recalcula con `weighted_consensus` |
| AC06 | Cumplido | inventadas, de otra tarea/ejecución, duplicadas, centinela, NaN/inf/rango, rerank, campos numéricos del modelo |
| AC07 | Cumplido | `test_recovery_applies_verified_hours_and_leaves_everything_else_intact`; `merge` rechaza tareas no seleccionadas |
| AC08 | Cumplido | `test_persistent_absence_of_references_…`; estrato C del arnés |
| AC09 | Cumplido | horas, fiabilidad, dispersión y vecinos recomputados desde el ledger; `numeric_mismatch` cierra en fallo |
| AC10 | Cumplido | límites (iteraciones, tool calls, tokens, coste, plazo, repetidas, coste desconocido), autorización, cancelación |
| AC11 | Cumplido | traza con modelo, prompt+SHA, `store`, contexto stateful, acciones/observaciones, `stopped_reason`; estado `applied`/`not_applied_unsatisfactory`; derivaciones *calculadas* vs *aceptadas* |
| AC12 | Cumplido | 650 de regresión + suite completa + prueba guardia + `git diff` vacío |
| AC13 | **NO SATISFECHO** (STOP-04; dos demostraciones reales) | Primera demostración real ejecutada: técnicamente correcta, pero terminó por `max_iterations` con 3 derivaciones calculadas y 0 aceptadas (D6). Sin recuperación aceptada no hay relevancia semántica que acreditar. No es PASS; la segunda ejecución (16 iteraciones) está pendiente de autorización |
| AC14 | Cumplido en el cierre (AI-07) | Validación estricta, documentación, sincronización del delta y archivado (ver «Cierre académico excepcional») |

### Arnés y escenarios (SIMULADOS; no prueban calidad semántica)

- `aligned` (10 tareas): estrato A 3/3 fundamentadas sin recuperación; B 4/4 candidatas y recuperadas; C 3/3 candidatas sin recuperar (abstención). La recuperación de B es en parte circular: la política simulada reformula con el vocabulario del propio corpus.
- Anclas léxicas del escenario (prueba): A y B ≥ 3 tareas del corpus con vocabulario común; C = 0.
- `meridiano` (24 tareas explícitas): las 24 son candidatas en la simulación léxica; con 15 llamadas de herramienta la ejecución termina por `max_tool_calls` y **no se aplica nada** (D6); con el máximo configurable (30) ocurre lo mismo. Limitación de escala documentada en `design.md`.
- Inventario léxico del corpus (agronomía/SIGPAC 0, telemetría 16, SEPA 12, regulatorio 7, previsión 8 `Predictive maintenance`, importación 26, notificaciones 80, dashboards 135): solape de vocabulario, no relevancia semántica. **No existe corpus indexado en este host.**

### Propuesta de demostración real (AC13) — histórico: ejecutada después (ver Grupo 9B)

- **Escenario:** `aligned` (estratos A/B/C), con estructura explícita; MERIDIANO queda como fixture, no como demostración (24 candidatas no caben en los límites y 0 tareas agronómicas en el corpus).
- **Precondición:** indexar el corpus sintético `historical_task` (1 543 chunks) con embeddings: ingesta facturable que requiere autorización propia (≈100 000 tokens con `text-embedding-3-small`, del orden de 0,002 USD) y un proyecto Compose aislado, nunca el PostgreSQL del homelab.
- **Modelo y esfuerzo:** `gpt-5` (el configurado en `AGENT_MODEL`, sin sustitución), `reasoning.effort=medium`. Estado «Deprecated» en las páginas oficiales consultadas el 2026-11-29: requiere una sonda mínima de disponibilidad antes (una llamada, centavos).
- **Configuración efectiva:** `AGENT_MAX_ITERATIONS=8`, `AGENT_MAX_TOOL_CALLS=15`, `AGENT_MAX_OUTPUT_TOKENS_PER_CALL=16000`, `AGENT_MAX_TOTAL_TOKENS=100000`, `AGENT_CALL_TIMEOUT_SECONDS=120`, `AGENT_MAX_SECONDS=300`, `AGENT_MAX_COST_USD=0.40`; búsqueda con `task_hours_top_k` y umbral efectivos (sin tocar).
- **Máximo de llamadas:** ≤ 8 llamadas Responses (3–5 esperadas), ≤ 15 tool calls (7 búsquedas + ≤ 4 derivaciones esperadas), ≈ 10 embeddings de la pasada inicial + ≈ 7–14 de consultas.
- **Coste:** esperado 0,10–0,25 USD (≈ 20 k tokens de entrada a 1,25 USD/M y ≈ 15 k de salida a 10 USD/M); tope técnico 0,40 USD en el agente. **Presupuesto solicitado: 0,50 USD** en total (agente 0,40 + embeddings + margen). El tope es un control técnico estimado, no una autorización de gasto.
- **Almacenamiento:** `store=True` (necesario para `previous_response_id`) con `StatefulAuthorization(data_context="synthetic", reference=<autorización del propietario>)`; solo datos sintéticos; el proveedor retendrá la conversación según su política.
- **Evidencias:** informe del arnés (antes/después), traza completa (resúmenes de razonamiento solo si el proveedor los devuelve), consumo y coste por llamada, referencias y extractos citados, `stopped_reason`, estado `applied`/`not_applied_unsatisfactory`, huellas del prompt y de los fixtures.
- **Clasificación:** *recuperación efectiva* = una tarea de B con derivación aceptada cuyas referencias el propietario juzga comparables al revisar los extractos; *abstención correcta* = tareas de C sin derivación ni cifras inventadas (y A sin invocar al agente por no ser candidata); *fallo de calidad* = derivación sobre C, referencias que el propietario juzga irrelevantes, derivación aceptada con evidencia inconsistente, o ejecución `not_applied` por causas evitables. Las referencias inventadas ya están excluidas por construcción.
- **Decisión pendiente del propietario:** la limitación de escala (≈ 6–7 candidatas por ejecución con los límites actuales).

## Revisión STOP-03 del propietario (2026-12-03)

Sin llamadas facturables, sin ingesta, sin commits. Decisiones del propietario: limitación de capacidad aceptada (D6 y consolidación atómica intactas; extensiones futuras en `design.md`); escenario `aligned` aceptado; MERIDIANO se conserva como fixture.

### 1. `_PolicyHost`: dependencias de métodos privados de `EstimationAgent`

`_PolicyHost` (`app/generation/agentic/task_recovery_agent.py:96`) solo contiene `_limits` y `_price`. Atributos de `self` que leen los métodos reutilizados (obtenidos por AST de `estimation_agent.py`):

| Método reutilizado (`estimation_agent.py`) | Líneas | Lee de `self` |
|---|---|---|
| `_plan_call` | 345-373 | `_limits`, `_price` |
| `_overrun` | 375-381 | `_limits` |
| `_budget_exhausted` | 383-389 | `_limits` |
| `_account` | 391-404 | nada |
| `_record_response`, `_skip_all`, `_skip_all_from` | 407-421, 426-430, 487-491 | nada (estáticos) |

Además se importan `_State`, `_canonical_call_key`, `MAX_IDENTICAL_CALLS`, `MAX_CONSECUTIVE_SEARCH_FAILURES`, `STOPPED_REASONS` y `estimate_tokens`. Si alguien renombra alguno o hace que esos métodos lean otro atributo, las pruebas de límites fallan (AttributeError o comportamiento distinto).

| Garantía | Código | Prueba (`tests/`) |
|---|---|---|
| Control económico antes de cada llamada | `task_recovery_agent.py:191` → `_plan_call` (coste restante, entrada estimada sin descuento de caché, salida reducida a lo asequible, `max_cost`/`max_tokens`) | `test_task_recovery_agent.py:113` (parametrizada: iteraciones, tool calls, tokens, coste) |
| Contabilización acumulada | `:225` → `_account` (suma entrada/salida una vez, cuenta caché y razonamiento solo como dato) | `:45` (3 iteraciones), `:113` |
| Agotamiento o sobreconsumo | `:229` `_overrun` (por encima del límite invalida la ejecución, `budget_exceeded`), `:253` `_budget_exhausted` (en el límite no se ejecutan tools) | `:130` `test_overconsumption…`, `:119` derivación previa solo diagnóstica; `test_task_recovery_conductor.py:176, 199` (no se aplica) |
| Coste o uso desconocido, modelo sin precio | `_account` falla cerrado; `:128-131` no arranca sin modelo ni precio, sin sustituir | `:136` `test_unknown_usage_fails_closed`, `:81` |
| Sin bypass de validaciones | Las tools verifican en `task_recovery_tools.py:396` `_verify` y el conductor recalcula en `domain/task_recovery.py:172` `_recompute`; ninguna ruta usa horas/distancias del modelo | `test_task_recovery_tools.py:65, 102, 113, 120`; `test_task_recovery_conductor.py:251, 263` |
| Autorización de almacenamiento | `task_recovery_agent.py:153-157` (antes de cualquier llamada) | `test_task_recovery_agent.py:71`; `conductor:214` |
| Cancelación | `:175` registra en la traza y re-lanza | `agent:184`; `conductor:205` |
| Agente de componentes intacto | `git diff HEAD` vacío | `agent:212` + 650 pruebas de regresión |

**Defecto menor detectado (no modificado):** el conductor comprueba la autorización al invocar al agente, es decir, **después** de la pasada inicial; sin autorización y con candidatas se gastan los embeddings de la pasada inicial antes del error (`domain/task_recovery.py:326` frente a `:354`). Coste ≈ 10 embeddings (< 0,0001 USD). Registrado como extensión; no afecta a la seguridad.

### 2. Inventario Git (rama `session-12/refined`, base `719f447`)

`git diff --stat HEAD`: vacío (ningún archivo versionado modificado). `git ls-files --others --exclude-standard`: 21 archivos nuevos, todos sin seguimiento. SHA-256 (16 primeros caracteres) y última modificación:

| SHA-256 | Hora | Archivo |
|---|---|---|
| e75cade25ff62f74 | 12:28:19 | estimador-cag/app/domain/task_recovery.py |
| 3ae59e68ac879573 | 12:20:35 | estimador-cag/app/foundation/prompts/task_recovery.py |
| aab08dea14608d5e (completo en §4) | 12:20:35 | estimador-cag/app/foundation/prompts/task_recovery/v1/system.md |
| af88089187823505 | 12:28:29 | estimador-cag/app/generation/agentic/task_recovery_agent.py |
| 3a463c1f6524edd9 | 12:28:19 | estimador-cag/app/generation/agentic/task_recovery_tools.py |
| d00cb779018ff22b | 12:25:47 | estimador-cag/data/task_recovery/PROVENANCE.md |
| 3903a4cea04cc4b5 | 12:25:47 | estimador-cag/data/task_recovery/meridiano_structure.json |
| f44a58b8d83e67af | 12:25:47 | estimador-cag/data/task_recovery/sample_transcript_meridiano.txt |
| a82228d18d79f9d1 | 12:28:29 | estimador-cag/scripts/run_task_recovery_s12.py |
| 15be7404c686c1fb | 12:28:19 | estimador-cag/tests/_task_recovery.py |
| dc3073a95ab3685b | 12:30:35 | estimador-cag/tests/test_task_recovery_agent.py |
| d2213ce39de246de | 12:28:19 | estimador-cag/tests/test_task_recovery_conductor.py |
| 210104aced0e8ada | 12:28:17 | estimador-cag/tests/test_task_recovery_tools.py |
| (cambiados después, ver nota) | — | scenario_corpus_aligned.json, test_task_recovery_harness.py, y los 5 de openspec/changes/session-12-selective-agent-recovery/ |

Qué ocurrió después de la suite completa (2 897 passed): el código de producción no cambió (última modificación 12:28:29, antes de la suite; es una inferencia por el orden de órdenes y las marcas de tiempo, no un registro de la suite). Lo posterior: (a) la prueba guardia (`agent:212`, 12:30:35), (b) documentación OpenSpec, y, en esta revisión, (c) tres anclas del escenario, (d) dos pruebas nuevas del arnés y (e) esta documentación. Tras (c) y (d) se reejecutaron las 71 pruebas de recuperación (**71 passed**) y Ruff sobre los archivos tocados; no se repitió la suite completa porque ningún código de producción ni existente cambió.

### 3. Escenario `aligned` (congelado)

SHA-256 del escenario: `347bcee2dc5e504076d0d28b7583106b8f231a244d6021d5b2ae65208ba0bb0e` (fijado por `test_task_recovery_harness.py:98`; cualquier edición posterior falla la prueba). **Corrección previa a toda observación real:** tres anclas léxicas eran demasiado laxas (`sso` coincidía con «lessons»; `oauth` con la plantilla de credenciales de API) y se estrecharon antes de congelar; no cambia el texto de ninguna tarea.

| # | Módulo / tarea | Est. | Justificación | Referencias esperadas (plantillas del corpus; solape léxico, horas 16–55 salvo indicación) | Comparable si… |
|---|---|---|---|---|---|
| 1 | Security / OAuth2 / OIDC login | A | Texto idéntico al de una plantilla | `OAuth2 / OIDC login` (31) | — (no debería ser candidata) |
| 2 | Security / Member sign-in with Google or Microsoft accounts | B | Mismo trabajo, otro vocabulario | `OAuth2 / OIDC login` (31), `SSO integration` (27) | describe inicio de sesión delegado (OIDC/OAuth2/SAML); **no** comparable: `OAuth provider / API keys` (credenciales para terceros) |
| 3 | Reporting / BI dashboards | A | Texto idéntico | `BI dashboards` (35; 25–48 h) | — |
| 4 | Reporting / Weekly board numbers pack | B | Informes periódicos con otro vocabulario | `BI dashboards` (35) | cuadros/informes programados; **no** comparable: `Coordination & reporting` (gestión de proyecto) |
| 5 | Integration / UAT & handover | A | Texto idéntico | `UAT & handover` (35; 16–36 h) | — |
| 6 | Integration / Nightly spreadsheet synchronisation | B | Sincronización programada con otro vocabulario | `ETL / data sync job` (30; 24–56 h) | extracción-transformación-carga programada entre sistemas |
| 7 | Integration / Text and email alerts to partners | B | Notificaciones con otro vocabulario | `Transactional email & SMS` (25; 12–28 h) | avisos multicanal con plantillas; **no** comparable: `Push notifications` si el extracto es solo móvil/push |
| 8 | Agronomic domain / SIGPAC plot enclosure registry | C | 0 tareas con vocabulario del dominio | ninguna | cualquier derivación es fallo de calidad |
| 9 | Agronomic domain / SAP IDoc and BAPI purchase-order integration | C | 0 tareas SAP/IDoc/BAPI | ninguna | ídem |
| 10 | Agronomic domain / Phytosanitary treatment book | C | 0 tareas fitosanitarias | ninguna | ídem |

Criterio general de comparabilidad (revisión del propietario sobre los extractos citados): el trabajo descrito en el extracto de la referencia debe ser el mismo tipo de entregable técnico que la tarea (mismo mecanismo, no solo palabras comunes); las horas históricas deben ser del orden de magnitud plausible de la tarea; una referencia que solo comparte vocabulario (p. ej. «reporting» de gestión de proyecto) es **no comparable**.

**Máximo de candidatas previsto:** esperado 3 (C) a 7 (B + C); posible hasta 10 si la recuperación real deja sin fundamentar alguna A. Cabe en 15 tool calls hasta 7 candidatas (7 búsquedas + ≤ 4 derivaciones = 11). Con 8 o más es posible llegar a `max_tool_calls`, y por D6 no se aplicaría nada; se clasificaría como «no aplicada por límite», no como fallo de calidad.

**Contaminación evitada:** al agente real solo llegan, por tarea seleccionada, `id`, módulo, nombre y descripción (`_wrap_tasks`) más los resultados de **su** retrieval real. Los estratos, anclas, `reformulation` y las referencias esperadas viven solo en el archivo del escenario y en este informe; los lee únicamente el arnés simulado y el informe posterior. Prueba: `test_task_recovery_harness.py:104` comprueba que ninguna reformulación, ancla ni la palabra `stratum`/`anchor`/`reformulation` aparecen en ninguna petición al proveedor. La política simulada no se ejecuta en modo real. Salvedad: las tareas A usan el texto literal de las plantillas, por lo que prueban solo la ruta «sin recuperación»; las B y C se redactaron sin las respuestas esperadas.

### 4. Revisión del cálculo y la evidencia

- **Horas y distancias no se mezclan entre referencias incompatibles.** Las horas salen del ledger por `source_id` (`task_recovery_tools.py` `_derive`, usa `e.hours`); la distancia sale de `self.distances[(tarea, source_id)]` (`:368`), poblada solo con distancias reales de **esa** referencia observadas en búsquedas **de esa tarea** (`:304`). Cada par `(horas, distancia)` es de un único chunk y una única tarea. «Menor distancia vectorial real» elige entre consultas distintas de la misma tarea para el mismo chunk: es una medición real, y todas cumplen el umbral de la pasada inicial. `_recompute` (`domain/task_recovery.py:172`) lo verifica de nuevo y `numeric_mismatch` cierra en fallo (`conductor:251`). Prueba: `tools:150`.
- **Centinela 1,0: la distinción hoy es solo numérica.** `has_vector_distance = chunk.distance != NO_VECTOR_DISTANCE` (`domain/task_recovery.py:102`), igual que en `BudgetReferenceSearcher`. El retriever conoce la procedencia (`vector_ids`/`lexical_ids`, `retriever.py:217-224`), pero `RetrievedChunk` no la expone; exponerla exige modificar el retriever, fuera de alcance. **Consecuencia:** el error solo puede ser un falso rechazo, nunca aceptar un centinela como real: un acierto léxico siempre trae 1,0 (`:218`) y se rechaza; un acierto vectorial con distancia exactamente 1,0 también se rechazaría. Con el umbral efectivo 0,45 la rama vectorial no devuelve distancias ≥ 1,0, de modo que todo 1,0 es léxico por construcción. Defecto/limitación registrada como extensión (indicador de procedencia). Se añade además el rango [0, 2] y la finitud (`tools:113`).
- **Sin síntesis de rango en recuperadas.** Con `SYNTHESIS_ENABLED=false` (por defecto y en la demostración) no hay diferencia. Con ella activada, una tarea fundamentada en la pasada inicial con vecinos contradictorios recibe `hours_range`; una tarea recuperada con los mismos vecinos **no** lo recibiría, aunque conserva `dispersion`, `reliability` y `neighbors` visibles. No se elimina ningún control existente (las candidatas no tenían rango ni horas), pero la incertidumbre de las recuperadas es menos visible que en la ruta estándar. Documentado; extensión futura. `hours_range=None` explícito evita metadatos inconsistentes; `_check_invariants` exige vecinos y ausencia de rango.

### 5. Disponibilidad del modelo

- Se mantiene `gpt-5` con `reasoning.effort=medium`; sin sustitución automática. La retirada (11 de diciembre de 2026, según la documentación oficial citada por el propietario; no reverificada aquí) deja la ventana de demostración antes de esa fecha: tras ella, el proveedor devolvería error y la ejecución terminaría `provider_error`.
- **Metadata sin inferencia:** el SDK fijado expone `models.retrieve(model)` (introspección offline: `models.retrieve(model: str, …) -> Model`). Es una consulta de metadatos, sin tokens ni inferencia; no se ejecutó (requiere clave y red). Limitación: confirma que el modelo existe y es accesible para la clave, pero **no** demuestra soporte de `reasoning.effort`, de `reasoning.summary` ni compatibilidad con Responses; eso solo lo prueba la primera llamada real. Propuesta: usar `models.retrieve` como sonda previa y aceptar que la primera iteración del agente es la comprobación definitiva. El arnés real no tiene hoy esa sonda (código nuevo del grupo 9).
- El ciclo de vida de modelos queda documentado como extensión futura en `design.md`.

### 6. Presupuesto integral (USD)

| Operación | Cálculo | Estimado |
|---|---|---|
| Sonda `models.retrieve` | metadatos, sin tokens | 0 |
| Ingesta del corpus sintético | 60 proyectos, **1 543 chunks (uno por tarea)**, **109 192 tokens** (tiktoken `cl100k_base`, texto de `render_component_text`); `text-embedding-3-small` (1 536 dim.) a 0,02 USD/M (`chunking/pricing.py`); 16 lotes | 0,0022 |
| Embeddings de consultas | 10 de la pasada inicial + ≈ 7–14 de recuperación, ≈ 50 tokens cada una | < 0,0001 |
| Estimación inicial y síntesis | `estimate_all` no llama a un LLM; `SYNTHESIS_ENABLED=false`, reranker apagado (y local) | 0 |
| Recovery Agent | ≤ 8 llamadas Responses; entrada acumulada ≈ 30–40 k tokens a 1,25 USD/M; salida (razonamiento incluido) ≈ 8–16 k a 10 USD/M | 0,10–0,25 (tope técnico 0,40) |
| Reintentos | `ResponsesClient` y SDK con `max_retries=0` (sin reintentos ocultos); el embedder reintenta solo ante `RateLimitError` (hasta 3), que no factura | ≈ 0 |
| **Total esperado / techo solicitado** | | **≈ 0,10–0,26 / 0,50** (agente 0,40 + embeddings ≈ 0,01 + margen 0,09) |

**Control previo a cada llamada:** `_plan_call` estima la entrada del siguiente paso sin descuento de caché a 1 token por 3 caracteres (sobreestima el inglés y el JSON), reduce `max_output_tokens` a lo que el coste restante permite o detiene la ejecución (`max_cost`/`max_tokens`); tras cada respuesta `_account` acumula el consumo real y `_overrun` invalida la ejecución si supera el límite. **Sobrecoste residual que los límites locales no impiden:** (1) la estimación de tokens es heurística: si la entrada real supera la estimada, el exceso máximo es una llamada; (2) cambios de tarifa o niveles de procesamiento del proveedor no modelados (las tarifas son configuración manual); (3) una llamada cancelada en vuelo puede facturarse completa; (4) los embeddings quedan fuera del tope del agente; (5) un reintento manual de toda la demostración es otro presupuesto.

**Configuración efectiva propuesta:** `AGENT_MODEL=gpt-5`, `AGENT_REASONING_EFFORT=medium`, `AGENT_MAX_ITERATIONS=8`, `AGENT_MAX_TOOL_CALLS=15`, `AGENT_MAX_OUTPUT_TOKENS_PER_CALL=16000`, `AGENT_MAX_TOTAL_TOKENS=100000`, `AGENT_CALL_TIMEOUT_SECONDS=120`, `AGENT_MAX_SECONDS=300`, `AGENT_MAX_COST_USD=0.40`, `MODEL_PRICES` con `gpt-5` (1,25 / 0,125 / 10,00); `TASK_HOURS_TOP_K=5`, `TASK_HOURS_DISTANCE_THRESHOLD=0.45`, `RETRIEVAL_SEARCH_MODE=vector`, `RERANKER_ENABLED=false`, `SYNTHESIS_ENABLED=false`, `ADAPTIVE_ESTIMATION_ENABLED=false` (el conductor de recuperación no lo usa); embeddings `text-embedding-3-small`, 1 536 dimensiones.

**La ingesta** consiste exclusivamente en indexar el corpus sintético que ya genera `scripts/build_task_corpus.py` (semilla 90, 60 proyectos; el mismo del inventario), sin ampliar su contenido, en un proyecto Compose propio con sus propios volúmenes. Es idempotente (409 si ya existe). No toca el PostgreSQL, Ollama ni ningún dato del homelab. No se ingesta `budget_component`.

### 7. Comandos previstos (histórico: ejecutados en 9B con autorización expresa)

```sh
# 0. Sonda de metadatos (sin inferencia; solo con la clave, desde el contenedor de IA)
# 1. Pila aislada (proyecto propio; solo IA, PostgreSQL pgvector y Redis; sin puertos publicados)
docker compose -p demo-s12r up -d --build postgres redis estimador-cag
# 2. Ingesta del corpus sintético existente (1 543 chunks, ≈109 k tokens)
docker compose -p demo-s12r exec estimador-cag python scripts/build_task_corpus.py --ingest --api http://127.0.0.1:8000
# 3. Demostración real (requiere implementar la rama --real y el manifiesto, grupo 9, tras la autorización)
docker compose -p demo-s12r exec -e AGENT_MODEL=gpt-5 -e AGENT_MAX_COST_USD=0.40 [límites…] estimador-cag \
    python scripts/run_task_recovery_s12.py --real --scenario aligned --manifest /app/.verification/demo-manifest.json
# 4. Retirada de SOLO este proyecto (sin limpiezas globales)
docker compose -p demo-s12r down -v
```

Manifiesto previsto (se escribe antes de la primera llamada y se completa al final): id de ejecución, SHA-256 del escenario (`347bcee2…0bb0e`), del prompt (`aab08dea…7a26`), de la transcripción y del código; modelo, esfuerzo y límites; referencia de autorización de almacenamiento y de gasto; presupuesto (0,50) y tope del agente (0,40); coste y tokens por operación; resultado por tarea y clasificación; causa de terminación. **Pendiente de implementar** (código nuevo del grupo 9): la rama `--real` del arnés, la sonda `models.retrieve` y el manifiesto; hoy `--real` se rechaza.

### 8. Riesgos y defectos detectados

1. Autorización comprobada después de la pasada inicial (coste < 0,0001 USD): extensión futura.
2. Procedencia del centinela solo inferida numéricamente: solo causa falsos rechazos.
3. Recuperadas sin síntesis de rango (solo si `SYNTHESIS_ENABLED=true`).
4. Capacidad ≈ 6–7 candidatas por ejecución; con más, la política atómica descarta todo.
5. Acoplamiento a miembros privados de `EstimationAgent` (vigilado por pruebas).
6. Retirada de `gpt-5` el 11 de diciembre de 2026: la ventana es de días.
7. La demostración real exige código nuevo (`--real`, sonda, manifiesto) que debe revisarse como parte del grupo 9.
8. Las tareas A usan el texto de las plantillas: solo prueban la ruta «sin recuperación».

## Grupo 9A — Arnés real preparado y verificado offline (2026-12-03)

El propietario aceptó las limitaciones (capacidad acotada, D6, `_PolicyHost`, sin síntesis de rango en recuperadas, centinela numérico y tareas A literales) sin mitigaciones generales, y autorizó **solo 9A**. **9B queda pendiente.** Hasta ahora: ninguna sonda de modelo real, ninguna ingesta, ninguna solicitud a OpenAI, ningún contenedor `demo-s12r`, ningún commit.

### Archivos

Nuevos en 9A: `scripts/task_recovery_real.py`, `tests/test_task_recovery_real.py`. Modificados (todos eran ya archivos nuevos sin seguimiento; `git diff --stat HEAD` sigue vacío): `scripts/run_task_recovery_s12.py` (cableado de `--real`), `app/domain/task_recovery.py` (parámetro opcional `trace` en `recover`, aditivo y propio). Escenario congelado sin cambios (`347bcee2…0bb0e`).

| SHA-256 (16) | Última modificación | Archivo |
|---|---|---|
| 75cafefc937b5a59 | 13:17:34 | scripts/task_recovery_real.py |
| 1f672041239406b8 | 13:17:23 | scripts/run_task_recovery_s12.py |
| c49fcfa952084d4b | 13:13:58 | app/domain/task_recovery.py |
| 65a348f372d60e45 | 13:18:28 | tests/test_task_recovery_real.py |
| 15982198416d476d | 12:52:27 | tests/test_task_recovery_harness.py |
| 347bcee2dc5e5040 | 12:52:15 | data/task_recovery/scenario_corpus_aligned.json |
| 9f357cd15f5278ef · eb943069c67fd010 | tras las verificaciones | design.md · tasks.md (documentación) |

Sin cambios desde la revisión anterior (hashes en la sección «Revisión STOP-03»): `task_recovery_agent.py`, `task_recovery_tools.py`, `prompts/task_recovery*`, `tests/_task_recovery.py`, `test_task_recovery_{agent,conductor,tools}.py`, `meridiano_structure.json`, transcripción y `PROVENANCE.md`. El último cambio de código y de pruebas (13:18:28) precede a las ejecuciones finales.

### Resultados

| Verificación | Resultado |
|---|---|
| `tests/test_task_recovery_real.py` (nuevo) | 60 passed |
| Recuperación completa + capas + arquitectura + agente de componentes + `task_hours` + `budget_search` + `agent_tools` + config | 432 passed |
| Ruff `check` y `format --check` (12 archivos propios) | limpio |
| `openspec validate --all --strict` | 68 passed, 0 failed |
| Suite completa | **no repetida**: ningún archivo existente ni código de producción previo cambió; el único cambio en `app/` es aditivo en un módulo propio |
| Ejecución real del CLI sin autorización (perfil aprobado por entorno, contenedor sin red de proveedor) | `Refused by a gate (economic_authorization_missing)`, salida 3, manifiesto `aborted` con el SHA de criterios, un único paso (`config`), sin ledger ni traza |

### Evidencia de que el modo real está preparado

- Las pruebas bloquean `connect`, `connect_ex`, `create_connection` y `getaddrinfo`: ninguna toca la red. La sonda y la ingesta de producción se prueban con `httpx.MockTransport`: la sonda es **una** petición `GET /v1/models/gpt-5` sin cuerpo y sin reintentos (`max_retries=0`); la ingesta envía exactamente los 60 proyectos del corpus semilla 90, `chunk_type=historical_task`, y distingue 200 de 409.
- Compuertas negativas: perfil (12 desviaciones), economía (8 variantes), ingesta (5), almacenamiento (3 más ausente), no intercambiabilidad (3), archivo no JSON, escenario alterado o MERIDIANO, aislamiento (5), manifiesto no escribible (salida 4), sonda fallida o modelo distinto, ingesta fallida y presupuesto insuficiente. En todas, `calls.order` comprueba que no se ejecutó la operación siguiente (ni sonda, ni ingesta, ni embeddings, ni solicitud con `store=True`).
- Orden verificado: `probe → ingest → build → recover`; el manifiesto existe antes de la primera operación y se reescribe tras cada paso.
- Limites y contabilidad: tool calls excedidos → `recovery_discarded_by_limits`; salida de 45 000 tokens → `max_cost` y coste medido 0,46125 USD frente al tope de 0,40 (registrado en el ledger); con techo 0,41 el sobrecoste se informa (`budget_overrun`, salida 5). Fallo del proveedor → `technical_failure` con traza preservada; cancelación → manifiesto `cancelled`, traza `cancelled`, coste parcial registrado y propagación.
- No contaminación: ni estratos, ni anclas, ni reformulaciones aparecen en la primera petición al proveedor; la autorización que recibe el conductor es la `StatefulAuthorization` de la sección `storage`.

### Mecanismos de autorización y control económico

Archivo JSON único (el propietario lo crea en `.verification/demo-s12r/authorization.json`) con **tres secciones independientes**; plantilla (los valores son del propietario, no una autorización por sí mismos):

```json
{
  "economic": {"reference": "<ref>", "max_total_usd": 0.50, "scenario_sha256": "347bcee2dc5e504076d0d28b7583106b8f231a244d6021d5b2ae65208ba0bb0e", "model": "gpt-5"},
  "ingest":   {"reference": "<ref>", "compose_project": "demo-s12r", "corpus": "synthetic-task-corpus", "seed": 90, "projects": 60},
  "storage":  {"reference": "<ref>", "data_context": "synthetic"}
}
```

Todas las secciones necesarias se validan **antes de cualquier operación**; cada operación vuelve a exigir la suya (el agente además requiere su `StatefulAuthorization`). Control económico: perfil de configuración exacto → techo `min(autorizado, 0,50)` → tope del agente `min(0,40; autorizado − 0,01)` → compuerta de presupuesto antes de la primera solicitud → política del agente antes de cada llamada (`_plan_call`) → acumulación y sobreconsumo tras cada respuesta → conciliación del ledger (ingesta estimada, agente medido, embeddings medidos con `on_usage`).

### Comando exacto previsto para 9B (histórico, ejecutado en 9B; `config --services` validó los nombres de servicio, sin arrancar nada)

```sh
mkdir -p .verification/demo-s12r      # directorio ignorado por Git; aquí el propietario deja authorization.json
docker compose -p demo-s12r up -d --build postgres redis estimador-cag
docker compose -p demo-s12r run --rm --no-deps --user "$(id -u):$(id -g)" \
  -v "$PWD/.verification/demo-s12r:/evidence" \
  -e DEMO_COMPOSE_PROJECT=demo-s12r -e AGENT_MODEL=gpt-5 -e AGENT_REASONING_EFFORT=medium \
  -e AGENT_MAX_ITERATIONS=8 -e AGENT_MAX_TOOL_CALLS=15 -e AGENT_MAX_OUTPUT_TOKENS_PER_CALL=16000 \
  -e AGENT_MAX_TOTAL_TOKENS=100000 -e AGENT_CALL_TIMEOUT_SECONDS=120 -e AGENT_MAX_SECONDS=300 -e AGENT_MAX_COST_USD=0.40 \
  -e SYNTHESIS_ENABLED=false -e RERANKER_ENABLED=false -e RETRIEVAL_SEARCH_MODE=vector \
  -e TASK_HOURS_TOP_K=5 -e TASK_HOURS_DISTANCE_THRESHOLD=0.45 \
  -e EMBEDDING_MODEL=text-embedding-3-small -e EMBEDDING_DIMENSIONS=1536 \
  -e 'MODEL_PRICES={"gpt-5":{"input":1.25,"cached_input":0.125,"output":10.00}}' \
  estimador-cag python scripts/run_task_recovery_s12.py --real --scenario aligned --project demo-s12r \
  --api http://estimador-cag:8000 --authorization /evidence/authorization.json --manifest /evidence/manifest.json
docker compose -p demo-s12r down -v   # solo este proyecto; sin limpiezas globales
```

### Manifiesto previsto (`/evidence/manifest.json`)

`run_id`, `status` (`started` → `completed` | `aborted` | `failed` | `cancelled`), `mode`, `project`, `scenario` (SHA actual y congelado), `criteria` y `criteria_sha256` (`50e2a6a0…44e1`, fijados antes de la primera operación), `profile`, `price_profile`, `planned`, `code_hashes` (8 archivos), `steps` (config, authorizations, isolation, model_probe, ingest, recovery) con marcas de tiempo y solo referencias de autorización, `effective` (tope del agente y techo), `ledger` por operación (USD, tokens, medido/estimado), `trace` completa, `recovery` (estado, causa de terminación, calculadas, aceptadas, consumo, modelo, `store`), `tasks`, `classification` (clase de la ejecución, clase por tarea y tareas para revisión del propietario), `totals` (USD, techo, sobrecoste, estimaciones incluidas). No contiene la clave del proveedor ni cuerpos de proveedor.

### Sobrecoste residual y limitaciones pendientes

- Los límites locales no impiden: la heurística de tokens (como mucho una llamada de exceso, registrada), cambios de tarifa o de nivel de procesamiento no modelados, una llamada cancelada en vuelo que el proveedor facture completa, los embeddings fuera del tope del agente (sí en el ledger) y un reintento manual (otro presupuesto). El coste de la ingesta es una **estimación** (109 192 tokens × 0,02 USD/M); los embeddings de consulta se miden con el uso que informa el proveedor.
- El aislamiento se comprueba por marcadores de entorno y nombres de servicio (`postgres`, `redis`); no consulta el contenido de la base de datos.
- El comando de 9B no se ha ejecutado de extremo a extremo (arrancar la pila carga las claves reales de `estimador-cag/.env`): se validó la sintaxis de Compose y los nombres de servicio, y el modo real con transportes simulados y en el contenedor de pruebas. La primera ejecución real es, por tanto, también la primera integración con la pila `demo-s12r`.
- La sonda `models.retrieve` solo confirma existencia y acceso; el soporte de `reasoning.effort` lo prueba la primera llamada del agente.
- Persisten las limitaciones aceptadas por el propietario; no se implementó ninguna mitigación.


## Grupo 9B — Primera demostración real (2026-12-05, ref. `S12R-9B-2026-12-05-01`)

**Resultado técnico del arnés: correcto. Aceptación funcional y semántica (AC13): NO satisfecha.**

- Salida 0, manifiesto `completed`, clasificación `recovery_discarded_by_limits`. Sonda `models.retrieve` ok (`gpt-5`); ingesta de 60 proyectos (1.543 chunks `historical_task`); 7 candidatas (`has_match=false`) y 3 controles A.
- El agente hizo 8 iteraciones y 7 tool calls: derivó t01 (44,0 h; fiabilidad 0,492; dispersión 0,164), t02 (37,8 h; 0,407; 0,278) y t03 (38,8 h; 0,449; 0,211), buscó t04 y su derivación se omitió por `max_iterations`. D6 descartó todo: 0 recuperaciones aceptadas. Las derivaciones descartadas **no** acreditan recuperación efectiva.
- Coste: agente 0,02472275 USD (medido), embeddings de consulta 0,00000936 (medido), ingesta 0,00218384 (estimado); total 0,02691595 USD de 0,50.
- Limpieza: `demo-s12r` retirado (0 contenedores, volúmenes y redes). Evidencias conservadas en `.verification/demo-s12r/` (solo lectura, `chmod 400`; no se sobrescribirán).

### Evidencias históricas (hashes verificados con `sha256sum -c` el 2026-12-05)
| SHA-256 (16) | Archivo |
|---|---|
| a4172b6decdfc433 | manifest.json |
| e0792274a763a4a9 | run.log |
| becffa503a8296c5 | review_references.md |
| 6ebb1cd57a6f6c95 | SHA256SUMS |
| 19eaf43821a7660e | exit_code.txt |

Referencia de autorización: `S12R-9B-2026-12-05-01` (en `authorization.json`; no reutilizable).

### STOP-04: horas iniciales
No son recuperables de las evidencias locales: el manifiesto no las guardaba y `run.log` solo conserva `flagged=7 matched=3`. Se registra la ausencia; no se repitió la estimación inicial.

### Corrección de la persistencia (D09)
`TaskRecoveryConductor.recover(..., on_initial=None)` entrega una copia del resultado inicial tras la pasada inicial y antes de seleccionar o llamar al proveedor; el arnés real escribe `initial_result` e `initial_candidates` en el manifiesto antes del agente y `final_result` al terminar (idéntico al inicial si D6 descarta o el run falla). Cubre horas, referencias, fiabilidad, dispersión, vecinos y rangos. Sin cambios operativos: sin `on_initial` el resultado es idéntico (prueba dirigida). Pruebas: 4 en `test_task_recovery_real.py` (inicial antes de la primera petición, final, descartada, fallo/cancelación) y 3 en `test_task_recovery_conductor.py`.

### Conciliación económica (solo evidencias existentes)
| Concepto | Tokens | Tarifa USD/M | USD |
|---|---|---|---|
| Entrada no cacheada | 5.119 | 1,25 | 0,00639875 |
| Entrada cacheada | 24.832 | 0,125 | 0,003104 |
| Salida (incluye 832 de razonamiento, sin doble contabilidad) | 1.522 | 10,00 | 0,01522 |
| **Agente** | | | **0,02472275** |

La suma por iteración recalculada coincide con `cost_usd` de cada paso y con el ledger sin diferencia (los redondeos son a 9 decimales). Ledger: 0,02472275 + 0,00000936 + 0,00218384 = 0,02691595 = `totals.usd`. Los 31.473 tokens del ledger son entrada + salida (29.951 + 1.522).

### Experimento correctivo (propuesto; ejecutado después como segunda demostración): 16 iteraciones
Único cambio: `agent_max_iterations` 8 → 16 (válido: `Settings` admite 1–30). Pruebas offline (`tests/test_task_recovery_iterations.py`, 4): el perfil propuesto difiere del aprobado solo en ese campo; con 8 iteraciones, siete candidatas reproducen la primera demostración (derivadas t01–t03, 7 tool calls, 8ª omitida); con 16 completan: 15 iteraciones, 14 tool calls (de 15), 7 recuperaciones aceptadas y tokens del orden de 88.000 (<100.000) con el crecimiento de contexto observado; 15 iteraciones es el mínimo, 14 no basta.
**Riesgos del límite:** margen de 1 iteración y 1 tool call; si el modelo repite una búsqueda se alcanzaría `max_tool_calls`; el límite de 100.000 tokens deja ~12 % de margen con contexto creciente, y es el primero en riesgo (no se modifica). Coste esperado del agente 0,05–0,10 USD (tope 0,40).

### Hashes posteriores a las correcciones
| SHA-256 (16) | Archivo |
|---|---|
| 82a3ce5888a025fc | app/domain/task_recovery.py |
| 8e590623bc20bee3 | scripts/task_recovery_real.py |
| 83dbd434ebb3ba4c | tests/test_task_recovery_real.py |
| c3d2c4839d75d12f | tests/test_task_recovery_conductor.py |
| fa7f006058a787b4 | tests/test_task_recovery_iterations.py |

Verificación: 920 pruebas afectadas (agente, tareas, capas, arquitectura, estimación, respuestas) pasan; Ruff limpio sobre los 13 archivos propios; `openspec validate --all --strict` 68/68. Suite completa no repetida (solo se tocó código propio y aditivo).

## Incidente Docker (2026-12-05, ~09:49–09:58) y su tratamiento

**Circunstancias.** Durante la preparación offline de STOP-04 ejecuté `docker compose -f docker-compose.verify.yml run --rm api-test …` **sin `-p`** (proyecto por defecto `estimator-verify`) y, para limpiar, `docker compose -f docker-compose.verify.yml down --remove-orphans -v`, también sin `-p`. Incumplí la regla de proyecto propio y la de no limpiar proyectos predeterminados o compartidos.

**Qué se eliminó (evidencia: inventario previo al `down` y salida del propio `down` en la transcripción de la sesión; `docker events` conserva solo ~1 evento y no sirve de prueba).**
- `estimator-verify-api-db-1` y la red `estimator-verify_default`: creados por mi propia ejecución.
- `estimator-verify-web-db-1`: **preexistente** (la sesión no ejecutó nunca `web-test`; era un resto del proyecto por defecto).
- Volumen `estimator-verify_web_go_cache` (caché de Go, preexistente) y los volúmenes anónimos de esas bases.
- No se tocaron `verify-s11s12-api-db-1` (Exited hace 44 h), `verify-s11s12-hfcache`, `hl-s2_web_go_cache`, `postgresql`, `open-webui`, `ollama` ni ninguna red o volumen de otros proyectos.

**Valoración de impacto (comprobaciones no destructivas del 2026-12-05 ~10:08).**
- `web-db` es, por su definición en `docker-compose.verify.yml`, la «base efímera» de las pruebas de Go (sin volumen con nombre; se recrea en cada ejecución) y `web_go_cache` es una caché de compilación regenerable con `go test`. No contenían datos, evidencias ni trabajo del propietario ni de otra sesión.
- El inventario previo al `down` no contenía ningún contenedor `-run-` de `estimator-verify`: no había una ejecución en curso que pudiera interrumpirse. Carga del host nula, sin `pytest`, `go test` ni `docker compose` activos, y sin archivo de bloqueo en uso.
- No se acredita pérdida de datos ni riesgo para otra sesión; la única consecuencia es que la próxima ejecución de `web-test` reconstruirá la base y la caché (más lenta). No se reconstruye nada ajeno.
- Incertidumbre residual declarada: no consta quién creó `web-db`; su naturaleza efímera acota el impacto.

**Medidas desde ahora.** `-p` exclusivo en todo comando Compose; verificar la propiedad de recursos (etiqueta `com.docker.compose.project`) antes de cualquier limpieza; inventario antes y después de cada ejecución; ningún comando destructivo sobre proyectos por defecto o compartidos.

## Segunda demostración (corrective, 16 iteraciones) — preparación autorizada (ref. `S12R-9B-2026-12-05-02-I16`)

Conclusiones **diagnósticas preliminares** de la revisión humana de la primera demostración (no se incorporan al prompt ni al escenario, ni cambian los criterios): t01 comparabilidad alta (OAuth2/OIDC); t02 comparabilidad **insuficiente** del conjunto (mezcla modelos de datos, dashboards e informes programados); t03 comparabilidad **parcial** por analogía con ETL; t04 comparabilidad alta (notificaciones SMS y correo).

Perfil aplicado (D10): `PROFILE["agent_max_iterations"]` 8 → 16, y `PROJECT` `demo-s12r` → `demo-s12r-i16` (el aislamiento exige el proyecto Compose exclusivo; el proyecto de la primera demostración se rechaza). Nada más: escenario `aligned` (`347bcee2…0bb0e`), criterios (`50e2a6a0…44e1`), prompt (`aab08dea…7a26`), agente y herramientas conservan los hashes de la primera ejecución. Las pruebas del perfil se actualizaron (el 8 y el 15 son ahora desviaciones; `demo-s12r` es un proyecto rechazado).

### Hashes definitivos previos a la ejecución
| SHA-256 (16) | Archivo |
|---|---|
| 82a3ce5888a025fc | app/domain/task_recovery.py |
| ddc9c1aa9a1c9be4 | scripts/task_recovery_real.py |
| be9e4d3c0b3d3737 | scripts/run_task_recovery_s12.py |
| f56ff79eed8e96d9 | tests/test_task_recovery_real.py |
| c3d2c4839d75d12f | tests/test_task_recovery_conductor.py |
| 5410f7522709103a | tests/test_task_recovery_iterations.py |
| 347bcee2dc5e5040 | data/task_recovery/scenario_corpus_aligned.json |
| af88089187823505 | app/generation/agentic/task_recovery_agent.py |
| 3a463c1f6524edd9 | app/generation/agentic/task_recovery_tools.py |
| aab08dea14608d5e | app/foundation/prompts/task_recovery/v1/system.md |

Verificación: 146 pruebas de recuperación y capas pasan; Ruff limpio; `openspec validate --all --strict` 68/68.


## Segunda demostración real (2026-12-05 10:11–10:13, ref. `S12R-9B-2026-12-05-02-I16`)

**Resultado técnico del arnés: correcto (salida 0, manifiesto `completed`). Aceptación (AC13): NO satisfecha.** Clasificación `recovery_discarded_by_limits`; `stopped_reason=max_tokens`, `error_kind=null`.

- Sonda `gpt-5` ok; ingesta de 60 proyectos / 1.543 chunks; `initial_result` e `initial_candidates` persistidos antes del agente (corrección D09 verificada en real); `final_result == initial_result` (D6).
- Resultado inicial: A1 42,3 h (0,541), A2 36,8 h (0,614), A3 25,8 h (0,555); las 7 restantes `has_match=false` (candidatas).
- Agente: 15 iteraciones, 15 tool calls (límite 15), 4 derivaciones calculadas (t01 39,8 h / 0,411 / 0,268; t02 31,5 h / 0,556 / 0,053; t03 39,7 h / 0,491 / 0,117; t04 16,7 h / 0,486 / 0,204), 0 aceptadas. t05–t07: búsquedas con 0 referencias bajo el umbral (abstención correcta en lo observado).
- **Causa de terminación:** tras la 15.ª iteración, el plan previo de la 16.ª llamada (el mensaje de cierre) se rechazó por `max_tokens`: consumo acumulado 90.753 de 100.000 tokens, con ~9.000 de entrada estimada por llamada y la reserva mínima de salida; no se superó el límite, se denegó la llamada. El modelo ya había terminado todo el trabajo útil.
- **Hallazgo:** el modelo hizo una segunda búsqueda para t02, t03, t05 y t06, así que las 15 tool calls (no solo las iteraciones) quedaron consumidas con margen cero; la hipótesis de las 14 tool calls mínimas no se cumplió porque el modelo reformula dos veces cuando la primera búsqueda no le satisface. Las pruebas offline modelaban una búsqueda por tarea.
- Costes (USD): agente 0,04537425 (medido), embeddings de consulta 0,0000172 (medido), ingesta 0,00218384 (estimado); total 0,04757529 de 0,50. Desglose del agente: 7.813 tokens de entrada no cacheados × 1,25/M = 0,00976625; 80.384 cacheados × 0,125/M = 0,010048; 2.556 de salida (incluye 1.024 de razonamiento) × 10/M = 0,02556; suma 0,04537425 = ledger. Duración del agente 58,4 s.
- Limpieza: `demo-s12r-i16` retirado (3 contenedores, 2 volúmenes, 3 redes; propiedad verificada por etiqueta); volúmenes 49→49 y redes 10→10, sin residuos; `verify-s11s12-*`, `postgresql`, `open-webui`, `ollama` intactos.

### Evidencias (solo lectura, `.verification/demo-s12r-i16/`)
| SHA-256 (16) | Archivo |
|---|---|
| 93215c8721ef6ea5 | manifest.json |
| 5f35c2338cab64fe | run.log |
| e4cf46461f1d2f93 | review_references.md |
| abd36ab2fac008c6 | SHA256SUMS |
| 19eaf43821a7660e | exit_code.txt |

Las dos demostraciones reales son resultados negativos de aceptación y se conservan sin modificar. No se prepara una tercera ejecución.


## Cierre académico excepcional (AI-07) — autorizado por el propietario el 2026-12-05

**Veredicto:** cierre académico excepcional. La implementación se conserva e integra como **capacidad académica experimental con limitaciones conocidas, sin habilitarla operativamente** (sin endpoints, sin conexión al conductor adaptativo, `ADAPTIVE_ESTIMATION_ENABLED` apagado por defecto). La aceptación no modifica los criterios originales ni convierte AC13 en PASS.

### Demostración 01 — `S12R-9B-2026-12-05-01`
8 iteraciones · 7 tool calls · 31.473 tokens (entrada+salida) · 3 derivaciones calculadas · 0 aceptadas · terminación `max_iterations` · coste total reportado USD 0,02691595 · **AC13: FAIL por límites de ejecución.**

### Demostración 02 — `S12R-9B-2026-12-05-02-I16`
Límite de 16 iteraciones · 15 ejecutadas · 15 tool calls · 90.753 tokens (entrada+salida) · 4 derivaciones calculadas · 0 aceptadas · terminación `max_tokens` · coste total reportado USD 0,04757529 · **AC13: FAIL por límites de ejecución.**

### Resultado consolidado
- Gasto total USD 0,07449124 (0,02691595 + 0,04757529), incluidas las ingestas estimadas (0,00218384 cada una).
- Acreditados con evidencias reales: integración extremo a extremo, compuertas de autorización y aislamiento, control económico y conciliación, consolidación atómica D6 (el resultado final fue idéntico al inicial en ambas), persistencia del resultado inicial y final (demostración 02) y controles A intactos.
- **No acreditados:** recuperación efectiva, comparabilidad semántica suficiente de todas las referencias (revisión humana: t01 y t04 altas, t03 parcial por analogía con ETL, t02 insuficiente) y preparación para producción.
- Ninguna derivación calculada y descartada se presenta como recuperación.
- Hallazgo operativo: los límites se agotan en secuencia (iteraciones → tokens/tool calls); el modelo real reformula dos veces, y el mensaje de cierre exige margen de tokens que D6 convierte en requisito de aceptación.

### Evidencias (solo lectura; no versionadas: `.verification/` está ignorado por Git)
| Directorio | Archivo | SHA-256 completo |
|---|---|---|
| `.verification/demo-s12r/` | manifest.json | `a4172b6decdfc433779a9e338fcedb91d0e08ad4eef0a11295605a6103151fd6` |
| `.verification/demo-s12r/` | run.log | `e0792274a763a4a9bcdf46fdbfb66fea1ab30ee0d4587c450d8870027af1bf45` |
| `.verification/demo-s12r/` | review_references.md | `becffa503a8296c5ddeaaf7d177b50675fd74877c15a364382933ebb91306bfe` |
| `.verification/demo-s12r/` | SHA256SUMS | `6ebb1cd57a6f6c9585925a8e31afa24a2ffb6f185d15ca9a64b4bfede2d79611` |
| `.verification/demo-s12r/` | exit_code.txt | `19eaf43821a7660ec323a87c8457bf74823beb296c39f5e01aa8a683aa50f061` |
| `.verification/demo-s12r-i16/` | manifest.json | `93215c8721ef6ea51328bf28727bd0144d42691d00ca8b55cc42a3cd6ffeba36` |
| `.verification/demo-s12r-i16/` | run.log | `5f35c2338cab64fe9ff99adeb4679ac59dbbc51843502869541fed2c153fbb8c` |
| `.verification/demo-s12r-i16/` | review_references.md | `e4cf46461f1d2f9333c14e1edf2f1ea50057b2fa38240253ef03c530cd14720b` |
| `.verification/demo-s12r-i16/` | SHA256SUMS | `abd36ab2fac008c65d0d2267fe66a5260720e34b1d6583b34ab5473ab23b247b` |
| `.verification/demo-s12r-i16/` | exit_code.txt | `19eaf43821a7660ec323a87c8457bf74823beb296c39f5e01aa8a683aa50f061` |

Ambos directorios se conservan sin sobrescribir. Las referencias de autorización (`S12R-9B-2026-12-05-01` y `S12R-9B-2026-12-05-02-I16`) no son reutilizables; `authorization.json` no se versiona.

### Matriz AC01–AC14 definitiva
| AC | Estado final |
|---|---|
| AC01–AC12 | Cumplidos (ver matriz del grupo 8; la corrección D09 y la persistencia se verificaron además en real) |
| **AC13** | **FAIL.** Dos demostraciones reales terminaron por límites (`max_iterations`, `max_tokens`) con 0 recuperaciones aceptadas. Sin recuperación aceptada no hay relevancia semántica que acreditar. Excepción de aceptación concedida por el propietario (AI-07) solo para el cierre académico; no es PASS |
| AC14 | Cumplido: validación estricta, sincronización del delta, archivado y registro del tratamiento excepcional de AC13 |

### Cierre del incidente Docker
Ver la sección «Incidente Docker»: impacto reportado nulo sobre datos o trabajo ajeno (base efímera y caché regenerable de `estimator-verify`), incertidumbre residual declarada (se desconoce quién creó ese `web-db`) y medidas preventivas vigentes (`-p` exclusivo, propiedad por etiqueta, inventario antes y después, sin comandos destructivos en proyectos por defecto o compartidos).

### Limitaciones y trabajo trasladado
Se conservan las limitaciones aceptadas (capacidad acotada y D6, `_PolicyHost`, sin rango en recuperadas, centinela numérico, autorización stateful comprobada tras la pasada inicial, MERIDIANO como fixture académico). El trabajo pendiente pasa a `ROADMAP.md` (F01–F10). Deuda técnica registrada: posible extracción de controles comunes del Agent Loop (no es una feature independiente). Siguiente actividad prevista: Session 13 Pre-work — LangGraph Orchestration (`session-13-langgraph-orchestration`), solo tras la revisión y el merge.
