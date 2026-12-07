# Verificación offline — llm-model-lifecycle-management (F10)

Alcance: implementación y verificación offline (fakes, Redis simulado), más la cualificación real autorizada de F10.7 (§0.8–§0.13).
Base `a24f1c9`, rama `feature/llm-model-lifecycle-management`. Cierre autorizado en §0.14 (sincronización, archivado, commit y PR, sin
merge). Evidencias locales, ignoradas por Git, en `.verification/evidence/verify-h3/` y `.verification/evidence/verify-f10/`.

## 0. Auditoría independiente de Codex (veredicto FAIL, conservado) y segunda ronda

La primera entrega (2026-12-07, §1–§6 más abajo, conservada tal cual como «ronda 1») fue auditada con veredicto **FAIL** por seis
hallazgos. Esta segunda ronda los corrige. Resultados negativos que se conservan: el fallo S11 de la primera pasada de la ronda 1; el
primer intento de la ronda 2 de H3 sobre la red interna, que **falló** porque tiktoken descargaba `cl100k_base` al primer uso (dependencia de
red oculta que la suite tenía con egreso); y la primera pasada completa de la ronda 2 (`api-test-r2.log`): `4 failed, 3124 passed, 8 skipped`
(3 cachés adaptativas descartadas por validar con `text` + opciones de Chat un origen ejecutado por Responses, y
`test_temperature_is_sent_only_when_configured`, que fijaba la temperatura sobre `gpt-5-mini`).

| # | Hallazgo | Corrección | Prueba | Resultado | Evidencia |
|---|---|---|---|---|---|
| 1 | H3: la suite Python conservaba egreso y `sentinels` podía dar «limpio» una sonda rota | `docker-compose.verify.yml`: red `offline` (`internal: true`) para `api-test`, `api-lint`, `api-eval`, `api-stress` y `api-db`; copia verificada de tiktoken montada; `verify-h3.sh`: `topology` sobre los servicios reales con y sin fake, `run_probe` exige código 0 y `PROBE_END`, `expect` falla si falta la línea, `selftest` | `verify-h3.sh selftest`, `sentinels`, `topology` | PASS (el primer `topology` falló por tiktoken y se corrigió) | `h3-selftest.log`, `h3-sentinels.log` (22 OK), `h3-topology.log` (30 OK) |
| 2 | Caché: colisiones de opciones/fallback/semántica; S11 probaba un destino OpenAI | `wrapper.py` `key()` incluye las opciones de OpenAI si el proveedor configurado **o cualquier destino real** las recibe; `generation_extras`/`generation_identity` (opciones no históricas + fallback) en la clave exacta y en la identidad semántica (`pipeline.py`, `semantic.py` `store(model=)`); `_valid` y `_cached` revalidan el origen con `lifecycle.problem` (retirada **e incompatibilidad**); S11 corregido con destino Claude sin quitar exigencias | `test_an_explicit_gpt_*`, `test_an_openai_fallback_*`, `test_completion_cache_does_not_reuse_a_fallback_*`, `test_exact_and_semantic_identity_*`, `test_semantic_lookup_and_store_*`, `test_semantic_hit_produced_with_incompatible_options_*`, `test_the_anthropic_cache_key_ignores_*` | PASS; mutación (volver a la regla por proveedor global) → 3 fallan; mutación `identity = model` → falla | `mutations.log` |
| 3 | Estabilidad de configuración y REST/SSE | `runtime_config.request_settings` (ContextVar) fija la resolución por solicitud; usado en `SessionEstimationService.estimate`, `ActorCriticBoss.run` y `GroundedEstimator._run`; `task_model` y `effective_settings` respetan el pin; REST y SSE Markdown resuelven una vez (`resolve_settings`) y validan `thinking_budget` con esa misma copia | `test_thinking_budget_is_judged_*`, `test_two_phase_request_*`, `test_conversation_turn_keeps_*`, `test_rag_run_pins_*`, `test_pinned_resolution_is_scoped_*` | PASS; mutación (sin `settings` en la validación SSE) → el 422 de SSE reaparece; mutación (pin anulado) → 3 fallan | `mutations.log` |
| 4 | Compatibilidad: restricciones oficiales y payload efectivo | `lifecycle.py`: `rejected_params={temperature}` para `gpt-5`, `gpt-5-mini` y sus snapshots (guía oficial «Parameter compatibility»), `gpt-4o-2024-05-13` (retirado 2026-10-23); `config.py` valida con los parámetros que cada knob **realmente envía** (los chunkers no envían temperatura); `responses.py` valida con las claves del payload construido | `test_gpt5_with_the_default_temperature_*`, `test_put_validates_the_options_each_knob_really_sends`, `test_the_registry_covers_*`, `test_responses_payload_with_strict_tools_*`, `test_responses_rejects_a_known_rejected_parameter_*` | PASS; mutación (restricción eliminada) → 3 fallan | `mutations.log` |
| 5 | Evidencias: atribución S11, manifiesto, procedencia | `dossier.json`: la línea base S11 es de `gpt-6-luna` (no evidencia de `gpt-4o-mini`), retiradas por ID, snapshot GPT-4o añadido; manifiesto (`eval_ragas_s11.py`): reformulación hereda el primario efectivo (no `generation_model`) y `observed` recoge modelo solicitado/devuelto por llamada; sonda: `origin=simulated` salvo el CLI autorizado, que **reutiliza `RealDeps.models_retrieve`**, rechaza `OPENAI_BASE_URL` y exige referencia de autorización; `access_is_real_evidence` exige procedencia verificable; Anthropic pendiente; plan del juez con reversión ejecutable | `test_probe_*`, `test_access_without_verifiable_provenance_*`, `test_simulated_evidence_*`, `test_the_real_probe_cli_*`, `test_dossier_*`, `test_the_procedure_applies_verifies_and_reverts_*` | PASS | `api-test-r3.log` |
| 6 | Cobertura temporal | Pruebas dirigidas con reloj UTC de producción controlado (`freeze_utc` restaura `utc_today` y parchea `datetime`), override sembrado en Redis simulado y REST+SSE, con comprobación de error saneado antes de cualquier lectura de caché o llamada al SDK | `test_persisted_retired_override_is_rejected_*`, `test_the_utc_boundary_is_inclusive_*` | PASS. Nota: la primera versión daba un **falso positivo** (el `conftest` fija la fecha y el 503 lo causaba la temperatura, no la retirada); se corrigió fijando `llm_send_temperature=False` y afirmando «retirado» | `api-test-r3.log` |

## 0.1 Verificaciones de la segunda ronda (Docker, invocación aislada, `HEAVY_LOCK`, guardia EXT4 constante en `0`)

| Comprobación | Resultado |
|---|---|
| H3 `selftest` / `sentinels` / `topology` (antes de cualquier suite) | PASS / PASS (22 OK) / PASS (30 OK) |
| `api-test` completo (tras corregir las 4 fallos de `r2`: `r3` = `3128 passed`; final tras añadir la comprobación de la siguiente solicitud y las muestras fijas del juez: `api-test-r4.log`) | `3129 passed, 8 skipped, 1 warning in 113.32s` |
| `api-lint` (`ruff check .`, final) / `web-lint` | exit 0 / exit 0 |
| `web-test` (`go test -p 1 ./...`) | 8 paquetes `ok`, exit 0 |
| `react-test` / `react-build` | 11 archivos y 175 tests / compila |
| Go → Python, arnés existente `verify-integration.sh run` | `TestLabCancellationThroughPython`, `TestSSECancellationThroughPython` (before/write/after/transcription) y `TestRESTCancellationThroughPython` PASS, sin omitidas |
| Extremo a extremo `verify-e2e.sh stack/flows/backend-down/cancellation` (React → Nginx → Go → Python real) | `flows: 39/39` (incluye 403 saneado, adjunto 4xx saneado y «fallo del proveedor → 5xx saneado»), `backend-down` OK (502/503/504 saneado), `cancellation: 8/8` (REST, SSE estructurada y SSE de transcripción hasta Python) |
| `openspec validate --all --strict` (final, `openspec-r4.log`) | `Totals: 70 passed, 0 failed (70 items)`, exit 0 |

Límite honesto: el error saneado por la frontera Go → Python se acredita con el 5xx del proveedor y con Python detenido; el 503 específico de
«modelo retirado» se acredita en Python (REST y SSE, `test_persisted_retired_override_*`) porque en el e2e no se puede adelantar el reloj
de los contenedores. Las pruebas de topología/H3 de la ronda 2 usan la red `offline`; las suites Go y el e2e conservan sus redes propias.

El archivo de Compose raíz y los contratos REST/SSE no cambiaron. `api-uv` (resolución de dependencias) queda en la red por defecto.

## 0.2 Estado de las tareas tras la segunda ronda

Estado de `tasks.md` al cerrar la segunda ronda, por tarea y con su base (la auditoría dejó 4.3 acreditada y las demás parciales o
pendientes; se reabrieron al empezar y se vuelven a marcar solo con estas evidencias):

