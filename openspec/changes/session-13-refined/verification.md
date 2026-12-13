# Verification

Informe consolidado del cambio. Se completa por bloques. La consolidación por AC, privacidad, costes y limitaciones se hace en 7.4.

## B02 · Clasificador, estructura e interrupts (tareas 2.1–2.3)

**Base y entorno.** Rama `session-13/refined` sobre `689f083`, sin commit. V1: fakes, `MemorySaver` y el cliente `AsyncOpenAI` real sobre `httpx.MockTransport`. La red `offline` de Compose es interna y no tiene salida. Las claves son ficticias y el proyecto es `verify-s13r-b02`. Antes de ejecutar se comprobó el disco: 740 GB libres (12 % usado).

**Implementación.**

| Archivo | Cambio |
|---|---|
| `app/domain/refined/classification.py` (nuevo) | `RefinedClassification` (complejidad y brief `EstimationQuery`), `classify_transcript`, `EffortMap` y `make_structure_step`. Un fallo F10 se propaga como `ModelUnavailable`. |
| `app/domain/refined/graph.py` (nuevo) | `RefinedDeps`, nodos, `build_refined_graph`, `run_config` con `recursion_limit` finito, `pending_gate`, `validate_resume` y `resume_gate`, más los errores `GateConflict`, `InvalidDecision` y `RefinedFailure`. |
| `app/domain/refined/state.py` | Campo aditivo `review_metrics`, de último valor. |
| `app/foundation/llm/service.py`, `app/config.py` | `generate_from_messages(reasoning_effort=None)` sustituye `LLM_REASONING_EFFORT` solo en esa llamada. Alias `ReasoningEffortSetting`. Si se omite, la llamada es idéntica a la histórica. |
| `app/generation/rag/structure.py` | Argumento opcional `reasoning_effort`. Si se omite, las opciones son las históricas y el manejo de errores no cambia. |
| `app/foundation/prompts/rag/refined_classification/v1/` y `loader.py` | Plantilla de clasificación y su alta en `RAG_TASKS`. |
| `docs/refined-decisions.md` (nuevo) | Ejemplos de ambas decisiones, validados por la suite. |

**Decisiones de B02.**

- **Costura provisional.** `estimate_tasks` es una sola llamada inyectada que pasa por el reducer, `consolidate` y `build_review` de B01. B03 la sustituye por Send, join y recuperación. Con cero tareas no se invoca.
- **Revisión.** Cada gate consumido avanza `revision` en 1. La estructura aprobada y sus ramas llevan la revisión posterior a Gate 1, que es 1.
- **Interrupt.** `interrupt()` es la primera instrucción de cada gate. Su valor solo contiene `{gate, revision}`.
- **Validación previa.** `resume_gate` valida gate y revisión (`GateConflict`) y luego la decisión y las claves de horas contra el estado confirmado (`InvalidDecision`) antes de `Command(resume=...)`. El nodo vuelve a validar. La reclamación atómica en PostgreSQL y el mapeo 409/422 quedan para B05.
- **Propuesta inválida.** Una propuesta de estructura con claves repetidas o más de 150 tareas falla cerrada (`structure_invalid`), sin deduplicar.
- **Ediciones en Gate 2.** Se aplican siempre. `validated` decide el resultado y `want_proposal` queda registrado para que B04 lo enrute.

**Evidencias (Docker, `docker compose -p verify-s13r-b02 -f docker-compose.verify.yml`).**

| Comando | Resultado |
|---|---|
| `run --rm api-test tests/test_refined_b02.py tests/test_refined_state_b01.py tests/test_layer_dependencies.py` | 142 passed |
| `run --rm api-test` sobre 21 archivos dirigidos: estructura y estimación histórica, `task_hours`, servicio y mensajes LLM, compatibilidad S11, ciclo de vida F10 y migración, preflight y observabilidad S13, prompts, capas, estructura del proyecto, ejemplos de documentación S10, B01 y B02 | 657 passed, 7 skipped |
| `run --rm api-lint check app tests/test_refined_b02.py` | All checks passed |

**Cobertura de `tests/test_refined_b02.py`.**

- **Traspaso y clasificación única.** Un `Command(goto="structure")` con el brief tipado. Una sola clasificación y una sola estructura durante todo el flujo, incluidas las reanudaciones. Orden `classify → structure → __interrupt__`.
- **Payload efectivo.** Para low, medium y high, el cuerpo enviado lleva `reasoning_effort` mapeado (con un mapa no identidad), `store=False` y ningún `temperature`.
- **F10.** `gpt-5-mini` con `xhigh` produce `ModelUnavailable` sin despacho y sin leer la caché, sin sustituir el modelo y sin pausa en el grafo.
- **Etapa histórica.** No lleva `reasoning_effort` ni `store` y conserva `temperature=0.3` y `max_completion_tokens=8000`.
- **Gate 1.** Cubre omisión, edición exacta, lista vacía (cero búsquedas y ratio 0) y rechazo (`completed / needs_review`, sin estimación).
- **Gate 2.** Cubre el rechazo con `want_proposal`, la validación y la ausencia de efectos o escrituras duplicadas tras el resume.
- **Decisiones inválidas.** Se rechazan `modules: null`, una decisión de rechazo con módulos, claves repetidas, más de 150 tareas, horas negativas, NaN o inf, campos protegidos, tipos no estrictos, claves desconocidas o repetidas, un gate distinto, una revisión obsoleta, un duplicado y una petición tras END. En todos los casos el estado y la revisión quedan intactos y el gate sigue consumible. Un resume que esquiva el servicio también es rechazado por el nodo.
- **Ediciones e indicadores.** Una tarea sin análogo editada no sube el ratio. Una tarea con análogo editada conserva la evidencia y cambia la procedencia a `manual`. Los totales y los contadores se recalculan.
- **Documentación.** Los siete ejemplos de decisión y el de pausa se cotejan con `parse_decision` y uno de ellos se ejecuta en el grafo.

**Huellas SHA-256 (16 primeros caracteres).** `classification.py` 10766cf49a60ba22 · `graph.py` 706a27f43312ed37 · `state.py` f30e780efb365351 · `test_refined_b02.py` 3130f5a82d6cbfa1 · `refined-decisions.md` ce235a3655c9d42c.

**Pendientes fuera de B02.**

| Bloque | Pendiente |
|---|---|
| B03 | Send, join y recuperación en lugar de la costura. |
| B04 | Análisis, segundo `Command` y enrutado de propuesta. |
| B05 | Reclamación atómica en PostgreSQL, API 409/422, snapshot de opciones y revalidación tras la pausa, flags y lifespan. |
| B06 | Spans por nodo. |

