# Tasks

Requiere `master` en `c00b618` (S11 integrada). Los grupos 2 y 3 no dependen de las tareas 1.4 ni 1.5 (no usan el corpus indexado ni la proyección). La evaluación semántica (1.4) sigue pendiente. Verificaciones en Docker desde la raíz
(`docker compose -p <proyecto> -f docker-compose.verify.yml run --rm …`). Ninguna tarea invoca proveedores reales salvo el grupo 10,
que requiere autorización expresa del propietario y datos académicos o sintéticos.

## 1. Verificación previa y decisiones

- [x] 1.1 Inventariar la cobertura de las fuentes versionadas del corpus (backend, SAP/ERP, móvil y analítica en `budget_component` e `historical_task`; distribución de `estimated_hours`) con lecturas sin embeddings en un proyecto Compose propio, fijar el `chunk_type` (`budget_component`, 2 de 4 firmes) y registrar la matriz en `verification.md`; no es una evaluación semántica del retrieval
- [x] 1.2 Incorporar en `design.md` y las especificaciones las resoluciones del propietario DP-01…DP-10 y la resolución de DP-11…DP-14 (`/openspec-update-change`)
- [x] 1.3 Comprobar offline que el SDK `openai` bloqueado (3.13.0) expone `responses.create` con `reasoning`, `parallel_tool_calls`, `max_output_tokens` y `previous_response_id`; verificado por introspección en `api-test`
- [ ] 1.4 (TRASLADADA el 2026-12-03 a `retrieval-relevance-optimization`, ver ROADMAP.md F01; el FAIL semántico del híbrido + reranking se conserva: precisión Backend 0,266667 frente al umbral 0,40; el retrieval vectorial fue PASS; NO acreditada) (etapa 10A: indexación y 12 consultas reales ejecutadas en dos configuraciones, vector sin reranking —baseline— e híbrida con cross-encoder; criterios automáticos cumplidos en ambas; PENDIENTE de la revisión semántica del propietario) Verificar la cobertura del corpus **indexado** y la relevancia semántica del retrieval (¿las consultas de backend, SAP, móvil y analytics devuelven referencias pertinentes?). **Bloqueada**: no existe corpus indexado en este host y indexar exige embeddings facturables; requiere autorización expresa
- [x] 1.5 Incorporar los parámetros de proyección aprobados para el entorno académico (60 EUR/h, 40 h/semana por FTE, 1 FTE, `HOURS_PER_DAY=8`; explícitos y configurables, no tarifas comerciales) y sus condiciones (DP-11, DP-12, DP-13, DP-14) en `design.md` y las especificaciones

## 2. Configuración y tarifas

- [x] 2.1 Añadir a `Settings` y `.env.example` los parámetros del conductor, el clasificador, el agente, el presupuesto y la proyección (tarifa, FTE y horas por semana obligatorios al activar el conductor), con validación de topes y plazos; verificar con `tests/test_config.py`
- [x] 2.2 Añadir `cached_input` opcional a `ModelPrice` y las tarifas de `gpt-5` y `gpt-5-mini` a `.env.example`; verificar compatibilidad hacia atrás y el cálculo de coste con caché (0,02025 USD del escenario)
- [x] 2.3 Comprobar que ningún campo de `Settings` ni de los esquemas públicos permite elegir la estrategia; verificar con un test de esquemas OpenAPI y de `Settings`

## 3. Cliente de Responses

- [x] 3.1 Implementar `foundation/llm/responses.py` (llamada, uso con razonamiento y caché sin doble contabilidad, coste, mapeo saneado de errores, cancelación, `store`); verificar con un SDK falso
- [x] 3.2 Crear `FakeResponsesClient` (respuestas con la forma real del SDK, incluidos `function_call` y reasoning items) en `tests/_agent_fakes.py`; verificar su propio contrato. El recuperador falso con la forma del stub pasa a la tarea 4.4

## 4. Tools y ledger

- [x] 4.1 Definir los esquemas planos `strict: true` de `search_budgets` (con `component_name`) y `calculate_estimate` (con `source_ids`); verificar las reglas del modo estricto
- [x] 4.2 Implementar `calculate_estimate` determinista (mediana, 0,15, `unbudgeted` con horas nulas); verificar 940/1150, referencia única, vacío y reproducibilidad
- [x] 4.3 Implementar el ledger por ejecución con horas canónicas y todas las validaciones (longitud, existencia, horas, pertenencia al componente, duplicados, doble conteo, valores y nombres); verificar cada rechazo y el aislamiento entre ejecuciones concurrentes
- [x] 4.4 Crear el recuperador falso con la forma del stub (solo para pruebas y arnés `--stub`, nunca en sustitución del retrieval real) e implementar `search_budgets` como adaptador de `ChunkRetriever` y `RuntimeRetrievalConfig` en `domain/budget_search.py` (años, sectores, pista de `component_type`, `component_name`); verificar el mismo `ChunkRetriever`, la precisión anual y que `component_type` no filtra
- [x] 4.5 Implementar el dispatcher autorizado (JSON, tool y argumentos inválidos → observación de error con el mismo `call_id`); verificar cada caso

