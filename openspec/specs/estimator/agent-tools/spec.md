# agent-tools Specification

## Purpose
Definir las herramientas que el agente puede invocar —recuperación de presupuestos históricos y cálculo determinista— y sus garantías contra importes inventados.

## Requirements

### Requirement: Definición plana y estricta de las tools
Cada tool SHALL declararse con el formato plano de la Responses API (`type`, `name`, `description`, `parameters`) y `strict: true`, con `additionalProperties: false` y todas las propiedades en `required` (los argumentos opcionales se expresan como `["<tipo>", "null"]`). Nombres, descripciones y parámetros SHALL estar en inglés.

#### Scenario: Esquema válido en modo estricto
- **WHEN** se inspeccionan los esquemas de `search_budgets` y `calculate_estimate`
- **THEN** ambos cumplen las reglas del modo estricto y declaran `strict: true`.

### Requirement: search_budgets reutiliza el retrieval existente
`search_budgets(query, component_name, component_type, date_range, sectors)` SHALL exigir `query` y aceptar el resto como opcionales anulables. SHALL recuperar mediante el mismo `ChunkRetriever` que el RAG, con el modo de búsqueda y el reranking efectivos en runtime (`RuntimeRetrievalConfig`, misma precedencia que las demás rutas), mediante un adaptador en `domain/` que SHALL NOT importarse desde `generation/agentic`, y SHALL NOT implementar un pipeline de recuperación paralelo. Solo se busca `chunk_type=budget_component`; los chunks `historical_task` SHALL NOT mezclarse con componentes completos. `AGENT_SEARCH_TOP_K` limita las referencias devueltas (con reranking se fija `rerank_top_n` igual a `top_k` solo en esa búsqueda) y `AGENT_SEARCH_DISTANCE_THRESHOLD` es una distancia coseno que el recuperador aplica solo a la rama vectorial: la distancia y la puntuación del reranker SHALL informarse por separado y SHALL NOT confundirse; ambos parámetros son provisionales hasta la evaluación semántica (tarea 1.4) y SHALL NOT modificar los valores por defecto históricos del RAG. Las referencias sin horas utilizables SHALL excluirse y contarse. La precisión de cada argumento SHALL documentarse y respetarse: `query` es semántica y léxica; `component_type` es una **pista semántica** cerrada (`backend`, `integration`, `mobile`, `analytics`, `frontend`, `infrastructure`, `other`) que enriquece la consulta y SHALL NOT presentarse ni aplicarse como filtro exacto; `date_range` se traduce a `project_year_min`/`project_year_max` con **precisión anual**; `sectors` es un filtro exacto sobre `client_sector`; `chunk_types` es fijo por diseño y su elección está sujeta a la cobertura verificada del corpus. `component_name` asocia los resultados al componente en el registro de evidencia.

#### Scenario: Reutilización
- **WHEN** el agente invoca `search_budgets`
- **THEN** la recuperación pasa por el mismo `ChunkRetriever` que el RAG, con el modo híbrido y el reranking efectivos, y devuelve chunks con `id`, `budget_id`, `sector`, `estimated_hours` y `distance`.

#### Scenario: Rango de fechas con precisión anual
- **WHEN** `date_range` es `{"from": "2022-03-01", "to": "2024-12-31"}`
- **THEN** el filtro aplicado es `project_year_min=2022` y `project_year_max=2024`, y la observación indica la precisión anual.

#### Scenario: Pista semántica
- **WHEN** `component_type` es `mobile`
- **THEN** no se añade ningún predicado SQL por tipo de componente.

#### Scenario: Consulta vacía
- **WHEN** `query` está vacío o solo contiene espacios
- **THEN** la tool devuelve una observación de error de validación y no recupera.

#### Scenario: Sin resultados
- **WHEN** la recuperación no supera el umbral
- **THEN** la observación indica cero elementos y nunca se completa con referencias sintéticas.

### Requirement: Cobertura del corpus verificada sin fabricar referencias
Antes de fijar el `chunk_type` de `search_budgets`, la verificación SHALL medir, con consultas de solo lectura sin embeddings ni llamadas facturables, la cobertura de backend, SAP/ERP, móvil y analítica en el corpus indexado y documentar el resultado. Los componentes sin cobertura SHALL quedar `unbudgeted`. El stub de `reference_retrieval.py` SHALL usarse solo en el arnés offline y SHALL NOT alimentar estimaciones reales.

#### Scenario: Componente sin cobertura
- **WHEN** no existe ninguna referencia para SAP
- **THEN** SAP se reporta `unbudgeted` y no se incorporan referencias de otro componente ni del stub.