No se ejecutó la regresión completa ni ninguna prueba con proveedores reales (V5).

## B03 · Send, snapshot y recuperación (tareas 3.1–3.4)

**Base y entorno.** Rama `session-13/refined` sobre `689f083`, sin commit, con B01–B02 en el árbol de trabajo. V1: fakes, `MemorySaver`, `ResponsesClient` real sobre `FakeResponsesClient` (respuestas validadas con los modelos del SDK) y recuperador guionizado. Proyecto `verify-s13r-b03`. Antes de ejecutar se comprobó el almacenamiento: `/dev/sda2` EXT4, 740 GB libres (12 % usado). Una escritura de 64 MiB con `fsync` terminó sin error y el log del kernel no muestra errores de E/S ni de EXT4 en las dos horas previas. Aislamiento: la red `verify-s13r-b03_offline` es `internal=true` y una conexión TCP a `1.1.1.1:443` desde `api-test` falló (`EGRESS_BLOCKED`). Las claves son ficticias. Al terminar se retiraron los contenedores y redes del proyecto, sin residuos.

**Implementación.**

| Archivo | Cambio |
|---|---|
| `app/generation/rag/task_hours.py` | `TaskHoursOptions` es un snapshot serializable e inmutable de top_k, umbral, modo, reranking, síntesis, umbral de contradicción y modelo de síntesis. Añade `resolve_options` y `estimate_task` (búsqueda y síntesis de una tarea). `estimate_all` usa las mismas piezas (`_search`, `_synthesize`) y conserva su secuencia en dos fases, su semáforo, su orden y sus errores. |
| `app/domain/refined/graph.py` | La costura `estimate_tasks` se sustituye por `dispatch` → `Send` por tarea → `estimate_task` → `join`. `dispatch` resuelve el snapshot una vez y con cero tareas no lo resuelve. Cada rama verifica `branch_id_for(workflow, revisión, posición)` antes de buscar (`branch_revision_unauthorized`). El join consolida una vez con el reducer de B01, entrega el resultado completo a la recuperación y persiste un resumen saneado en `recovery`. `run_config` añade `max_concurrency` (referencia 8 = `MAX_CONCURRENT_SEARCHES`). |
| `app/domain/refined/steps.py` (nuevo) | Fábricas para el composition root: `make_resolve_options_step`, `make_estimate_task_step` (reutiliza `estimate_task`) y `make_recovery_step`. Esta última traduce desalineación (`recovery_misaligned`) y configuración o continuación imposible (`recovery_blocked`) a `RefinedFailure` saneado. |
| `app/domain/refined/state.py` | Campos aditivos de último valor: `task_options` y `recovery`. |
| `app/domain/task_recovery.py` | La fase posterior a la estimación pasa a `_recover_phase`. `recover` conserva su pasada inicial, comprobación y autorización. `recover_consolidated` es la entrada de Refined: no llama a `estimate_all`, comprueba cardinalidad, identidad y orden antes de seleccionar y usa la continuación local. `TaskReferenceSearcher` acepta el snapshot. |
| `app/generation/agentic/task_recovery_agent.py` | `run(continuation="stored")` por defecto conserva el contrato histórico. `continuation="local"` envía siempre `store=False`, nunca `previous_response_id`, e incluye `include=["reasoning.encrypted_content"]`. Cada petición lleva el contexto completo: entrada, ítems de salida y `function_call_output` con su `call_id`. Antes del primer despacho exige `supports_local_continuation` en el adaptador y ninguna objeción F10 al payload. Si una respuesta que requiere continuación no trae el razonamiento cifrado, se detiene antes de la siguiente llamada (`provider_error / local_continuation_unavailable`). No hay fallback al modo histórico. |
| `app/foundation/llm/responses.py` | `build_request(include=None)` es aditivo y, si se omite, el payload es el histórico. `ResponsesClient.supports_local_continuation = True`. |
| `tests/test_refined_b02.py` | El fake se adapta a la interfaz por rama. `calls.estimate` agrupa las ramas por revisión, así que las aserciones de B02 no cambian. `run_config` incluye `max_concurrency`. |

**Decisiones de B03.**

- **Snapshot.** Se resuelve en `dispatch` y se persiste en el checkpoint. Las ramas lo reciben en el `Send` y la recuperación lo reutiliza. Un cambio de overrides posterior al snapshot no altera ramas ni búsquedas de recuperación. La revalidación de autorización y F10 tras una pausa sigue en B05.
- **Concurrencia.** Se acota con `max_concurrency` de LangGraph por invocación, independiente del techo de 150 tareas y del pool. Las N ramas ocupan un superstep, así que `recursion_limit=50` cubre 150 tareas.
- **Fallos.** Un fallo de rama propaga el error de recuperación histórico. Las escrituras ya confirmadas por otras ramas se conservan y una reanudación solo reejecuta la rama fallida. Un bloqueo de recuperación deja `task_results` en el checkpoint y no pausa el grafo. La proyección `failed` y su traducción HTTP corresponden a B05.
- **Recuperación ausente.** Con `recover=None`, el resumen declara `disabled` si hay candidatas. La composición real se conecta en B05.

**Evidencias (Docker, `docker compose -p verify-s13r-b03 -f docker-compose.verify.yml`).**

| Comando | Resultado |
|---|---|
| `run --rm api-test tests/test_refined_b03.py` | 37 passed |
| `run --rm api-test` sobre 20 archivos dirigidos: B01–B03, capas, estructura del proyecto, `task_hours` (unidad y API), síntesis de rangos, conductor, agente, iteraciones, herramientas, arnés y prueba real (omitida) de recuperación S12, cliente Responses, agente de componentes, privacidad S12, ciclo de vida F10, migración F10 e integración adaptativa | 777 passed, 7 skipped |
| `run --rm api-lint check app tests/test_refined_b03.py tests/test_refined_b02.py` | All checks passed |
| `ruff format --check` sobre los 13 archivos tocados (formato aplicado solo a los dos nuevos) | 13 files already formatted |
| `run --rm openspec validate --all --strict` (OpenSpec 1.13.2) | 71 passed, 0 failed |

**Cobertura de `tests/test_refined_b03.py`.**