| Tarea | Base de la acreditación | Límite que se conserva |
|---|---|---|
| 1.1 | `selftest`, `sentinels` (22 OK, con controles positivos y sondas estrictas), topología de los servicios reales | — |
| 1.2 | `topology`: red interna de los servicios Python reales, fake presente y ausente, base efímera, tiktoken sin red | `api-uv` y Go conservan red (descargan módulos) |
| 2.1 | Registro con las 12 entradas (incl. `gpt-4o-2024-05-13`) y restricciones oficiales de GPT-5; fechas confirmadas por la consulta directa de Codex | Los candidatos de sustitución siguen sin entrada (pendientes) |
| 2.2 | PUT por parámetros del endpoint real de cada knob, catálogo, avisos, reset; 403 en `web-test` y e2e `flows` | — |
| 3.1 | Pin por solicitud (conversación, ACB, RAG), REST/SSE coherentes, rechazo antes de caché/SDK con override persistido y reloj UTC | El pin no cubre al conductor adaptativo (sin cambios, fuera de F10) |
| 3.2 | Payloads con SDK falsos: Chat REST/SSE, Messages con `cache_control`, Structured Outputs, Responses con herramientas estrictas; rechazos locales con IDs reales | — |
| 3.3 | Identidad exacta/semántica/completions con opciones y fallback; origen revalidado; manifiesto con modelo solicitado y devuelto | La clave de completions de configuraciones con fallback cambia (una pérdida de caché única, sin efecto funcional) |
| 4.1 | Atribución corregida, sonda `simulated` vs `real`, CLI con referencia de autorización y sin URL alterada, Anthropic pendiente | Ningún resultado real; todo `pending` |
| 4.2 | Criterios congelados y atados a las constantes, comparabilidad del juez con las muestras fijas reales del repositorio | La comparabilidad con dos jueces reales y la revisión semántica requieren ejecución real (pendiente) |
| 4.3 | Sin cambios respecto de la auditoría (acreditada) | Toda tarifa de candidato sigue pendiente |
| 4.4 | Plan + procedimiento aplicar/verificar el payload de la siguiente solicitud/revertir con configuración ficticia; reversión ejecutable del juez | Ninguna activación (pendiente de autorización) |
| 5.1 | H3 antes de las suites; suites Python/Go/React; integración Go → Python y e2e; OpenSpec estricto (`openspec-r4.log`: 70 passed) | — |

## 0.3 Segunda auditoría de Codex (FAIL, conservado) y tercera ronda

La segunda auditoría cerró 1 (en el entorno local preparado) y 6, dejó parciales 2–5 y señaló tres regresiones de la segunda ronda. Esta ronda
corrige solo esos residuos. Resultados negativos que se conservan: el FAIL de la segunda auditoría; la primera pasada de esta ronda
(`api-test-s1.log`): `6 failed, 3123 passed` (dos pruebas de `test_pipeline.py` con una entrada sin identidad —correcto: ya no se
reutiliza— y cuatro pruebas propias aún sin adaptar), y las mutaciones de `mutations.log` que demuestran que cada regresión reproduce su defecto.

| Defecto pendiente | Corrección | Prueba | Resultado | Evidencia |
|---|---|---|---|---|
| Regresión: checkout limpio sin el archivo de tiktoken (CI) | `prepare.sh --tiktoken` (envs ficticios, certificado y la descarga verificada por SHA-256, sin adjuntos ni imágenes) y un paso de CI antes de `api-lint`/`api-test`; el CI se activa también al cambiar `verification/**` | Checkout limpio real: copia de los archivos versionados sin `.verification/` ni `.env`, `prepare.sh --tiktoken`, `api-lint` y `api-test` completos con la invocación aislada | PASS: `descargado y verificado` (SHA-256 `223921b7…b2a7`), `api-lint` exit 0, `3141 passed, 8 skipped` | `clean-prepare.log`, `clean-lint.log`, `clean-test.log` |
| Caché histórica ambigua | `CachedEstimation.identity` (identidad de generación: modelo + opciones no históricas + fallback). CAG exacta y semántica solo reutilizan entradas con la identidad vigente: las anteriores (sin identidad) no se pueden verificar y no se sirven. Las claves históricas no cambian | `test_historical_entries_without_a_verifiable_identity_*`, `test_an_entry_stamped_by_another_configuration_*` | PASS; mutación (sin la comprobación) → 2 fallan | `mutations.log` |
| Proveedor efectivo incoherente | El pipeline deriva el proveedor de `provider_for_model` (el mismo destino que ejecuta el wrapper) para la clave, la validación y las opciones; `generation_extras` usa el mismo destino | `test_provider_comes_from_the_same_target_the_wrapper_executes` (`LLM_PROVIDER=anthropic` + `gpt-4o`: clave OpenAI y `gpt-5-mini` rechazado por temperatura) | PASS; mutación → falla | `mutations.log` |
| Cobertura concurrente, cancelación y plazo | `estimate()` toma el plazo adaptativo **antes** de resolver y acota esa lectura con `within_deadline`; `request_settings(resolved=)` fija el resultado | `test_overlapping_turns_*` (dos turnos solapados por `estimate()`, Redis cambia, uno cancelado dentro del contexto, comprobación posterior), `test_the_adaptive_deadline_is_taken_before_the_redis_read_and_bounds_it` | PASS; mutación (plazo después) → falla; mutación (pin sin liberar) → falla la prueba del ámbito | `mutations.log` |
| Valores incompatibles del payload | `ModelEntry.rejected_values`: GPT-5 no admite `reasoning_effort` `none`, `xhigh` ni `max` (ficha oficial); validado en wrapper (antes de caché/SDK), PUT (parámetros del knob) y Responses (`reasoning.effort`) | `test_registry_rejects_the_documented_incompatible_effort_values_*`, `test_gpt5_with_effort_none_*`, `test_put_rejects_an_incompatible_effort_value_*`, `test_responses_rejects_effort_none_*` | PASS; mutación → 4 fallan | `mutations.log` |
| Manifiesto: opciones y procedencia | `ObservedModels` registra el modelo efectivo (no un marcador), el modelo devuelto, el proveedor del intento que respondió y **las opciones que ese proveedor recibió**, y separa los aciertos de caché; el manifiesto declara las opciones de OpenAI también para un fallback OpenAI tras un primario Claude y lista el fallback; la compatibilidad real exige procedencia `real` | `test_manifest_records_the_effective_attempt_options_*`, `test_manifest_without_a_fallback_*`, `test_historical_compatibility_marked_pass_*` | PASS; mutaciones → fallan | `mutations.log` |
| Comparabilidad del juez | `validate_judge_comparison(record, artifact)`: ambos jueces deben haber puntuado el **mismo archivo de muestras** (hash del artefacto con respuesta y contextos) y la revisión debe estar atada a ese hash, como el gate semántico ata el veredicto | `test_a_judge_change_needs_both_judges_on_the_same_scored_artifact_*`, `test_two_collections_with_the_same_golden_set_but_different_scored_samples_*` | PASS | `api-test-s2.log` |
| Regresión: `api-eval` sin salida a proveedores | Servicio `api-eval-authorized` (perfil `authorized`, con egreso; se activa al invocarlo por su nombre, no hace falta `--profile`) conserva el recorrido real documentado; README de `estimador-cag` y de `verification/` actualizados. `api-eval` queda offline | Renderizado del Compose + H3 `topology` | PASS | `h3-topology.log` |

### Verificaciones (Docker, invocación aislada, `HEAVY_LOCK`, guardia EXT4 constante en `0`)

| Comprobación | Resultado |
|---|---|
| H3 `selftest` / `sentinels` / `topology` (tras cambiar el Compose, antes de las suites finales) | PASS / PASS (22 OK) / PASS (30 OK) |
| `api-test` completo, árbol de trabajo (`api-test-s2.log`) | `3141 passed, 8 skipped, 1 warning in 113.57s` |
| `api-test` completo en el **checkout limpio** (`clean-test.log`) | `3141 passed, 8 skipped, 1 warning in 112.71s` |
| `api-lint` (árbol y checkout limpio) | exit 0 |
| `verify-integration.sh run` (Go → Python real: cancelación REST, SSE y Lab) | `integración OK`, exit 0 |
| `openspec validate --all --strict` (`openspec-s2.log`) | `Totals: 70 passed, 0 failed (70 items)`, exit 0 |

Sin cambios en Go, React ni Compose raíz: las suites Go/React y el e2e de la ronda anterior no se repiten (no se tocó nada de lo que ejercen).

Cambios en pruebas existentes de esta ronda (sin reducir exigencias): `test_pipeline.py` sella la entrada de fixture `ENTRY` con la identidad de generación del
pipeline de esas pruebas (`gpt-4o-mini`), porque una entrada sin identidad ya no se reutiliza por diseño.

