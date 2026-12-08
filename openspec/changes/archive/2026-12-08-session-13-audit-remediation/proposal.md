# Proposal

## Why

La auditoría independiente de Session 13 (Codex, 2026-12-06, commit auditado `a24f1c9`, veredicto **PASSED WITH FINDINGS**) dejó nueve hallazgos, A1–A9. La reconciliación de solo lectura sobre el código posterior a F10 (árbol `01341efb…`, merge `b027dd6`) los mantiene abiertos o parciales. Mientras sigan así, bloquean cualquier activación del motor LangGraph, cualquier campaña facturable y cualquier exportación de telemetría. Este cambio corrige esos defectos con el alcance mínimo y no activa nada.

Fuente: sesión Codex `rollout-2026-12-06T19-16-19-01a24cc9-…jsonl` (SHA-256 `5dfbd3ff…f198`), que no se versiona. Estos hallazgos son independientes de la revisión técnica interna H1–H7 (`verification.md` de S13) y de las auditorías de F10, y no las sustituyen.

**Recorridos que alcanzan el motor.** El motor no se alcanza solo por `POST /v1/estimate/from-transcript`. También llegan a él:
- React → Go → `POST /api/v1/estimate` y `/api/v1/estimate/stream` → `EstimationPipeline._run_adaptive()` → `AdaptiveEstimationConductor` → LangGraph.
- `POST /api/v1/sessions/{id}/estimate`, que llama directamente a `AdaptiveEstimationConductor.run()` desde el servicio de sesiones, sin pasar por el pipeline REST ni por su caché exacta.

Todos exigen elegibilidad, clasificación compleja, interruptores activos y autorización stateful. Se conserva la severidad original (D06): que el motor esté apagado por defecto describe la exposición operativa, no la severidad intrínseca.

**Historial de la formalización.**
- **Auditoría documental R1 (Codex): FAILED.**
  - Diez hallazgos, R01–R10.
  - Criterios: 5 COMPLETE, 15 PARTIAL y 3 CONTRADICTORY.
- **Auditoría documental R2 (Codex), sobre la primera remediación (decisiones P1–P6): FAILED.**
  - R01–R10: 1 RESOLVED (R06), 6 PARTIAL y 3 REGRESSION.
  - Observaciones O01–O06: confirmadas.
  - Hallazgos nuevos: N01–N04.
  - Criterios: 9 COMPLETE, 7 PARTIAL y 7 CONTRADICTORY.
  - Strict: 71/71.
  - Huellas de los artefactos auditados:
    - `.openspec.yaml`: `c9658ff0…e7b5`
    - `proposal.md`: `45f9c65b…f07d`
    - `design.md`: `6244dc2a…affc`
    - `tasks.md`: `d84dbcae…565e`
    - `adaptive-estimation-flow/spec.md`: `60e3b5b7…1a41`
    - `langgraph-orchestration/spec.md`: `97fa95e7…ad26`

- **Auditoría documental R3 (Codex), sobre la segunda remediación B01–B06: FAILED.**
  - Criterios: 11 COMPLETE, 8 PARTIAL y 4 CONTRADICTORY.
  - R05, R06, N02 y N04 quedaron RESOLVED en R3. G01 identifica el terminal prematuro antes de las escrituras exteriores.

Se conservan los veredictos históricos y las decisiones D01–D06, P1–P6 y B01–B06. La corrección focalizada C01–C05 autorizada por el propietario se entrega a Claude Code para R4 independiente. Los hallazgos documentales se distinguen de A1–A9.

## What Changes

- **A1 · Frontera de privacidad (D02, B02).**
  - La telemetría exportada lleva un UUID generado por el servidor una vez por petición.
  - Los campos exportables se definen por lista de permitidos.
  - En cada aplicación activa, las cabeceras de propagación se retiran antes de que la instrumentación ASGI extraiga el contexto. No cambian el propagador global del proceso, la inyección saliente, las demás aplicaciones ni las cabeceras del contrato HTTP.
  - No se añaden exportadores.