- **3.1 Paridad.** En seis combinaciones (vector o híbrido, reranking, top_k, umbral y síntesis con y sin modelo), `estimate_task` por tarea produce el mismo `TaskHoursResult` que `estimate_all`: tareas, orden, horas, vecinos, rangos y fiabilidad. También coinciden las búsquedas emitidas y los modelos de síntesis. Un `RetrievalError` se propaga igual. El snapshot hace round-trip JSON, rechaza claves extra y refleja los overrides.
- **3.2 Fan-out.** Cinco tareas dan cinco ramas, una por clave, un `dispatch`, un snapshot y un join. Una barrera de cuatro solo se supera con las cuatro ramas simultáneas. El pico observado coincide con el techo 1, 3 y 8 con 12 tareas. Las llegadas en orden inverso se consolidan en orden aprobado. Con cero tareas hay un join sin búsquedas, sin snapshot ni recuperación y con ratio 0. Gate 1 rechazado no lanza ninguna rama. 150 tareas caben en el límite finito.
- **Revisiones no autorizadas.** Se rechazan, sin búsqueda, las ramas con revisión distinta, posición o `branch_id` forjados y las cargas incompletas. También una estimación de otra tarea y un resultado de otra revisión en el join. Una actualización de rama repetida es idempotente en el reducer.
- **Fallo parcial y evidencia.** Si falla una rama de cuatro, las tres confirmadas no se reejecutan al reanudar. La fallida se ejecuta dos veces, hay un join y se alcanza Gate 2 en orden aprobado.
- **3.3 Recuperación.** Con estimador y conductor reales, `estimate_all` se invoca 0 veces y hay una recuperación conjunta (tres llamadas del SDK simulado). El agente recibe solo las tareas `has_match=false`. Beta se recupera con referencias 101 y 102 y Gamma queda sin estimar. Una tarea fundamentada con rango y fiabilidad < 0,35 no se selecciona y su fila coincide exactamente con la de una ejecución sin candidatas, igual que la de Alpha. Sin candidatas no se invoca ni el agente ni el SDK. Un límite (`agent_max_iterations=1`) descarta toda recuperación parcial (`not_applied_unsatisfactory`). Un resultado inicial desordenado, truncado o vacío falla antes del agente, con cero peticiones. El resumen persistido no contiene nombres de tareas.
- **3.4 Continuación local.** Las tres peticiones llevan `store=False`, `include` con razonamiento cifrado y ninguna `previous_response_id`. La segunda lleva la entrada del usuario, el razonamiento cifrado y las llamadas `s1` y `s2` con sus salidas correlacionadas. La tercera conserva íntegro el contexto anterior y añade `d1`. Un adaptador sin la capacidad o un destino que rechaza `include` (registro F10 parcheado) provocan `recovery_blocked` con cero despachos y conservan las cuatro ramas en el checkpoint. Lo mismo ocurre si falta la autorización. Una respuesta sin razonamiento cifrado detiene la ejecución antes de la segunda llamada. El modo histórico mantiene `store=True`, `previous_response_id` encadenado, sin `include` ni contexto local. Sus pruebas existentes pasan sin cambios.

**Huellas SHA-256 (16 primeros caracteres).** `graph.py` c9e902f80be623e5 · `steps.py` cd72d44bde2c59d5 · `state.py` c572aed83ae312aa · `task_recovery.py` 09165f8162621152 · `task_hours.py` 02ca09ad185c1d1d · `task_recovery_agent.py` 3736895fac1c5e79 · `responses.py` c3ccf97af056138d · `test_refined_b03.py` 2db9ab60c233afbc · `test_refined_b02.py` 8c3b25deb01b99d4. B03 modifica `graph.py`, `state.py` y `test_refined_b02.py`, por lo que sus huellas de B02 quedan sustituidas por estas. La evidencia de B02 sigue vigente a través de la reejecución de su suite en esta tabla.

**Pendientes fuera de B03.** B04: análisis, segundo `Command` y propuesta. B05: composición en el lifespan, autorización y presupuesto persistentes de la recuperación, revalidación del snapshot tras la pausa, estado `failed` y API. B06: spans por nodo y rama. B07: benchmark de tres modalidades. Con fakes no se acredita la calidad semántica ni la compatibilidad real de un modelo con la continuación local. No se ejecutó la regresión completa ni ninguna prueba con proveedores reales (V5).

## B04 · Análisis, propuesta y flujo en memoria (tareas 4.1–4.3)

**Base y entorno.** Rama `session-13/refined` sobre `689f083`, sin commit, con B01–B03 en el árbol de trabajo. V1: fakes, `MemorySaver`, generadores simulados con la firma de `generate_from_messages`, almacenamiento de propuestas en memoria y SDK de Responses simulado para la recuperación. Proyecto `verify-s13r-b04`. Antes de ejecutar se comprobó el almacenamiento: `/dev/sda2` EXT4, 740 GB libres (12 % usado). Una escritura de 64 MiB con `fsync` terminó sin error. El log del kernel de las dos horas previas (1064 líneas legibles con `journalctl -k`) no muestra errores de E/S ni de EXT4. Aislamiento: la red `verify-s13r-b04_offline` es `internal=true` y una conexión TCP a `1.1.1.1:443` desde `api-test` falló (`EGRESS_BLOCKED`). Las claves son ficticias y no se activó ningún modelo ni se facturó nada.

**Implementación.**

| Archivo | Cambio |
|---|---|
| `app/domain/refined/analysis.py` (nuevo) | `ReliabilityReport` determinista con métricas, procedencia por tarea (`has_analog`, `hours_source`, referencias) y puntos débiles (`no_match`, `contradiction`, `low_reliability` con umbral estricto 0,35). Rechaza totales no finitos. Analysis Agent (`make_analysis_step`) con salida estructurada sin campos numéricos. `verify_narrative` exige que toda cifra exista en el informe. `reconcile_final_review` y `reconcile_analysis` cubren la reconciliación tras Gate 2. |
| `app/domain/refined/proposal.py` (nuevo) | `ProposalService`: flag, revisión validada, informe coherente y una generación por (workflow, revisión). `ProposalBasis` (cifras, alcance y referencias en código) y Proposal Agent (`make_proposal_step`), cuya narrativa no puede citar cifras ausentes ni notas fuera de alcance. Protocolo `ProposalStore` e `InMemoryProposalStore`. Errores saneados `disabled`, `not_allowed`, `unavailable`, `rejected`, `uncertain` y `blocked`. |
| `app/domain/refined/graph.py` | El join pasa a `Command(goto="analysis")`, que es el segundo traspaso. Añade los nodos `analysis` y `proposal`. `final_review` reconcilia, reconstruye el informe de la revisión final y enruta la propuesta. `validate_resume` aplica la misma reconciliación antes de consumir el gate. Añade `request_proposal` para la petición explícita posterior sin reejecutar el grafo. `RefinedDeps` admite `analyze` y `proposal`, ambos opcionales. |
| `app/domain/refined/state.py` | Campos aditivos de último valor: `reliability_report`, `analysis` y `proposal`. |
| `app/foundation/prompts/rag/refined_analysis/v1/`, `refined_proposal/v1/` y `loader.py` | Plantillas con límites de confianza y contrato JSON. Alta en `RAG_TASKS`. |
| `scripts/run_refined_s13.py` (nuevo) | Runner académico `--memory --stub`. Sin ambas opciones termina con código 2. |
| `docs/refined-decisions.md` | Reconciliación, informe, propuesta y comando reproducible del runner. |