Limitaciones: la clave de las entradas anteriores no cambia, pero dejan de servirse (pérdida de caché única, sin efecto funcional). Las pruebas de cancelación
cubren que el pin no se filtra entre turnos solapados; el aislamiento por tarea de `asyncio` hace que esa propiedad no dependa solo del `reset`
(la prueba del ámbito sí lo exige). La comparación entre jueces reales, la sonda de Anthropic, el acceso y las tarifas de candidatos siguen pendientes de la fase autorizada.

## 0.4 Tercera auditoría de Codex (FAIL sobre 3.3 y 4.2, conservado) y cuarta ronda

La tercera auditoría acreditó 10 de las 12 tareas y dejó pendientes **3.3** y **4.2**. Se corrigen solo esos tres defectos (más las imprecisiones
documentales). Antes de corregir se escribieron las regresiones y se comprobó que **detectan los defectos originales**
(`round4-before-fix.log`: `7 failed, 90 passed` con el código anterior; el manifiesto se comprobó además con una copia de la prueba sobre la clase anterior:
`assert 'claude-haiku-4-5' == 'gpt-4o-mini'`).

| Defecto | Corrección | Prueba | Resultado | Evidencia |
|---|---|---|---|---|
| Completions: la clave de la base `a24f1c9` (`temperature=None` con primario Claude y fallback OpenAI) se recalculaba con `LLM_SEND_TEMPERATURE=false` y podía servir la entrada antigua | [SUPERADO en la quinta ronda por el versionado completo del namespace] Versionado dirigido en `LLMWrapper.key()`: marca `options_scope="targets"` si el proveedor configurado no es OpenAI pero un destino real sí | `test_completion_cache_does_not_serve_the_ambiguous_a24f1c9_entry_*` (clave literal de la base `estimation:v1:5f9d4ca5…a804`, entrada sembrada en la caché) y `test_completion_keys_of_configurations_that_the_base_keyed_correctly_are_unchanged` | Antes: falla (la clave nueva era idéntica a la de la base). Después: PASS | `round4-before-fix.log`, `api-test-t2.log` |
| Manifiesto: `ObservedModels` reconstruía el ID desde argumentos y `Settings` base | El wrapper informa el destino efectivo del intento que respondió (`Completion.target_model` y `sent_options`, excluidos de la caché); `ObservedModels` solo lee eso. Los aciertos de caché se anotan como `(acierto de caché)` | `test_manifest_takes_the_effective_attempt_from_the_wrapper_with_an_inherited_fallback_and_a_redis_override` (primario heredado que falla y responde el fallback; override de Redis), `test_manifest_records_the_effective_attempt_options_*` | Antes: registraba `claude-haiku-4-5` en lugar de `gpt-4o-mini`. Después: PASS | `round4-before-fix.log`, `api-test-t2.log` |
| Comparabilidad: los hashes de juez eran campos declarados | Cada resultado del puntuador registra el hash del archivo realmente consumido: `score_ragas_s11.py` en cada fila y en `--usage-out`; `write_gate_evidence` en `scores.json`. `validate_judge_comparison(record, artifact, baseline_scores, candidate_scores)` lee esos hashes y exige la revisión atada al artefacto | `test_the_score_file_route_*`, `test_the_gate_evidence_route_*`, `test_judge_comparability_reads_the_hash_each_scorer_recorded_*` (dos puntuadores con fakes sobre el mismo archivo, un tercero sobre otro y un campo falsificado) | Antes: `KeyError: 'samples_artifact_sha256'`. Después: PASS | `round4-before-fix.log`, `api-test-t2.log` |

Verificaciones (Docker, invocación aislada, `HEAVY_LOCK`, guardia EXT4 constante en `0`):

| Comprobación | Resultado |
|---|---|
| H3 `selftest` / `sentinels` / `topology` (antes de las suites) | PASS / PASS / PASS |
| `api-test` completo | primera pasada (`api-test-t1.log`): `1 failed, 3146 passed` (la prueba existente `test_the_scorer_cli_writes_the_usage_file` fijaba la salida exacta; se adaptó para incluir el hash, contrato aditivo); final (`api-test-t2.log`): `3147 passed, 8 skipped, 1 warning in 113.44s` |
| `api-lint` | exit 0 |
| `verify-integration.sh run` (Go → Python real) | `integración OK` |
| `openspec validate --all --strict` | `Totals: 70 passed, 0 failed (70 items)` |

Imprecisiones documentales corregidas: el modo `prepare.sh --tiktoken` también genera envs ficticios y certificado; el perfil `authorized` se activa al
invocar `api-eval-authorized` por su nombre. Límite: la comparación entre jueces reales sigue pendiente de la fase autorizada. Las tareas **3.3 y 4.2** se
vuelven a marcar con esta evidencia; el resto de la acreditación no se reabre.

## 0.5 Cuarta auditoría de Codex (FAIL sobre 3.3 y 4.2, conservado) y quinta ronda

La cuarta auditoría corrigió los casos concretos pero dejó **3.3 y 4.2** pendientes por tres defectos de fondo. Esta ronda sustituye las correcciones
selectivas por soluciones que cubren el requisito completo (decisión del propietario) y **supera** la conservación de claves históricas de las rondas 3 y 4
(`options_scope`, «clave histórica no cambia»). Antes de corregir se reprodujeron los defectos: `round5-before-fix.log` conserva
`19 failed, 102 passed` con el código anterior (matriz de claves, entradas históricas servidas, manifiesto frente a los payloads, puntuaciones vacías/incompletas).

| Defecto | Corrección (requisito completo) | Pruebas dirigidas | Resultado |
|---|---|---|---|
| Completions: la marca separaba solo el caso con proveedor configurado Anthropic (`LLM_PROVIDER=openai` + `LLM_MODEL` Claude + fallback OpenAI y temperatura omitida volvía a la clave `estimation:v1:5f9d4ca5…a804`) | **Versionado completo del namespace**: `COMPLETION_NAMESPACE = "estimation:completion:v2:"` y cada destino que puede ejecutarse lleva en la clave las opciones que recibe su SDK (`targets=[proveedor, modelo, opciones]`), con independencia del proveedor configurado. No se borra nada de Redis (las entradas `estimation:v1:` quedan inalcanzables y caducan por TTL). Las claves de la caché CAG de resultados no cambian y sus entradas ya exigían identidad de generación | `test_completion_key_equality_matches_effective_targets_and_options_for_every_configuration` (matriz de 96 configuraciones: proveedor configurado × ambas claves × fallback ninguno/OpenAI/Claude × temperatura presente/omitida × esfuerzo × destino efectivo Claude/OpenAI × fallback usable/ID explícito; igualdad de clave ⟺ igualdad de un oráculo independiente), `test_no_historical_completion_entry_is_served_in_any_configuration` (la clave exacta de la base a24f1c9 de cada configuración, con la entrada sembrada: nunca se sirve), `test_completion_cache_does_not_serve_the_ambiguous_a24f1c9_entry_*` | PASS |
| Manifiesto: opciones incompletas (sin límites de salida) y `temperature_sent` por un fallback que no se ejecutó | Los adaptadores registran en `Completion.sent_payload` el payload realmente enviado al SDK (`model`, temperatura, esfuerzo, `max_completion_tokens`/`max_tokens`, `thinking`, `store`, `stream`; sin contenido), construido una sola vez y pasado tal cual a la llamada. `ObservedModels` solo lee eso y distingue los aciertos de caché. El manifiesto declara solo el destino primario configurado; un fallback consta únicamente si se ejecutó | `test_manifest_records_the_payload_the_openai_adapter_really_sent`, `…_the_anthropic_payload_and_not_an_unused_openai_fallback`, `…_the_fallback_payload_when_the_fallback_runs_and_the_omitted_temperature`, `test_manifest_follows_a_redis_override_and_never_the_base_primary` (todas contra los kwargs capturados por los SDK falsos), `test_manifest_summary_declares_the_primary_target_*` | PASS |
| Comparabilidad: el gate sin puntuar podía escribir hash con `per_query: []` y el validador lo aceptaba | El gate solo registra el hash si hubo puntuación. `validate_judge_comparison` exige, para AMBOS jueces y por ambas rutas (archivo y gate): hash del artefacto consumido, resultado no vacío, mismas muestras y orden que el artefacto, y completitud según el criterio vigente (`incomplete_scores`: todas las métricas con valor finito, incluidas las de referencia), más la revisión atada al hash | `test_complete_scores_bound_to_the_artifact_*` (2 rutas), `test_empty_incomplete_or_foreign_scores_are_rejected_*` (vacío, sin puntuación, métrica ausente/`None`/`NaN`, fila ausente, otros ids, otro artefacto × 2 rutas × ambos jueces), `test_a_gate_without_scores_*`, `test_judge_comparability_through_the_real_score_file_route` | PASS |

Pruebas de rondas anteriores que fijaban el contrato superado se sustituyeron (no se reducen exigencias): `test_the_default_cache_key_is_the_historical_one` →
`…_deterministic_and_lives_in_the_versioned_completion_namespace`; las de «claves bien distinguidas por la base» y las de hashes declarados quedan cubiertas por la matriz y
la validación completa.