## 5. Bucle del agente

- [x] 5.1 Implementar el bucle (`previous_response_id`, `function_call_output`, `parallel_tool_calls=false`, `reasoning.summary="auto"`, `store`); verificar ciclo y encadenamiento con el cliente falso
- [x] 5.2 Implementar límites (iteraciones, tool calls, salida por llamada, tokens, plazo por llamada y total) y `stopped_reason`; verificar cada uno
- [x] 5.3 Implementar el presupuesto económico (fallo cerrado sin precio, comprobación previa, sin doble contabilidad); verificar `max_cost` y los escenarios de la especificación
- [x] 5.4 Implementar la traza (resumen o `null`, acción, observación, `store`) sin datos sensibles; verificar fidelidad y el caso sin resumen
- [x] 5.5 Propagar la cancelación hasta `responses.create`; verificar que no hay más llamadas ni escrituras
- [x] 5.6 Comprobar `tests/test_layer_dependencies.py` sin excepciones nuevas; ejecutar `api-lint`
- [x] 5.7 Corregir el agente: un consumo estrictamente por encima del límite de coste o tokens tras cualquier respuesta invalida la ejecución (`max_cost`/`max_tokens`), con casos frontera, consumo desconocido, evidencia diagnóstica conservada y sin llamadas posteriores; verificar con `tests/test_agent_budget_limits.py`

## 6. Ensamblado, proyección y calidad

- [x] 6.1 Implementar el manifiesto de componentes (contrato, validación y guardia de alcance en el despachador) y el ensamblado de `Estimate` con recálculo sobre el ledger, rechazo de cálculos contradichos por acciones posteriores, conservación de todos los componentes y `unbudgeted` como línea `grounded=false`; verificar inmutabilidad frente al modelo y validez del contrato
- [x] 6.2 Implementar `domain/estimate_projection.py` (fases, tarifa, FTE, horas por semana, confianza, procedencia en `summary`, abstención ante cualquier componente `unbudgeted`); verificar reproducibilidad, suma de costes, el límite de 2 000 caracteres y `validate_result`/`apply_out_of_scope_filter`; sin añadir campos a `EstimationResult`
- [x] 6.3 Pruebas de compatibilidad con el gate: casos n=1…5 con `run_gate(use_judge=False)` a tolerancia 0,5 y 0,15, prueba de sensibilidad (contingencia 0,6), juez falso respaldando y rechazando, citas y evidencia literal; sin tocar umbrales
- [x] 6.4 Ejecutar sobre el resultado `review`, `citation_report`, `check_coherence` y el gate existente; verificar cita colgante y rebaja `high`→`low`

## 7. Router

- [x] 7.1 Implementar el clasificador (`ComplexityAssessment`) y la regla determinista, evaluando reutilizar la misma extracción estructurada para producir además el manifiesto de componentes sin una llamada adicional; con una única llamada de extracción, validación estricta del manifiesto y política pura `hypothesis-v1`; verificar simple→`rag`, complejo→`agent`, largo de un componente→`rag`, recuperación diferenciada→`agent`
- [x] 7.2 Versionar ≥ 12 transcripciones etiquetadas (incluidos los dos ejemplos académicos sin modificar), fijar etiquetas y criterios de aprobación antes de cualquier ejecución real y probar el arnés de puntuación con modelos falsos. No es una evaluación semántica: esa es la tarea 10.7. Revisión del grupo 8, anterior a cualquier ejecución real: `c08` pasa a `expected_scope: none` (sin placeholder) y el contrato añade `scope_status`; umbrales sin cambios
- [x] 7.3 Verificar el fallo del clasificador (proveedor, plazo, salida o manifiesto inválidos) → 502 saneado sin estrategia por defecto, con cancelación propagada y consumo registrado aparte

## 8. Integración con el flujo principal