**Decisiones de B04.**

- **Análisis.** El informe se calcula siempre en código. El agente solo se invoca si hay puntos débiles (`not_needed` en caso contrario, incluidas cero tareas) y recibe el informe, nunca la transcripción. Un fallo saneado del agente deja el informe intacto (`unavailable`). F10 (`ModelUnavailable`) se propaga sin sustituir el modelo, como en estructura.
- **Cifras** (sustituido por A01-R1, ver la sección siguiente). Se aceptan los valores del informe o de la base, su redondeo a un decimal, su forma porcentual si son razones y los números que ya figuran en nombres de módulos, tareas o presupuestos. Cualquier otra cifra descarta la narrativa entera y no se persiste su texto. No se detectan cifras escritas con palabras; queda registrado como limitación.
- **Reconciliación.** Gate 2 recalcula métricas e informe con la revisión final (2). Un total no finito (p. ej. 1e308 + 1e308) se rechaza como `InvalidDecision` antes de consumir el gate y el nodo lo vuelve a rechazar. La narrativa aceptada se revalida: si una cifra citada deja de existir, pasa a `stale` y se excluye.
- **Propuesta.** El nodo y la petición explícita comparten `ProposalService.request`. Una respuesta perdida queda `uncertain` y un texto con cifras inventadas, `rejected`; ninguno de los dos vuelve a despacharse. Un bloqueo F10 previo al despacho libera la reserva (`blocked`). Un fallo del nodo se registra en `proposal` y conserva `completed / validated`. La reserva durable en PostgreSQL, el presupuesto y el endpoint corresponden a B05.
- **Runner.** Usa la transcripción MERIDIANO (SHA-256 verificado), que solo alimenta la clasificación simulada, y los escenarios explícitos del arnés S12 (`aligned` por defecto o `meridiano`). Importa los dobles de `tests/_agent_fakes.py`, igual que el arnés S12.

**Evidencias (Docker, `docker compose -p verify-s13r-b04 -f docker-compose.verify.yml`).**

| Comando | Resultado |
|---|---|
| `run --rm api-test tests/test_refined_b04.py` | 36 passed |
| `run --rm api-test tests/test_refined_b02.py tests/test_refined_b03.py tests/test_refined_state_b01.py tests/test_layer_dependencies.py` (tras el cambio del grafo, sin modificar sus expectativas) | 179 passed |
| `run --rm api-test` sobre 30 archivos y el directorio `tests/prompts`: B01–B04, capas, estructura del proyecto, prompts, grafo S13 (memoria, preflight, PostgreSQL efímero, cancelación, observabilidad y su política, privacidad, correlación de trazas), limpieza de Audit Remediation, ciclo de vida y migración F10, `task_hours` (unidad y API), agente, conductor, iteraciones, herramientas, arnés y prueba real (omitida) de recuperación S12, scripts del arnés S12, cliente Responses e integración adaptativa | 1095 passed, 7 skipped |
| `run --rm --entrypoint python api-test scripts/run_refined_s13.py --memory --stub` | `ACCEPTANCE: PASS` (13 comprobaciones). 10 ramas, recuperación `applied` con 3 peticiones `store=False`, 4 tareas recuperadas, ratio 0.7, 259.0 h y 3 puntos débiles. Narrativa `accepted` y propuesta `completed` |
| `... scripts/run_refined_s13.py --memory --stub --scenario meridiano` | `ACCEPTANCE: PASS` |
| `... scripts/run_refined_s13.py --stub` | código 2 (`Refused`) |
| `run --rm api-lint check app scripts/run_refined_s13.py tests/test_refined_b04.py tests/test_refined_b03.py tests/test_refined_b02.py` | All checks passed |
| `ruff format --check` sobre los 7 archivos Python tocados (formato aplicado solo a los tres nuevos) | 7 files already formatted |
| `run --rm openspec validate --all --strict` (OpenSpec 1.13.2) | 71 passed, 0 failed |

**Cobertura de `tests/test_refined_b04.py`.**

- **4.1 Traspaso e informe.** El join devuelve `Command(goto="analysis")`. El orden observado es `join → analysis → __interrupt__`, con una sola ejecución de análisis. Con cinco tareas el ratio es 0.8 y la confianza es la media de las fiabilidades respaldadas. Los totales son 28.0 h y las referencias se conservan por tarea. Las señales son exactas: Contra (`contradiction`), Low (0,34, `low_reliability`) y Orphan (`no_match`). Edge (0,35 exacto) no es punto débil. El informe persistido coincide con su recálculo. Con cero tareas el ratio es 0 y el agente no se invoca. Sin agente el informe se calcula igual.
- **Cifra inventada.** Un «92 %» o «31.5 horas» del LLM descarta la narrativa (`rejected / unverified_figure`), no deja su texto en el estado y mantiene intactos el informe y Gate 2. Las cifras exactas del informe, en formato porcentual o con coma decimal, se aceptan. Una nota sobre una tarea que no es punto débil se rechaza. Un JSON con `backed_ratio` o `total_hours` no supera el esquema estricto (`unavailable`, dos intentos por ejecución). El prompt contiene el informe y no la transcripción (centinela). F10 en el agente falla cerrado sin llegar a Gate 2.
- **Reconciliación.** Con horas manuales en Orphan (sin análogo) y en Grounded (con análogo), el ratio sigue en 0.8. Los totales pasan a 32.0 h manuales, 20.0 h derivadas y 52.0 h en total. Orphan queda `has_analog=false / manual` y Grounded `has_analog=true / manual`, con su referencia y sus horas derivadas conservadas. Las señales permanecen. Dos ediciones de 1e308 dan `InvalidDecision` sin cambiar estado ni revisión, y el nodo también las rechaza. Una narrativa cuya cifra cambia pasa a `stale` y una sin cambios se conserva.
- **4.2 Propuesta.** El nodo genera desde la revisión 2. Líneas, horas, procedencia, referencias (`source_id` y `budget_id`) y totales (40.0 h, de ellas 12.0 manuales) coinciden con la revisión y la huella SHA-256 de la base se verifica. La petición posterior reutiliza la propuesta sin otro despacho. Con `want_proposal=false` el nodo no se ejecuta, la petición explícita genera una vez y el estado del grafo no cambia. Una revisión rechazada o pendiente da `not_allowed` con cero generaciones. Con el flag apagado o sin servicio el estado queda `disabled`. Las cifras inventadas o las notas fuera de alcance dan `rejected` sin reintento. De dos peticiones concurrentes solo una despacha y la otra recibe `in_progress`. Una respuesta perdida queda `uncertain` sin reintento y sin eco del error. F10 libera la reserva. Se rechazan sin generar las métricas manipuladas, una revisión de informe obsoleta, horas editadas fuera del gate, una decisión forjada y totales no finitos. Una propuesta almacenada con otra huella se rehúsa.
- **4.3 Runner.** Sin `--memory --stub` termina con código 2. Los escenarios `aligned` y `meridiano` alcanzan END en el mismo hilo, pasan los dos gates en orden y consumen dos decisiones con revisión 2. El límite de recursión es finito (50). Hay una clasificación, una estructura y una rama por tarea aprobada. La recuperación usa continuación local, el informe es determinista y se genera una propuesta que coincide con la revisión.

