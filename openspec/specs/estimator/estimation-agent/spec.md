# estimation-agent Specification

## Purpose
Construir y gobernar, sin frameworks de agentes, el bucle Reason → Act → Observe que estima transcripciones complejas componente a componente, con límites, terminación autónoma, controles de calidad y traza verificable.

## Requirements

### Requirement: Cliente reutilizable de la Responses API
El sistema SHALL ofrecer en `foundation/llm/responses.py` un cliente asíncrono sobre `client.responses.create` del SDK fijado, sin abstracción multiproveedor y sin contener el bucle del agente. SHALL construir la petición con `reasoning.effort` y `reasoning.summary` explícitos, `parallel_tool_calls`, herramientas de función estrictas, salida estructurada por esquema JSON, `max_output_tokens` y `previous_response_id`; SHALL rechazar `previous_response_id` con `store` falso; el valor por defecto de `store` SHALL ser falso. SHALL devolver el id de respuesta, el texto, los `function_call` (con `call_id`, nombre y argumentos), los resúmenes de razonamiento realmente presentes (lista vacía si no hay, sin fabricar), `incomplete_reason`, `refusal` y el consumo (entrada, salida, caché y razonamiento, sin sumar dos veces). SHALL calcular el coste con `ModelPrice` incluyendo `cached_input`. SHALL aplicar un plazo total por llamada, traducir los errores del SDK a errores saneados con el mapeo existente, y dejar propagar la cancelación liberando la conexión. SHALL NOT registrar el contenido de la transcripción.

#### Scenario: Petición con herramientas y encadenamiento
- **WHEN** se llama con herramientas, `previous_response_id` y `store=True`
- **THEN** la petición enviada al SDK contiene esos campos, `parallel_tool_calls=false` y el esfuerzo y resumen de razonamiento configurados.

#### Scenario: Encadenamiento sin almacenamiento
- **WHEN** se llama con `previous_response_id` y `store=False`
- **THEN** el cliente rechaza la llamada sin invocar al proveedor.

#### Scenario: Sin resúmenes
- **WHEN** la respuesta contiene un ítem de razonamiento sin resumen
- **THEN** la lista de resúmenes está vacía y `reasoning_summary_available` es falso.

#### Scenario: Respuesta incompleta y rechazo
- **WHEN** la respuesta tiene estado `incomplete` por `max_output_tokens`, o contiene un rechazo (`refusal`)
- **THEN** el resultado informa `incomplete_reason` o `refusal` sin lanzar ni inventar texto.

#### Scenario: Plazo y cancelación
- **WHEN** la llamada supera el plazo, o la tarea se cancela
- **THEN** el plazo produce un error saneado 504 y la cancelación se propaga con la conexión cerrada.

### Requirement: Bucle manual sobre la Responses API
El agente SHALL conducirse con `client.responses.create` sin librerías de agentes. En cada turno SHALL procesar los ítems `function_call` de `response.output`, ejecutar la tool autorizada, devolver un `function_call_output` con el mismo `call_id` y continuar con `previous_response_id`, mientras existan llamadas pendientes. SHALL fijar `parallel_tool_calls=false` (tool calls secuenciales) y `reasoning={"effort": <AGENT_REASONING_EFFORT>, "summary": "auto"}`. Como el proveedor no conserva esos ajustes con `previous_response_id`, SHALL enviar de forma explícita en cada llamada las instrucciones versionadas, las definiciones de herramientas, el razonamiento, `store` y `max_output_tokens`. SHALL procesar en orden todos los `function_call` de cada respuesta —uno de salida por cada llamada, con su `call_id`—, comprobando los límites antes de ejecutar cada uno. Cada ejecución SHALL usar su propio `ToolDispatcher` y su propio registro de evidencia, y SHALL NOT contener lógica del Complexity Router ni cálculos hechos por el modelo.

#### Scenario: Ciclo completo
- **WHEN** el modelo emite un `function_call` y después responde sin más llamadas
- **THEN** el bucle devuelve el `function_call_output` con el mismo `call_id`, encadena `previous_response_id` y termina.

#### Scenario: Identificadores consistentes
- **WHEN** se ejecuta con un cliente falso que registra las peticiones
- **THEN** cada petición posterior a la primera lleva el `id` de la respuesta anterior y solo los `function_call_output` nuevos.

