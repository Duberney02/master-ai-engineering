# Design

## Context

Línea base: `master` en `719f447` (PR #23 integrado). Evidencia de la inspección (rutas relativas a `estimador-cag/app/`):

- `generation/rag/task_hours.py`: `TaskHoursEstimator.estimate_all` devuelve un `TaskHoursEstimate` por tarea; `has_match=false` cuando ningún vecino `historical_task` queda bajo `task_hours_distance_threshold` (0,45). `weighted_consensus(list[(horas, distancia)])` es pura y es la única fórmula de horas por tarea.
- `generation/agentic/estimation_agent.py`: bucle manual **acoplado a las tools de componentes**: construye su propio `ToolDispatcher`, fija `self._tools`, el estado exige `calculate_estimate` para `completed` y sus controles (`_plan_call`, `_account`, `_overrun`…) son métodos privados. Reutilizarlo tal cual para otro juego de tools obligaría a parametrizarlo (refactor del bucle existente).
- `generation/agentic/reference_ledger.py`: `register(origen, llamada, hits)`, `get`, `origins`, `canonical_id` son reutilizables. `LedgerEntry` **no conserva `has_vector_distance`** (sí lo trae `ReferenceHit`).
- `domain/budget_search.py`: `BudgetReferenceSearcher` fija `budget_component`; `_to_hit` marca `has_vector_distance = distancia != NO_VECTOR_DISTANCE`.
- Capas (`tests/test_layer_dependencies.py`): `generation/agentic` no puede importar `generation/rag`; los hermanos se reúnen en `domain/`. `weighted_consensus` vive en `rag`.
- **Referencia académica** (`session_12_live`, `agent_estimation.py`, `agent_tools.py`): selecciona por `has_match=false`, baja fiabilidad **y** contradicción; el LLM envía `estimated_hours` (entero) y `distance` en `derive_task_hours`; consenso inyectado como `consensus_fn`; fusión sobrescribe hora/fiabilidad.
- **Cobertura del corpus** (inventario léxico offline del corpus sintético `scripts/build_task_corpus.py`, 60 proyectos, 1 543 tareas, sin embeddings ni llamadas facturables; no existe corpus indexado en este host): tareas léxicamente afines a los bloques de MERIDIANO — agronomía/SIGPAC/parcelas **0**; telemetría MQTT/series temporales 16 (8 proyectos); SEPA/conciliación 12 (7); trazabilidad/informes regulatorios 7 (7); previsión predictiva 8 (`Predictive maintenance`, no cosecha); migración/importación 26; notificaciones 80; dashboards 135. Es solape léxico, **no** relevancia semántica.

## Goals / Non-Goals

**Goals:** recuperar horas de tareas `has_match=false` con evidencia verificable; que ningún número del cálculo provenga del LLM; no alterar nada que ya funcione.

**Non-Goals:** todo lo listado en las exclusiones del encargo (baja fiabilidad, contradicciones, umbrales, perfiles, UI de trazas, HITL, endpoints, Go/React, integración adaptativa, corpus, refactors, dependencias, campañas).

## Decisions

### DP01–DP07 (aprobadas, vinculantes)
DP01 solo Selective Agent Task Recovery · DP02 solo `has_match=false` · DP03 conductor Python + arnés aislado sin cambiar el comportamiento operativo · DP04 `weighted_consensus` para tareas, mediana + 15 % intacta para componentes · DP05 sin perfiles, avatares, wizard ni visualización · DP06 cambio OpenSpec independiente · DP07 pruebas dirigidas ahora; demostración real con autorización económica aparte.

### D1. Composición y capas
`domain/task_recovery.py` (`TaskRecoveryConductor`) es el único punto donde se encuentran `rag` (estimador, `weighted_consensus`, retriever) y `agentic` (agente). Inyecta en el agente: (a) un `TaskReferenceSearcher` (en `domain/`, análogo a `BudgetReferenceSearcher`, con `chunk_types=["historical_task"]` fijo y `top_k`/umbral/modo/rerank efectivos de la pasada determinista) y (b) `consensus_fn = weighted_consensus`, adaptado a un tipo estructural sin importar `rag` desde `agentic`. No se toca `dependencies.py` salvo, si el arnés lo necesita, una fábrica no enrutada; ningún `api/` lo importa.

### D2. Bucle: módulo propio que compone primitivas, sin refactorizar `EstimationAgent`
**Alternativas:** (A) parametrizar `EstimationAgent` con un conjunto de tools → **descartada**: altera sus contratos (`completed` exige cálculo, dispatcher fijo) y arriesga AC12; (B) subclase que reutilice métodos privados → descartada (acoplamiento frágil); (C) **elegida**: `generation/agentic/task_recovery_agent.py` con su propio bucle, que **importa y reutiliza** `ResponsesClient`, `AgentLimits`, `StatefulAuthorization`, `AgentConfigurationError`, `AgentTrace/TraceStep/TraceAction`, `sanitize_arguments`, `ReferenceLedger`, `ReferenceHit`, `estimate_tokens` y la política de límites/coste/plazo único. **Coste aceptado:** duplicar ~100 líneas de control (planificación previa de salida, acumulación, sobreconsumo) cubiertas por pruebas propias; extraerlas a un módulo común sería un refactor y queda como feature futura. **APROBADA por el propietario.** Precisiones vinculantes: módulo propio con duplicación mínima; se reutilizan `ResponsesClient`, `AgentLimits`, `StatefulAuthorization`, `AgentTrace` y `ReferenceLedger` mientras sus contratos sean compatibles; no se parametriza ni se refactoriza `EstimationAgent` ni se extrae un Agent Loop genérico; se duplica solo la coordinación imprescindible, nunca políticas económicas, validaciones de seguridad ni primitivas de cálculo (las ~100 líneas son una estimación, no un límite); pruebas demuestran que el agente de componentes permanece intacto.

### D3. Tools (strict, planas, Responses API)
- `search_task_references{task_id, query}`: `task_id` es un id opaco (`t01…`) del conjunto seleccionado; la consulta se compone con módulo y nombre de la tarea más la reformulación; devuelve `source_id`, `budget_id`, horas, `distance`, `has_vector_distance`, `relevance_score` y extracto (dato no confiable). Registra en el ledger con origen = `task_id`.
- `derive_task_hours{task_id, source_ids[]}`: **sin** horas ni distancias. Sin tercera tool (`validate_estimate` académica queda fuera: la validación es del conductor).
- Errores como observaciones saneadas (`unknown_task`, `invalid_arguments`, `unverified_references`, `already_derived`, `search_unavailable`, `internal`), sin eco de valores.

### D4. Verificación de `derive_task_hours`
Orden: validar esquema estricto → `task_id ∈ selección` → no derivada aún → lista no vacía, enteros, sin duplicados (también por alias del ledger), tope de referencias → cada id está en el ledger **de esta ejecución**, su origen incluye ese `task_id`, tiene horas finitas > 0 y `has_vector_distance=true` con distancia finita en [0, 2] → `weighted_consensus([(horas_ledger, distancia_ledger)])`. Como `LedgerEntry` no guarda `has_vector_distance`, el despachador de recuperación mantiene su propio mapa `source_id → has_vector_distance` (sin tocar el ledger). La puntuación de reranking jamás se usa como distancia; una referencia solo léxica se muestra al modelo pero no es derivable. Una misma referencia puede servir a dos tareas distintas solo si ambas búsquedas la recuperaron (la pasada determinista ya lo permite); se prohíbe duplicarla dentro de una llamada.

### D5. Parámetros de búsqueda de la recuperación
**Elegido y APROBADO** (sin codificar 0,45: se usa la configuración efectiva existente, overrides incluidos; se preservan filtros, modo de búsqueda y demás parámetros de la pasada inicial; el agente solo reformula consultas y no modifica parámetros ni relaja criterios): los de la pasada determinista (`task_hours_top_k`, `task_hours_distance_threshold`, modo y rerank efectivos), de modo que el agente solo cambia **la redacción** de la consulta y la acreditación de `has_match` conserva el mismo criterio de cercanía. **Descartado:** `agent_search_distance_threshold` (0,6): sería un criterio más laxo y una calibración nueva, excluida. Consecuencia: la recuperación puede no encontrar nada aunque haya analogías lejanas; es la abstención correcta.

### D6. Terminación y aplicación
`completed` = el modelo termina sin tool calls; **no exige** derivar (la abstención es legítima). Las derivaciones se aplican solo con `completed`; cualquier otra causa (`max_*`, `timeout`, `cost_unknown`, `provider_error`, `tool_error`, `refusal`, `incomplete_response`, `repeated_calls`) devuelve el resultado inicial y deja las derivaciones como diagnóstico interno (`applied=false`). **APROBADA como consolidación atómica.** Trade-off: se descartan derivaciones válidas previas a un timeout (conservador, evita presentar una ejecución fuera de límites como éxito). La evidencia registra la causa y un estado explícito de recuperación no satisfactoria (el fallback no se presenta como éxito del agente) y distingue *derivaciones calculadas* de *recuperaciones aceptadas*. La cancelación propaga y nunca se convierte en respuesta exitosa con el resultado inicial. Cancelación: `CancelledError` propaga y la traza conserva la evidencia.

### D7. Consolidación
`merge(initial, derivations)` construye una lista nueva con el mismo orden: tareas no candidatas → mismo objeto; candidata derivada → `TaskHoursEstimate(module, task, estimated_hours, reliability, has_match=true, dispersion, neighbors=[TaskNeighbor…], hours_range=None)` con valores **recomputados** por el conductor desde el ledger (no se confía en el resultado de la tool); sin derivación → intacta. Invariantes comprobados y fallo cerrado si se violan: mismo número y orden, las no candidatas son idénticas, cada vecino de una recuperada existe en el ledger y su distancia es la canónica. Nota: la síntesis de rango (S11) no se re-ejecuta sobre recuperadas (fuera de alcance); se documenta.

### D8. Evidencia y traza
`RecoveryOutcome{result: TaskHoursResult, evidence}` con `evidence{selected, per_task(status, references, reason), stopped_reason, error_kind, applied, usage/coste, model, store, trace}`. Interno; `TaskHoursResult` público no cambia. El prompt versionado (`foundation/prompts/task_recovery/v1/system.md`, en inglés, SHA-256 registrado) trata transcripción y extractos como datos no confiables y prohíbe inventar horas.

### D9. Arnés académico
`scripts/run_task_recovery_s12.py` con modos `--offline` (fakes deterministas de retriever y de proveedor, por defecto) y `--real` (**rechazado**: sin autorización explícita no hay ejecución real; la rama no está implementada). Fixtures en `estimador-cag/data/task_recovery/` (solo `estimador-cag/` está montado en `api-test`): transcripción `sample_transcript_meridiano.txt` (SHA-256 `f44a58b8d83e67af5024e333707fe6f5ff9871c6e78ad6546cbb084c436edf96`, procedencia `LIDR-academy-temp/ai-engineering@session_12_live 4489a73`, `estimator/exercises/session-12/`). Salidas a `.verification/`.

### D10. Limitación declarada de MERIDIANO
MERIDIANO es adecuado para ejercitar el flujo, pero **no puede demostrarse offline que haya recuperación efectiva**: no hay corpus indexado, el retrieval semántico no está evaluado (F01) y el corpus carece de tareas agronómicas (0 de 1 543). Es previsible que bloques como SIGPAC/cuaderno de campo queden sin estimar (abstención correcta). El inventario léxico **no demuestra relevancia semántica**. Caso alternativo (escenario de tres estratos: tareas fundamentadas sin recuperación, tareas potencialmente recuperables por reformulación y tareas sin cobertura que exigen abstención), **sin ejecutar** y alineado con el corpus existente: una transcripción sintética del propio corpus (p. ej. tareas de notificaciones/importación masiva/BI) donde la pasada determinista falle por redacción y no por ausencia de evidencia; su elección se basará en consultas léxicas SQL de solo lectura en el informe STOP-03.

### Hallazgos de implementación (grupos 2–8)
- **Reutilización sin refactor (D2):** la política económica y de límites de `EstimationAgent` (`_plan_call`, `_account`, `_overrun`, `_budget_exhausted`, `_record_response`, `_skip_all*`) se aplica a un anfitrión mínimo (`_PolicyHost`: solo `_limits` y `_price`), sin modificar esa clase. Es un acoplamiento a miembros privados: una prueba de contrato (`test_the_component_agent_is_untouched…`) y las pruebas de límites lo vigilan.
- **Distancia por tarea:** la distancia de una referencia depende de la consulta; el ledger guarda una sola. El despachador conserva por `(tarea, referencia)` la **menor distancia vectorial real** observada en las búsquedas de esa tarea. Las horas siguen siendo las canónicas del ledger.
- **Centinela:** el retriever marca los aciertos léxicos con `NO_VECTOR_DISTANCE = 1.0`; un acierto vectorial con distancia exactamente 1,0 sería indistinguible (límite heredado del retriever, no modificado). Además se exige 0 ≤ distancia ≤ 2 y finita.
- **Toggles:** el conductor resuelve los parámetros efectivos **una vez** y los pasa a `estimate_all` (`top_k`, umbral) y al buscador de recuperación (modo, rerank); `estimate_all` resuelve modo y rerank por su cuenta, de modo que un override cambiado entre ambas lecturas es teóricamente posible (ventana de milisegundos, sin consecuencia en la seguridad).
- **Escala:** con `AGENT_MAX_TOOL_CALLS`=15 (tope configurable 30) una ejecución cubre del orden de 6–7 candidatas (una búsqueda y una derivación cada una). Con más candidatas la ejecución termina por `max_tool_calls` y, por la política atómica aprobada (D6), no se aplica nada. En MERIDIANO simulado hay 24 candidatas: no cabe ni con el máximo de 30. **No se ha añadido** priorización, lotes ni límites propios (serían alcance nuevo, STOP-02): se documenta para decisión del propietario.
- **Síntesis de rango (S11):** no se vuelve a ejecutar sobre tareas recuperadas (`hours_range=None`); fuera de alcance.

### Extensiones futuras (no aprobadas ni implementadas; `ROADMAP.md` sin cambios)
El propietario aceptó (revisión STOP-03) la limitación de capacidad del alcance académico y mantiene D6. Quedan registradas, **sin implementar**, estas extensiones:
- Procesamiento por lotes de candidatas y priorización de tareas cuando superan la capacidad de una ejecución.
- Recuperaciones parciales (hoy descartadas por la política atómica) y elevación de los límites aprobados.
- Indicador de procedencia (vectorial o léxica) en `RetrievedChunk`, para sustituir la inferencia numérica del centinela.
- Síntesis de rango sobre las tareas recuperadas, para igualar el control de incertidumbre de la ruta estándar.
- Comprobación de la autorización stateful **antes** de la pasada inicial (hoy se comprueba al invocar al agente, tras gastar los embeddings de la pasada inicial).
- Extracción de la coordinación común de bucles de agente (hoy duplicada a propósito, D2).
- **Ciclo de vida de modelos:** gestión de la retirada y migración de modelos (la documentación oficial indica el 11 de diciembre de 2026 para GPT-5, GPT-5-mini y GPT-5-nano), con sonda de disponibilidad, precios y soporte de `reasoning.effort` por modelo. Hoy el modelo es configurable y nunca se sustituye en silencio: un modelo retirado produce el error saneado de proveedor.

### Decisiones STOP-04 (aprobadas por el propietario el 2026-12-05)
- **D08** Preservar la primera demostración como resultado negativo de aceptación, sin sobrescribir sus evidencias (`.verification/demo-s12r/`, solo lectura, hashes en `verification.md`).
- **D09** Corregir la persistencia: el manifiesto guarda el resultado inicial completo (antes de iniciar al agente) y el final completo. El conductor gana un parámetro opcional `on_initial` (solo evidencia, recibe una copia; no altera el comportamiento).
- **D10** Preparar offline un único experimento correctivo con `agent_max_iterations=16`, manteniendo los criterios originales; es la única variable de configuración.
- **D11** Mantener D6 (consolidación atómica); diferir lotes, priorización y recuperaciones parciales.
- **D12** Inventario futuro F01–F10 aprobado para documentarlo durante el cierre (grupo 10): F01 retrieval-relevance-optimization, F02 estimation-knowledge-base-expansion, F03 agent-quality-evaluation, F04 llm-cost-governance, F05 adaptive-routing-quality, F06 adaptive-estimation-production-readiness, F07 agent-profiles-management, F08 agent-trace-visualization, F09 human-in-the-loop-estimation, F10 llm-model-lifecycle-management. Se conservan las seis features existentes; `ROADMAP.md` no se toca todavía.
- **D13** Priorizar la migración de los modelos afectados (F10) después de resolver Session 12 Refined.

### Hallazgo de la primera demostración real
La política simulada del arnés encadenaba todas las búsquedas en **una** respuesta, lo que ocultó que el modelo real emite **una llamada de herramienta por iteración**. Con siete candidatas hacen falta 14 iteraciones con herramienta más una de cierre (15 llamadas al proveedor): el perfil de 8 iteraciones solo permitía unas 3,5 tareas. No fue un fallo técnico ni del escenario, sino un límite del perfil aprobado. La semántica exacta: cada llamada al proveedor es una iteración; si la respuesta de la última iteración permitida aún pide herramientas, se omiten sin ejecutar (`skipped_max_iterations`) y el run termina por `max_iterations` (por eso no se ejecutó `derive_task_hours` de t04).

### Modo real del arnés (grupo 9A: preparado; ejecutado dos veces en 9B, ver `verification.md`)
`scripts/task_recovery_real.py` (cableado en `run_task_recovery_s12.py --real`) no importa nada de `tests/` y se inyecta con `RealDeps` (en pruebas, dobles y `httpx.MockTransport`; en producción, cableado perezoso sin red al construirse). Compuertas, en este orden, y cualquier fallo detiene la ejecución dejando el manifiesto:
1. Escenario: solo `aligned` y con el SHA-256 congelado; MERIDIANO se rechaza.
2. Perfil: la configuración efectiva debe coincidir exactamente con el perfil aprobado (`gpt-5`, esfuerzo `medium`, 8 iteraciones, 15 tool calls, 100 000 tokens, 300 s, 0,40 USD, síntesis y reranker apagados, modo `vector`, `top_k` 5, umbral 0,45, `text-embedding-3-small` a 1 536 dimensiones, tarifas de `gpt-5`).
3. Autorizaciones: **tres secciones separadas** de un único JSON, todas validadas **antes** de cualquier operación: `economic` (referencia, `max_total_usd` ≥ 0,41, SHA del escenario y modelo), `ingest` (referencia, `compose_project=demo-s12r`, corpus sintético, semilla 90, 60 proyectos; no se exige con `--skip-ingest`) y `storage` (referencia y `data_context=synthetic`, que construye la `StatefulAuthorization`). Ninguna sustituye a otra; el agente exige además su propia `StatefulAuthorization` (defensa en profundidad). Los mensajes de error nombran campos, nunca valores.
4. Aislamiento: `--project` y `DEMO_COMPOSE_PROJECT` iguales a `demo-s12r`, `DATABASE_URL` hacia el servicio `postgres` del proyecto y, si existe, `REDIS_URL` hacia `redis`.
5. Sonda `models.retrieve(gpt-5)`: metadatos, sin tokens; un identificador distinto o un fallo detiene la ejecución, sin sustituir el modelo.
6. Ingesta idempotente del corpus existente (`generate_corpus`, semilla 90) por la API del proyecto; su coste se registra como estimación.
7. Compuerta económica y ejecución del conductor sobre las tareas con solo nombre y descripción (los estratos, anclas y reformulaciones no salen del arnés). Ledger único: ingesta (estimada), agente (medido desde la traza, también si falla) y embeddings de consulta (medidos con el gancho `on_usage` del embedder). El tope del agente es `min(0,40; autorizado − 0,01)`.
8. Clasificación con criterios fijados antes de ejecutar (SHA-256 en el manifiesto): `no_candidates`, `applied`, `recovery_discarded_by_limits` (iteraciones, tool calls, tokens, coste, llamadas repetidas, plazo global) y `technical_failure` (proveedor, plazo de llamada, tool, coste desconocido, rechazo, respuesta incompleta, consolidación inconsistente, excepción); por tarea: `grounded_control_ok`, `recovered_pending_semantic_review` (la comparabilidad semántica la decide el propietario: pasa a recuperación efectiva o fallo semántico), `abstention`, `correct_abstention`, `semantic_failure` (C con derivación), `discarded_by_limits`, `technical_failure`.
Códigos de salida: 0 completada, 1 fallo técnico, 2 argumentos, 3 compuerta, 4 manifiesto no escribible, 5 sobrecoste sobre el techo autorizado. El único cambio en código previo es aditivo y propio: `TaskRecoveryConductor.recover(..., trace=None)` para que una traza del llamante sobreviva a los fallos.

## Risks / Trade-offs

- [Duplicación de control del bucle (D2)] → pruebas propias y feature futura de extracción; decisión confirmable por el propietario.
- [Recuperar con el mismo umbral puede dar tasa baja de éxito (D5)] → se mide en la demostración; no se calibra.
- [Un LLM puede elegir referencias semánticamente irrelevantes: el ledger prueba procedencia, no relevancia] → la fiabilidad del consenso refleja distancia y dispersión; evaluación semántica queda en F03; las pruebas con fakes no acreditan calidad.
- [Descartar derivaciones ante terminación no satisfactoria (D6)] → coste de reintento a decisión del operador.
- [`store=True` retiene datos en el proveedor] → `StatefulAuthorization` explícita, solo datos académicos/sintéticos.
- [Convivencia con el agente de componentes] → ningún archivo de este se modifica; regresión obligatoria.