- [x] 8.1 Implementar `domain/adaptive_estimation.py` (idempotencia previa en `from-transcript`, elegibilidad pura, clasificador, estrategias, controles, evento `estimate_strategy_completed`) y su fábrica en `dependencies.py`; verificar elegibilidad (corta, larga, `reference_projects`, turno posterior, feedback); toda ejecución agentic recibe el manifiesto del router y el prompt sin manifiesto nunca actúa como sustituto silencioso
- [x] 8.2 Delegar `POST /v1/estimate/from-transcript` en el conductor; ejecutar los tests existentes de `from-transcript`, etapas, seguridad y límites sin cambiar sus expectativas
- [x] 8.3 Delegar `EstimationPipeline.run` (REST y SSE de `/api/v1/estimate`) con espacio de claves de caché propio; verificar claves distintas, aciertos exacto y semántico, `history.save`, evento `error` y la secuencia `result`/`metadata`/`done`; incluir una prueba explícita de que la proyección usa la confianza degradada y las abstenciones del gate y no restaura cifras del cálculo original
- [x] 8.4 Delegar `SessionEstimationService.draft` (desde `estimate`, con `allow_adaptive`; Actor–Critic–Boss conserva CAG) en el primer turno elegible sin feedback; verificar que `commit`, metadatos, audiencia y compresión no cambian y que los turnos posteriores usan el camino actual; misma prueba de propagación de la calidad del gate
- [x] 8.5 Verificar cancelación (`complete_while_connected`, `tests/test_stream_disconnect.py`) sin historial parcial, guardrails (400) antes de clasificar y el comportamiento idéntico con `adaptive_estimation_enabled=false`; verificar que un fallo o límite del agente no ejecuta el RAG como sustituto silencioso
- [x] 8.6 Verificar la aceptación de las respuestas proyectadas por Go (`contracts.go`) con las pruebas existentes de contratos y las integraciones Go↔Python de `verification/`, sin modificar Go ni React (sin cambios funcionales: solo una prueba nueva `adaptive_projection_test.go` con su fixture generada desde Python, que ejecuta los validadores reales de Go)

## 9. Arnés y evidencias offline

- [x] 9.1 Implementar `scripts/run_agent_s12.py` (`--model`, `--effort`, `--stub`, `--out`; solo `--stub` ejecuta, sin él se niega: las ejecuciones reales son del grupo 10), que ejecuta el conductor con dobles sobre la transcripción compleja académica (clasificador simulado, agente y recuperación simulados), evalúa el dataset v2 con métricas y devuelve estimación y traza completa, separando evidencia simulada, estructural y semántica (no evaluada); verificar offline con `--stub` y `ACCEPTANCE: PASS` sobre la transcripción compleja
- [x] 9.2 Medir en el arnés offline qué cambia en la ruta adaptativa frente a CAG con las opciones predeterminadas y verificar que las no predeterminadas siguen por CAG (DP-13)
- [x] 9.4 Revisión dirigida de las pruebas de privacidad que usan `capsys`: demostrar que capturan el evento esperado antes de comprobar la ausencia de información sensible; sin refactor general del registro
- [x] 9.3 Ejecutar la regresión completa (`api-test`, `api-lint`, `web-test`, `web-lint`, `react-test`, `react-build`, `verify-ragas-s11.sh` en `MODE=rehearsal`, integración, paridad, Nginx, red y E2E) sin cambios de umbral. El ensayo de S11 es offline (simulador): comprueba la infraestructura, no sustituye a una evaluación RAGAS real. `verify-ragas-s11.sh` se ejecutó solo en `MODE=rehearsal` (proveedor simulado, sin egreso; comprueba infraestructura, no calidad); `MODE=real` cuesta dinero y no se ejecutó

- [x] 9.5 Cubrir en el plazo común la compresión de sesión, la moderación SSE y la espera del cerrojo con `start_deadline`/`deadline_at` y pruebas deterministas de expiración y cancelación (fase 10A)
- [x] 9.6 Control negativo del E2E adaptativo (`verify-e2e.sh adaptive`, modo `adaptive-control`): estrategia incorrecta, fallback prohibido y abstención como estimación válida son detectados
- [x] 9.7 Preparar offline el modo real del arnés (libro de campaña, guardián cerrado, medidores, actividades 10.1, 1.4, 10.2 y 10.7 con dobles) y la contabilización de embeddings; no se ejecuta ninguna llamada real

## 10. Ejecuciones reales (autorización expresa, datos académicos o sintéticos)