Verificaciones (Docker, invocación aislada, `HEAVY_LOCK`, guardia EXT4 constante en `0`): H3 `selftest`/`sentinels`/`topology` PASS antes de las suites;
`api-test` completo `3168 passed, 8 skipped` (`api-test-u1.log`); `api-lint` exit 0; `verify-integration.sh run` `integración OK`; `openspec validate --all --strict`
`70 passed, 0 failed`. OpenSpec: solo se actualizó la decisión de conservación de claves históricas de `design.md`. Pendiente de la fase autorizada: comparación entre jueces reales,
sonda de Anthropic, acceso y tarifas de candidatos.

## 0.6 Quinta auditoría de Codex (FAIL sobre 3.3 y 4.2, conservado) y sexta ronda

La quinta auditoría separó el espacio histórico de completions pero dejó 3.3 y 4.2 parciales por cuatro defectos. Antes de corregir se reprodujeron
(`round6-before-fix.log`: `6 failed, 122 passed` con el código anterior; los casos `extra_row` e `inf_metric` ya se rechazaban por otras vías y se conservan como cobertura).

| Hallazgo | Corrección | Prueba | Resultado |
|---|---|---|---|
| Identidad de completions: faltaban `store` y los límites de salida efectivos (dos llamadas OpenAI idénticas salvo `store=False` frente a omitido compartían clave; el oráculo compartía el resolver) | Cada destino lleva en la clave exactamente las opciones que recibe su SDK: OpenAI = muestreo + esfuerzo + `max_completion_tokens` + `store` solo si son explícitos (omitido ≠ `False`); Anthropic = `anthropic_request_options` (límite omitido = 4096 efectivo, `thinking`). Una sola definición (`wrapper.py`) usada por la clave y por los adaptadores | `test_completion_key_equality_matches_the_payload_the_sdk_really_received`: el camino real (`_complete`) con SDK falsos, 60 configuraciones (proveedor configurado × temperatura × esfuerzo × límite × `store` × `thinking`); la igualdad de clave coincide con la del payload capturado en AMBOS sentidos, sin compartir el resolver; `test_store_omitted_and_explicit_*` | PASS |
| Delta normativo del namespace v2 | Delta MODIFIED de `generation-evaluation` (`Compatibilidad de parámetros del modelo`): namespace versionado `estimation:completion:v2:`, opciones efectivas por destino, entradas anteriores inalcanzables sin borrarse; resumen del manifiesto | `openspec validate --all --strict` | PASS (70) |
| `llm.temperature_sent` atribuía el primario de base con override o fallback | Con intentos observados el resumen se deriva de lo que el adaptador envió (`source: observed`); sin ellos se identifica como `source: configuration` | `test_manifest_temperature_summary_follows_a_redis_override_and_an_executed_fallback` (override Redis a Claude → `False`; fallback OpenAI ejecutado → `True`/0,3; sin observación → `configuration`) y `test_manifest_summary_declares_the_primary_target_*` | PASS |
| Gate: `write_gate_evidence` truncaba filas de más; el comparador aceptaba booleanos | `per_query` conserva todas las filas (la sobrante con `id` nulo); el validador solo admite números finitos no booleanos | `test_a_gate_scorer_that_returns_extra_rows_*`, matriz `…rejected_through_both_routes[bool_metric|inf_metric|extra_row-*]` | PASS |

Verificaciones (Docker, invocación aislada, `HEAVY_LOCK`, guardia EXT4 constante en `0`): H3 `selftest`/`sentinels`/`topology` PASS antes de las suites; `api-test` completo
`3178 passed, 8 skipped` (`api-test-v1.log`); `api-lint` exit 0; `verify-integration.sh run` `integración OK`; `openspec validate --all --strict` `70 passed, 0 failed`.
Pruebas existentes adaptadas al contrato nuevo (sin reducir exigencias): `test_the_default_cache_key_*` (payload con límites efectivos). `test_keys_include_all_inputs_and_fallback_policy` se conserva:
`thinking_budget` sigue siendo entrada de la clave. Pendiente de la fase autorizada: comparación entre jueces reales, sonda de Anthropic, acceso y tarifas de candidatos.

## 0.7 Sexta auditoría de Codex (FAIL sobre 3.3 y 4.2, conservado) y séptima ronda

La sexta auditoría acreditó la procedencia de `temperature_sent`, la colisión de `store` y el rechazo de las filas sobrantes y los booleanos en
el comparador. Mantuvo 3.3 y 4.2 como parciales por dos defectos (D01, D02), que esta ronda corrige sin tocar el namespace v2, la resolución,
el registro, los manifiestos acreditados, los controles económicos ni los umbrales. **Reproducción previa** (`round7-before-fix.log`: `17 failed`
con el código anterior):
- D01: con C01, `thinking_budget=2000` frente a omitido daba claves distintas con el mismo payload del SDK.
- D02: E03, E04, E06 y E07 persistían `exit_code: 1` con `passed: true` y sin motivo. E08 (NaN), E09 (+inf) y E11 (`True`) daban **PASS** (`exit 0`). E13 abortaba con `TypeError` al calcular medias. E05 y E14 persistían `verdict: null`.
- E01 y E02 solo fallaban por la ausencia del campo nuevo `integrity`: no son reproducciones de un defecto.

| Defecto | Causa demostrada | Corrección mínima | Prueba (oráculo independiente) | Resultado |
|---|---|---|---|---|
| D01 · identidad de completions | `LLMWrapper.key()` añadía `thinking_budget` al payload global, además de dentro de cada destino Anthropic (`anthropic_request_options`). Un GPT explícito bajo `LLM_PROVIDER=anthropic`, o un fallback de Claude no ejecutable, separaba claves de payloads idénticos | `wrapper.py`: se elimina la copia global redundante; `thinking` solo cuenta en los destinos aplicables que lo reciben (la misma definición que usan los adaptadores) | `test_completion_identity_follows_the_options_the_applicable_targets_really_receive`: camino real `generate_estimation` (con `_resolve_model`) y SDK falsos. 6 rutas × 3 `thinking` × 2 límites; misma clave ⟺ mismos kwargs capturados en ambos sentidos. Con fallback ejecutable, el primario falla de forma transitoria y el SDK del fallback también registra lo que recibe. `test_thinking_budget_separates_keys_only_where_an_anthropic_target_receives_it` cubre C01–C08 y C10 por nombre | PASS. C09 (`store`) y C11 (v1 sembrado) siguen cubiertos por `test_store_omitted_*`, `test_completion_key_equality_matches_the_payload_*` y `test_no_historical_completion_entry_*`, intactas |
| D02 · gate y veredicto persistido | `run_gate` decidía la integridad, pero `write_gate_evidence` **recalculaba** el veredicto desde las medias. `incomplete_scores` solo rechazaba `None`, y las medias se calculaban antes de validar | `eval_ragas_s11.incomplete_scores` (validador único) rechaza además NaN, ±inf, booleanos y valores no numéricos. `eval_generation_s11.evaluate_gate` es la **única** decisión: primero integridad (recolección y puntuación) y después umbrales. `GateVerdict` lleva `integrity` y `exit_code`, y no admite `passed=True` con fallos de integridad. `write_gate_evidence` persiste ese veredicto (con `integrity` y sus motivos) y su `exit_code`, sin recalcular. Sin medias cuando falla la integridad, y las filas se conservan sin truncar ni corregir. El comparador usa el mismo validador (se retira su filtro paralelo) | `test_the_gate_return_code_and_persisted_verdict_are_one_decision[E01–E13]`: `main --gate --evidence-dir` real, con comprobación conjunta del código, `scores.json`, `verdict.json`, `passed`, el motivo y el comparador (E15: otro artefacto, rechazado). También `test_non_finite_and_invalid_scores_stay_observable_*` (el +inf consta en `scores.json` y la fila sobrante, con `id` nulo), `test_an_incomplete_collection_is_a_persisted_fail_without_scoring` (E14) y `test_a_gate_scorer_that_returns_extra_rows_*` (3 filas / 2 muestras, `verdict.json` con `passed: false`) | PASS. E01 da PASS y E02 da FAIL por umbral con su causa. Ambos son comparables porque su puntuación es íntegra |

Pruebas existentes adaptadas al contrato normativo (sin reducir exigencias):
- `test_keys_include_all_inputs_and_fallback_policy`: el `thinking` ahora se exige distinto en un destino Claude e igual en el destino OpenAI que no lo envía.
- `test_the_default_cache_key_*`: payload sin la copia global.
- `test_an_incomplete_collection_persists_the_failures_without_scores`: `passed=false` con motivo, en lugar de `verdict: null`, por el requisito «Evidencia de un FAIL».
- Tres llamadas directas a `write_gate_evidence` reciben el veredicto decidido en lugar de un `exit_code` suelto.

Las pruebas con fakes acreditan contratos e integridad de la evidencia, no calidad semántica. Los valores no finitos se persisten con la
representación JSON de Python (`Infinity`, `NaN`), que es inequívoca y legible con `json.loads`. No se ejecutaron sondas, llamadas facturables ni
evaluaciones reales.