### Requirement: Descomposición y búsqueda por componente
Con una transcripción de varios componentes, el agente SHALL identificar cada componente y SHALL invocar `search_budgets` más de una vez, con consultas específicas de componente (no la transcripción completa).

#### Scenario: Transcripción compleja
- **WHEN** se ejecuta con `sample_transcript_complex.txt`
- **THEN** se identifican al menos cuatro componentes (backend de negocio, integración SAP, app móvil, panel de analítica) y hay al menos cuatro llamadas a `search_budgets`.

### Requirement: Límites, presupuesto económico y terminación autónoma
El bucle SHALL respetar `AGENT_MAX_ITERATIONS`, `AGENT_MAX_TOOL_CALLS`, un máximo de salida por llamada (`AGENT_MAX_OUTPUT_TOKENS_PER_CALL`, que incluye el razonamiento), `AGENT_MAX_TOTAL_TOKENS` (suma de los tokens facturables de cada respuesta), `AGENT_CALL_TIMEOUT_SECONDS`, `AGENT_MAX_SECONDS` y un presupuesto económico por ejecución (`AGENT_MAX_COST_USD`). El coste de cada respuesta SHALL calcularse con `model_prices` como `(input − cached)·precio_entrada + cached·precio_caché + output·precio_salida`; los tokens de razonamiento y los de caché son subconjuntos de `output_tokens` e `input_tokens` y SHALL registrarse como información sin sumarse otra vez. Antes de cada llamada SHALL comprobarse el presupuesto y, al alcanzar un límite, el bucle SHALL detenerse sin nuevas llamadas al proveedor y registrar `stopped_reason` (véase «Causas de terminación»). Si el modelo no tiene precio configurado, el agente SHALL NOT arrancar. `AGENT_MAX_COST_USD` es un control técnico estimado por ejecución, no una autorización de gasto, y SHALL cubrir las llamadas de la Responses API del bucle de esa ejecución; el clasificador, los embeddings de las consultas, el juez del gate y otras etapas SHALL medirse y registrarse aparte. Una ejecución aceptada SHALL terminar por sí sola con `stopped_reason=completed` por debajo de todos los límites.

#### Scenario: Terminación normal
- **WHEN** el modelo consolida y no emite más `function_call`
- **THEN** `stopped_reason` es `completed` y las iteraciones y tool calls son menores que sus límites.

#### Scenario: Límite de iteraciones
- **WHEN** el modelo sigue emitiendo `function_call` tras la iteración máxima
- **THEN** el bucle se detiene, `stopped_reason` es `max_iterations` y no se ejecutan más tools.

#### Scenario: Presupuesto económico
- **WHEN** el coste acumulado alcanza `AGENT_MAX_COST_USD`
- **THEN** no se realiza otra llamada y `stopped_reason` es `max_cost`.

#### Scenario: Sin doble contabilidad
- **WHEN** una respuesta informa 10 000 tokens de salida de los cuales 6 000 son de razonamiento
- **THEN** el coste y el total acumulado usan 10 000 tokens de salida, no 16 000.

#### Scenario: Modelo sin precio
- **WHEN** `AGENT_MODEL` no figura en `model_prices`
- **THEN** el agente rechaza arrancar con un error de configuración saneado.

#### Scenario: Plazo agotado
- **WHEN** se supera `AGENT_MAX_SECONDS`
- **THEN** el bucle se detiene con `stopped_reason=timeout`.

### Requirement: Causas de terminación
Cada ejecución SHALL terminar con una causa explícita (`stopped_reason`): `completed` (sin `function_call` y con al menos un `calculate_estimate` válido), `no_calculation` (finalizó sin cálculo: no es éxito), `incomplete_response`, `refusal`, `provider_error`, `tool_error` (error interno de una tool o fallo de búsqueda persistente tras tres observaciones seguidas), `max_iterations`, `max_tool_calls`, `repeated_calls`, `max_tokens`, `max_cost`, `cost_unknown` (uso o precio desconocidos: fallo cerrado) y `timeout`; la cancelación propaga `asyncio.CancelledError` y deja `stopped_reason=cancelled` en la traza recibida. La ausencia de `function_call` SHALL NOT bastar para considerar éxito. Las respuestas incompletas SHALL NOT ejecutar llamadas posiblemente truncadas. El resultado SHALL conservar el último cálculo determinista, el registro de evidencia y la traza, y SHALL distinguir terminación normal del bucle (`completed`) de estimación completa (`estimate_complete`): un cálculo con componentes `unbudgeted` termina `completed` con `estimate_complete=false`. No se SHALL reintentar de forma automática ninguna llamada al proveedor; los errores recuperables de las tools SHALL devolverse al modelo y los fatales terminar la ejecución de forma controlada.

