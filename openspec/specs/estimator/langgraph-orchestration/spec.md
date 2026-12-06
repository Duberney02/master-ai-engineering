# estimator/langgraph-orchestration Specification

## Purpose
Orquestar de forma secuencial y opcional la estimación compleja con LangGraph (cinco nodos, estado tipado, checkpoints en PostgreSQL y observabilidad con Logfire), coexistiendo con el agente manual de S12, con activación deshabilitada por defecto, privacidad por minimización y saneamiento, `store=False` explícito, límites técnicos y sin cambios en los contratos REST/SSE. Alcance académico: el nivel 3 (ramas condicionales, revisión humana, reanudación) queda fuera.

## Requirements

### Requirement: Grafo secuencial de cinco nodos
El sistema SHALL ofrecer en `estimador-cag/app/domain/graph/` (`state.py`, `nodes.py`, `build.py`, `__init__.py`) un `StateGraph` compilado con exactamente cinco nodos en este orden: `extract_requirements`, `classify_components`, `search_budgets`, `generate_estimate` y `validate_and_consolidate`, construido con `add_node` y `add_edge` (`START → … → END`) y compilado con el checkpointer inyectado. SHALL invocarse con `await graph.ainvoke(...)`. SHALL NOT encapsular `EstimationAgent.run()` en un nodo ni usar `add_conditional_edges`, `flag_for_review`, fan-out o paralelismo. El dominio SHALL NOT importar `app.main` ni `app.dependencies`, y `test_layer_dependencies.py` SHALL NOT recibir excepciones nuevas.

#### Scenario: Topología
- **WHEN** se compila el grafo con un checkpointer en memoria
- **THEN** sus nodos son exactamente los cinco indicados y sus aristas forman la cadena secuencial.

### Requirement: Estado tipado y reducers acumuladores
`EstimationState` SHALL ser un `TypedDict` con al menos `transcript`, `requirements`, `components`, `budget_matches`, `estimate`, `status` y `errors`; `budget_matches` SHALL ser `Annotated[list[BudgetMatch], operator.add]` y `errors` `Annotated[list[str], operator.add]`. `status` SHALL ser `Literal["validated","needs_review"]` y SHALL ser interno. El estado SHALL contener solo datos serializables, destilados y mínimos, y SHALL NOT contener clientes, conexiones, sesiones de base de datos, el dispatcher, respuestas crudas del proveedor ni embeddings.

#### Scenario: Estado serializable
- **WHEN** se persiste el estado final
- **THEN** es serializable y no contiene objetos de infraestructura ni embeddings.

### Requirement: Nodos puros con dependencias inyectadas
Cada nodo SHALL recibir el estado sin mutarlo, devolver solo los campos modificados (y únicamente elementos nuevos para los reducers), recibir sus dependencias por inyección, no compartir estado mutable entre ejecuciones y ser comprobable con fakes. `search_budgets` SHALL recorrer los componentes secuencialmente.

#### Scenario: Sin mutación
- **WHEN** se ejecuta un nodo con un estado de entrada
- **THEN** el estado de entrada no cambia y el resultado contiene solo los campos modificados.

### Requirement: Extracción estructurada única
El motor SHALL reutilizar `ComplexityRouter.classify()` y su `ComponentManifest` y SHALL NOT realizar llamadas adicionales al LLM para extraer requisitos o clasificar componentes. `extract_requirements` y `classify_components` SHALL materializar y validar las partes correspondientes de la clasificación entregada por el conductor mediante el contexto de ejecución, sin regenerar ni sustituir el manifiesto. La clasificación real SHALL registrarse como etapa diferenciada y los dos nodos SHALL NOT presentarse como llamadas LLM independientes.

#### Scenario: Una sola extracción
- **WHEN** se ejecuta una estimación con LangGraph
- **THEN** el clasificador se invoca una vez y los nodos no realizan llamadas LLM de extracción.

### Requirement: Recuperación secuencial verificable
`search_budgets` SHALL usar `BudgetReferenceSearcher.search()` sobre `budget_component` por componente, sin mezclar `historical_task`, con el retrieval híbrido, reranking, filtros, umbrales y configuración efectiva existentes, registrando los resultados en un `ReferenceLedger` por ejecución.