**Huellas SHA-256 (16 primeros caracteres).** `analysis.py` f700bc4451fd3729 · `proposal.py` aae4c60be20cefdb · `graph.py` 48a3078478090365 · `state.py` 8ebe67e0013648c8 · `loader.py` fee86eeb6cbf09a0 · `refined_analysis/v1/system.j2` 7f837fc848838646 · `refined_analysis/v1/user.j2` 755e7d112fbfce39 · `refined_proposal/v1/system.j2` 7cc7a016f6fb3904 · `refined_proposal/v1/user.j2` 7c7277d937fd61fc · `run_refined_s13.py` 7d4a002485753550 · `test_refined_b04.py` c96a49c178d9940e · `refined-decisions.md` ae46e9f379a0232e. B04 modifica `graph.py` y `state.py`, por lo que sus huellas de B03 quedan sustituidas por estas. Las huellas de B03 de `steps.py`, `task_recovery.py`, `task_hours.py`, `test_refined_b03.py` y `test_refined_b02.py` no han cambiado. Sus suites se reejecutaron en la batería anterior sin modificar expectativas, así que la evidencia de B02–B03 sigue vigente.

**Pendientes fuera de B04.** B05: flags en `config.py` y composición en el lifespan, reserva durable de la propuesta y del presupuesto en PostgreSQL, endpoint `POST /{id}/proposal` con 404/409/422, estado `failed` y reconciliación. B06: spans por nodo, incluidos `analysis` y `proposal`. B07: E2E con la fixture `c02_academic_complex.txt` y benchmark. Con fakes no se acredita la calidad semántica de las narrativas ni de la propuesta. No se ejecutó la regresión completa ni ninguna prueba con proveedores reales (V5).

## A01-R1 · Remediación de H01 y H02 (auditoría A01)

**Alcance.** Solo H01 (la propuesta acepta cifras intercambiadas, referencias falsas y alcance añadido) y H02 (Analysis acepta atribuciones falsas y conserva una narrativa obsoleta tras Gate 2). H03–H06, A01-R2 y B05 quedan fuera. Sin jueces LLM ni funcionalidades nuevas. Rama `session-13/refined` sobre `689f083`, sin commit. Proyecto `verify-s13r-a01r1`.

**Entorno.** `/dev/sda2` EXT4 con 740 GB libres (12 % usado). Una escritura de 64 MiB con `fsync` terminó sin error. En las 1446 líneas del log del kernel de las dos horas previas no hay errores de E/S ni de EXT4. La red `verify-s13r-a01r1_offline` es `internal=true` y una conexión TCP a `1.1.1.1:443` desde `api-test` falla (`EGRESS_BLOCKED`). Las claves son ficticias y no se facturó nada.

**Reproducción previa (código B04, fakes de `test_refined_b04.py`).**

| Caso de A01 | Resultado antes de A01-R1 |
|---|---|
| H01 · «12 horas en total, 40 manuales. Incluye migración de datos; referencia PRESUPUESTO-FALSO» con 40 h totales y 12 h manuales validadas | `completed` |
| H01 · «Noventa y nueve horas en total» | `completed` |
| H02 · nota «Fiabilidad 0,8» sobre Low (0,34) | `accepted` |
| H02 · «Total de 28 horas» y Grounded editado de 8 a 28 h en Gate 2 (total 48 h) | `accepted` en revisión 2 |

**Corrección.**

| Archivo | Cambio |
|---|---|
| `app/domain/refined/analysis.py` | Se eliminan `allowed_figures`, `unverified_figure_count` y `report_figures`. `AnalysisNarrative` solo admite `weak_point_notes` tipadas, con `position`, `signal`, `action` y `priority` de conjuntos cerrados (`extra="forbid"`). `verify_narrative` exige que el par (posición, señal) exista, que no se repita y que la acción sea compatible con la señal (`unknown_weak_point`, `duplicate_note`, `action_mismatch`). `render_analysis` renderiza el resumen y cada nota desde el informe. `analysis_input_sha256` calcula la huella del informe sin `revision`. `reconcile_analysis` marca `stale / input_changed` si cambia esa huella, sin llamar al agente. |
| `app/domain/refined/proposal.py` | `ProposalNarrative` solo admite `line_notes` (`position`, `emphasis` cerrado) y `assumptions` cerradas, sin título ni texto libre. `verify_proposal_narrative` exige que cada rasgo sea cierto en la línea o en la base (`out_of_scope_line`, `duplicate_note`, `emphasis_mismatch`, `duplicate_assumption`, `assumption_mismatch`). `render_proposal` genera `ProposalDocument` (título, resumen, alcance, destacados y supuestos) solo desde `ProposalBasis`. Al reutilizar una propuesta se vuelven a comprobar la base, las referencias y el documento renderizado. |
| `app/domain/refined/graph.py` | Solo docstring y comentario. El flujo no cambia. |
| `refined_analysis/v1/*.j2`, `refined_proposal/v1/*.j2` | Contrato JSON tipado sin texto libre. Las plantillas no estaban versionadas en `master` y se ajustan en su v1. |
| `scripts/run_refined_s13.py` | El generador simulado devuelve referencias tipadas. Nueva comprobación `proposal_document_rendered_from_basis`. |
| `tests/test_refined_b04.py` | Fakes y expectativas adaptados al contrato tipado. Las aserciones de flujo, gates, propuesta y runner se conservan. Las de cifras en texto libre se sustituyen por las equivalentes tipadas. |
| `tests/test_refined_a01_r1.py` (nuevo) | 35 casos de H01 y H02. |
| `docs/refined-decisions.md`, `design.md` (decisión 4) | Contrato tipado, renderizado e invalidación conservadora. |