### Requirement: Registro de evidencia por ejecución
Cada ejecución del agente SHALL mantener un registro (ledger) inmutable con, por chunk devuelto por `search_budgets`: id, `document_id`, `budget_id`, **horas canónicas** (metadato `estimated_hours` o la cifra «Estimated hours: N» del texto), contenido, la llamada y el componente de origen. El registro SHALL NOT compartirse entre ejecuciones concurrentes, SHALL NOT requerir persistencia externa y SHALL NOT interpretarse como prueba de relevancia semántica: solo acredita que la referencia se recuperó en esa ejecución. Las referencias sin horas utilizables SHALL NOT registrarse.

#### Scenario: Aislamiento
- **WHEN** dos ejecuciones del agente se solapan
- **THEN** cada una solo ve y valida contra su propio registro.

#### Scenario: Referencia de otra ejecución
- **WHEN** un `source_id` pertenece a una ejecución anterior
- **THEN** la tool lo rechaza como desconocido.

### Requirement: calculate_estimate determinista
`calculate_estimate(components)` SHALL recibir una lista de componentes con `name`, `reference_amounts` (horas-ingeniero) y `source_ids` (ids de chunk, mismo orden y longitud) y SHALL devolver `components` (`name`, `reference_count`, `median_hours`, `estimated_hours`, `unbudgeted`, `source_ids`), `total_hours` (subtotal conocido; nulo, nunca cero, si ningún componente tiene referencias), `complete` (verdadero solo si todos los componentes solicitados están presupuestados), `unbudgeted_components`, `contingency_factor` y `summary`, que SHALL distinguir el subtotal conocido de la estimación completa. La contingencia SHALL aplicarse una sola vez, a la mediana de cada componente; el total SHALL ser la suma de los componentes ya redondeados. El redondeo SHALL usar aritmética decimal con un decimal y `ROUND_HALF_UP`. SHALL conservar todos los componentes solicitados en el orden recibido. SHALL ser una función pura de Python, sin LLM, reloj ni aleatoriedad. El importe central de un componente SHALL ser la mediana de sus referencias, incrementada con una contingencia fija e igual para todos (`CONTINGENCY_FACTOR=0.15`), redondeada a un decimal. Un componente sin referencias SHALL marcarse `unbudgeted=true` con `estimated_hours` nulo, SHALL NOT sumarse al total como cero y SHALL NOT inventarse un valor; cero horas presupuestadas no equivale a cero esfuerzo.

#### Scenario: Cálculo reproducible
- **WHEN** se invoca dos veces con `[940, 1150]`
- **THEN** ambas devuelven `1201.8` horas (mediana 1045 × 1,15).

#### Scenario: Componente sin referencias
- **WHEN** un componente llega con listas vacías
- **THEN** su `estimated_hours` es nulo, `unbudgeted` es `true` y el total no lo incluye.

#### Scenario: Una sola referencia
- **WHEN** un componente tiene una referencia de 780
- **THEN** su importe es `897.0`.

### Requirement: Importes verificables contra el registro
`calculate_estimate` SHALL rechazar con una observación de error legible por el modelo, y sin ejecutar el cálculo, cualquier componente que incumpla alguna regla: igual longitud de `reference_amounts` y `source_ids`; cada `source_id` presente en el registro de esta ejecución; importe igual a las horas canónicas; chunk devuelto por una búsqueda asociada a ese componente; sin duplicados dentro del componente ni el mismo chunk en dos componentes; importes finitos y mayores que 0; nombres de componente únicos; chunks distintos que representan el mismo componente histórico (mismo presupuesto y mismo nombre de componente) cuentan como una sola referencia y SHALL NOT aumentar su peso. Una referencia con 0 horas SHALL NOT contar como horas utilizables: un componente sin ninguna referencia con horas mayores que 0 SHALL ser `unbudgeted`. El cálculo SHALL usar siempre las horas canónicas del registro, nunca las escritas por el modelo.

#### Scenario: Importe inventado
- **WHEN** el modelo envía `reference_amounts=[999]` con un `source_id` cuyo chunk registra 940 h
- **THEN** la tool devuelve un error de importe no verificado y el total no se calcula.

#### Scenario: Id desconocido
- **WHEN** un `source_id` no aparece en el registro
- **THEN** la tool devuelve un error y no calcula.

#### Scenario: Pertenencia al componente
- **WHEN** un componente cita un chunk recuperado para otro componente
- **THEN** la tool lo rechaza.

#### Scenario: Mismo componente histórico en dos chunks
- **WHEN** dos chunks del mismo presupuesto describen el mismo componente histórico
- **THEN** solo el primero se registra y citar el segundo se rechaza señalando al primero.