#### Scenario: Granularidad
- **WHEN** se recupera evidencia
- **THEN** solo se consultan fragmentos `budget_component` y se conservan las reglas de duplicados, alias históricos y horas canónicas del ledger.

### Requirement: Selección de evidencia y cálculo determinista
`generate_estimate` SHALL pedir al modelo una salida estructurada con IDs de referencias por componente, SHALL verificarla con `ReferenceLedger.verify_request()` y SHALL descartar referencias inexistentes o no asociadas. Las horas, medianas, contingencia, conversiones y totales SHALL calcularse solo con `estimate_calculator.calculate()` y el ensamblado compartido; el modelo SHALL NOT aportar cifras. SHALL NOT seleccionarse indiscriminadamente todo lo recuperado ni fabricarse `AgentRunResult`, trazas o evidencia ficticia. No SHALL existir una tool `validate_estimate`.

#### Scenario: Cifras inventadas
- **WHEN** el modelo devuelve horas o IDs que no coinciden con el ledger
- **THEN** se descartan, se registran en `errors` y el estado final es `needs_review` o un error saneado de integridad, nunca una estimación aparentemente válida.

### Requirement: Controles de calidad y status interno
`validate_and_consolidate` SHALL ejecutar `review_assembled()` y los controles S11 y SHALL fijar `status`: `validated` con estimación completa y controles satisfactorios; `needs_review` con estimación incompleta, abstención o degradación; un error fatal de proveedor, persistencia o integridad SHALL producir un error saneado conforme a los contratos vigentes. `validated` SHALL NOT equivaler a certificación semántica.

#### Scenario: Estimación parcial
- **WHEN** algún componente queda sin evidencia
- **THEN** el estado es `needs_review` y la `Estimate` conserva sus campos sin ampliar el contrato HTTP.

### Requirement: Checkpoints en PostgreSQL
El motor SHALL usar `AsyncPostgresSaver` con `AsyncConnectionPool` de Psycopg sobre el PostgreSQL de IA (`DATABASE_URL`, adaptando `postgresql+asyncpg://` a un DSN de Psycopg sin exponer credenciales), con `autocommit=True`, `row_factory=dict_row`, prepared statements compatibles, apertura explícita del pool, `await checkpointer.setup()` idempotente y cierre seguro en el `shutdown` y ante fallos de inicialización, con un pool de una a dos conexiones. El grafo SHALL compilarse en el `lifespan` y conservarse en `app.state` solo con la capacidad activa y la configuración válida; apagada, SHALL NOT existir ningún recurso LangGraph y los caminos sin `DATABASE_URL` SHALL funcionar. SHALL NOT haber reanudación automática, endpoints públicos de checkpoints ni reintentos.

#### Scenario: Ciclo de vida
- **WHEN** arranca y se detiene la aplicación con la capacidad activa
- **THEN** el pool se abre, el esquema se inicializa de forma idempotente y el pool se cierra incluso si falla `setup()`.

### Requirement: Thread ID independiente y caché con identidad de motor
Cada ejecución efectiva SHALL usar `config={"configurable":{"thread_id": <UUID nuevo>}}`; SHALL NOT reutilizarse session ID, idempotency key ni request ID, ni crearse un thread por un acierto de caché. Los reducers SHALL NOT acumular entre ejecuciones. El espacio de nombres de caché SHALL incluir la identidad y versión del motor, y con la capacidad apagada el comportamiento de caché histórico SHALL conservarse.

#### Scenario: Aislamiento
- **WHEN** dos ejecuciones se completan
- **THEN** tienen threads distintos, estados recuperables independientes y sin elementos duplicados por reducers.

### Requirement: Observabilidad Logfire sin contenido sensible
Logfire SHALL complementar a Structlog. SHALL emitirse exactamente un span explícito por nodo ejecutado con atributos acotados (thread ID, request ID, nodo, duración, número de componentes y de referencias, estado de validación, modelo y consumo cuando existan). SHALL NOT registrarse transcripciones, nombres de clientes, prompts, respuestas crudas, cuerpos HTTP, encabezados sensibles, parámetros SQL ni secretos, tampoco por las instrumentaciones automáticas (`instrument_fastapi`, `instrument_asyncpg`, `instrument_httpx`, `instrument_psycopg`). `LOGFIRE_TOKEN` SHALL figurar sin valor real. Las pruebas SHALL usar exportadores locales; la exportación real SHALL permanecer sin autorizar hasta una decisión expresa.