#### Scenario: Fin sin cálculo
- **WHEN** el modelo responde sin `function_call` y no hubo ningún `calculate_estimate` válido
- **THEN** `stopped_reason` es `no_calculation`.

#### Scenario: Estimación incompleta
- **WHEN** el cálculo deja el componente SAP como `unbudgeted`
- **THEN** `stopped_reason` es `completed` y `estimate_complete` es falso.

#### Scenario: Límite dentro de un lote
- **WHEN** una respuesta pide tres tools y `AGENT_MAX_TOOL_CALLS` permite dos
- **THEN** se ejecutan dos, la tercera se registra como omitida, no hay más llamadas al proveedor y `stopped_reason` es `max_tool_calls`.

### Requirement: Contabilidad de llamadas y detección de repeticiones
Cada intento de llamada al proveedor, con o sin error, SHALL contar como iteración, y cada `function_call` solicitado —incluidos los de tools desconocidas, argumentos inválidos y ejecuciones fallidas— SHALL contar como tool call. El plazo `AGENT_MAX_SECONDS` SHALL ser un único plazo global que cubra las llamadas al proveedor y la ejecución de las tools, y una nueva llamada SHALL NOT reiniciarlo. Una misma llamada (tool y argumentos canónicos) SHALL ejecutarse como máximo dos veces; la siguiente solicitud idéntica SHALL detener la ejecución con `repeated_calls` sin ejecutarla.

#### Scenario: Repetición
- **WHEN** el modelo pide por tercera vez la misma búsqueda con los mismos argumentos
- **THEN** no se ejecuta y `stopped_reason` es `repeated_calls`.

#### Scenario: Plazo global con tools
- **WHEN** una tool tarda más que el plazo restante
- **THEN** se cancela, `stopped_reason` es `timeout` y no se hace otra llamada.

### Requirement: Comprobación económica previa
Antes de cada llamada, el agente SHALL estimar de forma conservadora la entrada siguiente (sin descuento de caché y con el crecimiento del contexto acumulado) y SHALL reducir `max_output_tokens` a lo que el presupuesto económico y de tokens restante permitan; si lo restante es inferior a una salida útil mínima (1 024 tokens), SHALL detenerse con `max_cost` o `max_tokens` sin llamar al proveedor. Una respuesta sin uso o sin coste conocido SHALL detener la ejecución con `cost_unknown`. El coste estimado SHALL documentarse como un control técnico del bucle, no como un límite duro de facturación ni una autorización de gasto ni el coste total de la solicitud.

#### Scenario: Salida reducida
- **WHEN** el presupuesto restante no alcanza para 16 000 tokens de salida pero sí para más de 1 024
- **THEN** la llamada se envía con `max_output_tokens` reducido.

#### Scenario: Presupuesto insuficiente
- **WHEN** el presupuesto no alcanza para una salida útil
- **THEN** no se llama al proveedor y `stopped_reason` es `max_cost`.

#### Scenario: Uso desconocido
- **WHEN** una respuesta no informa el uso
- **THEN** `stopped_reason` es `cost_unknown` y no se ejecutan más tools.

### Requirement: Autorización explícita de la ejecución con estado
El agente SHALL NOT ejecutarse con `store=True` sin una autorización explícita del contexto de uso (datos académicos o sintéticos autorizados) pasada por el llamador; el interruptor de despliegue SHALL NOT interpretarse como permiso para almacenar datos comerciales. La traza SHALL registrar `store=true` y el contexto autorizado.

#### Scenario: Sin autorización
- **WHEN** se ejecuta el agente sin autorización explícita, aunque `ADAPTIVE_ESTIMATION_ENABLED` sea verdadero
- **THEN** se rechaza antes de cualquier llamada al proveedor.

