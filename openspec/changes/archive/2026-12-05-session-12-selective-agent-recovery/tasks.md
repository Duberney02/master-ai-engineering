# Tasks

Base: `master` en `719f447`, rama `session-12/refined`. Verificaciones en Docker con proyecto propio (`docker compose -p <proyecto> -f docker-compose.verify.yml run --rm …`). Ninguna tarea invoca proveedores reales salvo el grupo 9, que requiere autorización expresa. Las pruebas con fakes acreditan comportamiento funcional, no calidad semántica. Cada grupo aporta sus pruebas y documentación.

## 1. Inspección, línea base y formalización

- [x] 1.1 Verificar Git, ramas, PR #23 integrado, `master` en `719f447`, rama `session-12/refined` creada desde él y OpenSpec sin cambios activos; evidencia en `verification.md`
- [x] 1.2 Inventariar la cobertura léxica de `historical_task` para los bloques de MERIDIANO con el corpus sintético offline, sin embeddings; evidencia en `design.md` (Context)
- [x] 1.3 Validar el cambio con `openspec validate session-12-selective-agent-recovery --strict` y registrar el resultado

## 2. Conductor y selección determinista de candidatas

- [x] 2.1 Implementar `domain/task_recovery.py` con la selección `has_match=false` y el atajo sin candidatas; pruebas AC01/AC02 (sin candidatas: el agente y el cliente Responses no se llaman; baja fiabilidad y rango no seleccionan)
- [x] 2.2 Asignar ids opacos de tarea y construir el alcance del agente solo con las seleccionadas; prueba AC03 (mezcla de tareas)

## 3. Retrieval especializado y evidencia

- [x] 3.1 Implementar `TaskReferenceSearcher` (`chunk_types=["historical_task"]`, parámetros de la pasada determinista, `ReferenceHit` con `has_vector_distance`); pruebas AC04 con retriever fake (filtro, parámetros, sin `budget_component`) y comprobación de que `BudgetReferenceSearcher` no cambia
- [x] 3.2 Registrar evidencia en un `ReferenceLedger` por ejecución con origen = id de tarea y mapa propio de distancia vectorial; prueba de aislamiento entre ejecuciones

## 4. Derivación determinista de horas

- [x] 4.1 Definir los esquemas strict de `search_task_references` y `derive_task_hours` (sin horas ni distancias) y el despachador con errores saneados; pruebas de esquema y de rechazo de campos numéricos
- [x] 4.2 Implementar la verificación D4 y el cálculo con `weighted_consensus` inyectado; pruebas AC05/AC06: igualdad con la función, id inventado, de otra tarea o de otra ejecución, duplicados y alias, distancia centinela/rerank, lista vacía, doble derivación, coherencia numérica con el ledger

## 5. Ejecución agéntica y controles

- [x] 5.1 Implementar `task_recovery_agent.py` (bucle D2, prompt versionado con SHA-256, `StatefulAuthorization` obligatoria) reutilizando las primitivas; pruebas con `ResponsesClient` fake: autorización ausente, aislamiento, `completed` sin derivar
- [x] 5.2 Pruebas AC10 de límites (iteraciones, tool calls, tokens, coste, plazo, llamadas repetidas, coste desconocido, error de proveedor/tool, rechazo, incompleta) y de cancelación con propagación

## 6. Consolidación y trazabilidad

- [x] 6.1 Implementar el merge D7 con invariantes y fallo cerrado; pruebas AC07/AC08/AC09 (tareas fundamentadas intactas, orden y número, abstención, coherencia horas–fiabilidad–vecinos, intento de tocar tarea no seleccionada, terminación no satisfactoria no sustituye el resultado)
- [x] 6.2 Construir `RecoveryEvidence` y la traza (selección, acciones, observaciones, referencias, resultado por tarea, causa; resúmenes solo si existen); prueba AC11 y de ausencia de transcripción en logs

## 7. Arnés académico y ejemplo MERIDIANO

- [x] 7.1 Incorporar `estimador-cag/data/task_recovery/sample_transcript_meridiano.txt` byte a byte con procedencia y SHA-256 y una prueba que verifique la huella
- [x] 7.2 Implementar `scripts/run_task_recovery_s12.py` (offline por defecto con fakes; `--real` bloqueado sin autorización) con comparación antes/después; prueba de ejecución offline y de que no hay red ni claves
- [x] 7.3 Documentar en el informe la limitación de MERIDIANO y preparar, sin ejecutarlo, un escenario alternativo alineado con el corpus existente con tres estratos (fundamentadas sin recuperación, recuperables por reformulación, sin cobertura/abstención), basado en consultas léxicas de solo lectura y sin declarar relevancia semántica

