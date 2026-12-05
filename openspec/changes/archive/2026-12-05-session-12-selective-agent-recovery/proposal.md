# Proposal

## Why

El estimador determinista por tarea (`TaskHoursEstimator`, Sesión 10) deja una tarea sin horas (`has_match=false`) cuando ningún vecino `historical_task` queda bajo el umbral de distancia. La academia (`session_12_live`, SHA `4489a73`) añade un patrón de **recuperación selectiva**: tras la pasada determinista, un agente acotado reformula la consulta solo para esas tareas y deriva sus horas con la misma aritmética. El repositorio ya dispone de las primitivas (cliente Responses, `ReferenceLedger`, `AgentTrace`, `AgentLimits`, `StatefulAuthorization`), pero no de este flujo. Este cambio incorpora **únicamente ese patrón**, con las garantías de verificabilidad que la versión académica no tiene (el LLM aporta allí horas y distancias).

## What Changes

- **Conductor de recuperación selectiva** en Python (`domain/`): ejecuta `TaskHoursEstimator.estimate_all`, selecciona las tareas con `has_match=false`, lanza el Recovery Agent solo con ellas y consolida de forma determinista. Sin candidatas devuelve el resultado intacto y no llama al agente.
- **Recovery Agent** acotado sobre la Responses API con strict function calling y dos tools: búsqueda de referencias `historical_task` por tarea y `derive_task_hours`.
- **`derive_task_hours` verificable**: el LLM solo identifica la tarea y elige `source_id`; Python resuelve horas y distancias canónicas contra el ledger de la ejecución y calcula con `weighted_consensus` (única primitiva de cálculo).
- **Consolidación segura**: se conservan identidad, número y orden de las tareas; las tareas ya fundamentadas no se tocan; una recuperación no satisfactoria o una ejecución fuera de límites no sustituye el resultado inicial.
- **Evidencia interna y traza** por ejecución (tareas seleccionadas, acciones, observaciones, referencias, causa de terminación). Sin campos públicos nuevos.
- **Arnés académico aislado** (`scripts/`) con la transcripción MERIDIANO (procedencia y SHA-256 registrados), que permite verificaciones offline y una demostración real con compuertas de autorización (se ejecutó dos veces en el cierre; ver `verification.md`). Las pruebas automáticas no realizan llamadas facturables.

No cambia ningún endpoint, ni Go, ni React, ni el conductor adaptativo, ni el agente de componentes, ni umbrales ni el corpus. `ADAPTIVE_ESTIMATION_ENABLED` permanece apagado por defecto.

## Capabilities

### New Capabilities
- `estimator/selective-task-recovery`: selección de tareas no fundamentadas, recuperación agéntica acotada sobre `historical_task`, derivación determinista verificable de horas, consolidación segura, trazabilidad y arnés académico offline.

### Modified Capabilities
<!-- Ninguna: los requisitos de estimation-agent, agent-tools y adaptive-estimation-flow no cambian. -->

## Impact

- **Código nuevo** (`estimador-cag/`): `app/domain/task_recovery.py` (conductor), `app/generation/agentic/task_recovery_agent.py` y `task_recovery_tools.py` (bucle y tools), un buscador `historical_task` en `app/domain/`, prompt versionado en `app/foundation/prompts/`, `scripts/run_task_recovery_s12.py`, fixtures (transcripción, procedencia y escenarios) en `estimador-cag/data/task_recovery/`, pruebas bajo `tests/`.
- **Código existente**: solo cambios aditivos mínimos y justificados (p. ej. `Settings` si hiciera falta un límite propio). No se modifica `EstimationAgent`, `ToolDispatcher`, `ReferenceLedger`, `weighted_consensus` ni `TaskHoursEstimator`.
- **Sin** dependencias nuevas, endpoints, cambios en Go/React, ni ampliación del corpus. Las pruebas usan fakes; la demostración real (AC13) se ejecutó dos veces con autorización expresa del propietario (STOP-03/STOP-04) y **no logró una recuperación efectiva aceptada**; el cambio se cierra como capacidad académica experimental con limitaciones conocidas (AI-07, ver `verification.md`).