#### Scenario: Cinco spans
- **WHEN** se ejecuta el grafo con un exportador de prueba
- **THEN** se capturan exactamente cinco spans de nodo y ninguno contiene contenido de la transcripción.

### Requirement: Autorizaciones separadas y activación controlada
`LANGGRAPH_ORCHESTRATION_ENABLED` SHALL ser `false` por defecto y SHALL NOT seleccionar `rag` o `agent`. Las autorizaciones de almacenamiento local de checkpoints, almacenamiento remoto del proveedor, telemetría a Logfire y consumo económico SHALL tratarse por separado. La capacidad SHALL limitarse a contextos académicos o sintéticos autorizados. SHALL documentarse el contenido persistido, su ciclo de vida, la retención académica y que borrar un campo del estado actual no elimina sus valores de checkpoints anteriores.

#### Scenario: Apagado
- **WHEN** el interruptor está apagado
- **THEN** el comportamiento es idéntico al de Session 12 y no se inicializa pool, grafo ni Logfire.

### Requirement: Cancelación y errores
Una cancelación SHALL propagarse sin confirmar un resultado parcial en el historial de negocio; los checkpoints técnicos pueden conservarse como diagnóstico. Los errores de proveedor, persistencia o integridad SHALL ser `AdaptiveEstimationError` saneados sin fallback a otro motor.

#### Scenario: Cancelación
- **WHEN** la solicitud se cancela durante el grafo
- **THEN** no se persiste resultado de negocio y se propaga la cancelación.

### Requirement: Límites técnicos de la ejecución
El motor SHALL aplicar los mismos techos técnicos que el bucle manual: no más búsquedas que `AGENT_MAX_TOOL_CALLS` (una por componente), y un consumo de la selección que no supere `AGENT_MAX_TOTAL_TOKENS` ni `AGENT_MAX_COST_USD`; superarlos SHALL producir un error saneado (`graph_search_limit_exceeded`, `graph_budget_limit_exceeded`) sin estimación. Estos techos SHALL NOT interpretarse como autorización de gasto. El plazo único de la solicitud SHALL seguir envolviendo la ejecución completa.

#### Scenario: Techo de búsquedas
- **WHEN** el manifiesto tiene más componentes que `AGENT_MAX_TOOL_CALLS`
- **THEN** no se ejecuta ninguna búsqueda y la solicitud falla con un error saneado.

### Requirement: Almacenamiento remoto del proveedor desactivado de forma explícita
Cada llamada a OpenAI del motor LangGraph (clasificación, selección de referencias y juez) SHALL enviar `store=False` de forma explícita en el payload efectivo del SDK; la ausencia del parámetro SHALL NOT considerarse suficiente, porque el valor por defecto documentado difiere entre la referencia de Chat Completions y la guía de migración. El envío SHALL localizarse en el camino del motor (envoltorio `without_provider_storage` y router construido con él solo con el interruptor activo): el payload del agente manual de S12 (`store=True` autorizado aparte), de los demás flujos y de los demás proveedores SHALL NOT cambiar. Los motores SHALL NOT usar la Responses API ni `previous_response_id`. La persistencia local de checkpoints SHALL NOT exigir almacenamiento remoto, y exigir `ADAPTIVE_STATEFUL_DATA_CONTEXT` para activar el motor SHALL ser una condición de gobernanza académica. La documentación SHALL indicar que `store=False` NO equivale a Zero Data Retention y no elimina necesariamente los registros de monitorización de abuso del proveedor.

#### Scenario: Payload efectivo
- **WHEN** el motor ejecuta clasificación, selección o juez con OpenAI
- **THEN** el payload enviado al SDK contiene `store=False` y las llamadas sin el envoltorio no contienen el parámetro.