Verificaciones (Docker, invocación aislada, `HEAVY_LOCK`, guardia EXT4 constante en `0`):
- H3 `selftest`/`sentinels`/`topology`: PASS (3/22/30 OK) antes de las suites (`h3-*-r7.log`).
- Regresiones dirigidas: `19 passed` (`round7-after-fix.log`).
- `api-test` completo: `3195 passed, 8 skipped` (`api-test-w2.log`).
- `api-lint`: `All checks passed!` (`api-lint-w2.log`).
- `ruff format --check` sobre los archivos tocados: solo queda la firma de `run_gate`, cuyo formato procede de `a24f1c9` y no se reformatea (`api-format-w2.log`).
- `verify-integration.sh run`: `integración OK` (`integration-w1.log`).
- `openspec validate --all --strict`: `70 passed, 0 failed` (`openspec-validate-w1.log`).
- Go, React y E2E no se repiten porque el diff no toca contratos HTTP, Go ni React.

Pendiente de la fase autorizada: comparación entre jueces reales, sonda de Anthropic, acceso y tarifas de candidatos.

## 0.8 F10.7 etapa A: cualificación real de `gpt-6-luna` (autorización `F10.7-A-2026-12-07`)

Evidencia **real**, separada de la offline y de la histórica. Ejecución del 2026-12-07 sobre `a24f1c9` con el árbol de trabajo de F10 (sin
commits). Evidencias locales (ignoradas por Git) en `.verification/evidence/verify-f10/f107a-20261207T094326Z/` (manifiesto, ledger,
`SHA256SUMS`) y `.verification/evidence/verify-s11f10a/f107a/`. Control económico: hard limit mensual de 10,00 USD acreditado mediante
capturas del propietario. **CP07 es una aceptación expresa del riesgo residual de exceso por parte del propietario, no una cota económica
estricta.** El hard limit no garantiza los presupuestos nominales de A (0,50 USD) ni de B (0,25 USD).

| Recorrido | Resultado | Estado |
|---|---|---|
| A1 acceso | `models.retrieve`: `accessible`, ID devuelto `gpt-6-luna`, `origin=real`. El primer intento falló antes de llamar (ImportError de la CLI sin `PYTHONPATH=/app`) | Acceso acreditado |
| A2 CAG `saas-01` | PASS (esquema, reglas de negocio, coste y duración en rango, recall 7/7); 2 Chat Completions con `gpt-6-luna` y `finish_reason=stop`, 1 moderación; 1932/640 tokens | Superado (smoke) |
| A3 REST, SSE y conversación | NOT_EXECUTED — DEFERRED (decisión del propietario); pendiente antes del corte | Diferido |
| A4 proposicional | 8 llamadas, 127 proposiciones, sin `propositional_call_failed` ni texto original conservado; `reasoning_effort` no enviado (rige el default del modelo); el arnés no expone los textos completos | PENDING_REVIEW |
| A5 S11 G1–G6 | D1–D3 PASS (error medio 0,067; 5/6 dentro de ±10 %; recall 0,979; precisión 0,535). RAGAS **FAIL** original: faithfulness 0,444 (−0,060) y answer_relevancy 0,312 (−0,063) frente a la línea base; `samples.json` `c65fbeab…`, `verdict.json` `ccf9676d…` | FAIL semántico: requiere revisión explícita |
| A6 catálogo | Offline: `gpt-6-luna` elegible y aceptado; el registro no tiene entrada de Luna y acepta la selección con `LLM_SEND_TEMPERATURE=true` | Superado offline, con hallazgo |

Consumo de A: 0,030460 USD calculados a partir del usage y 0,003235 USD estimados o desconocidos (usage de `score-1` y embeddings no
reportados por los arneses). Facturación no observada. Incidencias de arnés sin llamadas: la CLI de la sonda necesita `PYTHONPATH=/app`, y
`verify-ragas-s11.sh` en `MODE=real` espera la red `<proyecto>_default`, que Compose ya no crea tras el aislamiento H3 (se creó manualmente
para esta ejecución y se eliminó al terminar). La etapa B sigue sin liberar.

## 0.9 F10.7: aceptación académica del FAIL de A y CHECKPOINT B0 (autorización `F10.7-B-2026-12-07`)

El propietario aceptó el FAIL semántico de A para el ejercicio académico. La decisión se registra con el mecanismo vigente, una entrada
`accepted` en `estimador-cag/evals/semantic_reviews_s11.json` atada al `verdict.json` `ccf9676d…` (muestras `c65fbeab…`), con fecha,
responsable, justificación (D1–D3 PASS; G4 +200 h / +40 % como limitación material) y alcance. La aceptación no convierte el FAIL en PASS,
no modifica `scores.json` ni `verdict.json`, no cambia umbrales y no autoriza la activación operativa. Veredicto por capas offline: «FAIL
revisado y aceptado» (D1–D3 PASS) y `tests/test_functional_gate_s11.py` con 29 superadas.

**CHECKPOINT B0: BLOCKED, sin llamadas a proveedores.** Falta que el propietario confirme que el proyecto `proj_d…nemw` es el ámbito del
hard limit, y que no hay consumidores concurrentes de la clave (Open WebUI, otras máquinas). Hay un consumidor local latente: el
contenedor detenido `s13-campaign-estimador-cag-1` usa la misma clave. La normalización de `score-file` se reprodujo offline: lista
`7ac74146…`, idéntica en contenido, IDs y orden. Evidencias en `.verification/evidence/verify-f10/f107b-20261207T102124Z/`.

## 0.10 F10.7 etapa B: comparabilidad de jueces RAGAS (real, `F10.7-B-2026-12-07`)

B0 quedó liberado con la confirmación del propietario: hard limit de 10 USD asociado a la clave del estimador en `proj_d…nemw`, 0,28 USD
de consumo mensual, `s13-campaign-estimador-cag-1` detenido y sin otros consumidores. `gpt-4o-mini` es accesible (sonda real, ID devuelto
igual). Se hizo una puntuación por juez con `score-file` sobre la misma lista normalizada `7ac74146…` (dos copias idénticas byte a byte,
derivadas de `c65fbeab…`), sin regenerar respuestas. `validate_judge_comparison`: sin problemas en ambos sentidos (mismo hash, IDs y orden
G1–G6, 24 valores finitos por juez).

| Métrica | gpt-4o-mini | gpt-6-luna | Δ (Luna − 4o-mini) | Criterio ≤ 0,05 |
|---|---:|---:|---:|---|
| faithfulness | 0,4543 | 0,4277 | −0,0265 | Cumple |
| answer_relevancy | 0,2282 | 0,3252 | +0,0970 | **No cumple** |
| context_precision | 0,7397 | 0,5852 | −0,1545 | **No cumple** |
| context_recall | 0,4444 | 0,5357 | +0,0913 | **No cumple** |

**La comparación es íntegra y trazable, pero no satisface el criterio descriptivo aprobado** (3 de 4 métricas lo superan). El resultado
se conserva. Contraste descriptivo Luna A frente a Luna B, sobre las mismas muestras: −0,0165, +0,0131, −0,0320 y −0,0357. No estima de
forma concluyente la varianza del juez. Limitaciones: el log del scorer no registra el modelo devuelto ni el payload por solicitud, y el
usage de los embeddings no se reporta. Consumo de B: 0,039562 USD calculados y 0,0002 USD estimados (saldo nominal 0,2102 USD). Conjunto
A+B: ≈0,0735 USD de los 0,75 USD nominales. El juez por defecto no cambia.

## 0.11 Correcciones offline posteriores a F10.7 y plan de A3 y reversión

Decisiones del propietario (2026-12-07): `gpt-6-luna` será el futuro juez RAGAS por continuidad con S11, sin activación. A4 y
`claude-sonnet-5-5` quedan diferidos, sin activar sus usos. Bloque offline autorizado. Ni llamadas reales ni cambios de defaults.

| Cambio | Prueba | Resultado |
|---|---|---|
| `lifecycle.py`: entrada de `gpt-6-luna` por ID exacto, sin retirada, con `temperature` rechazada. La validación existente la aplica en el PUT por knob y antes de caché o proveedor. El chunker proposicional (sin temperatura) sigue elegible | `test_gpt6_luna_with_the_default_temperature_is_rejected_before_cache_and_sdk_and_works_without_it`, `test_gpt6_luna_selection_is_validated_per_knob_and_the_propositional_chunker_stays_eligible`, `test_gpt6_luna_is_registered_by_exact_id_without_retirement_and_keeps_compatible_paths`. Ajustadas: el ID desconocido de ejemplo pasa a ser `gpt-6-sol`, y una entrada sin retirada solo se admite con usos verificados | PASS |
| `f10_migration.py`: `_real_deps_class()` añade la raíz del servicio a `sys.path` (antes, `ModuleNotFoundError: app` sin `PYTHONPATH`) | `test_the_probe_cli_resolves_the_service_package_without_pythonpath` (intérprete `-I`, fuera de la raíz) | PASS |
| `verify-ragas-s11.sh`: `ensure_networks` crea la red interna y, en `MODE=real`, `<proyecto>_default` etiquetada (Compose ya no la crea tras H3). `clean` la retira solo con esa etiqueta. `score-1` añade `--usage-out` | `selftest-timeout` en `MODE=real` sin clave ni proveedor: red interna `internal=true`, red de egreso etiquetada; `clean` retira ambas | PASS |
| Expediente (`dossier.json`, `plan.json`) con la evidencia real de A y B: los dos FAIL (`ccf9676d…` con aceptación académica y la comparabilidad `7ac74146…`), las limitaciones de trazabilidad, A3 y A4 pendientes y Sonnet 5.5 diferido. Ninguna tarea queda activable | `test_f10_7_real_evidence_keeps_its_provenance_and_both_fails_and_no_task_is_activatable` | PASS |