### Requirement: Superar un límite invalida la ejecución
Tras cada respuesta, antes de decidir la terminación satisfactoria o de ejecutar herramientas, el agente SHALL acumular y verificar el uso, los tokens y el coste. Un consumo estrictamente superior al límite SHALL terminar la ejecución con `max_cost` o `max_tokens` (`error_kind=budget_exceeded`), SHALL conservar el cálculo, la traza y el texto final solo como evidencia diagnóstica y SHALL NOT presentarse como satisfactoria, aunque la respuesta no contenga `function_call`. Un consumo exactamente igual al límite SHALL ser válido pero sin presupuesto restante: una respuesta final se acepta y una respuesta con herramientas pendientes no las ejecuta (`max_cost` o `max_tokens` sin `budget_exceeded`). Un consumo desconocido SHALL terminar con `cost_unknown`. Tras el incumplimiento SHALL NOT realizarse otra llamada. El coste estimado y la estimación de tokens por caracteres (1 token por 3 caracteres, conservadora y sin tokenizador del modelo) SHALL documentarse como controles técnicos, no como un límite duro de facturación.

#### Scenario: Respuesta final por encima del presupuesto
- **WHEN** la última respuesta, sin `function_call`, deja el coste acumulado por encima de `AGENT_MAX_COST_USD`
- **THEN** `stopped_reason` es `max_cost`, la ejecución no es satisfactoria y el cálculo y la traza se conservan.

#### Scenario: Exactamente en el límite
- **WHEN** el consumo acumulado de tokens es exactamente `AGENT_MAX_TOTAL_TOKENS` con una respuesta final
- **THEN** `stopped_reason` es `completed`; con un token más, `max_tokens`.

### Requirement: Manifiesto de componentes
El alcance de una estimación SHALL fijarse en un manifiesto interno (`ComponentManifest`) antes del cálculo definitivo: cada componente tiene una identidad estable (`id`, minúsculas, dígitos, `_` o `-`, hasta 40 caracteres), un nombre y una descripción de su alcance; los identificadores y los nombres normalizados (sin distinguir mayúsculas ni espacios repetidos) SHALL ser únicos, con entre 1 y 30 componentes. Las herramientas identifican el componente por su nombre del manifiesto (adaptación mínima de contrato: sin campos nuevos ni tercera tool) y el ensamblador lo reasigna a su `id`. Con un manifiesto, el despachador SHALL rechazar con `unknown_component` los nombres que no pertenezcan al alcance. `calculate_estimate` SHALL NOT ser la fuente de verdad del alcance. La validación determinista SHALL informar componentes omitidos, desconocidos, duplicados, renombrados (solo mayúsculas o espacios), sin referencias, y la correspondencia entre búsquedas y cálculos. El inventario real SHALL generarse a partir de la transcripción (la misma extracción estructurada del Complexity Router, aprobada); un manifiesto con los componentes esperados SHALL usarse solo en pruebas offline. La protección determinista contra omisiones posteriores a la planificación SHALL NOT darse por prueba de que la descomposición inicial sea semánticamente completa.

#### Scenario: Componente omitido por el cálculo
- **WHEN** el manifiesto planifica cuatro componentes y el cálculo solo incluye dos
- **THEN** los otros dos se conservan como `unbudgeted` y el resultado es parcial.

#### Scenario: Nombre fuera del alcance
- **WHEN** el modelo busca o calcula con un nombre que no está en el manifiesto
- **THEN** la herramienta devuelve `unknown_component` con los nombres planificados y no ejecuta nada.

### Requirement: Ensamblado verificable de la estimación
El ensamblador SHALL aceptar únicamente una ejecución que haya terminado satisfactoriamente (`completed`) con el mismo manifiesto con el que se ejecutó, y cuyo último cálculo siga vigente según las acciones realmente ejecutadas: SHALL rechazar un cálculo seguido de una búsqueda correcta o de un intento de cálculo fallido. SHALL recalcular las cifras con la función determinista a partir de las horas canónicas del registro de las referencias citadas por el modelo para cada componente (nunca de los importes ni de los totales que escribió), SHALL exigir que el recálculo coincida con `calculate_estimate` y SHALL conservar todos los componentes del manifiesto. Una referencia presente en el registro SHALL NOT usarse si el modelo no la citó para ese componente. Las jornadas de cada línea SHALL ser las horas exactas (mediana más contingencia, sin redondear) entre `HOURS_PER_DAY`, redondeadas a un decimal hacia abajo, para que ninguna línea afirme más de lo que respaldan las fuentes. Las citas SHALL ser fragmentos literales de los chunks recuperados. Un componente sin referencias SHALL ser una línea `grounded=false` sin jornadas; el estado SHALL ser `complete`, `partial` (subtotal conocido, con aviso explícito y confianza máxima `low`) o `insufficient` (la estimación canónica sin cifras). La confianza SHALL limitarse a `medium` (todos los componentes con al menos dos referencias) y nunca alcanzar `high`. Las cifras de la narrativa del modelo que no coincidan con el cálculo SHALL descartarse y registrarse.