**Decisiones.**

- Ningún verificador léxico puede detectar sin juez una afirmación como «Incluye migración de datos», que no contiene cifras. Por eso se suprime el texto libre en ambos agentes en lugar de ampliar el filtro: el LLM elige qué señales o líneas destacar y con qué acción, rasgo o supuesto, y el código redacta el texto.
- Una respuesta que no cumple el esquema tipado sigue el tratamiento previo de generación fallida: Analysis queda `unavailable / analysis_failed` y Proposal, `uncertain / generation_failed`, sin segundo despacho y sin persistir el texto. Una respuesta tipada pero falsa da `rejected` con su motivo.
- La invalidación es conservadora: cualquier cambio en el informe sin `revision` (horas, procedencia, totales, métricas o señales), aunque afecte a una tarea no citada, deja la narrativa `stale`. La huella se guarda con la narrativa aceptada.

**Acreditación (`tests/test_refined_a01_r1.py`).**

- **Cifras intercambiadas.** El texto de A01 en `executive_summary`, `assumptions` o una nota no supera el esquema: `uncertain`, sin rastro del texto en el estado y sin redespacho (dos intentos estructurados). En la versión tipada, `manual_estimate` sobre Grounded (derivada) o `historical_backing` sobre Orphan (manual) da `emphasis_mismatch`. El documento renderizado dice «40 h en total: 28 h derivadas y 12 h manuales» y todas sus cifras pertenecen a la base.
- **Números escritos con palabras.** «Noventa y nueve horas…» en la propuesta y en el análisis no supera el esquema. No existe ningún campo de texto libre donde escribirlos.
- **Referencias falsas.** «PRESUPUESTO-FALSO» no supera el esquema. `multiple_references` sobre una línea con una sola referencia, una posición 99 o una nota repetida se rechazan. Las referencias del documento coinciden exactamente con los `budget_id` de la base. Un documento o unas referencias manipulados en el almacén se rehúsan (`report_inconsistent`) sin regenerar.
- **Alcance añadido.** «Incluye migración de datos» no supera el esquema, igual que un supuesto `data_migration`. Un supuesto falso (`unestimated_excluded` sin líneas pendientes) o repetido se rechaza. El alcance renderizado enumera exactamente las cinco líneas validadas.
- **Atribución en Analysis.** «Fiabilidad 0,8» en texto libre da `unavailable`. La señal `contradiction` atribuida a Low da `unknown_weak_point` y una acción incompatible, `action_mismatch`. La nota tipada de Low se renderiza como «fiabilidad 0,34 inferior al umbral 0,35».
- **Narrativa obsoleta.** El caso de A01 (Grounded de 8 a 28 h, total 48 h) queda `stale / input_changed` en revisión 2 con una sola llamada al agente, tanto por `resume_gate` como por el resume directo. Una edición de una tarea no citada o con el mismo valor y otra procedencia también invalida. Sin ediciones, la narrativa se conserva idéntica con revisión 2.

**Reproducción posterior (mismos casos, el modelo devuelve el texto de A01 como JSON).** Swapped/referencia falsa/alcance: `uncertain`, sin fuga de texto. Palabras: `uncertain`, sin fuga de texto. Respaldo falso tipado de Orphan: `rejected`. «Fiabilidad 0,8»: `unavailable / analysis_failed`. Reconciliación: `stale / input_changed`, total 48.0, una llamada al agente.

**Evidencias (Docker, `docker compose -p verify-s13r-a01r1 -f docker-compose.verify.yml`).**

| Comando | Resultado |
|---|---|
| `run --rm api-test tests/test_refined_a01_r1.py tests/test_refined_b04.py tests/test_refined_b02.py tests/test_refined_b03.py tests/test_refined_state_b01.py tests/test_layer_dependencies.py tests/prompts` | 361 passed, 1 warning preexistente (deprecación de `anyio.abc.BlockingPortal` en Starlette) |
| `... --entrypoint python api-test scripts/run_refined_s13.py --memory --stub` (`aligned` y `meridiano`) | `ACCEPTANCE: PASS` (14 comprobaciones), narrativa `accepted` y propuesta `completed` |
| `... scripts/run_refined_s13.py --stub` | código 2 |
| `run --rm api-lint check app/domain/refined scripts/run_refined_s13.py tests/test_refined_b04.py tests/test_refined_a01_r1.py` | All checks passed |
| `run --rm api-lint format --check` sobre los 6 archivos Python tocados (formato aplicado solo a las dos pruebas tocadas) | 6 files already formatted |
| `run --rm openspec validate --all --strict` | 71 passed, 0 failed |

Las salidas están en `.verification/a01-r1/` (ignorado por Git). No se ejecutó la regresión completa: el cambio solo afecta a `app/domain/refined/` (sin consumidores fuera de Refined), a sus plantillas y al runner, cubiertos por la batería dirigida.

**Huellas SHA-256 (16 primeros caracteres).** `analysis.py` 4372f0ae952a571a · `proposal.py` 52fe54a25a4e9670 · `graph.py` 94972162d204bc42 · `refined_analysis/v1/system.j2` 8231bc160954c8eb · `refined_analysis/v1/user.j2` e0f88c70417ff099 · `refined_proposal/v1/system.j2` 3e6916a352dd8b81 · `refined_proposal/v1/user.j2` 068c2e022c4f93ae · `run_refined_s13.py` e3fbc7a4256cf44a · `test_refined_b04.py` 412437e9b7e19a77 · `test_refined_a01_r1.py` 489c0d019080860e · `refined-decisions.md` 2ded01d631bc3843. Sustituyen a las huellas de B04 de esos archivos. Sin cambios: `state.py` 8ebe67e0013648c8 y `loader.py` fee86eeb6cbf09a0, que coinciden con B04. B02, B03 y B01 se reejecutaron sin modificar sus expectativas.

**Pendiente.** H03–H06 (resueltos en A01-R2, sección siguiente) y B05–B08. Con fakes no se acredita la calidad de la priorización elegida por un modelo real.