- **A2 · Exportación denegada por defecto (D03, P1, P6, B02).** Con el motor activo, se controlan las fuentes antes de su primer efecto, incluida la carga ambiental de OpenTelemetry al importar:
  - variables `OTEL_` y `LOGFIRE_` por lista de permitidos;
  - `[tool.logfire]`;
  - directorios y archivo de credenciales, comprobado por su existencia y sin leerlo;
  - atributos y detectores de recurso;
  - proveedores ajenos.

  El servicio pasa explícitamente su configuración, con métricas operativas y exportación de métricas desactivadas, y conserva la identidad del propagador global. El transporte nativo y la validación de token respetan el destino y la autorización de proyecto o credencial, que también determinan la reutilización o el rechazo. La garantía cubre el arranque controlado. Con el motor apagado no cambia nada.
- **A3 · Techo económico de la selección (D04, P3, B03).**
  - Hasta dos intentos estructurados, sin reintentos del SDK ni fallback, solo en la selección LangGraph.
  - El peor caso se calcula en tokens y con las tarifas por millón del resolvedor, sobre una base conservadora documentada por destino exacto. `gpt-4o-mini` tiene una entrada documental condicionada a la tarifa existente y a su vigencia hasta la retirada registrada el 2027-01-14. Sin base o sin tarifa, la selección se rechaza antes de llamar; hoy Anthropic carece de base, y RAG no cambia.
  - El envío y el consumo se observan en la frontera del SDK. Se distinguen no enviado, acierto local, enviado, observado, desconocido y parcialmente conocido.
  - El consumo observado no se pierde por un fallo posterior.
- **A5 (parcial) · Snapshot, procedencia y coherencia destino–modelo–tarifa (D05, P2, B01).**
  - La configuración efectiva se resuelve una vez por solicitud, reutilizando la resolución del recorrido, y se fija dentro del plazo antes del namespace y de las cachés.
  - Las entradas adaptativas guardan su procedencia, que se valida localmente.
  - En exacta se descarta un origen no utilizable si el destino actual sigue siendo utilizable. Si el destino efectivo de la estrategia está retirado o es incompatible, se devuelve el error saneado sin regenerar.
  - En la idempotencia, un replay no utilizable termina en error saneado, sin clasificar ni generar.
  - Un acierto RAG legítimo no se rechaza por el destino de selección.
  - No hay migraciones, activaciones, tarifas nuevas ni cambios de defaults.
- **A4 · Integridad y caché (P4, B04).**
  - Las infracciones se detectan antes de normalizar, también en las filas descartadas.
  - Precedencia del status: error fatal, después `needs_review` y solo después `validated`.
  - `ENGINE_VERSION` pasa a `s13-v2`. R06 se conserva resuelto.
- **A6 · Cancelación HTTP (D01, B05).**
  - Con el motor activo, `from-transcript` propaga `http.disconnect` y conserva el 499.
  - Cada escritura tiene su frontera de envío y confirmación. El par y los metadatos se confirman en memoria en `record_turn`. Compresión, observación del turno e historial SQL tienen efectos distinguibles.
  - Con el motor activo se emite un único evento terminal con el consumo observado tras resolver la ejecución y sus escrituras exteriores.
  - Prueba obligatoria Go→Python con el grafo activo. Con el motor apagado no cambia nada.
- **A7 · Lifecycle y propiedad de recursos (D01, B05).**
  - Cada operación de limpieza tiene un plazo total desde su inicio, también ante adquisición parcial. La cancelación prevalece sobre la excepción original y esta sobre el fallo de limpieza. El presupuesto es independiente de la parada del contenedor.
  - Cierres no confirmados registrados.
  - `GraphRuntime` por aplicación.
  - Alta, última salida y cierre de historial y motor SQLAlchemy se coordinan, incluso cuando entra una aplicación durante el cierre.
  - Configuración de telemetría de proceso e instrumentación por aplicación activa.