Regresión afectada en Docker (H3, `HEAVY_LOCK` global): `301 passed` en 9 archivos, y luego `149 passed` tras formatear (Ruff, solo
las líneas nuevas). `api-lint` sin hallazgos. Evidencias en `.verification/evidence/verify-f10/f10fix-20261207T104819Z/`.

**Plan de A3 y reversión del primario (propuesta: requiere autorización y no se ha ejecutado).** Se usa la pila raíz existente en un
proyecto propio `verify-f10a3`, con PostgreSQL y Redis efímeros y sin overrides. Un override de Compose fuera del repositorio fija
`LLM_MODEL=gpt-6-luna`, `LLM_SEND_TEMPERATURE=false`, `LLM_REASONING_EFFORT=none` y `LLM_RETRIES=0`, y excluye Anthropic y Logfire. El
recorrido entra por Nginx (`127.0.0.1:3001`), pasa por Go y llega a Python. Casos: SSE estructurado completo, SSE de transcripción
completo, una desconexión durante SSE, dos turnos de conversación y una repetición para comprobar la caché. Retorno: `gpt-4o-mini` con
`LLM_SEND_TEMPERATURE=true` (acceso real acreditado en B1), viable solo hasta el 2027-01-14. Después no hay retorno acreditado y la
activación debe quedar pendiente. Presupuesto nominal propuesto: 0,10 USD (≈0,005 USD estimados). El detalle consta en el informe de
cierre de esta ronda.

## 0.12 Propiedad de redes del arnés, A3 real y ensayo de reversión (2026-12-07)

Autorización del propietario (2026-12-07):
- corrección de la propiedad de redes y del selftest;
- A3 y reversión con 0,10 USD nominales, aceptando el riesgo residual bajo el límite duro mensual de 10 USD;
- limpieza exclusiva de los recursos de A3;
- inventario operativo de solo lectura;
- `gpt-4o-mini` como candidato temporal de retorno.

Se mantienen sin cambios:
- los FAIL de A (`ccf9676d…`) y de B (`7ac74146…`);
- A4 y `claude-sonnet-5-5` diferidos;
- el juez RAGAS sin activar.

**Arnés (`verify-ragas-s11.sh`).**
- **Redes.** Cada red se crea con la etiqueta `verify.harness=<proyecto>` y la topología esperada:
  - interna: `<proyecto>-int`;
  - egreso: `<proyecto>-egress` en `MODE=real` (bridge con salida, ya fuera del espacio de nombres `_default` de Compose) y
    `<proyecto>-egress-sim` en el ensayo (interna).
- **Redes preexistentes.** Una red homónima sin la etiqueta, o con otra topología, detiene el paso sin tocarla. `clean` solo retira
  las redes etiquetadas.
- **Selftest.** Solo pasa si el vigilante detuvo el contenedor (código 137 o 143) dentro de la ventana `[límite, límite + 30 s]`. Un
  fallo de arranque o una parada natural no cuentan.

Regresión afectada (offline, sin clave):

| Caso | Resultado |
|---|---|
| Selftest en `MODE=real` y en ensayo | PASS (137 en 16 s) |
| `clean` | PASS (retira las redes etiquetadas) |
| Parada natural (`SELFTEST_SLEEP=1`) | FAIL detectado (rc 1) |
| Red ajena homónima | Rechazada (rc 2) y conservada |
| Topología incorrecta | Rechazada (rc 2) |

`verification/s12_launcher_test.py` simula `docker` y la red ajena, y asserta la red `-egress` y las etiquetas: 19 OK, con una prueba
nueva de red ajena. Se ejecutó de forma nativa con la biblioteca estándar, como en S12: la imagen de pruebas no trae `git`.

**A3: pila desechable `verify-f10a3`.**
- Composición: Compose raíz más un override fuera del repositorio, con imágenes de tag propio y puerto `127.0.0.1:3091`.
- Credenciales:
  - `env_file: !reset []`, de modo que no se carga `estimador-cag/.env`;
  - solo entra `OPENAI_API_KEY`, desde el entorno del propio `docker compose`;
  - Anthropic y Logfire quedan sin credencial.
- Perfil:
  - `LLM_MODEL=gpt-6-luna`, `LLM_SEND_TEMPERATURE=false`, `LLM_REASONING_EFFORT=none`;
  - `LLM_RETRIES=0`, `VALIDATION_MAX_ATTEMPTS=3` (valor operativo);
  - sin fallback y con el modo adaptativo desactivado.
- Aislamiento acreditado offline antes del egreso (red de salida interna y clave ficticia):
  - la imagen no trae `.env`;
  - Go y React no tienen variables de credenciales;
  - sin DNS ni IP externas;
  - modelo efectivo `gpt-6-luna` por la ruta pública;
  - una solicitud offline devuelve un 502 saneado y la sonda registra el payload.
- Observación del payload: una sonda `sitecustomize` de la pila desechable registra los nombres de los parámetros y los escalares de
  control, nunca el contenido.
- Consumidores concurrentes: ninguno (solo la pila A3 y los servicios del homelab).

| Caso | Resultado | Evidencia clave |
|---|---|---|
| C1 REST estructurado (`saas-01`) | PASS | 200; payload `messages`, `model` y `reasoning_effort=none`, sin `temperature`; devuelto `gpt-6-luna`; 1143/443 tokens |
| C2 caché exacta | PASS | `cache_source=exact`, mismo resultado, sin llamada de generación |
| C3 SSE estructurado (`mobile-01`) | PASS | `result`, `metadata` y `done` emitidos por Python, sin `done` sintetizado; `gpt-6-luna` |
| C4 SSE de transcripción (`internal-01`) | PASS | 1469 `token`, `metadata` y `done`; streaming con `include_usage`, sin temperatura |
| C5 cancelación REST (`POST /api/v1/estimate`) | PASS (solo REST; la cancelación SSE real queda pendiente) | Corte del cliente a 3,5 s; la llamada a `gpt-6-luna` termina `cancelled` a 2720 ms en Python; historial 3→3 y claves Redis 7→7. Limitación: el log de acceso de Go anota `status=200` |
| C6 conversación de dos turnos (`mobile-02`) | PASS | `turn_count` 1→2 en la misma sesión; el turno 2 lleva el historial (prompt de 1295→2093 tokens); estimación y metadatos con `gpt-6-luna` |
| Reversión | Parcial | Solo se recrea `estimador-cag` con `gpt-4o-mini` (`LLM_SEND_TEMPERATURE=true`, sin esfuerzo), con los mismos contenedores y datos de PostgreSQL y Redis. `GET /api/v1/ai/primary-model` devuelve `gpt-4o-mini` |
| C7 retorno REST | **FAIL** | Separación de caché PASS (la solicitud de C1 no reutiliza la entrada de Luna) y payload PASS (`temperature=0.3`, devuelto `gpt-4o-mini-2024-07-18`). Pero 502 saneado tras 3 intentos de validación (`estimation_validation_exhausted`) |
| C7b repetición de C7 | DESVIACIÓN (no acredita) | Iba en el mismo comando que C7 y se ejecutó aunque C7 había fallado; presupone un C7 válido. Repitió el fallo (3 llamadas, 502); 0,001127 USD contabilizados |
| C8 retorno SSE | NO EJECUTADO | Parada ante bloqueo material. C7b y C8 quedan condicionados a un C7 válido |

La causa del FAIL de C7 no es observable: la allowlist de logs (`SAFE_FIELDS`) excluye `error` y la sonda no captura contenido. La
rama no modifica `validation.py`, los esquemas ni las plantillas.

**Inventario operativo (solo lectura).**
- La pila `estimator` no existe en este host: no hay contenedores, redes, volúmenes ni Redis operativo, así que tampoco hay overrides
  en `estimator:runtime_config`.
- Settings de `.env` (solo valores no secretos):
  - `LLM_MODEL=gpt-4o-mini`, sin `LLM_SEND_TEMPERATURE`, que vale `true` por defecto;
  - sin fallback;
  - sin `AVAILABLE_MODELS`: la lista por defecto no incluye `gpt-6-luna`;
  - `VALIDATION_MAX_ATTEMPTS=3`.