## A01-R2 · Remediación de H03–H06 (auditoría A01)

**Alcance.** Solo H03 (esfuerzo explícito incompatible), H04 (continuación local sin soporte positivo del destino), H05 (destino de síntesis no congelado) y H06 (R05 contradice la semántica ratificada del reducer). A01-R1 se conserva. B05, F10 y la activación de modelos quedan fuera. Sin proveedores reales ni facturación. Rama `session-13/refined` sobre `689f083`, sin commit. Proyecto `verify-s13r-a01r2`.

**Entorno.** `/dev/sda2` EXT4 con 740 GB libres (12 % usado). Una escritura de 64 MiB con `fsync` terminó sin error. En las 285 líneas del log del kernel de las dos horas previas no hay errores de E/S ni de EXT4. La red `verify-s13r-a01r2_offline` es `internal=true` y una conexión TCP a `1.1.1.1:443` desde `api-test` falla (`EGRESS_BLOCKED`). Las claves son ficticias.

**Reproducción previa** (`.verification/a01-r2/repro.py`, SDK y caché simulados, código anterior a A01-R2).

| Hallazgo | Caso | Resultado antes de A01-R2 |
|---|---|---|
| H03 | Primario Anthropic con `reasoning_effort="high"` explícito | Despachado sin esfuerzo, una lectura de caché |
| H03 | Primario `gpt-5-mini` y fallback Anthropic, fallo transitorio | Fallback Anthropic despachado sin esfuerzo |
| H03 | Primario sin entrada y fallback `gpt-5-mini` con `xhigh` | Lectura de caché y despacho del primario (`xhigh`) antes del rechazo |
| H04 | Continuación local con `gpt-5` (real) y `gpt-4.1` (sin entrada) | Ejecutada: 3 y 1 despachos |
| H05 | Snapshot de Refined con `synthesis_model=None` y override del primario durante la pausa | Snapshot sin destino. Síntesis en `gpt-4o-mini` y después en `gpt-4.1` |
| H06 | Resultado de revisión anterior que llega último. Divergencia en una misma revisión | Se conserva el vigente (10.0, no 99). `TaskResultConflict`, no «último valor» como dice R05 |

**Corrección.**

| Archivo | Cambio |
|---|---|
| `app/foundation/llm/wrapper.py` | `target_chain` (la cadena primario y fallback que ya usaba `LLMWrapper.targets`) y `ensure_explicit_effort`. Con esfuerzo explícito, cada destino de la cadena debe ser OpenAI y pasar F10 con las opciones que recibiría su SDK. Si no, `ModelUnavailable` saneado, sin sustituir modelos ni desactivar el fallback. |
| `app/foundation/llm/service.py` | `generate_from_messages` llama a `ensure_explicit_effort` antes de `_complete` (caché y SDK) solo si el esfuerzo es explícito. Nuevo argumento aditivo `target` (`GenerationTarget`). `model` y `target` distintos dan `ValueError`. Sin ellos la llamada es la histórica. |
| `app/foundation/llm/runtime_config.py` | `GenerationTarget` es serializable e inmutable. Contiene proveedor, modelo, temperatura, esfuerzo y fallback. `resolve` toma el modelo propio o el primario efectivo y `apply` lo impone sobre los settings vigentes. |
| `app/generation/rag/task_hours.py`, `quality/synthesis.py` | Campo aditivo `TaskHoursOptions.synthesis_target`. `resolve_options(pin_synthesis=True)` lo congela si la síntesis está habilitada, también con `synthesis_model=None`. `synthesize_range(target=...)` lo entrega al generador en lugar de `model`. Por defecto (`estimate_all` y demás consumidores históricos) no se fija y las opciones enviadas son las históricas. |
| `app/domain/refined/steps.py` | `make_resolve_options_step` usa `pin_synthesis=True`. |
| `app/foundation/llm/lifecycle.py` | Uso `LOCAL_CONTINUATION` y `supports()`, de soporte positivo: exige entrada exacta, uso acreditado en `verified_uses` y ninguna objeción. Ninguna entrada real lo tiene. |
| `app/generation/agentic/task_recovery_agent.py`, `responses.py` | `_ensure_local_continuation` exige además `lifecycle.supports(..., LOCAL_CONTINUATION)`. `supports_local_continuation` del adaptador se documenta como propiedad del adaptador, no del destino. |
| `tests/_task_recovery.py`, `tests/test_refined_b03.py`, `scripts/run_refined_s13.py` | ID ficticio `stub-local-continuation` registrado solo durante cada prueba (fixture autouse) o ejecución del runner `--memory --stub` y retirado después. La prueba de destino incompatible suma los casos sin uso acreditado, `gpt-5` real e ID sin entrada, todos con cero despachos. |
| `specs/.../refined-estimation-workflow/spec.md` (R05), `design.md` (decisión 3) | Enmienda autorizada expresamente por el propietario el 2026-12-09. Gana la revisión mayor y se descarta la superada. Un replay idéntico es idempotente. Dos divergentes de una misma revisión marcan la clave como `TaskResultConflict`, sin conservar los valores, hasta que la supere una revisión posterior. Se rechazan las claves repetidas, mal formadas o ajenas. El fan-in rechaza faltantes, sobrantes, conflictos y otra revisión, rama o posición. Nuevo escenario «Revisión superada y resultados divergentes». El código del reducer no cambia. |
| `tests/test_refined_a01_r2.py` (nuevo) | 22 casos de H03–H05. |

**Decisiones.**

- **H03.** El esfuerzo explícito exige que lo reciba y lo admita toda la cadena alcanzable, porque un fallback que lo descarta sirve otra configuración. Con `allow_fallback=False` solo cuenta el primario. Un ID OpenAI sin entrada en el registro conserva la validación vigente (F10 no lo trata como evidencia). La configuración global `LLM_REASONING_EFFORT` sin esfuerzo por llamada mantiene su contrato.
- **H04.** El adaptador declara lo que reenvía y el registro F10 declara lo que admite el modelo exacto. Hasta acreditar un modelo con el proveedor real, la recuperación de Refined queda bloqueada (`recovery_blocked`, cero despachos) para cualquier destino real. Acreditarlo exige añadir el uso a su entrada con evidencia propia, fuera de este bloque.
- **H05.** El destino se congela en el snapshot del checkpoint. Una reanudación tras un override, un reinicio u otro `.env` usa el mismo destino. F10 se sigue comprobando en cada llamada antes de la caché o del SDK. Si el destino congelado deja de ser compatible, la síntesis usa el motivo de plantilla (contrato S11: nunca rompe la estimación).
- **H06.** No se cambia código: B01-R1 ya implementa la semántica ratificada y su suite la cubre (conflicto en cualquier orden, revisión superada, conflicto superado por una revisión posterior, marcas mal formadas). Solo se alinea el requisito.