- **A8 (parcial) · Documentación residual.** La clasificación con `store=False` también cuando termina en RAG; `store` solo en OpenAI; se preserva la identidad de caché F10.
- **A9 · Documentación y conformidad.** Autorizaciones con finalidad, estado, vigencia y evidencia. Atributos por nodo con consumo observado conservado y juez omitido, ejecutado o fallido.

**Exclusiones:**
- Migración, activación o cualificación de modelos, y cambios de defaults, tarifas o `APPROVED_MODELS` (plan F10).
- F04 y F01–F09.
- Nivel 3, HITL, reanudación y retención general de checkpoints.
- Endpoints o exportadores nuevos, limpieza de Redis, cambios del esquema de la caché de completions de F10 y llamadas externas de conteo de tokens.
- La vigilancia de desconexión de `from-transcript` y la revalidación del replay con el motor apagado.
- Un gestor general de recursos.

No se reabren F10 ni los archivos de S13, y se conserva `rollback.accredited=false`.

## Capabilities

### New Capabilities

Ninguna.

### Modified Capabilities

- `estimator/langgraph-orchestration`:
  - Se reescriben como contratos completos once requisitos: selección, status, checkpoints, thread ID y caché, observabilidad, autorizaciones, cancelación, almacenamiento remoto, límites económicos, telemetría y correlación.
  - Se añaden «Exportación de telemetría denegada por defecto» y «Snapshot efectivo y destino de la selección».
- `estimator/adaptive-estimation-flow` (delta acotado, autorizado por el propietario): se reescriben seis requisitos que el contrato adaptativo ya regula.
  - «Caché sin mezcla de estrategias»: procedencia y precedencia del replay frente a F10 y `complexity-routing`.
  - «Persistencia compatible»: fronteras de confirmación y turno de sesión.
  - «Registro por estrategia»: consumo ante cancelación con el motor activo y variación declarada del logger.
  - «Identidad del motor en la caché adaptativa»: destino y límites de la identidad.
  - «Plazo único por solicitud»: lecturas previas dentro del plazo y cancelación conciliada.
  - «Delegación opcional en el motor LangGraph»: salvedades expresas con el motor activo.

  Sin estos ajustes, los deltas contradirían el contrato adaptativo. Ninguna garantía histórica se reduce; los ajustes de frases concretas se justifican en `design.md`.

## Impact

- **Código (fase de implementación):**
  - API: `estimador-cag/app/api/request_id.py` y `app/api/estimate.py`.
  - Telemetría y logs: `app/foundation/observability.py` y `app/logging_config.py`.
  - Generación: `app/foundation/llm/service.py` y `app/foundation/llm/structured.py`, con parámetros aditivos y un observador de intentos inactivo por defecto.
  - Caché e idempotencia: `app/generation/cag/exact.py` y `app/generation/rag/idempotency.py`, con campos y sobre aditivos solo con el motor activo.
  - Selección y motor: `app/generation/agentic/reference_selection.py` y `app/domain/graph/`.
  - Conductor y pipeline: `app/domain/adaptive_estimation.py` y `app/domain/pipeline.py`.
  - Composición: `app/dependencies.py` y `app/main.py`.
  - Documentación: `estimador-cag/ARCHITECTURE.md` y el comentario de `docker-compose.yml`.
  - Consumidores de pruebas que dependen de los globales actuales.
- **Contratos:** sin cambios en REST, SSE, Go ni React, y sin endpoints nuevos. Las fronteras de capas no cambian.
- **Comportamiento con LangGraph apagado:** idéntico al actual. La única excepción declarada es que la salida del logger operativo deja de descartar campos seguros ya emitidos. Las claves de caché históricas no cambian.
- **Trazabilidad:** A1–A9, D01–D06, P1–P6, B01–B06, C01–C05, R01–R10, O01–O06, N01–N04, V01–V06, G01 y AC01–AC23 se relacionan en `design.md` y `tasks.md`. Los AC01–AC23 de este cambio son distintos de los AC01–AC15 históricos de S13.