#### Scenario: Doble conteo
- **WHEN** el mismo `source_id` aparece en dos componentes o dos veces en uno
- **THEN** la tool lo rechaza.

### Requirement: Compatibilidad de unidades y monedas
Los importes de referencia SHALL expresarse en horas-ingeniero, la única magnitud que el corpus registra (`estimated_hours`); el corpus SHALL NOT tratarse como monetario. La conversión a jornadas SHALL usar `HOURS_PER_DAY` (8) del gate de S11 y SHALL realizarse en el conductor, no en la tool. Mientras el corpus no registre moneda, SHALL NOT existir conversión monetaria.

#### Scenario: Conversión a jornadas
- **WHEN** el cálculo devuelve 1201.8 horas
- **THEN** la `Estimate` expresa `150.2` jornadas (redondeo a un decimal).

### Requirement: Validación fuera del control del LLM
`validate_estimate` NO es una tool del agente en este cambio. Las validaciones obligatorias (ids citados presentes en el registro, coherencia, informe de citas por línea y gate de alucinaciones con ancla numérica) SHALL ejecutarse en el conductor sobre la `Estimate` ensamblada, independientemente de lo que el modelo afirme.

#### Scenario: Estimación sin validar por el modelo
- **WHEN** el modelo finaliza sin haber pedido ninguna validación
- **THEN** el conductor valida igualmente la `Estimate` antes de devolverla.

### Requirement: Dispatcher autorizado
El bucle SHALL ejecutar solo las tools registradas, validar sus argumentos contra su esquema antes de ejecutarlas y convertir un nombre desconocido, JSON inválido o argumentos inválidos en una observación de error devuelta al modelo (con el mismo `call_id`), sin lanzar excepciones que rompan el bucle. El dispatcher SHALL resolver las tools solo mediante una lista cerrada, devolver un resultado estructurado y serializable que conserve el `call_id`, clasificar los errores (`unknown_tool`, `invalid_json`, `invalid_arguments`, `unknown_component` (nombre fuera del manifiesto, si hay uno), `unverified_references`, `search_unavailable` —reintentable—, `internal`), no exponer valores enviados, trazas, SQL ni detalles del proveedor, y dejar propagar la cancelación. SHALL NOT contener el bucle del agente, reintentos ni presupuesto.

#### Scenario: Tool desconocida
- **WHEN** el modelo emite un `function_call` con un nombre no registrado
- **THEN** se devuelve un `function_call_output` de error con el mismo `call_id` y se cuenta como tool call.

### Requirement: Filtro sectorial validado y recuperación acotada
La tool `search_budgets` SHALL validar en Python cada sector recibido contra los sectores que existen en el corpus de presupuestos (lectura SQL de los valores distintos, sin llamadas LLM, leída una vez por ejecución y acotada a 50 valores). Un valor desconocido SHALL devolver el error recuperable y saneado `unknown_sector`, sin ejecutar ninguna búsqueda, sin repetir los valores enviados, con la lista acotada de sectores válidos, y SHALL NOT tratarse como ausencia de evidencia ni incluir lenguaje de abstención. SHALL resolver un valor solo si coincide exactamente o difiere de un único sector válido únicamente por mayúsculas y espacios; SHALL NOT aplicarse ninguna otra correspondencia (por ejemplo `Fintech` frente a `finance`). Si un filtro sectorial elegido por el propio modelo devuelve cero referencias, el dispatcher SHALL ejecutar, desde Python, una única búsqueda adicional con la misma consulta y los mismos años y sin ese filtro opcional, SHALL informarlo (`sector_filter_relaxed`, `applied.sectors_requested`) y SHALL notificarlo al orquestador para que cuente como una llamada más contra `AGENT_MAX_TOOL_CALLS`; solo si esa búsqueda también devuelve cero referencias el resultado SHALL declarar `no_evidence_after_recovery`. Una restricción sectorial marcada como obligatoria SHALL NOT relajarse. El prompt SHALL NOT contener los sectores del corpus.

#### Scenario: Sector desconocido
- **WHEN** el modelo envía `sectors=["Fintech"]` y el corpus contiene `finance`
- **THEN** la tool devuelve `unknown_sector` con los sectores válidos, no busca y no sugiere declarar el componente sin presupuesto.

#### Scenario: Filtro opcional sin resultados
- **WHEN** un sector válido elegido por el modelo no devuelve referencias
- **THEN** se ejecuta una sola búsqueda sin sector, se informa de la relajación y se cuenta contra el límite de tool calls.

#### Scenario: Restricción obligatoria
- **WHEN** la restricción sectorial es obligatoria y no devuelve referencias
- **THEN** no se relaja y el resultado declara `no_references_under_mandatory_sector`.