### Requirement: Límites económicos antes y después de la llamada
Antes de la llamada de selección, el motor SHALL calcular el peor caso de todos los intentos (tamaño de entrada estimado y techo de salida) con la tarifa configurada y SHALL rechazar la ejecución sin llamar al proveedor si lo supera `AGENT_MAX_COST_USD` o `AGENT_MAX_TOTAL_TOKENS`, o si la tarifa es desconocida. Después, SHALL sumar el consumo medido de todas las completions (reintentos incluidos) y SHALL rechazar un consumo que supere los techos o que no pueda medirse. Estos techos acotan la etapa de selección; el presupuesto total de la campaña (clasificación, embeddings, juez) SHALL ser un tope del operador, controlado con el consumo por etapa.

#### Scenario: Peor caso previo
- **WHEN** el peor caso supera el techo de coste
- **THEN** no se realiza ninguna llamada facturable y se devuelve un error saneado.

### Requirement: Redacción de excepciones en la telemetría
Antes de que cualquier exportador vea un span, SHALL eliminarse el mensaje, la traza y la descripción de estado de las excepciones registradas (conservando solo su tipo), incluidas las de las instrumentaciones automáticas (un error de PostgreSQL puede citar un parámetro SQL). Los spans de nodo SHALL NOT registrar la excepción, solo su tipo o su `kind` saneado. Un `LOGFIRE_TOKEN` en el entorno SHALL NOT habilitar la exportación sin `LOGFIRE_EXPORT_ENABLED=true`, y el Compose SHALL NOT redeclarar el token.

#### Scenario: Error con parámetro sensible
- **WHEN** una sentencia SQL instrumentada falla citando un parámetro
- **THEN** ningún atributo, evento ni descripción de estado exportados lo contiene.

### Requirement: Correlación de la traza con la petición
Cada ejecución efectiva del grafo SHALL producir un único span `graph.run` abierto durante todo `await ainvoke`, del que cuelgan (por `parent span id`) exactamente los cinco spans explícitos de nodo, y SHALL descender del span HTTP de la petición, de modo que HTTP, `graph.run` y los cinco nodos compartan el mismo Trace ID. La instrumentación de FastAPI y la configuración de Logfire SHALL realizarse al crear la aplicación (antes de construir la pila de middleware) y solo con la capacidad activa; el ciclo de vida de los recursos asíncronos (pool, grafo) SHALL permanecer en el `lifespan`, y la configuración SHALL ser idempotente (sin instrumentación duplicada). Un acierto de caché SHALL NOT crear `graph.run` ni hilo. Dos solicitudes independientes SHALL NOT mezclar trazas, thread IDs ni contextos. `graph.run` SHALL cumplir la redacción de excepciones y la propagación de errores y cancelaciones existentes. Los spans automáticos (HTTP, PostgreSQL, HTTPX) SHALL NOT contarse como spans de nodo.

#### Scenario: Traza de una petición completa
- **WHEN** una petición completa atraviesa el endpoint con el motor activo
- **THEN** existen el span HTTP, un `graph.run` descendiente suyo y cinco spans de nodo hijos de `graph.run`, todos con el mismo Trace ID, comprobado con los identificadores reales de span.

### Requirement: Telemetría sin datos de la petición
La instrumentación de FastAPI SHALL registrar un `request_attributes_mapper` restrictivo que descarte los argumentos validados del endpoint y los errores de validación (`fastapi.arguments.values` y `.errors`) sin mutar las estructuras recibidas, y SHALL mantener deshabilitada la captura de cabeceras. Antes de cualquier exportador, SHALL eliminarse la cadena de consulta y el fragmento de los atributos de URL y del mensaje de los spans HTTP. Ningún span, evento, estado, recurso ni carga OTLP serializada SHALL contener la transcripción, el cuerpo de la petición (válida o inválida), cabeceras o credenciales, parámetros de consulta, prompts, respuestas del proveedor, texto de referencias, parámetros SQL ni mensajes de excepción. SHALL conservarse la información segura necesaria para correlacionar (método, ruta, estado, duración, request ID, thread ID). Esta propiedad SHALL comprobarse con valores canario sintéticos sobre la aplicación real, buscándolos en todos los spans y en el payload OTLP, y la prueba SHALL fallar con la implementación que exportó el cuerpo de la petición.

#### Scenario: Petición con canarios
- **WHEN** la aplicación real atiende peticiones con canarios en cuerpo, cabeceras, consulta, prompts, referencias, SQL y excepciones
- **THEN** ningún canario aparece en los spans finalizados ni en la carga OTLP, y el span HTTP conserva método, ruta y estado.
