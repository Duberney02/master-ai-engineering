# Verification

Estado: **diseño + grupos 1 a 9, preparación offline del grupo 10 y ejecución real parcial de la etapa 10A (10.1 parcial; 1.4 con baseline vectorial y repetición híbrida, pendiente de revisión semántica)**. 10.2 no ejecutada; 10.3 a 10.7 y el grupo 11 pendientes. La evidencia es offline (fakes): no hay ejecuciones reales ni evaluación semántica; este documento se completa durante la aplicación.

## Evidencia de planificación

- Rama `session-12/pre-work`, base `c00b618` (merge del PR #22); OpenSpec 1.13.2.
- Inspección del flujo React → Go → Python (REST y SSE) y del RAG S9–S11, del material académico (rama `session_12`) y de los datos
  versionados de `estimador-cag/data/`; resultados en `design.md` (§Call graph, §Comparación de contratos).
- Hallazgo: el flujo principal (sesiones) y `/api/v1/estimate` no usan recuperación; el RAG solo es alcanzable por
  `/v1/estimate/from-transcript`, que Go no llama. Solución recomendada: delegación interna en Python (DP-01, alternativa B).
- Tarifas de `gpt-5` y `gpt-5-mini` contrastadas con las páginas oficiales de OpenAI el 2026-12-01 (coinciden con las
  indicadas por el propietario); ambos modelos figuran como *Deprecated* sin fecha de retirada.
- Sin llamadas a proveedores, sin cambios en datos ni volúmenes.

## Evidencia del grupo 1 (Fase 2, 2026-12-01)

Alcance: lecturas sin red ni embeddings; contenedores del proyecto Compose propio `s12-g1-*` (retirados con `down`); sin tocar
`postgresql`, `ollama`, `open-webui` ni sus volúmenes; sin llamadas a proveedores, ni siquiera sondas.

**Cobertura de las fuentes versionadas (tarea 1.1)** — inventario de datos, no evaluación semántica del retrieval:

| Componente | `budget_component` (52 componentes, 15 presupuestos) | `historical_task` (1 543 tareas sintéticas, 60 proyectos) | Horas utilizables | Evidencia | Limitación |
|---|---|---|---|---|---|
| Backend | Sí, ~35 servicios/API | Sí, 288 tareas (59 proyectos) | Sí | `BUD-2024-001/AUTH-001` 120 h, `TXN-003` 140 h, `BUD-2024-005/CATALOG-001` 150 h | categoría amplia; relevancia semántica sin verificar |
| SAP integration | No | No | No | solo texto sin horas: `DOC-SAP-INTEGRATION`, una transcripción; `BUD-2025-101` es un ERP genérico (estrés) | `unbudgeted` |
| Mobile application | No firme (`STORE-004` es PWA web; `NOTIF-004` solo notificaciones) | Débil: 33 tareas (29 push, 4 app de conductor) | Parcial | `BUD-2024-005/STORE-004` 60 h, `BUD-2024-001/NOTIF-004` 60 h | no equivale a una app móvil: `unbudgeted` |
| Analytics | Sí, 5 componentes | Sí, 241 tareas (60 proyectos) | Sí | `REPORT-004`, `DASH-004`, `CARE-003`, `SCADA-003`, `KPI-004` (50–150 h) | nivel cuadro de mandos/informe |

Cobertura firme: **2 de 4**; el criterio preliminar de 3 de 4 no se cumple. No existe corpus indexado del proyecto en el host
(solo el volumen `postgresql_data` del homelab, intacto). Corpus de tareas: generado con `scripts/build_task_corpus.py` en el
contenedor (determinista, sin ingesta). Pendiente: tarea 1.4.

**Representación de horas y referencias**: todos los componentes y tareas llevan `estimated_hours` numérico; no hay moneda en
ellos; el `id` de chunk lo asigna la ingesta (los ids citados arriba son los de los presupuestos de origen).

**SDK (tarea 1.3)**: `openai 3.13.0` (lock); `responses.create` con `previous_response_id`, `store`, `reasoning`,
`parallel_tool_calls`, `max_output_tokens`, `max_tool_calls`, `include`, `timeout`; `usage.input_tokens_details.cached_tokens`,
`output_tokens_details.reasoning_tokens`; `ResponseReasoningItem.summary/encrypted_content`. Introspección en `api-test`.

**Parámetros de proyección (DP-11)**: 60 EUR/h solo como instrucción de los prompts `v3` (por defecto) y `v4`; rate card 2024
45/60/70/85 EUR/h excluido de la ingesta y obsoleto; `HOURS_PER_DAY=8`; ejemplos `v4` ⇒ 40 h/semana, 1 FTE; ninguna evidencia
respalda un equipo de dos. Sin valor implícito: quedan como parámetros obligatorios pendientes de aprobación (tarea 1.5).

**Contrato parcial (DP-12)**: Go devuelve el JSON del servicio sin reescribirlo y acepta campos extra; React solo muestra
`total_cost_eur` como coste total y no lee campos adicionales; el historial proyecta campos concretos. Un subtotal se vería como
total, de modo que las estimaciones incompletas usan la abstención vigente.

## Evidencia de los grupos 2 y 3 (Fase 3, 2026-12-01)

Entorno: Docker, proyecto Compose propio `s12-g23` (Python 3.11.18, pytest 9.1.1, `openai 3.13.0`); sin llamadas a proveedores,
sin sondas de modelos, sin embeddings, sin tocar Go, React, corpus ni volúmenes existentes. Los fakes verifican contratos de
ingeniería: **no** acreditan la disponibilidad real de `gpt-5` ni de `gpt-5-mini`, ni calidad semántica.

| Comprobación | Comando | Resultado |
|---|---|---|
| Configuración y tarifas (grupo 2) | `api-test tests/test_adaptive_config.py` | 42 pasan |
| Cliente de Responses y fakes (grupo 3) | `api-test tests/test_responses_client.py` | 34 pasan |
| Capas (sin excepciones nuevas) | `api-test tests/test_layer_dependencies.py` | pasa |
| Regresión Python completa | `api-test` | 1 952 pasan, 7 omitidas, 0 fallan (91,9 s) |
| Lint | `api-lint` | `All checks passed!` |
| OpenSpec | `openspec validate --all --strict` | ver informe |

Cubierto por las pruebas: conductor apagado por defecto y sin parámetros adicionales; defaults efectivos de límites; configuración
activada completa o incompleta (cada parámetro obligatorio), sin sustitución del modelo primario; topes y plazos inválidos; ausencia
de selector de estrategia en `Settings` y en los esquemas OpenAPI de estimación; `ModelPrice.cached_input` opcional, compatible
hacia atrás, y coste 0,02025 USD del escenario oficial; sin doble contabilización de razonamiento ni de caché; coste desconocido
(no cero) sin precio o sin uso; `.env.example` (tarifas `gpt-5` y `gpt-5-mini`, interruptor falso, sin credenciales); construcción
de la petición (herramientas estrictas, `parallel_tool_calls=false`, razonamiento, `store` falso por defecto, `previous_response_id`
solo con `store=True`); extracción de `function_call`, salida, uso, caché y razonamiento; resúmenes ausentes sin fabricación;
rechazo, respuesta incompleta y fallida; errores del SDK saneados; plazo total (504) y cancelación; encadenamiento de dos
llamadas con solo los `function_call_output` nuevos; sin registro del contenido; cliente de Chat Completions intacto.
Limitaciones: la disponibilidad real, el soporte de `reasoning.effort`/`summary` por modelo y la semántica de `max_tool_calls`
siguen sin comprobar (tarea 10.1); no se ejecutaron `web-test`, `web-lint`, `react-test` ni `react-build` porque Go y React no
cambian.

## Evidencia del grupo 4 (Fase 4, 2026-12-01)

Entorno: Docker, proyecto Compose propio `s12-g4` (retirado al terminar); sin llamadas a proveedores, sin sondas, sin embeddings,
sin tocar Go, React, corpus ni volúmenes. El recuperador falso devuelve lo que la prueba programa: **no** evalúa la relevancia
semántica del retrieval real (tarea 1.4 sigue pendiente).

| Comprobación | Resultado |
|---|---|
| `test_estimate_calculator.py`, `test_reference_ledger.py`, `test_agent_tools.py`, `test_budget_search.py` + `test_layer_dependencies.py` | 168 pasan |
| `api-test` completo | 2 119 pasan, 7 omitidas, 0 fallan (antes 1 953 + 7; diferencia = 166 pruebas nuevas, ninguna eliminada ni modificada) |
| `api-lint` | `All checks passed!` |

Pendiente de acreditar: la protección contra la omisión de componentes en la descomposición (orquestador, tarea 6.1) y la
relevancia semántica de las referencias (1.4).

## Evidencia del grupo 5 (Fase 5, 2026-12-01)

Entorno: Docker, proyecto Compose propio `s12-g5`; sin llamadas a proveedores, sin sondas, sin embeddings, sin tocar Go, React,
corpus ni volúmenes. Los fakes programan al proveedor y al retrieval: acreditan el comportamiento de ingeniería del bucle, **no**
la autonomía semántica real de ningún modelo.

| Comprobación | Resultado |
|---|---|
| `tests/test_estimation_agent.py` | 57 pasan |
| `tests/test_layer_dependencies.py` | pasa, sin excepciones nuevas |
| `api-test` completo | 2 176 pasan, 7 omitidas, 0 fallan (antes 2 119 + 7; diferencia = 57 pruebas nuevas, ninguna eliminada ni modificada) |
| `api-lint` | `All checks passed!` |

Pendiente: 1.4, 6.1 (omisión de componentes), y la ejecución real del grupo 10 (autonomía, resúmenes reales, coste real).

## Evidencia del grupo 6 (Fase 6, 2026-12-01)

Entorno: Docker, proyecto Compose propio `s12-g6`; sin llamadas a proveedores, sin sondas, sin embeddings, sin RAGAS reales, sin
tocar Go, React, corpus ni volúmenes. Los manifiestos de las pruebas son datos explícitos; los jueces falsos solo prueban el flujo.

| Comprobación | Resultado |
|---|---|
| `test_agent_budget_limits.py` (corrección del bucle, casos frontera) | 11 pasan |
| `test_component_manifest.py`, `test_agent_estimate.py` | 53 pasan |
| `test_estimate_projection.py`, `test_agent_estimate_quality_s11.py` (n = 1…5 × tolerancias 0,5 y 0,15, sensibilidad, juez falso) | 59 pasan |
| `test_layer_dependencies.py` y las pruebas de los grupos 2–5 | pasan, sin excepciones nuevas |
| `api-test` completo | 2 299 pasan, 7 omitidas, 0 fallan (antes 2 176 + 7; diferencia = 123 pruebas nuevas, ninguna eliminada ni modificada) |
| `api-lint` | `All checks passed!` |

Limitaciones: la completitud semántica de la descomposición, la relevancia de las referencias y la autonomía real del modelo
siguen sin verificar (tareas 1.4 y grupo 10). El ancla numérica del gate no detecta un exceso de contingencia con ≥ 2 referencias
(documentado y probado). Valores de la proyección: parámetros académicos, no tarifas comerciales.

## Evidencia del grupo 7 (Fase 7, 2026-12-01)

Entorno: Docker, proyecto Compose propio `s12-g7`; sin llamadas a proveedores, sin sondas, sin embeddings, sin RAGAS reales, sin
tocar Go, React, corpus ni volúmenes. Los dos ejemplos académicos se obtuvieron de una copia de solo lectura del repositorio
académico (rama `session_12`) y se versionaron byte a byte (SHA-256 `7287ab03…` y `cc8cd536…`). Los fakes prueban contratos y
control de flujo: no acreditan la capacidad semántica del clasificador ni su resistencia a la inyección.

| Comprobación | Resultado |
|---|---|
| `test_complexity_router.py` (contrato, política, una llamada, errores, consumo, logs, aislamiento) | 66 pasan |
| `test_router_dataset.py` (integridad y etiquetas fijadas, arnés de puntuación con fakes) | 15 pasan |
| `test_agent_units_consistency.py` (revisión de unidades y redondeo) | 46 pasan |
| `test_layer_dependencies.py` y grupos 2–6 | pasan, sin excepciones nuevas |
| `api-test` completo | 2 426 pasan, 7 omitidas, 0 fallan (antes 2 299 + 7; diferencia = 127 pruebas nuevas, ninguna eliminada ni modificada) |
| `api-lint` | `All checks passed!` |

Pendiente: evaluación semántica real del clasificador y de la completitud del manifiesto (10.7), integración (grupo 8), 1.4.
Observación: pruebas anteriores que comprueban «no se registra X» con `capsys` pueden no capturar los logs de structlog según el
orden de ejecución; las del router usan `structlog.testing.capture_logs`.

## Evidencia del grupo 8 (Fase 8, 2026-12-01)

Alcance: integración del conductor adaptativo con los tres flujos existentes. Offline, con fakes; Docker con el proyecto propio `s12-g8` (retirado con
`down -v`); sin llamadas facturables, sondas, embeddings ni RAGAS reales; sin tocar Go, React, corpus ni volúmenes.

| Verificación | Resultado |
|---|---|
| `test_adaptive_estimation.py` (conductor: elegibilidad, routing, manifiesto, ausencia de alcance, autorización, errores, plazo, cancelación, calidad, consumo, aislamiento) | 59 pasan |
| `test_adaptive_integration.py` (flag apagado, no elegibles, caché y claves, idempotencia, REST, SSE, historial, sesiones, continuidad, espejo del contrato de Go) | 51 pasan |
| `test_complexity_router.py` / `test_router_dataset.py` (corrección sin alcance; precisión, cobertura, F1, FP/FN y método de correspondencia) | 74 / 18 pasan (antes 66 / 15) |
| `test_layer_dependencies.py` | pasa, sin excepciones nuevas |
| `api-test` completo | 2 547 pasan, 7 omitidas, 0 fallan (antes 2 426 + 7; diferencia = 121 pruebas nuevas, ninguna eliminada) |
| `api-lint` | `All checks passed!` |
| `openspec validate --all --strict` | 64 de 64 pasan |

Resultados que respaldan los criterios del grupo (todos con fakes):
- Flag apagado: sin clasificador ni agente; claves y camino CAG idénticos a los históricos.
- No elegibles (`reference_projects`, `detail_level`, `output_format`, corta, turno posterior, feedback, audiencia): camino CAG, sin clasificar, evento `legacy_cag` con razón.
- Simple → solo RAG (el agente no se crea); complejo → solo agente (sin recuperación ni generación RAG); el agente recibe el manifiesto del router (mismo objeto en
  ejecución, ensamblado y validación), prompt v2 y una sola extracción.
- Sin alcance: ni agente ni RAG; abstención nativa (`insufficient`) y de negocio; no se almacena. Distinguido de salida inválida y de fallo del proveedor.
- Sin autorización stateful: se detiene antes de cualquier llamada stateful, sin RAG; la afirmación en la transcripción o los campos extra del clasificador no la generan.
- Fallo del agente (sin cálculo, presupuesto, tokens, proveedor), fallo de RAG, rechazo de calidad: 502 saneado con `kind`, consumo conservado, sin fallback.
- Plazo único: cubre clasificación y agente; `AGENT_MAX_SECONDS` no reinicia el plazo (el agente recibe el tiempo restante); cancelación en clasificación, búsqueda, bucle y
  validación sin llamadas posteriores; desconexión REST sin historial.
- Caché: espacio de claves propio; 15 cambios de configuración cambian el espacio de nombres; acierto exacto y semántico sin clasificar; los guardrails se ejecutan antes;
  fallos, cancelaciones, abstenciones e incompletos no se almacenan; idempotencia con espacio propio.
- Calidad: rebaja del juez, línea degradada por el ancla, evidencia invalidada, incoherencia, fallo del juez, parcial, sin referencias y tarea no fundamentada del RAG llegan
  (o se rechazan) en la proyección sin restaurar el cálculo original; las cifras salen de las horas canónicas.
- REST/SSE/persistencia: contrato conservado (`result`, `metadata`, `done`; `error` saneado), `history.save` solo en éxito con el modelo de la estrategia ejecutada.
- Continuidad: el primer turno guarda el resultado proyectado (con tarifas y referencias en el `summary`); el segundo no clasifica y envía al modelo el alcance y las
  referencias anteriores. Solo estructural: el uso correcto por el modelo **no** está verificado.

No acreditado: calidad semántica real (router, retrieval, agente), compatibilidad real de `gpt-5`/`gpt-5-mini`, tiempos reales frente al plazo de 570 s, regresión de Go y React (8.6, grupo 9) ni ejecuciones reales (10.x).

## Evidencia del grupo 9 (Fase 9, 2026-12-01)

Alcance: validación estructural y regresión integral, sin proveedores reales. Docker con proyectos propios `s12-g9`, `verify-s11g9` y `verify-s12int` (todos
retirados con `down -v`); una carga pesada a la vez; sin tocar `postgresql`, `ollama` ni `open-webui`. Distinción: **verificado** (ejecución real de Go/React/Python
con dobles de proveedor), **simulado** (cifras de los dobles) y **no evaluado** (calidad semántica).

| Verificación | Resultado |
|---|---|
| 9.4 privacidad: `test_content_is_not_logged` y `test_trace_arguments_are_sanitized…` pasan a `capture_logs` y exigen antes el evento (`responses_call_completed`, `agent_run_finished`); controles negativos (fuga deliberada, captura vacía) | pasan (93 en los dos ficheros) |
| 8.6 Go real: `adaptive_projection_test.go` con la fixture generada por los endpoints REST/SSE/sesión de Python (RAG, agente, degradado por el gate, abstención sin referencias, parcial, sin alcance, tarea no fundamentada, error controlado) sobre `PublicClient.Estimate/Turn` y `ValidStreamPayload`; control negativo con 6 mutaciones rechazadas | pasa |
| `web-test` completo (Go) / `web-lint` | todos los paquetes `ok` / sin hallazgos |
| `verify-integration.sh run` (Go real ↔ Python real: cancelación REST, SSE y Lab) | `integración OK` (preexistente, no adaptativa) |
| `react-test` / `react-build` | 11 ficheros y 175 pruebas pasan / build OK |
| 9.1 `run_agent_s12.py --stub` (dataset v2, clasificador solo recibe prompt y transcripción, 11 comprobaciones) | `ACCEPTANCE: PASS`, digest reproducible entre procesos; sin `--stub` se niega (código 2) |
| 9.2 `compare_strategies_s12.py --stub` (CAG, RAG y agente por separado; opción no predeterminada → CAG) | `ACCEPTANCE: PASS`, reproducible; sin conclusión semántica |
| `verify-ragas-s11.sh` `MODE=rehearsal` (`prepare`, `ingest`, `collect-1`, `clean`) | OK, sin egreso (`gaierror` a api.openai.com); 0 chunks recuperados por embeddings simulados (limitación documentada) |
| `api-test` completo | 2 550 pasan, 7 omitidas, 0 fallan (antes 2 547) |
| `api-lint` / `test_layer_dependencies.py` / `openspec validate --all --strict` | sin hallazgos / pasa / 64 de 64 |

Hallazgo 8.6: para Go, un 502 de Python en el cliente público es `InvalidResponse` con mensaje saneado (DA-15..19); la expectativa inicial de la prueba
(`ServerError`) era errónea y se corrigió a lo que el contrato vigente documenta. No hay incompatibilidad en implementación, contrato ni especificación.

No acreditado: calidad semántica real (router, manifiesto, retrieval, estimaciones), `verify-ragas-s11.sh` en modo real, compatibilidad real de `gpt-5` y
`gpt-5-mini`, tiempos reales, flujo React→Go→Python con el conductor activo (10.4).

## Evidencia del grupo 9 y de la tarea 8.6 (Fase 9, 2026-12-01)

Alcance: validación integral **offline** (proveedores simulados, claves ficticias, sin llamadas facturables, sondas, embeddings ni RAGAS reales). Proyectos Compose
propios, una carga pesada a la vez, EXT4 sin cambios, recursos retirados con `down -v`. Evidencias en `.verification/evidence/verify-p9/` (ignorado por Git).
Versiones: Go 1.25.14, imagen `estimador-cag:test` (Python 3.11), React `estimator-web-react:test`, OpenSpec 1.13.2.

| Comando (todos con `PROJECT=…` propio) | Resultado | Tiempo |
|---|---|---|
| `docker compose -f docker-compose.verify.yml -p s12-p9 run --rm api-test -q` | 2 586 pasan, 7 omitidas, 0 fallan | 96 s |
| `… api-lint` | `All checks passed!` | — |
| `… api-test tests/test_layer_dependencies.py` | 2 pasan, sin excepciones nuevas | 7 s |
| `… web-test` (`go test -p 1 ./...`, incluye `adaptive_projection_test.go`) | 8 paquetes `ok`, 0 omitidas | 29 s |
| `… web-lint` / `react-test` / `react-build` | rc 0 / 11 archivos, 175 pruebas / rc 0 | 6 s / 4 s / 1 s |
| `verification/verify-integration.sh run` (Go → Python real) | `integración OK`, sin omitidas | 30 s |
| `verification/verify-parity.sh` | matriz de paridad OK | 43 s |
| `verification/verify-nginx.sh run` | `nginx OK` | 34 s |
| `verification/verify-e2e.sh stack` y `flows` (interruptor apagado, IA real) | 39/39 correctas | 130 s + 7 s |
| `verification/verify-e2e.sh backend-down` / `cancellation` | 3/3 / 8/8 correctas | 9 s / 24 s |
| `verification/verify-e2e.sh adaptive` (nuevo; Nginx y Go reales, Python real con dobles) | 24/24 correctas | 25 s |
| `verification/verify-network.sh static`, `stack`, `persistence`, `network` | rc 0 las cuatro | 6/43/38/144 s |
| `MODE=rehearsal verification/verify-ragas-s11.sh prepare`, `ingest`, `collect-1`, `clean` | rc 0 (simulador sin egreso: 0 chunks, `insufficient`) | 24 s |
| `scripts/run_agent_s12.py --stub` / `scripts/compare_strategies_s12.py --stub` | `ACCEPTANCE: PASS` ambos | — |

Diferencias respecto a la fase 8: 2 547 → 2 586 pruebas Python (2 560 tras incorporar el trabajo previo de la otra sesión —arnés, utilidades de logging, fixtures de Go— y las pruebas de caché; el resto son las de plazo, privacidad, arneses, frontera y cota de retrieval). Ninguna se eliminó ni se debilitó. Las 7 omitidas son las mismas: pruebas de estructura que
necesitan ficheros del repositorio que el contenedor `api-test` no monta (Compose raíz y `estimator-web-go`); esos controles los cubren `verify-network.sh static` y
el resto de arneses, que sí corren con el repositorio completo. El ensayo de S11 comprueba infraestructura, no calidad: las pruebas funcionales de S11 no sustituyen a una
evaluación RAGAS real y no se ejecutaron `collect`, `score` ni `gate` reales.

**Tarea 8.6 (ejecutando Go)**: `adaptive_projection_test.go` consume 25 respuestas proyectadas (RAG y agente completos, abstención por referencias insuficientes,
línea degradada por el gate, tarea no fundamentada, parcial → abstención, ausencia de alcance y error controlado; REST, turno de sesión y SSE `result`/`metadata`/`error`)
con los validadores reales (`PublicClient.Estimate`/`Turn`, `ValidStreamPayload`), más un control negativo (seis mutaciones del contrato son rechazadas). La fixture
se genera con los endpoints de Python (`test_adaptive_go_fixtures.py` falla si queda obsoleta) y es idéntica en ambos directorios. No se modificó código funcional de Go.

**React y extremo a extremo**: el E2E adaptativo (cliente Node → Nginx → Go → Python) cubre primer turno elegible completo, selección automática (agente y RAG), continuidad
estructural al turno 2, REST con historial por ID, acierto de caché exacta sin nueva ejecución, SSE, abstención por referencias insuficientes y por ausencia de alcance,
errores controlados (sin autorización y fallo del agente) sin filas ni caché ni RAG de sustitución, opciones legacy y descripción corta por CAG, y cancelación durante la
clasificación hasta Python. `backend-down` y la cancelación REST/SSE existentes pasan. **Es una prueba del backend y del contrato con un cliente HTTP, no del frontend**: el
comportamiento de React lo prueban sus 175 pruebas Vitest (incluida la abstención «No estimable» sin cifras), que no cambiaron.

**Propagación de calidad** (pruebas del conductor y fixtures de Go): rebaja de confianza sin invalidar cifras, línea degradada por el ancla, evidencia no literal e incoherencia
(rechazo), fallo del juez (política vigente), parcial y sin referencias (abstención) y tarea no fundamentada del RAG; la proyección usa siempre la estimación posterior a S11.

No acreditado (grupo 10): calidad semántica real, 1.4, compatibilidad de `gpt-5` y `gpt-5-mini`, latencia real frente al plazo, resúmenes de razonamiento reales, uso semántico de las
referencias en turnos posteriores y comportamiento con corpus real.

## Evidencia de la fase 10A (2026-12-01): preparación offline de las ejecuciones reales

Alcance: exclusivamente offline, sin llamadas facturables, sondas ni embeddings externos; claves ficticias o inexistentes; proyectos Compose propios (`s12-p10a`,
`verify-p10a`, `verify-p10ai`), una carga pesada a la vez, EXT4 sin cambios, recursos retirados. Evidencias en `.verification/evidence/verify-p10a/`.
Una sola sesión escritora: la otra sesión de Claude trabajaba en otro repositorio y el proceso de Codex en `~`; ningún otro proceso modificó el árbol.

| Comando | Resultado |
|---|---|
| `docker compose -f docker-compose.verify.yml -p s12-p10a run --rm api-test -q` | 2 655 pasan, 7 omitidas (mismas que en la fase 9), 0 fallan; 100 s |
| `… api-lint` y `… api-test tests/test_layer_dependencies.py` | pasan, sin excepciones nuevas |
| `verify-e2e.sh stack`, `flows`, `backend-down`, `cancellation` | 39/39, 3/3, 8/8 correctas |
| `verify-e2e.sh adaptive` (24 comprobaciones previas intactas + control negativo) | 24/24 y `adaptive-control` 6/6 |
| `verify-integration.sh run` (Go → Python real) | `integración OK` |

Primera ejecución de `cancellation` e `integration` (evidencia en `before-fix/`): fallaron por una regresión mía: había cambiado la firma de `Pipeline.check_input` y el
arnés de integración la sobrescribe con la firma original. Se corrigió (el plazo viaja en la instancia, la firma no cambia), se añadió una prueba de regresión y ambos
arneses pasaron. No se ejecutaron de nuevo Go ni React: no cambiaron.

Plazo residual: pruebas deterministas de expiración y cancelación para moderación, espera del cerrojo, metadatos y compresión (sin llamadas ni escrituras tras expirar o cancelar;
ver «Plazo residual» en `design.md`). Control negativo del E2E: tres dobles defectuosos solo del fixture de pruebas (RAG en lugar del agente, fallback a RAG tras fallar
el agente, abstención como estimación válida de coste cero) hacen fallar los detectores del arnés, que antes aceptan el comportamiento correcto. Embeddings: corpus
original medido offline con el chunker (52 chunks, 4 126 tokens por el tokenizador local, 19 385 bytes como cota garantizada); la tarifa (0,02 USD/M) no se re-verificó.
Arnés real: 57 pruebas del guardián, el libro, los medidores y las actividades con dobles; el modo real no se ejecutó.

No acreditado (sigue pendiente): todo lo que requiere ejecución real, incluidas 1.4, 10.1 a 10.7 y 11.x.

## Evidencia real de la etapa 10A (2026-12-02): 10.1 y 1.4 (10.2 NO ejecutada)

Autorización del propietario: referencia `S12-10A-OWNER-2026-12-01`, contexto `academic`, tope 0,65 USD (10.1: 0,10; 1.4: 0,05; 10.2: 0,50), modelos `gpt-5`, `gpt-5-mini` y
`text-embedding-3-small` (tarifa 0,02 USD/M confirmada por el propietario). Archivo de autorización fuera del repositorio (`/home/dccadmin/.s12-auth/`, modo 600). Pila aislada
`verify-s11s12` (base y API propias, red interna, `REDIS_URL` sin definir, sin simulador), `.env` operativo sin modificar, una carga a la vez, EXT4 sin cambios (0).
Evidencias: `.verification/evidence/verify-s11s12/s12-10a/` (sin patrones de clave; ignorado por Git). Comandos: `verify-ragas-s11.sh prepare`, `s12-probe`, `ingest`, `s12-retrieval`
con `MODE=real PROJECT=verify-s11s12 RUN=s12-10a` y las variables `S12_*`; el guardián (`run_s12_campaign.py check`) autorizó 10.1, 1.4 y 10.2 sin construir clientes.

**10.1 (6 llamadas, 12 s)**: `gpt-5` (`gpt-5-2025-08-07`) y `gpt-5-mini` (`gpt-5-mini-2025-08-07`) disponibles por Responses con `reasoning.effort=medium` aceptado; `reasoning.summary=auto`
aceptado pero sin resumen devuelto en la sonda trivial (13 tokens de entrada; 0 y 64 tokens de razonamiento); **`temperature` rechazada (400) en Chat Completions por ambos**, aceptada la llamada
sin ella (consecuencia: `EVAL_SEND_TEMPERATURE=false` para el clasificador, por configuración de la evaluación y sin cambiar nada global). Coste medido 0,0022 USD; cargado 0,0096 USD (las dos
llamadas rechazadas se cargan al peor caso). No se sondeó salida estructurada estricta: el clasificador valida JSON con `ComplexityAssessment`.

**1.4**: corpus original verificado (`budgets_sample.json` sha256 `64c2a237…0392`: 15 presupuestos, 52 chunks `budget_component`, 1536 dimensiones, 52 con horas canónicas). Ingesta única
(no medida por el libro; reserva conservadora 0,000388 USD, estimación local 4 126 tokens). 12 consultas reales con la configuración efectiva: modo `vector`, sin reranking (por defecto; el
cross-encoder no está habilitado), `top_k=5`, distancia 0,6. Consumo medido por el proveedor: 68 tokens (≈ 1,4 × 10⁻⁶ USD). Criterios automáticos fijados de antemano: **cumplidos**
(backend 2/3 consultas con resultado y precisión 0,60; analítica 2/3 y 0,67; SAP y móvil sin resultado por palabras clave). **Es un proxy**: la lectura semántica queda **pendiente del propietario**
(hay hallazgos que revisar: la primera consulta de backend y «iOS and Android app» y «KPI panel metrics» no devolvieron nada; las consultas de móvil devolvieron componentes de logística de
`BUD-2024-007`; la ayuda por palabras clave de backend es laxa).

Presupuesto de la etapa (estimado, no factura): 0,00997 USD cargados de 0,65 (10.1: 0,00958; 1.4: 0,00039 incluida la reserva de ingesta; 10.2: 0). Restante 0,64003 USD.

Estado de los recursos: contenedor de la API retirado (guardaba la credencial); se conservan la base `verify-s11s12-api-db-1` (con el corpus) y sus redes/volumen para continuar tras la revisión.

## Evidencia real de la etapa 10A, repetición de 1.4 con retrieval híbrido y reranking (2026-12-02)

Motivo: la primera ejecución usó la configuración efectiva por defecto (vector, sin reranking), distinta de la prevista (híbrido con reranking). La repetición corrige esa desviación,
identificada antes de ejecutarla; **no** ajusta criterios ni consultas tras ver resultados. El baseline vectorial se conserva (marca `baseline-vector-marker.json` con SHA-256 de `result-1.4.json`
y del ledger). Mismas 12 consultas, mismo corpus (SHA-256 `64c2a237…0392`, 15/52/1536, todo `budget_component` con horas; sin nueva ingesta ni embeddings de documentos) y mismos criterios.

Configuración efectiva probada **antes de cualquier llamada facturable** (`verify_hybrid_rerank_config`): `search_mode=hybrid`, `rerank=true`, `top_k=5`, distancia 0,6, cross-encoder
`cross-encoder/mmarco-mMiniLMv2-L12-H384-v1` cargado y puntuando. Los defaults operativos no cambian (`vector`, sin reranking); solo la pila de evaluación los fija por variables de entorno. Los pesos del reranker
(modelo público de Hugging Face, no facturable, sin enviar datos) se descargaron al volumen de la evaluación `verify-s11s12-hfcache`. Consumo medido por el proveedor: 68 tokens (igual que el baseline).

Resultado automático: criterios cumplidos también en la configuración híbrida (backend 3/3 consultas con resultado y precisión proxy 1,00; analítica 3/3 y 0,80; SAP y móvil 0/3 por palabras clave). La híbrida devuelve
resultados donde el baseline no (6 consultas antes vacías) porque la rama léxica y el reranker no aplican umbral de relevancia: la mayoría de esos resultados son de puntuación baja. La latencia media pasó de 377 ms a 766 ms
(la primera consulta incluye la carga del modelo). **No se afirma que la híbrida sea mejor.** La valoración semántica preliminar (borrador del asistente) sobre los 28 chunks distintos recuperados: backend relevante
en los dos resultados que corresponden a autenticación y a los pagos/libro mayor, parcial en APIs de catálogo; **SAP: ninguna referencia de SAP/ERP** (a lo sumo integraciones análogas como FHIR o conectores PSD2, parciales);
**móvil: ninguna aplicación móvil** (los componentes de `BUD-2024-007` son servicios de servidor; el PWA de la tienda es la referencia cliente más cercana y es parcial); analítica relevante en el panel de cuidados y el
reporte de KPI operativos. La lectura es del propietario.

**Defecto encontrado y corregido**: la repetición híbrida **no heredó el ledger** de la primera ejecución porque el parche de `--carry-ledger` no se aplicó en `run_real` (y tampoco su importación); lo reveló una prueba nueva.
Impacto real nulo (consumo de ≈ 1,4 × 10⁻⁶ USD frente a un saldo de 0,0496 USD) pero el control no se aplicó en esa corrida. Corrección: `build_ledger` (con prueba de regresión, 69 pruebas del arnés) reanuda los cargos de
`stage-10A-ledger.json` y rechaza un ledger de otra autorización o por encima del tope. El acumulado de la etapa se consolida en `stage-10A-ledger.updated.json` calculado desde los tres ledgers: **0,00997 USD
cargados de 0,65; restan 0,64003** (10.1 0,00958; 1.4 0,00039 con la reserva de ingesta; 10.2 0).

Entregables (no versionados): `.verification/evidence/verify-s11s12/s12-10a/` con `s12-1.4/result-1.4.json` (baseline), `s12-1.4-hybrid/result-1.4.json`, `s12-1.4-comparison/comparison-matrix.json` y `review-sheet.md`,
`s12-1.4-review/chunks.json` y `preliminary-review.json`, y `stage-10A-ledger.updated.json`.

Estado de 10.1 contrastado con su criterio: acreditados disponibilidad de ambos modelos, `reasoning.effort` y comportamiento de `temperature` (rechazada: `EVAL_SEND_TEMPERATURE=false` para Chat Completions);
**pendientes** resumen de razonamiento realmente devuelto, salida estructurada estricta (no probada) y function calling estricto (se ejercita en 10.2). Por eso 10.1 queda **parcialmente acreditada**.

## Fase 10A (2026-12-02): entrega para revisión semántica y continuidad del ledger (solo offline, sin llamadas facturables)

**Estado: 1.4, 10.1 y 10.2 siguen pendientes.** La configuración híbrida con reranking se acepta técnicamente; la revisión semántica de 1.4
sigue siendo del propietario.

**Copias de entrega** (originales intactos; nombres distintos para los dos `result-1.4.json`), en
`.verification/evidence/verify-s11s12/s12-10a/handoff-review/` con `SHA256SUMS.txt`: `review-sheet.md`, `chunks.json`,
`result-1.4-hybrid-rerank.json`, `result-1.4-vector-baseline.json`, `comparison-matrix.json` y `stage-10A-ledger.updated.json`. Cada copia es
idéntica byte a byte a su original (`cmp`), los hashes del baseline coinciden con `baseline-vector-marker.json`, no hay patrón de credencial y
el contexto de datos es `academic`.

**Continuidad del ledger: hallazgos y correcciones.** Se probó el camino efectivo (`main` → guardián → `run_real` → `build_ledger` →
`CampaignLedger` → medidor de embeddings → libro y evidencia), con un proveedor falso que cuenta llamadas y con la construcción de clientes
reales prohibida. Dos huecos más allá del ya corregido en `build_ledger`:

1. El paso `s12-agent-debug` (10.2) del arnés no pasaba `--carry-ledger`, y el único archivo consolidado conocido era el anterior a la
   repetición híbrida. Corregido: pasa `stage-10A-ledger.updated.json` (sobrescribible con `S12_CARRY_LEDGER`).
2. Una ejecución que debía reanudar sin `--carry-ledger` arrancaba de cero sin rechazo. Corregido: 1.4 híbrida y 10.2 exigen el ledger
   acumulado (`resumption_required`); la primera ejecución base de 1.4 no lo necesita. El rechazo ocurre antes de construir cliente alguno.
3. `load_carried` solo comparaba referencia y tope. Ahora también rechaza actividades sin presupuesto aprobado, presupuestos individuales
   distintos de los autorizados, cargos negativos y cargos por encima del presupuesto de su actividad.
4. Para probar el medidor real se extrajo `_metered_embedder` de `_isolated_searcher` (mismo código; el cliente es inyectable en las pruebas).

**Pruebas** (`tests/test_s12_campaign.py`, 87 aprobadas, 1 omitida por no montarse el arnés en el contenedor): reanudación con consumo
acumulado y suma sin doble conteo de la ingesta (el libro de la repetición solo tiene los 12 cargos de consulta), precisión de nueve
decimales, topes individuales, rechazo por otra referencia, otro tope, presupuesto movido, actividad desconocida, cargo superior a su
presupuesto, total superior al tope, cargo negativo, archivo ausente, vacío o inválido, reanudación sin ledger (1.4 y 10.2), presupuesto
agotado, llamada cuyo peor caso supera el saldo restante (cabría en un presupuesto nuevo) y tope acumulado; en todos los rechazos el
proveedor falso registra 0 llamadas y 0 clientes. **Control negativo:** reintroducir el defecto original (`carried_usd=None`) hace fallar 6
de estas pruebas. El paso del arnés se comprobó con `grep` sobre el script (la prueba lo omite en el contenedor). Los dos ledgers
consolidados reales se cargaron además con la autorización real (solo lectura): original 0,00996906 y actualizado 0,00997042 USD, saldo
0,64002958.

**Validación:** 2 685 pruebas Python aprobadas, 8 omitidas, Ruff sin hallazgos; `openspec validate --all --strict` más abajo.

**Configuración recomendada para 10.2 (NO ejecutada, pendiente de aceptación del propietario):** retrieval `hybrid`; reranking activo con el
cross-encoder existente (`cross-encoder/mmarco-mMiniLMv2-L12-H384-v1`); `top_k=5`; distancia coseno 0,6; sin umbral nuevo de reranking;
`gpt-5-mini`; `reasoning.effort=medium`; `EVAL_SEND_TEMPERATURE=false`; corpus original aislado sin reingesta (`verify-s11s12-api-db-1` y el
volumen `verify-s11s12-hfcache` se conservan); presupuesto de 10.2 de 0,50 USD acumulado; máximo cinco ejecuciones. Los defaults operativos no
cambian. **Aviso:** el paso `s12-agent-debug` aún no inyecta `RETRIEVAL_SEARCH_MODE`, `RERANKER_ENABLED` ni `HF_HOME`; aplicarlos es parte
de la preparación posterior a la aceptación, no de esta fase.

## Fase 10A (2026-12-02): veredicto semántico de 1.4 y preparación offline de 10.2

**Revisión semántica independiente del propietario (28 chunks).** Registrada de forma reproducible con
`scripts/review_retrieval_s12.py` (sin llamadas): `.verification/evidence/verify-s11s12/s12-10a/s12-1.4-review/independent/independent-review.{json,md}`
(hashes de las evidencias evaluadas y de los juicios, juicio por pareja consulta–referencia, métricas por consulta y componente, comparación con
el proxy, limitaciones). Criterios originales sin cambios; solo cuentan las referencias `relevant` (las `partial` no); precisión = relevantes sobre
devueltas, 0 si la consulta es vacía. **Vector: PASS** (14 referencias: 7 relevantes, 2 parciales, 5 irrelevantes; Backend 2/3 y 0,600000;
Analytics 2/3 y 0,444444; SAP y móvil 0). **Híbrido + reranking: FAIL** (52 referencias: 9, 13 y 30; Backend 2/3 y **0,266667 < 0,4**;
Analytics 3/3 y 0,433333; SAP y móvil 0). El proxy de palabras clave daba "cumplido" en ambos y no aprueba la calidad semántica. **1.4 sigue
pendiente** por el incumplimiento híbrido.

**Preparación de 10.2 (offline).**
- `s12-agent-debug` ahora es la función `step_s12_agent_debug` del arnés: hybrid + reranking, cross-encoder `mmarco-mMiniLMv2-L12-H384-v1`,
  `top_k=5`, distancia 0,6, `HF_HOME=/hf` con el volumen `verify-s11s12-hfcache` en solo lectura y `HF_HUB_OFFLINE=1` (los pesos no se descargan
  de nuevo), `EVAL_SEND_TEMPERATURE=false` obligatorio, `AGENT_REASONING_EFFORT=medium`, `AGENT_MAX_COST_USD=0,25`, y `--carry-ledger` con el
  ledger reconciliado. Antes de crear el contenedor comprueba el ledger, el volumen, la base aislada, el corpus 52|15|1536|1536 sin documentos
  ajenos y que quede saldo. No toca los defaults operativos ni la configuración histórica de S9–S11.
- Preflight obligatorio dentro del script (`agent_preflight`, antes de cualquier llamada): configuración híbrida y modelo del reranker, reranker
  cargado y puntuando, base aislada, sin `OPENAI_BASE_URL` ni Redis, `temperature` desactivada, esfuerzo `medium` y corpus original. Ejecutado
  además contra la pila real aislada sin red de egreso ni credencial: `s12-10a/preflight-offline-10.2.json`.
- Reconciliación: `scripts/reconcile_ledger_s12.py` reconstruye el consolidado desde TODOS los ledgers originales (sha256 de cada uno, sin doble
  conteo; la reserva de ingesta una sola vez). `load_carried` ya no acepta un consolidado sin declarar sus fuentes, que omita un ledger o una reserva,
  que cite uno ausente, cuyo origen haya cambiado o cuyos cargos no sumen lo de los originales. Resultado real: `stage-10A-ledger.reconciled.json`
  (10.1 0,00958 · 1.4 0,00039042 · 10.2 0 · total 0,00997042; saldo 0,64002958) es aceptado; los consolidados anteriores (`.json`,
  `.before-hybrid.json`, `.updated.json`) son **rechazados** por no declarar sus fuentes.
- Prueba de comportamiento del launcher: `verification/s12_launcher_test.py` ejecuta el script shell real con un `docker` falso (11 pruebas, 0
  contenedores y 0 llamadas reales): argumentos, entorno, montajes (exactamente seis, ninguno operativo), redes, paso de `--carry-ledger`, y rechazos
  (temperatura, ledger ausente o fuera del directorio, saldo de actividad o de etapa agotado, volumen ausente, base caída, corpus distinto,
  autorización dentro del repositorio). Controles negativos: quitar `--carry-ledger` o desactivar el reranking del paso hace fallar la prueba.
- Pruebas de `tests/test_s12_campaign.py` (113 aprobadas, 1 omitida por no montarse el arnés en el contenedor, la que cubre la prueba shell): 11
  casos de fallo del preflight de 10.2 (vector, reranker que no carga, otro modelo, `top_k`, distancia, base distinta, temperatura, esfuerzo,
  corpus con un chunk de más, documento ajeno, otra dimensión) con 0 construcciones facturables y 0 llamadas; reconciliación y consolidados
  obsoletos; y la matriz por componente de la evidencia del agente (sin atribuir razones que el modelo no dio).
- Suite completa: 2 711 aprobadas, 8 omitidas; Ruff sin hallazgos.

**Propósito de 10.2.** Evaluar la viabilidad técnica y la capacidad del agente para seleccionar referencias pertinentes frente a candidatos
imperfectos. Un eventual éxito no resuelve el FAIL semántico de 1.4. Las valoraciones de relevancia son datos de evaluación y no se introducen en el
prompt del agente.

## Fase 10A (2026-12-02): ejecución real de 10.2 (retrieval híbrido + reranking, `gpt-5-mini`)

Evidencia en `.verification/evidence/verify-s11s12/s12-10a/s12-10.2/` (`result-10.2.json`, con la traza sanitizada completa, y `ledger.jsonl`), no
versionada. Autorización `S12-10A-OWNER-2026-12-01`; ledger reanudado desde el consolidado reconciliado.

- **Preflight** dentro del contenedor real, antes de cualquier llamada: hybrid, reranking, `mmarco-mMiniLMv2-L12-H384-v1` cargado desde el volumen
  (offline), `top_k=5`, distancia 0,6, base aislada, corpus 52|15|1536, sin `OPENAI_BASE_URL` ni Redis, temperatura desactivada.
- **Resultado:** 5 de 5 ejecuciones completadas (`stopped_reason=completed`), una sola transcripción (c01) con un componente. 4 de 5 terminan con 138 h
  (mediana 120 h de la referencia 1 + 15 %). La ejecución 4 declaró el componente **no presupuestado**: aplicó el filtro `sector=Fintech` (el corpus
  usa `finance`), obtuvo 0 referencias y no reformuló; la ejecución 1 sí reformuló quitando el filtro tras el mismo vacío. Es un falso negativo
  causado por un filtro, no por falta de cobertura.
- **Selección frente a candidatos imperfectos:** la búsqueda sin filtro devolvió la referencia 1 (OAuth 2.0, relevante) y 3, 2, 4, 10 o 18 (libro de
  transacciones, conectores PSD2, notificaciones, detección de fraude, tienda: irrelevantes o a lo sumo parciales para este componente). El modelo
  seleccionó solo la 1. No se afirma que descartara las demás por irrelevancia: no expresó ese motivo.
- **Compatibilidad (10.1):** resúmenes de razonamiento devueltos (14), function calling estricto, `previous_response_id` con `store=True`.
  Structured Outputs estricto en el proveedor NO se ejerció (el clasificador valida JSON con Pydantic): 10.1 sigue parcialmente acreditada.
- **Consumo de 10.2:** 0,08712451 USD cargados (responses 0,02054955 medido, embeddings 0,00000496 medido, 5 llamadas de clasificación a Chat
  Completions cargadas en su peor caso, 0,06657, por coste desconocido: el modelo devuelto es la instantánea `gpt-5-mini-2025-08-07`, que la ruta de
  chat no resuelve en la tabla de precios; el coste medido de esas llamadas sería ≈ 0,0077 USD). Acumulado 0,09709493 de 0,65; saldo 0,55290507.
- **Desviación:** el arnés ejecutó las cinco ejecuciones sin criterio de parada por «evidencia suficiente de viabilidad técnica» (solo se detiene por
  presupuesto o fallo sistemático). Con el resultado de la primera ya había evidencia; el gasto extra fue ≈ 0,07 USD cargados.

## Estabilización posterior a 10.2 (2026-12-02, solo offline, sin llamadas facturables)

**Hallazgos de 10.2 y su resolución** (las cinco ejecuciones reales y sus ledgers, traces y hashes se conservan intactos; copias de revisión
idénticas en `s12-stabilization/owner-review-10.2/` con `MANIFEST.json` y `SHA256SUMS.txt`). Las cinco ejecuciones se realizaron aunque las
instrucciones fijaban parada por evidencia suficiente: eso fue una desviación del arnés. Las cuatro estimaciones completas de 138 h NO son cinco
éxitos: la ejecución 4 declaró `unbudgeted` por un filtro inválido, y la relevancia semántica de lo recuperado sigue pendiente de revisión.

- **Filtro sectorial** (`tool_dispatcher.py`, `estimation_tools.py`, `budget_search.py`, `ChunkRetriever.distinct_sectors`). No existía una fuente de
  sectores válidos: se añade una lectura SQL de los distintos `client_sector` de `budget_component` (sin LLM, una vez por ejecución, ≤ 50 valores,
  expuestos al modelo solo en el error). Contrato: coincidencia exacta o solo por mayúsculas/espacios con un único sector válido; `Fintech` NO se
  mapea a `finance`. Valor desconocido → `unknown_sector` recuperable y saneado (sin eco del valor, sin lenguaje de abstención, sin búsqueda). Filtro
  elegido por el modelo con cero resultados → una única búsqueda adicional sin ese filtro (mismos años y consulta), informada
  (`sector_filter_relaxed`) y descontada del límite de tool calls; cero tras la recuperación → `no_evidence_after_recovery`. No hay restricción
  sectorial obligatoria en el camino del agente (los filtros los elige el modelo): se deja la marca `sectors_mandatory`, nunca relajada y probada, para
  una restricción futura. Los años no se relajan. Sin tercera tool ni cambio de prompt (v2 intacto).
- **Pruebas** (`test_agent_sector_filters.py`, 25): sector válido, desconocido, variaciones de formato, forma ambigua, mezcla, lista acotada,
  catálogo leído una vez o no disponible, recuperación, años y consulta conservados, definitiva, obligatoria, fallo y cancelación durante la
  recuperación, y la secuencia de la ejecución 4 con dobles (error recuperable → reformulación; recuperación; límites). Reproduce lo que el
  CÓDIGO garantiza, no que el modelo real vaya a corregirse siempre.
- **Parada por evidencia suficiente** (`technical_sufficiency`, `activity_agent_debug`; `test_s12_agent_debug_stop.py`, 17): ocho comprobaciones
  independientes; `completed` con estimación incompleta no detiene; tras la parada no se clasifica ni ejecuta nada más (contadores de llamadas de los
  dobles); presupuesto insuficiente, consumo desconocido, fallo sistemático (mismo fallo dos veces), 80 %, máximo de 5 y cancelación. El resultado
  incluye `stop` y `technical_sufficiency` por ejecución. No se aplica a 10.7 (prueba que lo verifica). Es suficiencia técnica, no revisión semántica.
- **Tarifas** (`foundation/llm/pricing.py`): la diferencia estaba en que Chat buscaba el modelo informado por el proveedor solo por nombre exacto
  (`gpt-5-mini-2025-08-07`, sin entrada), mientras Responses caía al modelo solicitado. Ahora ambos usan un único resolutor: entrada exacta o
  alias de dos snapshots autorizados; un snapshot no listado ya no hereda la tarifa del alias (cambio deliberado también en Responses). Tarifa
  verificada contra las páginas oficiales de modelos (leídas el 2026-12-02): gpt-5-mini 0,25 / caché 0,025 / salida 2,00 y gpt-5 1,25 / 0,125 /
  10,00 USD por millón, un único snapshot cada uno (`…-2025-08-07`); ambas páginas figuran como «Deprecated»: riesgo de disponibilidad a vigilar
  antes de futuras campañas. Chat no informa de tokens cacheados: factura toda la entrada (conservador, sin doble conteo). Política conservadora
  para modelo o `usage` desconocidos intacta. `test_llm_pricing_snapshots.py` (23).
- **Reconciliación propuesta** (`scripts/reprice_s12.py`; `s12-stabilization/reprice-proposal/reprice-proposal.json`; el ledger vigente NO se modifica
  y no se libera ninguna reserva): las cinco clasificaciones (5965 tokens de entrada, 3041 de salida, uso medido) costarían 0,00757325 USD frente
  a los 0,06657 cargados; 10.2 pasaría de 0,08712451 a 0,02812776 (diferencia 0,05899675). Requiere aprobación del propietario.
- **Structured Outputs.** El clasificador usa Chat Completions con JSON generado por el modelo y validado localmente por `ComplexityAssessment`;
  el payload efectivo (cliente OpenAI real sobre transporte simulado, `test_router_provider_payload.py`, 5) no lleva `response_format`, `tools` ni `text`,
  usa `max_completion_tokens` y omite `temperature` con `LLM_SEND_TEMPERATURE=false`; respuesta inválida → una corrección en la misma
  conversación, y dos inválidas → rechazo sin reparar. La especificación aprobada del router exige un contrato LOCAL estricto (inmutable, sin campos
  desconocidos), no Structured Outputs del proveedor; por eso NO se implementó ninguna adaptación. La brecha de 10.1 se mantiene: la forma mínima de
  acreditarla es una sonda real autorizada con una sola llamada a `gpt-5-mini` con `text.format` JSON Schema estricto (`ResponsesClient` ya admite
  `text_format`) o con `response_format` estricto en Chat, sobre el esquema de `ComplexityAssessment`; si se adoptara en el router haría falta un
  cambio de especificación propio. Los dobles NO acreditan la compatibilidad real.
- **Plan de 10B (propuesta, requiere nueva autorización):** 14 transcripciones × 3 = 42 clasificaciones. Estimación con la resolución corregida:
  esperada 0,0633 USD, conservadora 0,1387 USD y reserva de preflight en el peor caso 0,5559 USD (solo se carga si falta el uso); el presupuesto
  propuesto de 1,50 USD no se modifica. Etiquetas, umbrales y agregación sin cambios.
- **Verificación:** +70 pruebas nuevas (25 + 17 + 23 + 5): 2781 aprobadas y 8 omitidas (2711 + 70; las omitidas, sin cambio, son las mismas 8 de antes);
  2789 recogidas; lint limpio; launcher host-side 11 pruebas; 6 mutaciones (sin recuperación, sin parada, obligatoria ignorada, sin validación,
  recuperación sin contar, Chat solo por nombre exacto) hacen fallar entre 1 y 10 pruebas cada una.
- **Pendiente de verificación real:** comportamiento del modelo ante `unknown_sector` y la recuperación, Structured Outputs estricto del proveedor,
  disponibilidad de los modelos deprecados, y todo 10.3–10.7. 1.4 sigue pendiente (híbrido FAIL), 10.1 parcial.

## Matriz de aceptación

| Criterio | Tareas | Estado |
|---|---|---|
| Simple → RAG, complejo → agente, sin parámetros públicos | 2.3, 7.1, 7.2, 8.1 | Cubierto offline; la validación real es 10.7 |
| Accesible desde el flujo principal sin cambiar Go ni React | 8.2–8.6, 10.4 | 8.2–8.6 acreditados offline (Go y E2E ejecutados); 10.4 pendiente |
| Varios componentes y más de una llamada a `search_budgets` | 5.1, 10.3 | Pendiente |
| Retrieval híbrido + reranking reutilizados | 4.4 | Pendiente |
| `calculate_estimate` determinista con referencias verificadas | 4.2, 4.3 | Pendiente |
| Protección contra importes inventados y ensamblado inalterable | 4.3, 6.1 | Pendiente |
| Estimación parcial y abstención con contratos vigentes | 6.1, 6.2 | Pendiente |
| Compatibilidad con el gate (pruebas reales) | 6.3, 6.4 | Pendiente |
| Terminación autónoma, límites y presupuesto | 5.2, 5.3, 10.3 | Pendiente |
| Traza real de resúmenes, acciones y observaciones | 5.4, 10.3 | Pendiente |
| Escenarios A (abstención con el corpus actual) y B (corpus aislado ampliado) | 10.5, 10.6 | Pendiente |
| Cobertura del corpus sin fabricar referencias | 1.1, 1.4, 4.4 | 1.1 inventario completado (2 de 4); 1.4 y 4.4 pendientes |
| Controles de S11 conservados | 6.3, 9.3 | Offline acreditado (umbrales sin cambios); real pendiente |
| REST, SSE, caché, persistencia, errores y cancelación | 8.3–8.5 | Cubierto offline (grupo 8); real pendiente |
| Consumo y duración por estrategia | 8.1 | Cubierto offline (`usage_by_stage`); real pendiente |
| Pruebas offline y reales diferenciadas | 3.2, 9.1, 10.x | Pendiente |
| Privacidad (`store=True` solo con datos autorizados) | 10.x | Pendiente |

## Fase 10B (2026-12-03): reconciliación de 10A, sonda de Structured Outputs (10.1) y evaluación del router (10.7)

**Correcciones históricas a 10.2 (sin reescribir la evidencia original).** Solo las ejecuciones E1/E3/E4/E5 usaron el filtro inválido `Fintech`; tres se
recuperaron por reformulación; E4 fue una abstención falsa. La referencia #18 es "Personalized recommendations". Revisión semántica independiente de c01:
fuente #1 pertinente, #2 parcial, #3/#4/#10/#18 no pertinentes; precisión de candidatos 20 % y de referencias seleccionadas 100 %, condicionadas a las
búsquedas no vacías de ese caso. 10.2 NO aporta evidencia de ejecución extremo a extremo del gate de alucinaciones de S11 y se acredita solo como viabilidad técnica.

**Reconciliación económica.** `stage-10A-ledger.repriced-approved.json` (sha256 `8005f6fe…d72e`): 10.1 0,00958 · 1.4 0,00039042 · 10.2 0,02812776, total
0,03809818. Se aceptan solo cinco ajustes recalculados desde el ledger original, vinculados por hash; los originales no se modificaron; idempotente.

**Incidente de formato.** Un `ruff format` sobre árboles completos reformateó 93 archivos ajenos. Con autorización se restauraron desde HEAD tras comprobar que
los 93 eran idénticos a HEAD a nivel de AST (solo ruido de formato) y respaldar el diff (`~/.s12-backup-format-incident/`, sha256 `d4832d05…efdcee2`).
AGENTS.md incorpora la regla de formato acotado.

**10.1, Structured Outputs (1 llamada, `gpt-5-mini-2025-08-07`, `store=False`, `text.format` estricto, sin `temperature`, sin reintentos).** Estado completed,
sin rechazo ni truncado, JSON validado localmente contra el esquema; coste 0,0003935 USD (10.1 acumula 0,0099735). Soporte confirmado solo para gpt-5-mini; nada se
infiere para gpt-5. El router NO adopta este mecanismo. Evidencia: `s12-10a/s12-10.1-structured/` (result sha256 `f8905962…663e`).

**10.7, router (`S12-10B-OWNER-2026-12-02`, ledger independiente, `LLM_RETRIES=0`).** Preflight: 42 iniciales + hasta 42 correcciones, máximo teórico 1,451642 USD
frente a 1,50. Resultado: 42/42 clasificaciones completas, 42 llamadas medidas, 0 correcciones, 0 errores; coste 0,09312075 USD. Exactitud de estrategia 1,0 en las
tres repeticiones; casos obligatorios (c01, c02, c09, c10) correctos siempre; recall, precisión y F1 de manifiesto 1,0; sin casos inestables; veredicto PASS según
los criterios sin modificar (0,85 / 0,80). Limitación: la correspondencia de componentes es por palabras clave (aproximación, no equivalencia semántica) y es un
dataset sintético de 14 casos: PASS no prueba generalización. Evidencia: `s12-10a/s12-10.7/` (result sha256 `85263dd6…691ceb`), con
comparación esperados/producidos por clasificación para la revisión del propietario.

**Controles offline añadidos.** Parada solo por infraestructura (dos fallos consecutivos), inmediata ante autenticación o solicitud rechazada; recuperación de sector
que no excede el límite de llamadas y que no se declara ausencia definitiva; componente "sin presupuesto" sin búsqueda efectiva rechazado en el ensamblado;
sonda estructurada solo reanuda el ledger reconciliado. Regresión: 2826 pasadas, 8 omitidas (referencia 2781/8; +45 pruebas nuevas), capas y lint verdes,
`openspec validate --all --strict` 64/64.

**Estado.** 1.4 sigue PENDIENTE (híbrido FAIL). 10.1 acreditada para Structured Outputs de gpt-5-mini; el resto de sus requisitos ya estaba acreditado. 10.7 ejecutada
con PASS. 10.3–10.6 y 10C/10D no se ejecutaron. Gasto de esta fase: 0,09351425 USD (≤ 1,55).

## Cierre académico (2026-12-03): reducción de alcance y demostración compleja (10.3)

**Alcance aprobado por el propietario.** Se conservan las tareas acreditadas y 10.3 (reducida a los criterios académicos), 11.1, 11.2 y 11.3. Se trasladan **sin acreditarlas**:
1.4 → F01 `retrieval-relevance-optimization` (FAIL semántico preservado: híbrido + reranking, precisión de Backend 0,266667 frente al umbral 0,40; el vectorial fue PASS),
10.4 → F06, 10.5 → F03, 10.6 → F02 (ver `ROADMAP.md`). Las campañas 10C y 10D quedan canceladas en este alcance; las ampliaciones de 10.3 pasan a F03 y las de 10D a F06.

**Ejecución única (stage `ACADEMIC`, `S12-ACADEMIC-FINAL-OWNER-2026-12-03`, tope 0,50 USD).** Transcripción `c02_academic_complex` (sha256 del texto en el JSON de evidencia),
agente `gpt-5` (`gpt-5-2025-08-07`) con `reasoning.effort=medium` y `summary=auto`, Responses API, funciones estrictas, `previous_response_id`, `store=True` (datos académicos, pila aislada),
retrieval híbrido + reranking sobre el corpus original (15 presupuestos, 52 chunks), `text-embedding-3-small`, manifiesto por una clasificación de `gpt-5-mini`, SDK sin reintentos, sin stub, sin guion.
Resultado: `stopped_reason=completed` en 12 iteraciones, 11 llamadas a herramientas (10 `search_budgets`, 1 `calculate_estimate`), 20 resúmenes de razonamiento, 88,8 s.
Consumo: 0,07387484 USD (agente 0,0713115; clasificación 0,002557; embeddings 0,00000634); ledger independiente `s12-10.3-academic/ledger.jsonl`. Acumulado de S12 contabilizado: 0,13161243 + 0,07387484 = 0,20548727 USD.

| ID | Criterio | Resultado |
|---|---|---|
| AC01 | Procesa la transcripción compleja original | PASS |
| AC02 | Identifica los cuatro componentes | PASS: Business backend and API, SAP ERP integration, Driver mobile app (Android & iOS), Analytics and dashboards |
| AC03 | Más de una llamada real a `search_budgets` | PASS: 10 |
| AC04 | Búsquedas adaptadas a distintos componentes | PASS: 3 consultas distintas para backend, 3 para SAP, 3 para móvil y 1 para analítica, con reformulaciones tras leer los resultados |
| AC05 | `calculate_estimate` con referencias reales y pertinentes | PASS con reserva: referencias reales verificadas en el ledger; backend #21 (gestión de pedidos, 170 h) y #25 (optimización de rutas, 180 h); analítica #36 (panel de cuadro de mandos, 150 h) y #35 (motor de alertas clínicas, 150 h, de dominio sanitario). Pertinencia **parcial** a juicio de este informe (#35 es la más débil); la revisión semántica independiente del propietario sigue pendiente |
| AC06 | Cálculo determinista sobre horas canónicas | PASS: mediana 175 h → 201,3 h; mediana 150 h → 172,5 h; subtotal conocido 373,8 h |
| AC07 | Terminación autónoma sin agotar límites | PASS: `completed`, 12 de 15 iteraciones |
| AC08 | Estimación estructurada y coherente | PASS (interpretación del propietario): cálculo estructurado con SAP y móvil `unbudgeted` y subtotal conocido separado del total; la ejecución no ensambló el `Estimate` completo del conductor |
| AC09 | Traza con resúmenes, acciones y observaciones | PASS: 12 respuestas, todas con resumen de razonamiento; `estimador-cag/docs/session-12/trace-complex-gpt5.md` y `.json` |
| AC10 | Dentro del presupuesto autorizado | PASS: 0,07387484 de 0,50 USD |

La aceptación de una estimación parcial corresponde al cierre académico aprobado por el propietario; **no consta que la academia la haya confirmado expresamente**. SAP y móvil quedaron `unbudgeted`
porque el agente no seleccionó ninguna de las referencias recuperadas (ninguna describe SAP ni una aplicación móvil), sin inventar horas. No se verificó la pertinencia semántica de las referencias de forma independiente.

**No acreditado:** relevancia semántica del retrieval híbrido (1.4), validación real React→Go→Python (10.4), generalización del agente (una sola ejecución compleja) y del router (14 casos sintéticos, palabras clave).
