# Proposal

## Why

El pipeline RAG de las Sesiones 9–11 recupera una vez con una consulta global y genera una `Estimate` fundamentada, pero **ningún
flujo que React use hoy lo ejecuta**: la aplicación principal estima por `POST /api/v1/sessions/{id}/estimate` (y, sin uso en React,
`POST /api/v1/estimate[/stream]`), flujos de generación directa con ejemplos CAG y sin recuperación (`design.md`, §Call graph).
Una transcripción que mezcla piezas independientes (backend de negocio, ERP, app móvil, analítica) necesita buscar presupuestos
históricos por separado para cada componente, costear cada uno y consolidar. La Sesión 12 añade una capa de decisión —un agente
construido a mano, sin frameworks— y la **conecta al flujo principal por delegación interna en Python**, de modo que el router
selecciona RAG o agente sin tocar Go ni React.

## What Changes

- **Conductor adaptativo común** (`domain/`): clasifica la solicitud, ejecuta la estrategia `rag` (pipeline S9–S11 intacto) o
  `agent` (bucle S12) y devuelve una `Estimate` con evidencia. Lo consumen tres puntos de entrada Python existentes:
  `POST /v1/estimate/from-transcript` (nativo), `EstimationPipeline.run` (`/api/v1/estimate` y `/stream`) y
  `SessionEstimationService.draft` (`/api/v1/sessions/{id}/estimate`, el flujo de React).
- **Proyección determinista `Estimate → EstimationResult`** para los dos flujos que Go valida (horas ↔ EUR/semanas con
  parámetros configurables), con parámetros obligatorios y sin valor implícito (tarifa, FTE, horas por semana). Las estimaciones incompletas (algún
  componente sin referencias) usan la abstención vigente (`out_of_scope`), porque React mostraría un subtotal como coste total;
  no se añaden campos a `EstimationResult`.
- **Elegibilidad declarada y activación explícita**: el conductor solo actúa sobre entradas compatibles con el contrato RAG y se
  activa con un interruptor de despliegue (`adaptive_estimation_enabled`, apagado por defecto) que **no selecciona estrategia**.
  Fuera de ello rige el camino CAG actual, registrado como `strategy=legacy_cag`.
- **Complexity Router**: clasificador ligero (`gpt-5-mini` candidato) que extrae rasgos + regla determinista en Python (hipótesis
  inicial a validar con casos etiquetados). Sin selector manual ni parámetro público.
- **Agent Loop manual** sobre la Responses API (`previous_response_id`, tool calls secuenciales, `function_call_output` por
  `call_id`), con límites por llamada y acumulados, presupuesto económico verificable y terminación autónoma.
- **Tools** `search_budgets` (envuelve el retrieval híbrido + reranking vigente) y `calculate_estimate` (determinista, mediana +
  15 %, en horas), con **ledger por ejecución** (id/horas canónicas, pertenencia al componente, duplicados). `validate_estimate`
  se aplaza como tool; la validación obligatoria es del conductor.
- **Controles S9–S11 conservados** y probados con pruebas de compatibilidad reales (no por desigualdad matemática).
- **Costes**: `ModelPrice` admite `cached_input` (aditivo); tarifas de `gpt-5` y `gpt-5-mini` verificadas; ambos modelos figuran
  como *Deprecated* (sin sustitución silenciosa; disponibilidad como precondición de las pruebas reales).
- **Privacidad**: `store=True` (necesario para `previous_response_id`) restringido a datos académicos o sintéticos autorizados;
  alternativa sin estado documentada, no implementada.
- **Traza interna y arnés** `scripts/run_agent_s12.py` que devuelve estimación y traza completa.

## Capabilities

### New Capabilities
- `estimator/adaptive-estimation-flow`: conductor común, elegibilidad, puntos de delegación, proyección, parcialidad y abstención,
  caché, persistencia, SSE, errores y cancelación.
- `estimator/complexity-routing`: clasificación por solicitud, regla determinista y política ante fallos.
- `estimator/estimation-agent`: bucle, límites y presupuesto, privacidad, traza y controles de calidad.
- `estimator/agent-tools`: contratos de las tools, fórmula determinista, ledger y precisión de filtros.

### Modified Capabilities
- `estimator/task-model-configuration`: parámetros del conductor, clasificador, agente, presupuesto y tarifas.

## Impact

- `estimador-cag/`: `domain/adaptive_estimation.py` (conductor), `domain/estimate_projection.py`, cambios acotados en
  `domain/pipeline.py`, `domain/session_estimation.py`, `api/estimate.py`, `dependencies.py`, `config.py`;
  `generation/agentic/` (bucle, tools, clasificador, esquemas); `foundation/llm/responses.py`; `scripts/run_agent_s12.py`.
- **Sin cambios en Go ni en React.** Go valida `EstimationResult` solo por los campos que conoce (los extras pasan) y no se altera
  ninguna ruta, schema ni error público. Las adaptaciones de Go/React que se descartan, con su justificación, están en `design.md`.
- Sin dependencias nuevas ni migraciones de base de datos.
- Fuera de alcance: autenticación, multiproveedor general, nuevas rutas Go, rediseño del frontend, cambio de umbrales de S11,
  llamadas facturables durante la planificación.

## Alcance final (decisión del propietario, 2026-12-03)

El cambio se cierra con el ejercicio académico y las adaptaciones de integración aprobadas. Las tareas 1.4, 10.4, 10.5 y 10.6 se trasladan, sin acreditarse, a features independientes del `ROADMAP.md`
(F01, F06, F03 y F02); 10.3 se reduce a una única demostración académica real; las campañas 10C y 10D se cancelan en este alcance. El FAIL semántico de 1.4 se conserva.