- [x] 10.1 (acreditada el 2026-12-03 con la sonda de Structured Outputs de gpt-5-mini; antes PARCIAL) (ejecutada el 2026-12-02 en la etapa 10A: ambos modelos disponibles, `reasoning.effort` aceptado, `temperature` rechazada en Chat Completions por ambos —el clasificador necesita `LLM_SEND_TEMPERATURE=false`—, `reasoning.summary=auto` aceptado pero sin resumen devuelto en una sonda trivial: su disponibilidad real se verifica en 10.2/10.3; el clasificador no usa salida estructurada estricta, que no se sondeó) PENDIENTE para acreditarla: salida estructurada estricta en el proveedor (no probada; el clasificador valida JSON localmente con Pydantic, que NO es equivalente). Acreditado: disponibilidad de ambos modelos, `reasoning.effort`, comportamiento de `temperature` y, con la ejecución real de 10.2 (2026-12-02), resúmenes de razonamiento realmente devueltos (14 en 5 ejecuciones), function calling estricto (herramientas con `strict: true` aceptadas y llamadas ejecutadas) y continuidad con `previous_response_id` (3 continuaciones por ejecución con `store=True`). Sonda de disponibilidad de `gpt-5` y `gpt-5-mini` y de soporte de `reasoning.effort` y `summary`; registrar el resultado y, si algún modelo no está disponible, detenerse sin sustituirlo
- [x] 10.2 (ejecutada el 2026-12-02 con retrieval híbrido + reranking, 5 ejecuciones reales completadas, viabilidad técnica acreditada; NO resuelve el FAIL semántico de 1.4; ver `verification.md`) Depurar con `gpt-5-mini` y la transcripción simple en un proyecto Compose propio; guardar traza en `.verification/`
- [x] 10.7 (ejecutada el 2026-12-03, 42 clasificaciones, PASS con criterios sin modificar; correspondencia por palabras clave, ver verification.md; etapa 10B; agregación de las tres repeticiones fijada: cada repetición debe cumplir, nunca la mejor) Evaluación semántica real del clasificador con el modelo configurado sobre `data/complexity_router/` (acierto de estrategia, casos académicos y de inyección, completitud del manifiesto generado desde la transcripción, más precisión, cobertura y F1 del manifiesto, falsos positivos y negativos de routing y el método de correspondencia que registra el arnés) frente a los criterios fijados sin modificarlos; no se entregan componentes esperados al clasificador; requiere autorización y no sustituye a las pruebas deterministas
- [ ] 10.5 (TRASLADADA a `agent-quality-evaluation`, F03; no acreditada; la ejecución de 10.3 muestra SAP y móvil `unbudgeted` pero no sustituye esta evaluación) Escenario A (corpus actual): verificar que el agente reconoce la insuficiencia de referencias para SAP y móvil y produce una abstención fundamentada, sin stub ni cifras inventadas
- [ ] 10.6 (TRASLADADA a `estimation-knowledge-base-expansion`, F02; no acreditada; la campaña extensiva 10C queda cancelada en el alcance académico) (mismas ejecuciones que 10.3: se presupuestan una sola vez) Escenario B (corpus aislado ampliado, referencias autorizadas o fixtures sintéticos identificados): verificar la estimación completa de los cuatro componentes de `sample_transcript_complex.txt`; requiere autorización y embeddings aislados
- [x] 10.3 (ALCANCE ACADÉMICO REDUCIDO, ejecutada el 2026-12-03: UNA ejecución real de `gpt-5` con `reasoning.effort=medium` sobre la transcripción compleja `c02_academic_complex`, retrieval híbrido + reranking sobre el corpus original, autorización `S12-ACADEMIC-FINAL-OWNER-2026-12-03`, 0,07387484 USD; traza en `estimador-cag/docs/session-12/trace-complex-gpt5.md`; criterios AC01–AC10 en `verification.md`; repeticiones, evaluaciones extensivas y requisitos de producción pasan a `agent-quality-evaluation`, F03) Ejecutar `gpt-5` con `reasoning.effort=medium` sobre la transcripción compleja; verificar más de una llamada a `search_budgets`, `calculate_estimate` con referencias, terminación autónoma, coste medido y traza real
- [ ] 10.4 (TRASLADADA a `adaptive-estimation-production-readiness`, F06; no acreditada; la campaña 10D queda cancelada en el alcance académico) Ejecutar el flujo completo React→Go→Python en la pila temporal con el conductor activado y la transcripción de ejemplo; verificar REST, SSE y cancelación

- [x] 10.8 (estabilización offline posterior a 10.2, sin llamadas facturables; 2026-12-02) Corregir los hallazgos de 10.2: validación de sectores y recuperación acotada del filtro opcional (`tests/test_agent_sector_filters.py`), parada por evidencia suficiente en `activity_agent_debug` (`tests/test_s12_agent_debug_stop.py`) y resolución única de tarifas de snapshots autorizados (`tests/test_llm_pricing_snapshots.py`); fijar el payload efectivo del clasificador (`tests/test_router_provider_payload.py`). La corrección se demuestra con dobles: NO acredita el comportamiento del modelo real, que sigue pendiente de una ejecución autorizada; no cierra 1.4 ni completa 10.1

## 11. Documentación y cierre

- [x] 11.1 Actualizar `estimador-cag/ARCHITECTURE.md` (conductor, router, agente, proyección, caché) y el `README` del servicio
- [x] 11.2 Completar `verification.md`, ejecutar `openspec validate --all --strict`, sincronizar las especificaciones y archivar el cambio
- [x] 11.3 Publicar `session-12/pre-work`, abrir el Pull Request hacia `master` y esperar revisión, CI y merge autorizado (política de `AGENTS.md`)