**Consumo A3.**
- 0,00514 USD calculados con las tarifas oficiales, conciliados con el `usage` de 27 llamadas observadas (Luna 0,002783; `gpt-4o-mini`
  0,002357; embeddings incluidos; moderación gratuita).
- Reserva estimada de 0,00112 USD por la llamada cancelada, cuya facturación real no es observable.
- Calculado más reserva estimada: 0,00626 USD frente a 0,10 nominales. No es una cota superior garantizada.
- Total de F10.7 (A, B y A3): 0,07516 USD calculados más 0,00456 USD estimados o desconocidos (≈0,0797 USD; no es una cota garantizada).

**Vigencia del rollback.** `gpt-4o-mini` es el retorno temporal como mucho hasta su retirada el 2027-01-14. Hoy no hay punto de
reversión acreditado: es seleccionable y compatible en payload y caché, pero no produce una estimación estructurada válida en el caso
ensayado.

**Evidencias:** `.verification/evidence/verify-f10/f10a3-20261207T115607Z/` (casos, sonda, libro de consumo, override y residuos).
Los recursos de A3 (contenedores, redes, volúmenes e imágenes `f10a3`) se retiraron; no hay residuos.

## 0.13 Correcciones finales de cierre (2026-12-07, sin proveedor)

Correcciones derivadas de la última auditoría de Codex. No hay llamadas a proveedores, campañas, migraciones ni cambios de umbrales.
Se mantienen:
- `rollback.accredited=false` y todas las activaciones bloqueadas;
- los FAIL de A (`ccf9676d…`), de B (`7ac74146…`) y de C7;
- pendientes de futuras autorizaciones: A4, `claude-sonnet-5-5` y la cualificación de otro retorno.

| Corrección | Regresión | Resultado |
|---|---|---|
| `clean` comprueba la propiedad de `<proyecto>-int` antes de desconectar la base; una red homónima ajena ni se desconecta ni se retira | Docker falso: `test_clean_never_disconnects_or_removes_a_foreign_network_with_the_same_name` y `test_clean_disconnects_and_removes_only_owned_networks`. Docker real: red interna ajena con un contenedor conectado; tras `clean`, el contenedor sigue conectado y la red se conserva | PASS (falla con el código anterior) |
| Reutilizar una red etiquetada exige `Driver=bridge`, además de la etiqueta y la topología | Docker falso: `test_an_owned_network_with_a_driver_other_than_bridge_is_refused_before_any_container` y `test_an_owned_bridge_network_is_reused_without_recreating_it`. Docker real: red etiquetada `ipvlan` rechazada (rc 2) sin tocarla | PASS (falla con el código anterior) |
| Expediente y plan: C5 acredita solo la cancelación REST; la cancelación SSE real queda pendiente. Por eso la compatibilidad real del primario pasa a `pending` (origen `real`), con los casos acreditados. C7 FAIL; C7b como desviación contabilizada (0,001127 USD) que no acredita nada; C8 no ejecutado. El procedimiento de reversión condiciona C7b y C8 a un C7 válido | `test_f10_7_real_evidence_keeps_its_provenance_and_both_fails_and_no_task_is_activatable` | PASS |
| Economía: coste calculado más reserva estimada, sin cota superior garantizada (`calculated_plus_estimated_reserve`) | Misma prueba (sin `upper_bound`) | PASS |
| Notas de 3.3 y 4.2 en `tasks.md` resueltas contra la evidencia existente: §0.7 offline más la evidencia real de §0.8–§0.10 y §0.12 | `openspec validate --all --strict` | PASS |

Regresiones afectadas:
- `verification/s12_launcher_test.py`: 23 OK, con 4 pruebas nuevas.
  - Comprobación previa con las dos correcciones revertidas temporalmente: 2 FAIL. El script se restauró con el mismo hash.
  - Se ejecuta de forma nativa con la biblioteca estándar, como en S12, porque la imagen de pruebas no trae `git`.
- Regresión real del arnés, offline y sin clave, bajo el bloqueo global. Incluye el camino nominal: selftest 137 en 16 s, y `clean`
  retira solo las redes etiquetadas. No quedan residuos y EXT4 sigue en 0.
- `api-test tests/test_f10_migration.py` en Docker con el bloqueo global: `79 passed`.
- `api-lint`: sin hallazgos. `format --check`: limpio. Se formateó solo la línea nueva.

**Evidencias:** `.verification/evidence/verify-f10/f10close-20261207T123755Z/`.

## 0.14 Cierre (2026-12-07)

Autorización del propietario: sincronizar las delta specs, archivar el cambio, validar OpenSpec, preparar el commit, publicar la rama y
crear el PR hacia `master`, sin merge. F10 se entrega como **capacidad de lifecycle implementada, sin activaciones operativas**.

Se preservan:
- el FAIL de A (`ccf9676d…`), con aceptación exclusivamente académica;
- el FAIL de comparabilidad de B (`7ac74146…`);
- el FAIL de C7, con C7b como desviación contabilizada y C8 sin ejecutar;
- `rollback.accredited=false` y todas las activaciones bloqueadas.

Pendientes de activación, que requieren futuras autorizaciones:
- reversión acreditada: diagnóstico de C7 y, solo con un C7 válido, C7b y C8; u otro candidato de retorno antes del 2027-01-14;
- cancelación SSE real;
- calidad de `gpt-6-luna`;
- A4;
- `claude-sonnet-5-5`;
- aprobación expresa del propietario.

Sin llamadas a proveedores en el cierre. Las validaciones del cierre constan en el informe del PR.

---

# Ronda 1 (conservada; el veredicto de la auditoría sobre ella fue FAIL)

## 1. Aislamiento H3 (tareas 1.1 y 1.2)

Invocación aislada de todas las suites de esta verificación (`env -i` + `--env-file /dev/null`, `/dev/null` sobre `/app/.env`,
`HEAVY_LOCK=.verification/heavy.lock`, guardia EXT4 con contador `0` constante en `sda2`). Documentada en `verification/README.md`;
la máscara vive en `docker-compose.verify.yml` (`x-api-dev`).

`PROJECT=verify-h3 verification/verify-h3.sh sentinels` → **PASS** (22 comprobaciones OK, sin imprimir valores):

| Canal | Control positivo (sin neutralizar) | Con la invocación aislada |
|---|---|---|
| Interpolación de Compose (`.env` del proyecto) | `LEAKED_ENV=H3_PROBE_INTERP,…` | vacío |
| Entorno heredado de la shell | `LEAKED_ENV=…,H3_PROBE_SHELL` | vacío (`env -i`) |
| Dotenv de Python (`/app/.env`) | `LEAKED_SETTINGS=anthropic_api_key,available_models,database_url,llm_model,logfire_token,redis_url` | `api-test`, `api-eval`, `api-stress` y `api-uv`: sin centinelas, y Redis, BD, Logfire, caché semántica y Anthropic en su valor de prueba |

`/app/.env` queda enmascarado (`/dev/null`) en `api-test`, `api-lint`, `api-eval`, `api-stress` y `api-uv`; el hash de
`estimador-cag/.env` no cambió (el árbol de centinelas es temporal bajo `.verification/`).

`PROJECT=verify-h3 verification/verify-h3.sh fake` → **PASS**: en la red interna del proyecto, el fake de OpenAI y la `api-db` efímera
resuelven dentro de la subred de prueba y responden (`FAKE_CALL:ok:chat.completion`, `EPHEMERAL_DB_REACHABLE:yes`);
`api.openai.com` y `api.anthropic.com` no resuelven (`gaierror`). Sin el fake: `FAKE_CALL:local_failure:ConnectError`
(`APIConnectionError` local, sin egreso). Recursos limpiados con `verify-h3.sh clean`.

[SUPERADO en la ronda 2 (hallazgo 1): `api-test` y los demás servicios Python ya están en la red interna `offline`; el límite descrito aquí era el defecto señalado por la auditoría.]

## 2. Cambios implementados

| Área | Cambio |
|---|---|
| `app/foundation/llm/lifecycle.py` (nuevo) | Registro local por ID exacto (alias/snapshot, fuente, verificación, retirada, usos y parámetros incompatibles); estado por fecha UTC (la fecha efectiva ya es retirada); `ensure_usable`, `problem`, avisos de deprecación. Sin red. |
| `app/api/config.py` | El catálogo oculta IDs retirados; `PUT` rechaza con 422 saneado una selección retirada o incompatible (todo o nada); `null` sigue válido; aviso de deprecación con fecha en el log. Contrato JSON sin cambios. |
| `app/foundation/llm/wrapper.py` | Valida el destino efectivo tras resolverlo y antes de leer la caché o llamar; valida el fallback antes de invocarlo; descarta aciertos cuyo modelo identificado está retirado. Sin sustitución de IDs. |
| `app/domain/pipeline.py`, `generation/cag/exact.py` | Valida antes de las cachés exacta y semántica; descarta entradas de origen retirado; la clave exacta incorpora las opciones efectivas **solo si no son las históricas** (`LLM_SEND_TEMPERATURE=false`, `LLM_REASONING_EFFORT`): la clave histórica no cambia. |
| `generation/rag/chunking/registry.py` | Estrategia de pago con modelo retirado/incompatible → `StrategyUnavailableError` (503 vigente) **antes** de procesar datos. |
| `foundation/llm/responses.py` | Valida el modelo antes de llamar a Responses. |
| `scripts/f10_migration.py`, `evals/f10_migration/*.json` | Sonda de metadatos con SDK inyectado (CLI rechaza sin autorización), expediente por tarea, criterios congelados y plan de sustitución. |
| `tests/conftest.py` | Fecha UTC fija (2026-01-01) para las suites existentes: ninguna depende del reloj. |