## 8. Verificación offline y regresiones

- [x] 8.1 Ejecutar pruebas dirigidas nuevas, `test_estimation_agent`, `test_agent_tools`, `test_agent_estimate`, `test_adaptive_*`, `test_task_hours*`, `test_budget_search`, `test_layer_dependencies` y `test_architecture`; justificar cualquier ampliación
- [x] 8.2 Ejecutar `api-lint` solo sobre los archivos tocados y `openspec validate --all --strict`; comprobar que `ADAPTIVE_ESTIMATION_ENABLED` sigue apagado y que Go/React no cambian (`git diff --stat`)
- [x] 8.3 Redactar `verification.md` con evidencias y la propuesta de demostración real (STOP-03)

## 9A. Preparación y verificación offline del arnés real (autorizada por el propietario)

- [x] 9A.1 Implementar `--real` en `scripts/task_recovery_real.py` con compuertas ordenadas: escenario congelado (SHA-256), perfil de configuración efectiva aprobado, autorizaciones, aislamiento (`demo-s12r`), sonda `models.retrieve`, ingesta aislada del corpus existente y ejecución del conductor sobre `aligned`; sin red en las pruebas (`tests/test_task_recovery_real.py`, 60 pruebas)
- [x] 9A.2 Comprobar las tres autorizaciones por separado (económica, de ingesta y de almacenamiento) antes de cualquier operación facturable y antes de cualquier solicitud con `store=True`, con pruebas negativas por sección y de no intercambiabilidad
- [x] 9A.3 Registrar manifiesto (escrito antes de la primera operación y reescrito de forma atómica), ledger de coste, traza y clasificación con criterios fijados antes de ejecutar; preservar evidencias ante fallos, terminaciones anómalas y cancelación
- [x] 9A.4 Verificar offline límites efectivos, contabilización acumulada, parada económica, aislamiento, preservación del escenario y no contaminación de las peticiones; ejecutar Ruff, pruebas afectadas y OpenSpec strict

## 9B. Ejecución real (primera demostración EJECUTADA el 2026-12-05, ref. `S12R-9B-2026-12-05-01`; AC13 NO satisfecho)

- [x] 9B.1 Comprobar la disponibilidad del modelo con `models.retrieve` (sin inferencia)
- [x] 9B.2 Indexar el corpus sintético existente en el proyecto Compose aislado `demo-s12r`
- [ ] 9B.3 **[AC13: FAIL — diferida por decisión del propietario, AI-07]** Ejecutar la demostración `aligned`, revisar con el propietario las referencias recuperadas y registrar la clasificación (AC13). La primera ejecución terminó por `max_iterations` (3 derivaciones calculadas, 0 aceptadas, D6): **resultado negativo de aceptación**, evidencias preservadas.
- [x] 9B.4 STOP-04: corregir la persistencia (resultado inicial y final completos, el inicial antes del agente) con pruebas dirigidas
- [x] 9B.5 STOP-04: evaluar offline el experimento correctivo con 16 iteraciones (único cambio de configuración) y preparar su propuesta de presupuesto
- [x] 9B.6 Segunda demostración real con 16 iteraciones (ref. `S12R-9B-2026-12-05-02-I16`, `.verification/demo-s12r-i16/`): ejecutada; terminó por `max_tokens` con 4 derivaciones calculadas y 0 aceptadas (D6). **AC13 sigue no satisfecho.** No se prepara una tercera demostración sin decisión del propietario

## 10. Cierre académico excepcional (AI-07, autorizado por el propietario el 2026-12-05)

- [x] 10.1 Consolidar evidencias, actualizar `ROADMAP.md` (F01–F10 y Session 13 Pre-work), sincronizar la especificación `estimator/selective-task-recovery` y archivar el cambio
- [ ] 10.2 Publicar `session-12/refined` y crear el Pull Request (la rama se publica con el commit de cierre; `gh` no está disponible: PR y merge pendientes de acción del propietario)

> **AC13 permanece como FAIL.** 9B.3 queda sin marcar a propósito: la recuperación efectiva con comparabilidad semántica no se acreditó en dos demostraciones reales. No se interpreta como cumplida; el trabajo pendiente se traslada a F01, F02, F03, F04, F06 y F08 (`ROADMAP.md`).