#### Scenario: Cálculo contradicho
- **WHEN** tras `calculate_estimate` el modelo realiza una búsqueda correcta y termina
- **THEN** el ensamblado se rechaza con `calculation_stale_after_search`.

#### Scenario: Narrativa con cifras contradictorias
- **WHEN** la narrativa afirma un total distinto del calculado
- **THEN** prevalece el calculado, la narrativa se descarta del razonamiento y la discrepancia se registra.

### Requirement: Estimación estructurada compatible y construida en código
La estimación final SHALL ser una `Estimate` del contrato existente (jornadas-ingeniero, un módulo por componente, citas por línea con `chunk_id`, `document_id` y `evidence` literal del chunk). Las cifras SHALL provenir de un recálculo determinista del conductor sobre el registro de evidencia, convertido a jornadas con `HOURS_PER_DAY`, no del texto del modelo, que SHALL limitarse a la narrativa (supuestos, razonamiento); el alcance proviene del manifiesto de componentes. El resultado SHALL conservar todos los componentes identificados: uno ausente del cálculo SHALL añadirse como `unbudgeted`. Un componente `unbudgeted` SHALL ser una línea `grounded=false` sin jornadas y la confianza global SHALL NOT superar `low` mientras exista alguno. Sin ningún `calculate_estimate` válido la ejecución SHALL fallar de forma saneada sin cifras inventadas.

#### Scenario: Compatibilidad
- **WHEN** el agente termina
- **THEN** la salida valida contra `Estimate` y `total_engineer_days` es la suma de las líneas fundamentadas.

#### Scenario: Cifra escrita por el modelo
- **WHEN** la narrativa del modelo contiene un total o un importe distinto del calculado
- **THEN** prevalece el calculado y la discrepancia se registra.

#### Scenario: Componente omitido por el modelo
- **WHEN** el modelo identificó cuatro componentes pero calculó tres
- **THEN** el cuarto aparece como `unbudgeted` y no se descarta.

#### Scenario: Sin referencias para ningún componente
- **WHEN** ningún componente obtiene referencias
- **THEN** el resultado es la estimación canónica `insufficient`, sin cifras.

### Requirement: Conservación de los controles de calidad de S9–S11
Antes de devolver, el conductor SHALL ejecutar sobre la estimación del agente la revisión de ids citados, la regla de coherencia, el informe de citas por línea y, con el gate habilitado, el gate de alucinaciones existente, con los mismos umbrales y la misma rebaja a `low`. Los umbrales y las evaluaciones de S11 SHALL NOT modificarse. La compatibilidad SHALL demostrarse con pruebas que ejecuten el código vigente (`numeric_anchor`, `gate_line`, `run_gate`) sobre estimaciones ensambladas con n de 1 a 5 referencias y dispersiones variadas, con la tolerancia por defecto y con una más estricta, sin que ninguna línea fundamentada quede `degraded`; y SHALL incluir una prueba de sensibilidad en la que una contingencia excesiva o una referencia sustituida sí provoque `degraded`. Un fallo de compatibilidad SHALL corregirse en el diseño del cálculo o de las citas, nunca en los umbrales. La limitación conocida SHALL documentarse: el ancla numérica es la suma de las horas citadas, por lo que con dos o más referencias no detecta un exceso de contingencia; la política de contingencia SHALL garantizarla la función determinista y el recálculo canónico, no el gate.

#### Scenario: Compatibilidad real
- **WHEN** se ensambla una `Estimate` con las referencias del ledger y se ejecuta `run_gate` con `use_judge=False`
- **THEN** ninguna línea fundamentada queda `degraded`.