**Acreditación (`tests/test_refined_a01_r2.py` y `tests/test_refined_b03.py`).**

- **H03.** Primario Anthropic, modelo de tarea Anthropic bajo OpenAI y fallback Anthropic dan `ModelUnavailable` con cero lecturas de caché y cero despachos. El fallback `gpt-5-mini` con `xhigh` se rechaza antes del primario. La etapa de estructura propaga el bloqueo sin sustituir el modelo. Una cadena OpenAI compatible envía el esfuerzo a ambos destinos. Sin fallback solo cuenta el primario. El esfuerzo global con Anthropic sigue despachándose como antes.
- **H04.** Ninguna entrada real del registro tiene `LOCAL_CONTINUATION`. `supports` es falso sin entrada, sin el uso acreditado, con el modelo retirado o con un parámetro rechazado. `gpt-5` no tiene objeciones para `responses`, que era el criterio anterior, pero tampoco soporte positivo. En el grafo, el adaptador heredado, el parámetro rechazado, la entrada sin el uso, `gpt-5` y `gpt-4.1` dan `recovery_blocked` con cero despachos. Las ramas siguen en el checkpoint.
- **H05.** El snapshot fija el primario heredado (`gpt-4o`) y el fallback, y supera el round-trip JSON. Con un override durante la pausa, las dos síntesis van a `gpt-4o-mini` con `temperature=0.3`. Reanudar en otro proceso con otro modelo, otra temperatura y otro esfuerzo conserva `gpt-4o` y la temperatura, sin esfuerzo. Un destino congelado incompatible (`gpt-5-mini` con temperatura) se bloquea antes de la caché y del SDK. Con la síntesis apagada no hay destino. `estimate_all` envía exactamente `{"max_tokens": 300, "model": "gpt-4o"}`, sin `target`. Un `model` distinto del destino da `ValueError`.

**Reproducción posterior (mismos casos).** H03: `ModelUnavailable` en los tres casos, con cero lecturas de caché y cero despachos. H04: `recovery_blocked` con 0 despachos para `gpt-5` y `gpt-4.1`. H05: snapshot `{"provider": "openai", "model": "gpt-4o-mini", "send_temperature": true, ...}` y ambas síntesis en `gpt-4o-mini`. H06: sin cambios (10.0 y `TaskResultConflict`), conforme a R05 enmendado.

**Evidencias (Docker, `docker compose -p verify-s13r-a01r2 -f docker-compose.verify.yml`).**

| Comando | Resultado |
|---|---|
| `run --rm api-test` sobre 27 archivos y `tests/prompts`. Incluye A01-R2, A01-R1, B01–B04, capas y prompts. También los consumidores directos de los módulos tocados: mensajes LLM, compatibilidad S11, ciclo de vida F10 y migración, runtime config, síntesis de rangos, `task_hours` (unidad y API), agente, conductor, iteraciones, arnés y prueba real (offline) de recuperación, cliente Responses, caché, generación resiliente, salida estructurada, payload del router, ejemplos S11 y preflight S13 | 925 passed, 1 warning preexistente (`anyio.abc.BlockingPortal`) |
| `... --entrypoint python api-test scripts/run_refined_s13.py --memory --stub` (`aligned` y `meridiano`) | `ACCEPTANCE: PASS` en ambos y `recovery_local_continuation` en ok. `aligned`: `applied`, 3 peticiones `store=False` y 4 tareas recuperadas |
| `... scripts/run_refined_s13.py --stub` | código 2 |
| `run --rm api-lint check` sobre los 13 archivos Python tocados | All checks passed |
| `run --rm api-lint format --check` sobre los mismos 13 | 10 formateados. `service.py`, `wrapper.py` y `runtime_config.py` tienen avisos en líneas no tocadas, que ya existían en `HEAD` en las mismas regiones (comprobado sobre la copia de `HEAD`). No se formatean, por la regla de formato acotado. El formato se aplicó solo a `test_refined_a01_r2.py` y `test_refined_b03.py` |
| `run --rm openspec validate --all --strict` | 71 passed, 0 failed (avisos informativos de longitud de requisito) |

Las salidas están en `.verification/a01-r2/` (ignorado por Git). No se ejecutó la regresión completa. El cambio en módulos compartidos es aditivo: el bloqueo solo actúa con esfuerzo explícito, `target` y `pin_synthesis` son opcionales y `supports` solo lo llama la continuación local de Refined. Sus consumidores directos están en la batería dirigida.

**Huellas SHA-256 (16 primeros caracteres).** `wrapper.py` 9e886db63653b7ab · `service.py` 4c126aff74ac2092 · `runtime_config.py` e60fc061d3d3f374 · `lifecycle.py` f179ff927260a7d3 · `responses.py` fb64a3ee05bb7d65 · `task_recovery_agent.py` b4daf6562fe62afe · `task_hours.py` 3f83226b52fbafb6 · `synthesis.py` 836aec8204a46173 · `steps.py` d4aefd819f9e7f6d · `run_refined_s13.py` 2ab7bf1d48bb17a1 · `_task_recovery.py` 92d8f033869ef634 · `test_refined_b03.py` d18e6dd247b4e1b5 · `test_refined_a01_r2.py` 263e0f5837a74c37 · `refined-estimation-workflow/spec.md` d76741c2ec5192a1. Sustituyen a las huellas anteriores de esos archivos (el runner, a la de A01-R1). A01-R1 se conserva sin cambios: `analysis.py` 4372f0ae952a571a, `proposal.py` 52fe54a25a4e9670, `graph.py` 94972162d204bc42, `test_refined_a01_r1.py` 489c0d019080860e, `test_refined_b04.py` 412437e9b7e19a77 y `state.py` 8ebe67e0013648c8 coinciden con su registro. Sin cambios en B01-R1: `reducer.py` 415d612e08ccc4a6 y `test_refined_state_b01.py` 6c4bed3c20504ced.

**Pendiente.** B05–B08. Ningún modelo real tiene acreditada la continuación local: hasta acreditarlo con el proveedor real, la recuperación de Refined queda bloqueada para destinos reales. Con fakes no se acredita la compatibilidad real de ningún modelo con el esfuerzo explícito ni con la continuación local.