Datos del registro (fuente: páginas oficiales de deprecaciones de OpenAI y Anthropic, leídas el 2026-12-07 mediante búsqueda web;
extractos de resultados de búsqueda, no lectura directa de las páginas; no contrastadas con el panel de las cuentas: la revisión independiente debe releer los anuncios): `gpt-5`, `gpt-5-mini` y sus snapshots → 2026-12-11; `gpt-4o`, `gpt-4o-mini` y
snapshots → 2027-01-14; `claude-sonnet-4-5` y `-20250929` → **2026-11-30 (ya retirado hoy)**. La tabla de Anthropic aún marcaba la fecha
como «tentativa» mientras las notas de versión la dan por cumplida. [Corregido en la ronda 2: OpenAI nombra explícitamente también `gpt-5-2025-08-07`; la consulta directa de Codex confirma las 11 fechas. Se añadió `gpt-4o-2024-05-13` (retirado el 2026-10-23).]

Inconsistencias de identidad corregidas (solo las demostradas): (a) clave de la caché exacta sin opciones efectivas;
(b) cachés servibles tras retirarse el destino. **Probada y revertida**: incluir las opciones de OpenAI en la clave de completions
cuando solo el fallback es OpenAI; rompió `test_the_anthropic_cache_key_ignores_the_openai_only_options` (contrato S11) y no
estaba demostrada como defecto, por lo que no se conserva.

Efecto operativo visible hoy (sin migrar nada): el default `contextual_chunker_model=claude-sonnet-4-5` está retirado, así que la
comparación `contextual_retrieval` responde 503 antes de procesar y el catálogo no lo ofrece; los defaults `gpt-4o-mini` quedan
«deprecados» con aviso. Los defaults no se tocaron (cambiarlos es la migración, pendiente de autorización).

## 3. Resultados exactos

| Comprobación (Docker, invocación aislada, proyecto `verify-f10`) | Resultado |
|---|---|
| `api-test` completo, primera ejecución | `1 failed, 3047 passed, 8 skipped` — fallo conservado: `test_the_anthropic_cache_key_ignores_the_openai_only_options` (ver §2) |
| `api-test tests/test_model_lifecycle.py tests/test_f10_migration.py` | `52 passed` (30 + 22) |
| `api-test` completo, final | `3100 passed, 8 skipped, 1 warning in 114.89s` |
| `api-lint` (`ruff check .`) | exit 0, `All checks passed!`; `ruff format --check` de los 4 archivos nuevos: limpio |
| `web-lint` / `web-test` (`go test -p 1 ./...`) | exit 0 / 8 paquetes `ok`, sin FAIL (incluye la autorización administrativa y el 403) |
| `react-test` / `react-build` | 11 archivos, 175 tests pasan / `tsc` + `vite build` correctos |
| `openspec validate --all --strict` | `Totals: 70 passed, 0 failed` (solo INFO de longitud de requisitos, preexistentes) |

Observaciones: `ruff format --check app/api/config.py` marca la firma de `update_models`, **preexistente** (no se reformateó el archivo).
Los 8 omitidos son los mismos antes y después del cambio.

## 4. Cobertura por tarea

- **2.1** `test_retirement_boundary_*`, `test_same_prefix_*`, `test_registry_entries_*`, `test_known_incompatibility_*`.
- **2.2** `test_catalog_hides_*`, `test_put_rejects_*`, `test_put_accepts_a_deprecated_*`, `test_reset_stays_valid_*`; el contrato
  de Ajustes y su 403 en Go se verifican con la suite Go completa (sin cambios en Go).
- **3.1** `test_legacy_override_*`, `test_cached_response_of_a_retired_target_*`, `test_retired_explicit_id_*`, `test_admissible_fallback_*`,
  `test_valid_fallback_*`, `test_cached_hit_from_a_retired_fallback_*`, `test_streaming_rejects_*`, `test_override_change_*`,
  `test_pipeline_*` (precedencia: la validación precede a cualquier caché).
- **3.2** Chat/SSE (`test_streaming_*`, suites de servicio existentes), JSON local (`structured`, existentes), Structured Outputs
  (`test_propositional_payload_*`), Messages con `cache_control` (`test_contextual_payload_*`), Responses con herramientas y controles
  (`test_responses_with_tools_*` más `test_responses_client.py`), comparación de pago bloqueada antes de procesar
  (`test_chunking_comparison_reports_unavailable_*`, `test_paid_chunker_*`, `test_modality_incompatibility_*`).
- **3.3** `test_historical_result_and_completion_keys_are_unchanged_*`, `test_equivalent_configurations_*`, `test_pipeline_discards_*`;
  TTL, guardrails, aceptación antes de cachear y aislamiento de estrategia/motor siguen cubiertos por las suites existentes
  (`test_resilient_generation.py`, `test_pipeline.py`, `test_cache_fakeredis.py`, `test_rag_idempotency.py`), que pasan sin cambios.
  Sin cambios en la idempotencia RAG ni en la consulta histórica.
- **4.1** `test_probe_*` (SDK falso: acceso ≠ compatibilidad ≠ calidad; sin fuga de texto del proveedor; CLI rechazada sin autorización;
  sonda fuera de rutas y arranque), `test_dossier_*`, `test_offline_and_historical_evidence_never_unblock_*`.
- **4.2** `evals/f10_migration/criteria.json` congelado el 2026-12-07 antes de recoger resultados; `test_frozen_criteria_*` lo ata a las
  constantes vigentes (D2 0,15/±10 %/4 de 6; D3 0,95/0,45; RAGAS 4 métricas, tolerancia 0,05, revisión explícita del FAIL);
  `test_a_judge_change_*`. D1–D3, tolerancia y revisión del FAIL siguen cubiertos por `test_functional_gate_s11.py` y
  `test_eval_generation_s11.py` (evidencia histórica sintética), que pasan. CAG, conversación y chunking tienen criterios separados.
- **4.3** `test_historical_prices_and_snapshots_*` y las suites existentes de precios, reserva y conciliación (`test_llm_pricing_snapshots.py`,
  `test_s12_campaign.py`, `test_agent_budget_limits.py`). Tarifas, perfiles y evidencia histórica intactos.
- **4.4** `evals/f10_migration/plan.json` y `test_the_procedure_applies_verifies_and_reverts_*` (aplicar por PUT atómico, siguiente
  solicitud, reversión y reset con configuración ficticia); `test_plan_*`.
- **5.1** §3 de este documento. React → Go → Python: suites de Go y React íntegras y verdes; no se ejecutó `verify-e2e.sh`,
  `verify-integration.sh` ni los arneses de red/Nginx (no se tocó ni Go, ni React, ni Compose raíz ni contratos). Eventos y cancelación SSE:
  `test_stream_disconnect.py`, `test_estimate_api.py` y la suite Go, sin cambios.

## 5. Pendiente (requiere acceso real, evaluación semántica o autorización)

Todos los resultados de `dossier.json` para acceso, compatibilidad real y calidad del candidato están en `pending`; no hay candidato
elegido en ninguna tarea. Quedan bloqueadas (`activation_blockers`): `primary-openai`, `catalog-gpt-4o`, `chunker-propositional`,
`chunker-contextual`, `judge-ragas` y `academic-gpt5`. Falta, por tarea: sonda de metadatos autorizada, comprobación real del payload,
evaluación con los arneses (RAGAS/gates) y revisión semántica, tarifa y reglas de snapshot del candidato, punto de reversión acreditado
y aprobación expresa del propietario. Falta también contrastar el registro con el panel de cada cuenta (acceso real de las cuentas) y
decidir qué hacer con los defaults ya retirados o por retirarse (`contextual_chunker_model`, `gpt-5*` el 2026-12-11, `gpt-4o*` el 2027-01-14).

## 6. Evidencia por procedencia

| Procedencia | Contenido |
|---|---|
| offline | Todo lo de §1–§4 (fakes y contrato de la aplicación) |
| histórica | S12/Refined/S13 (verification.md archivados) y tarifas de `pricing.py` para `gpt-5`/`gpt-5-mini`; la línea base S11 (`evals/ragas_baseline_s11.json`) es de `gpt-6-luna` y **no** es evidencia de `gpt-4o-mini` (corregido en la ronda 2). Antecedente, no reejecutada |
| real | **Ninguna** en esta fase |