#### Scenario: Sensibilidad de la prueba
- **WHEN** la contingencia se eleva a 0,6 con una sola referencia
- **THEN** el gate degrada la línea.

#### Scenario: Cita colgante
- **WHEN** la `Estimate` ensamblada cita un id ausente del registro
- **THEN** la revisión lo detecta y la confianza no es `high` ni `medium`.

#### Scenario: Juez
- **WHEN** el juez dictamina `supported=false` para una línea
- **THEN** queda `degraded` y la confianza se rebaja a `low`, y el juez se invocó una sola vez.

### Requirement: Traza verificable y sin invención
Cada ejecución SHALL producir una traza interna con, por paso: el resumen de razonamiento que la API haya devuelto (o `null` con `reasoning_summary_available=false`), la acción real (tool, `call_id` y argumentos saneados), la observación real, el estado o error, la duración, el uso y el coste, el identificador de respuesta y de iteración, la causa de terminación y `store`. Las acciones de una misma respuesta SHALL asociarse a los resúmenes de esa respuesta. El sistema SHALL NOT fabricar resúmenes de razonamiento ni presentarlos como el razonamiento interno del modelo, y el criterio académico de resúmenes SHALL NOT darse por satisfecho sin evidencia de una ejecución real. La traza SHALL NOT incluir la transcripción íntegra, claves ni cuerpos de proveedor y SHALL NOT añadirse al contrato público. El arnés SHALL devolver la estimación y la traza completa.

#### Scenario: Resumen no disponible
- **WHEN** la API no devuelve ítems `reasoning` con resumen
- **THEN** el paso registra `reasoning_summary=null`, `reasoning_summary_available=false` y no se sustituye por texto generado.

#### Scenario: Acción y observación reales
- **WHEN** se compara la traza con las peticiones y resultados del cliente falso
- **THEN** cada acción coincide con un `function_call` emitido y cada observación con el resultado devuelto.

#### Scenario: Arnés
- **WHEN** se ejecuta el arnés con el cliente falso
- **THEN** devuelve la `Estimate` y la traza completa de todos los pasos.

### Requirement: Cancelación y plazos
La cancelación de la solicitud (desconexión del cliente) SHALL propagarse por `asyncio` hasta la llamada pendiente a `client.responses.create`, SHALL liberar al proveedor y SHALL NOT persistir resultados parciales; una escritura ya confirmada MAY conservarse. El agente SHALL respetar su propio plazo por debajo de los plazos de Go.

#### Scenario: Desconexión durante el bucle
- **WHEN** el cliente se desconecta con una llamada al proveedor en curso
- **THEN** la tarea se cancela, no se invoca otra tool ni otra llamada y no se almacena la estimación en la caché de idempotencia.

### Requirement: Privacidad de la modalidad con estado
El agente SHALL usar `previous_response_id`, lo que implica `store=True` y la retención de la conversación por el proveedor. Las ejecuciones reales de esa modalidad SHALL limitarse a datos académicos o sintéticos expresamente autorizados por el propietario; el sistema SHALL NOT habilitarla de forma indiscriminada para transcripciones comerciales (el conductor está apagado por defecto), y cada ejecución SHALL registrar `store=true`. La alternativa sin estado (`store=False` con reenvío de los ítems de salida y `reasoning.encrypted_content`) SHALL permanecer documentada y no implementada hasta decisión expresa.

#### Scenario: Registro de retención
- **WHEN** el agente completa una ejecución
- **THEN** el evento de resumen y la traza indican `store=true`.

### Requirement: Pruebas offline separadas de las reales
Las pruebas automatizadas SHALL usar un cliente de Responses falso y un recuperador falso, sin claves ni red. Las ejecuciones contra el proveedor real SHALL realizarse en un arnés aislado con datos académicos o sintéticos, SHALL requerir autorización expresa del propietario y una sonda previa de disponibilidad del modelo (los modelos `gpt-5` y `gpt-5-mini` figuran como *Deprecated*), y NO SHALL ejecutarse en las pruebas ni en la CI. No SHALL existir sustitución silenciosa de modelo.

#### Scenario: Suite por defecto
- **WHEN** se ejecuta `api-test` sin credenciales
- **THEN** ninguna prueba contacta al proveedor y todas las del agente pasan con fakes.

#### Scenario: Modelo no disponible
- **WHEN** el proveedor responde que el modelo no existe
- **THEN** la ejecución falla con un error saneado y no se usa otro modelo.

### Requirement: Plazo restante de la solicitud
`EstimationAgent.run` SHALL aceptar `remaining_seconds`, el tiempo que queda de un plazo de solicitud que pertenece al llamador. El bucle SHALL NOT durar más que ese tiempo y `AGENT_MAX_SECONDS` SHALL poder solo acortarlo, nunca reiniciarlo.

#### Scenario: Tiempo restante menor que el máximo del agente
- **WHEN** quedan 0,3 s y `AGENT_MAX_SECONDS` es 30
- **THEN** la ejecución termina con `stopped_reason=timeout` en torno a 0,3 s.

### Requirement: Resolución única de tarifas de modelo
El coste de Chat Completions y de la Responses API SHALL resolverse con un único resolutor (`foundation/llm/pricing.py`): entrada exacta de `MODEL_PRICES` y, solo si no existe, la tarifa del alias de una lista cerrada de snapshots autorizados (`gpt-5-mini-2025-08-07` → `gpt-5-mini`, `gpt-5-2025-08-07` → `gpt-5`), cuya existencia y tarifa se verificaron contra las páginas oficiales de modelos. SHALL NOT existir eliminación genérica de sufijos ni asignación de la tarifa de un modelo conocido a un snapshot no listado; el modelo informado por el proveedor decide y el solicitado solo se usa si no se informó ninguno. Un modelo o `usage` desconocidos SHALL seguir dando coste desconocido (cargado a su peor caso en una campaña). Los tokens cacheados SHALL tratarse como subconjunto de la entrada y los de razonamiento como parte de la salida, sin sumarse dos veces; Chat Completions, que no informa de los cacheados, SHALL facturar toda la entrada a la tarifa completa.

#### Scenario: Snapshot autorizado en Chat
- **WHEN** el clasificador devuelve `gpt-5-mini-2025-08-07` con `usage`
- **THEN** su coste se mide con la tarifa de `gpt-5-mini` y coincide con el de la Responses API para el mismo `usage`.

#### Scenario: Snapshot no listado
- **WHEN** el proveedor informa `gpt-5-mini-2099-01-01`
- **THEN** el coste es desconocido y la campaña lo carga a su peor caso.

### Requirement: Parada por evidencia suficiente en la depuración de 10.2
La actividad de depuración del agente SHALL tratar el máximo de cinco ejecuciones como un límite y SHALL detenerse, sin llamadas adicionales, tras la primera ejecución técnicamente suficiente: terminación normal, manifiesto válido, búsqueda real registrada, cálculo determinista ejecutado, referencias verificadas contra el registro de la ejecución, estimación completa (sin componentes sin presupuesto), sin fallo de integridad ni consumo desconocido y con las evidencias requeridas. `stopped_reason=completed` por sí solo SHALL NOT bastar. La condición acredita viabilidad técnica, no calidad semántica, y SHALL NOT aplicarse a la evaluación 10.7. SHALL conservar la parada por presupuesto insuficiente, consumo desconocido, fallo sistemático (el mismo fallo dos veces seguidas) y la regla del 80 %.

#### Scenario: Primera ejecución suficiente
- **WHEN** la primera ejecución cumple todos los requisitos
- **THEN** no se clasifica ni se ejecuta una segunda.

#### Scenario: Resultado incompleto
- **WHEN** una ejecución termina con `completed` pero deja un componente sin presupuesto
- **THEN** la actividad continúa hasta una ejecución suficiente o un límite.

### Requirement: Alcance del agente manual frente a LangGraph
El bucle `EstimationAgent` de Session 12 SHALL permanecer sin frameworks de agentes y SHALL conservarse como motor por defecto. El workflow LangGraph de Session 13 es un motor distinto y coexistente, activado de forma explícita, que no modifica los requisitos del bucle manual. El ensamblado verificable MAY factorizarse en una primitiva compartida, sin cambiar las garantías existentes.

#### Scenario: Coexistencia
- **WHEN** el interruptor de LangGraph está apagado o la estimación no es compleja
- **THEN** el agente manual se comporta como antes y sin dependencias de LangGraph en su ruta.
