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
`generate_estimate` SHALL pedir al modelo una salida estructurada con IDs de referencias por componente, SHALL verificarla con `ReferenceLedger.verify_request()` y SHALL descartar referencias inexistentes o no asociadas. Las horas, medianas, contingencia, conversiones y totales SHALL calcularse solo con `estimate_calculator.calculate()` y el ensamblado compartido; el modelo SHALL NOT aportar cifras. SHALL NOT seleccionarse indiscriminadamente todo lo recuperado ni fabricarse `AgentRunResult`, trazas o evidencia ficticia. No SHALL existir una tool `validate_estimate`. Las infracciones de la selección SHALL detectarse sobre la salida estructurada tal como llega, ANTES de normalizarla por nombre canónico de componente, y SHALL registrarse todas en `errors`, también las que contienen las entradas que después se descartan. Son infracciones de selección: un componente desconocido, un componente repetido (también cuando dos nombres o alias distintos resuelven al mismo nombre canónico), un ID inexistente, un ID repetido dentro de un componente, un ID no asociado al componente y un ID ya asignado a otro componente. Ante un componente repetido, el resultado SHALL ser determinista: se conserva la primera aparición y las siguientes se descartan y se contabilizan. Las referencias de una entrada descartada SHALL verificarse solo para registrar sus infracciones y SHALL NOT asignarse a ningún componente ni contar como evidencia. Un fallo de integridad que impide ensamblar una estimación coherente (salida estructurada inválida tras los intentos permitidos, manifiesto incoherente o rechazo de los controles de calidad) SHALL producir un error saneado y no una estimación; el status de los demás casos sigue la precedencia del requisito «Controles de calidad y status interno».

#### Scenario: Cifras inventadas
- **WHEN** el modelo devuelve horas o IDs que no coinciden con el ledger
- **THEN** se descartan, se registran en `errors` y el estado final es `needs_review` o un error saneado de integridad, nunca una estimación aparentemente válida.

#### Scenario: Componente repetido mediante alias con referencias inválidas
- **WHEN** la salida contiene dos entradas cuyos nombres distintos resuelven al mismo componente canónico y la entrada repetida contiene además un ID inexistente
- **THEN** antes de construir la selección por componente se registran en `errors` el componente repetido y la referencia inválida de la entrada descartada, solo la primera entrada aporta referencias y el estado final no es `validated`.

### Requirement: Controles de calidad y status interno
`validate_and_consolidate` SHALL ejecutar `review_assembled()` y los controles S11 y SHALL fijar `status`: `validated` con estimación completa y controles satisfactorios; `needs_review` con estimación incompleta, abstención o degradación; un error fatal de proveedor, persistencia o integridad SHALL producir un error saneado conforme a los contratos vigentes. `validated` SHALL NOT equivaler a certificación semántica. El `status` SHALL fijarse a partir de resultados explícitos y nunca deduciendo la degradación solo de un cambio de confianza. La precedencia SHALL ser: (1) un fallo de integridad fatal produce un error saneado sin estimación; (2) en otro caso, una infracción de selección registrada en `errors`, una discrepancia entre la narrativa y las cifras calculadas, un dictamen degradado del gate (`gate_report.totals.degraded`) cuando el gate se ejecuta, una estimación incompleta o una abstención producen `needs_review`; (3) solo cuando no concurre ninguna de esas condiciones el estado es `validated`. Tener referencias válidas suficientes tras descartar las inválidas, o partir de una confianza ya baja que el gate no modifica, SHALL NOT ocultar ninguna de esas condiciones. Un resultado `needs_review` SHALL NOT almacenarse ni reutilizarse como estimación final validada en la caché exacta adaptativa ni en la idempotencia de `from-transcript`; la respuesta HTTP de esa misma solicitud conserva su contrato y su persistencia de negocio sigue el contrato del recorrido.

#### Scenario: Estimación parcial
- **WHEN** algún componente queda sin evidencia
- **THEN** el estado es `needs_review` y la `Estimate` conserva sus campos sin ampliar el contrato HTTP.

#### Scenario: Infracción de selección con referencias válidas suficientes
- **WHEN** la selección propone un ID inexistente, un componente desconocido o un componente repetido y, tras descartarlo, cada componente conserva al menos una referencia válida
- **THEN** el estado es `needs_review`, no `validated`, y el resultado no se escribe en la caché exacta adaptativa ni en la idempotencia.

#### Scenario: Degradación explícita sin cambio de confianza
- **WHEN** el gate dictamina una degradación sobre una estimación cuya confianza ya era baja, o el ensamblado descarta un resumen con cifras incompatibles con el cálculo, de modo que la confianza no cambia
- **THEN** el estado es `needs_review`.

#### Scenario: Fallo de integridad fatal
- **WHEN** la selección no produce un objeto válido tras los intentos permitidos o los controles de calidad rechazan la estimación
- **THEN** la solicitud termina con un error saneado, sin estimación, y no se escribe en la caché exacta ni en la idempotencia.

#### Scenario: Todas las condiciones satisfechas
- **WHEN** la estimación es completa, no hay abstención, `errors` no contiene infracciones de selección, no hay discrepancias de la narrativa y el gate no está degradado
- **THEN** el estado es `validated` y el resultado es apto para la caché exacta adaptativa y la idempotencia.

### Requirement: Checkpoints en PostgreSQL
El motor SHALL usar `AsyncPostgresSaver` con `AsyncConnectionPool` de Psycopg sobre el PostgreSQL de IA (`DATABASE_URL`, adaptando `postgresql+asyncpg://` a un DSN de Psycopg sin exponer credenciales), con `autocommit=True`, `row_factory=dict_row`, prepared statements compatibles, apertura explícita del pool, `await checkpointer.setup()` idempotente y cierre seguro en el `shutdown` y ante fallos de inicialización, con un pool de una a dos conexiones. El grafo SHALL compilarse en el `lifespan` y conservarse en `app.state` solo con la capacidad activa y la configuración válida; apagada, SHALL NOT existir ningún recurso LangGraph y los caminos sin `DATABASE_URL` SHALL funcionar. SHALL NOT haber reanudación automática, endpoints públicos de checkpoints ni reintentos. El motor y sus recursos de checkpoint SHALL pertenecer a la aplicación que los creó: las fábricas de `dependencies.py` SHALL entregarlos desde el estado de esa aplicación y SHALL NOT usar un estado global mutable de módulo como fuente. Los recursos compartidos por el proceso (registro de historiales por URL y motor SQLAlchemy cacheado) SHALL cerrarse al terminar el último propietario. El alta y la transición de la última salida a la disposición SHALL coordinarse. Una nueva aplicación SHALL NOT adquirir ni publicar recursos en cierre y un cierre pendiente SHALL NOT alcanzar recursos de una aplicación posterior. Con una sola aplicación se conserva el momento histórico de iniciar la disposición.

La limpieza SHALL cubrir lo efectivamente adquirido, incluso por una fábrica que falla antes de devolverlo. Cada operación de limpieza SHALL fijar al entrar un único plazo total absoluto con reloj monotónico. Incluye los cierres internos de la misma operación, el manejo de resultados y las cancelaciones. Cada cierre pendiente SHALL intentarse en orden inverso de adquisición con una parte acotada del tiempo restante, reservando saldo para los demás. Una cancelación original o adicional SHALL NOT reiniciar el plazo ni suprimir los intentos restantes con saldo. Al agotar el presupuesto, un cierre interrumpido, pendiente o sin confirmar SHALL registrarse como tal y nunca como cerrado. Cualquier trabajo pendiente SHALL quedar bajo propiedad explícita del supervisor del recurso, aislado de recursos que puedan volver a adquirirse y sin prolongar la espera del llamante indefinidamente. Los fallos se registran de forma saneada. Después de la limpieza la prioridad SHALL ser cancelación original o primera recibida, excepción original del cuerpo y, sin ellas, error saneado de limpieza. El plazo cubre la limpieza desde su entrada. El drenaje previo de Uvicorn y una parada forzosa del contenedor quedan fuera de esa garantía.

#### Scenario: Ciclo de vida
- **WHEN** arranca y se detiene la aplicación con la capacidad activa
- **THEN** el pool se abre, el esquema se inicializa de forma idempotente y se confirma su cierre normal. Si falla `setup()`, la adquisición parcial sigue el mismo contrato de limpieza, con cierre confirmado o estado no confirmado explícito.

#### Scenario: Salida excepcional del lifespan
- **WHEN** el cuerpo de la aplicación termina con una excepción después de inicializar los recursos y sus cierres completan dentro de la asignación sin otra cancelación ni fallo
- **THEN** el pool, el motor y los demás recursos del `lifespan` quedan cerrados, comprobado en su estado, y se propaga la excepción original.

#### Scenario: Fallo parcial de inicialización
- **WHEN** el pool se abre pero falla la construcción del grafo o de sus dependencias antes de `yield`
- **THEN** el pool se cierra, no queda motor publicado en la aplicación y el fallo se propaga.

#### Scenario: Fallo de un cierre
- **WHEN** falla el cierre de un recurso mientras quedan otros cierres pendientes
- **THEN** se intentan los cierres restantes dentro de su asignación, se comprueba el estado de cada recurso y se registra el fallo sin detalle sensible. Si había una excepción original y no hubo cancelación, se propaga esa excepción.

#### Scenario: Cancelación o expiración durante la limpieza
- **WHEN** un cierre expira o la limpieza del `lifespan` recibe una cancelación original y otra adicional mientras hay cierres pendientes, también en una adquisición parcial
- **THEN** se registran cierre no confirmado y titular del trabajo pendiente, se observa el intento de los cierres restantes con el saldo reservado y el llamante deja de esperar dentro del plazo común. Se propaga la cancelación conservada con prioridad sobre los demás errores.

#### Scenario: Aplicaciones con lifespans solapados
- **WHEN** coexisten dos aplicaciones con lifespans solapados, ambas activas o una activa y otra apagada, y una termina, o una aplicación arranca durante el cierre del último propietario
- **THEN** cada conductor usa solo el motor de su aplicación, la apagada carece de motor, la superviviente consulta historial y recupera datos y los recursos compartidos se cierran al salir el último propietario. En el arranque durante el cierre, la aplicación nueva solo adquiere recursos utilizables que ningún cierre anterior puede disponer.

### Requirement: Thread ID independiente y caché con identidad de motor
Cada ejecución efectiva SHALL usar `config={"configurable":{"thread_id": <UUID nuevo>}}`; SHALL NOT reutilizarse session ID, idempotency key ni request ID, ni crearse un thread por un acierto de caché. Los reducers SHALL NOT acumular entre ejecuciones. El espacio de nombres de caché SHALL incluir la identidad y versión del motor, y con la capacidad apagada el comportamiento de caché histórico SHALL conservarse. Dos ejecuciones solapadas en el tiempo SHALL mantener estados, threads, contextos de ejecución, registros de consumo y trazas independientes. La versión del motor SHALL cambiar cuando cambie la regla que decide qué resultado es cacheable o la información de procedencia que se guarda con él. Como el espacio de nombres adaptativo se calcula antes del routing y lo comparten la caché exacta y la idempotencia, el cambio de versión SHALL volver inalcanzables, con la capacidad activa, tanto las entradas anteriores del motor como las entradas RAG adaptativas anteriores; con la capacidad apagada, las claves SHALL NOT cambiar. Las entradas anteriores SHALL NOT borrarse: caducan por su TTL.

#### Scenario: Aislamiento
- **WHEN** dos ejecuciones se completan
- **THEN** tienen threads distintos, estados recuperables independientes y sin elementos duplicados por reducers.

#### Scenario: Ejecuciones solapadas
- **WHEN** dos ejecuciones sobre PostgreSQL efímero se sincronizan con una barrera para que ambas estén dentro del grafo a la vez
- **THEN** cada una conserva su thread, su estado recuperable, su contexto, su registro de consumo y su traza, sin mezclar elementos ni identificadores.

#### Scenario: Nueva versión de identidad
- **WHEN** existen entradas de la versión anterior del motor en la caché exacta y en la idempotencia, también de solicitudes que terminaron en RAG, y la capacidad está activa
- **THEN** ninguna se sirve, las nuevas entradas válidas se escriben y se sirven con la nueva versión, y con la capacidad apagada las claves históricas no cambian.

### Requirement: Observabilidad Logfire sin contenido sensible
Logfire SHALL complementar a Structlog. SHALL emitirse exactamente un span explícito por nodo ejecutado con atributos acotados (thread ID, request ID, nodo, duración, número de componentes y de referencias, estado de validación, modelo y consumo cuando existan). SHALL NOT registrarse transcripciones, nombres de clientes, prompts, respuestas crudas, cuerpos HTTP, encabezados sensibles, parámetros SQL ni secretos, tampoco por las instrumentaciones automáticas (`instrument_fastapi`, `instrument_asyncpg`, `instrument_httpx`, `instrument_psycopg`). `LOGFIRE_TOKEN` SHALL figurar sin valor real. Las pruebas SHALL usar exportadores locales; la exportación real SHALL permanecer sin autorizar hasta una decisión expresa. Los exportadores locales SHALL inyectarse de forma explícita. El request ID de los spans SHALL ser el generado por el servidor. Cuando el nodo de selección llega a enviar algún intento, su span SHALL registrar el destino de la selección (proveedor, modelo solicitado y, si el proveedor lo informa, el snapshot reportado) y su registro de consumo con las categorías del requisito «Límites económicos antes y después de la llamada», también si el nodo termina en error o cancelación. El consumo observado de una respuesta recibida SHALL conservarse aunque después falle la validación de su contenido, el envoltorio, la persistencia o la solicitud se cancele; solo la parte sin respuesta medida SHALL marcarse como desconocida. Cuando el juez del gate no se invoca, el span de `validate_and_consolidate` SHALL indicarlo como omitido; cuando se invoca, SHALL registrar su modelo y su consumo con la misma regla, también si la llamada falla y el control continúa sin él o termina en error. La invocación y la medición del juez SHALL observarse antes de que el gate absorba su error, con un registro distinto del de selección. Un consumo no medido SHALL registrarse como desconocido y SHALL NOT registrarse como cero, y los tokens históricos de un acierto local de la caché de completions SHALL NOT sumarse al coste de la solicitud. Ningún valor SHALL inventarse: un atributo no disponible se omite o se marca como desconocido.

#### Scenario: Cinco spans
- **WHEN** se ejecuta el grafo con un exportador de prueba
- **THEN** se capturan exactamente cinco spans de nodo y ninguno contiene contenido de la transcripción.

#### Scenario: Modelo y consumo de la selección
- **WHEN** la selección termina con todo su consumo observado
- **THEN** el span de `generate_estimate` contiene el proveedor, el modelo solicitado, el snapshot reportado si existe, los intentos enviados, los aciertos locales, los tokens y el coste, sin contenido.

#### Scenario: Consumo observado ante un fallo posterior
- **WHEN** un intento recibe una respuesta con consumo informado y después falla la validación de su contenido, falla la escritura de caché o la solicitud se cancela
- **THEN** el span conserva los tokens y el coste observados de ese intento y no los marca como desconocidos.

#### Scenario: Consumo desconocido de un intento enviado
- **WHEN** un intento enviado termina sin respuesta medida (error de transporte o cancelación antes de recibirla) después de otro intento con consumo observado
- **THEN** el span conserva el subtotal observado, marca el consumo como parcialmente conocido y no contiene un coste igual a cero.

#### Scenario: Juez omitido, ejecutado o fallido
- **WHEN** el gate se ejecuta sin juez, con un juez que responde o con un juez invocado cuya llamada falla
- **THEN** el span de `validate_and_consolidate` indica el juez como omitido, registra su modelo y consumo, o registra su modelo, la invocación y su consumo observado o desconocido, respectivamente, incluso si el gate recupera con el control por anclas.

### Requirement: Autorizaciones separadas y activación controlada
`LANGGRAPH_ORCHESTRATION_ENABLED` SHALL ser `false` por defecto y SHALL NOT seleccionar `rag` o `agent`. Las autorizaciones de almacenamiento local de checkpoints, almacenamiento remoto del proveedor, telemetría a Logfire y consumo económico SHALL tratarse por separado. La capacidad SHALL limitarse a contextos académicos o sintéticos autorizados. SHALL documentarse el contenido persistido, su ciclo de vida, la retención académica y que borrar un campo del estado actual no elimina sus valores de checkpoints anteriores. Para cada autorización, la documentación SHALL indicar su finalidad, su estado (ejecutada, agotada o vigente), su vigencia y la evidencia histórica que la respalda, y SHALL distinguir las capacidades aceptadas académicamente de las no acreditadas para producción. SHALL distinguir también el `store=False` efectivo en las llamadas a OpenAI, el almacenamiento local de checkpoints en PostgreSQL y los permisos históricos ya agotados. Una autorización ejecutada SHALL NOT presentarse como vigente, ni una restricción vigente como pendiente de una autorización ya consumida.

#### Scenario: Apagado
- **WHEN** el interruptor está apagado
- **THEN** el comportamiento es idéntico al de Session 12 y no se inicializa pool, grafo ni Logfire.

#### Scenario: Estado documental de las autorizaciones
- **WHEN** se consulta la documentación de arquitectura del motor
- **THEN** cada autorización figura con su finalidad, estado, vigencia y evidencia, y ninguna afirmación contradice las ejecuciones registradas.

### Requirement: Cancelación y errores
Una cancelación SHALL propagarse sin confirmar un resultado parcial en el historial de negocio; los checkpoints técnicos pueden conservarse como diagnóstico. Los errores de proveedor, persistencia o integridad SHALL ser `AdaptiveEstimationError` saneados sin fallback a otro motor. Con la capacidad activa, la desconexión HTTP del cliente (`http.disconnect`) en `POST /v1/estimate/from-transcript` SHALL cancelar la ejecución en curso hasta la llamada pendiente al proveedor, como ya ocurre en los recorridos públicos REST y SSE; la respuesta de cancelación SHALL conservar el código saneado 499 del helper común y SHALL NOT convertirse en 502. Con la capacidad apagada, el comportamiento de `from-transcript` SHALL NOT cambiar. Las escrituras que una cancelación encuentra en curso se clasifican con las fronteras de confirmación del requisito «Persistencia compatible» de `adaptive-estimation-flow` (no enviada, confirmación incierta, confirmada): cancelar una espera SHALL NOT presentarse como reversión de una operación remota ya enviada, y una escritura completa confirmada antes de la cancelación SHALL NOT considerarse un resultado parcial. Ante un fallo o una cancelación, el registro de consumo por etapa SHALL conservar las búsquedas de retrieval completadas y, para la selección, los intentos enviados, el consumo observado y la parte desconocida, con las categorías del requisito «Límites económicos antes y después de la llamada».

#### Scenario: Cancelación
- **WHEN** la solicitud se cancela durante el grafo
- **THEN** no se persiste resultado de negocio y se propaga la cancelación.

#### Scenario: Desconexión en from-transcript durante la llamada al proveedor
- **WHEN** el cliente se desconecta de `from-transcript` mientras una llamada de selección al proveedor fake está pendiente
- **THEN** la llamada se cancela, la respuesta es el 499 saneado, no se escribe ninguna entrada idempotente ni resultado de negocio y el registro conserva el intento enviado con su consumo desconocido.

#### Scenario: Desconexión en from-transcript durante el retrieval
- **WHEN** el cliente se desconecta mientras una búsqueda está pendiente
- **THEN** no se envía ninguna llamada de selección, no se escribe ninguna entrada idempotente y las búsquedas completadas quedan registradas.

#### Scenario: Desconexión en la frontera pública con el grafo activo
- **WHEN** el cliente de `POST /api/v1/estimate` o de `/api/v1/estimate/stream` se desconecta ante Go mientras el grafo ejecuta la selección
- **THEN** Go cancela el upstream, Python cancela la ejecución y libera el proveedor fake, no queda historial ni caché de esa ejecución y los contratos REST y SSE no cambian.

#### Scenario: Fallo de persistencia
- **WHEN** falla una escritura de checkpoint durante la ejecución, después de un intento de selección con consumo observado
- **THEN** la solicitud termina con un error saneado, sin estimación, sin historial, sin entrada de caché ni idempotente, y el registro conserva el consumo observado.

### Requirement: Límites técnicos de la ejecución
El motor SHALL aplicar los mismos techos técnicos que el bucle manual: no más búsquedas que `AGENT_MAX_TOOL_CALLS` (una por componente), y un consumo de la selección que no supere `AGENT_MAX_TOTAL_TOKENS` ni `AGENT_MAX_COST_USD`; superarlos SHALL producir un error saneado (`graph_search_limit_exceeded`, `graph_budget_limit_exceeded`) sin estimación. Estos techos SHALL NOT interpretarse como autorización de gasto. El plazo único de la solicitud SHALL seguir envolviendo la ejecución completa.

#### Scenario: Techo de búsquedas
- **WHEN** el manifiesto tiene más componentes que `AGENT_MAX_TOOL_CALLS`
- **THEN** no se ejecuta ninguna búsqueda y la solicitud falla con un error saneado.

### Requirement: Almacenamiento remoto del proveedor desactivado de forma explícita
Cada llamada a OpenAI del motor LangGraph (clasificación, selección de referencias y juez) SHALL enviar `store=False` de forma explícita en el payload efectivo del SDK; la ausencia del parámetro SHALL NOT considerarse suficiente, porque el valor por defecto documentado difiere entre la referencia de Chat Completions y la guía de migración. El envío SHALL localizarse en el camino del motor (envoltorio `without_provider_storage` y router construido con él solo con el interruptor activo): el payload del agente manual de S12 (`store=True` autorizado aparte), de los demás flujos y de los demás proveedores SHALL NOT cambiar. Los motores SHALL NOT usar la Responses API ni `previous_response_id`. La persistencia local de checkpoints SHALL NOT exigir almacenamiento remoto, y exigir `ADAPTIVE_STATEFUL_DATA_CONTEXT` para activar el motor SHALL ser una condición de gobernanza académica. La documentación SHALL indicar que `store=False` NO equivale a Zero Data Retention y no elimina necesariamente los registros de monitorización de abuso del proveedor. La documentación SHALL indicar también que la clasificación ocurre antes de decidir la estrategia, por lo que, con el interruptor activo, las solicitudes que terminan en RAG también se clasificaron con `store=False`, y que `store` solo tiene efecto en OpenAI. La identidad de la caché de completions SHALL seguir distinguiendo `store` omitido, `store=False` y `store=True`.

#### Scenario: Payload efectivo
- **WHEN** el motor ejecuta clasificación, selección o juez con OpenAI
- **THEN** el payload enviado al SDK contiene `store=False` y las llamadas sin el envoltorio no contienen el parámetro.

#### Scenario: Identidad de caché según store
- **WHEN** dos solicitudes idénticas difieren solo en `store` (omitido, `False` o `True`)
- **THEN** sus claves de la caché de completions son distintas y ninguna reutiliza la completion de la otra.

### Requirement: Límites económicos antes y después de la llamada
Antes de la llamada de selección, el motor SHALL calcular el peor caso de todos los intentos (tamaño de entrada estimado y techo de salida) con la tarifa configurada y SHALL rechazar la ejecución sin llamar al proveedor si lo supera `AGENT_MAX_COST_USD` o `AGENT_MAX_TOTAL_TOKENS`, o si la tarifa es desconocida. Después, SHALL sumar el consumo medido de todas las completions (reintentos incluidos) y SHALL rechazar un consumo que supere los techos o que no pueda medirse. Estos techos acotan la etapa de selección; el presupuesto total de la campaña (clasificación, embeddings, juez) SHALL ser un tope del operador, controlado con el consumo por etapa. Las reglas de este requisito son exclusivas de la selección LangGraph y SHALL NOT modificar la clasificación, el retrieval, el RAG, el juez ni la gobernanza económica general. El peor caso SHALL expresarse en tokens y calcularse con las tarifas por millón de tokens del resolvedor de tarifas, para el destino efectivo de la selección, sobre una base de cota documentada para ese proveedor e ID exacto que declare su fundamento: la cota del contenido de los mensajes, el tratamiento de texto Unicode no ASCII, el framing por mensaje y por petición y el límite de salida efectivo que el adaptador envía, incluidos los tokens de razonamiento cuando el proveedor los cuenta dentro de ese límite. La base SHALL ser una estimación conservadora justificada y SHALL NOT presentarse como cota universal demostrada ni como límite de facturación. Si el destino carece de tarifa resoluble o de base de cota documentada, una solicitud dirigida al motor SHALL rechazarse con un error saneado antes de cualquier llamada de selección; SHALL NOT realizarse llamadas externas de conteo de tokens, y una solicitud que no necesita la selección SHALL NOT rechazarse por ello. La cota de entrada de cada intento (hasta dos) SHALL cubrir sus mensajes reales; la del segundo SHALL añadir la respuesta previa y el mensaje correctivo, ambos con longitud máxima fija. La tarifa de entrada SHALL aplicarse sin descuentos de caché. El cómputo de los mensajes SHALL incluir los roles además del contenido y la estimación de framing. Si el consumo observado supera la estimación, SHALL aplicarse el techo a la medición efectiva y conservarse esa medición. Antes de cada intento, el motor SHALL comprobar el saldo restante (techo menos consumo observado) con la cota del payload efectivo de ese intento y SHALL NOT enviarlo si no cabe o si el consumo de un intento anterior no es plenamente conocido. En la selección LangGraph, y solo en ella, los reintentos automáticos del SDK y el fallback de proveedor SHALL estar desactivados, de modo que cada intento enviado corresponde a una sola petición al destino resuelto; los demás recorridos SHALL conservar su política. El registro de cada intento SHALL distinguir: no enviado (rechazado antes de la frontera del SDK); acierto local de la caché de completions (sin envío ni coste para la solicitud, con sus tokens históricos registrados aparte); enviado (marcado en la frontera del SDK o del transporte, después de descartar un acierto local); consumo observado (capturado al recibir la respuesta, antes de validar su contenido o de esperar escrituras de caché); consumo desconocido (enviado sin respuesta medida); y consumo de la etapa parcialmente conocido (subtotal observado más intentos desconocidos). Un consumo observado SHALL NOT convertirse en desconocido porque después falle la validación, el envoltorio o la persistencia. Un rechazo previo SHALL impedir las llamadas de selección; la clasificación y el retrieval pueden haberse ejecutado antes y su consumo se conserva.

#### Scenario: Peor caso previo
- **WHEN** el peor caso supera el techo de coste
- **THEN** no se realiza ninguna llamada de selección y se devuelve un error saneado.

#### Scenario: Peor caso con texto Unicode
- **WHEN** los fragmentos candidatos contienen texto no ASCII cuyo número de caracteres infravalora sus tokens y la cota de la base del destino supera el techo
- **THEN** la ejecución se rechaza antes del primer intento de selección.

#### Scenario: Destino sin base de cota
- **WHEN** el router dirige la solicitud al motor y el destino efectivo de la selección no tiene base de cota documentada
- **THEN** la ejecución se rechaza con un error saneado antes de cualquier llamada de selección y sin llamadas de conteo de tokens, mientras que una solicitud que el router dirige a RAG se atiende.

#### Scenario: Segundo intento con su payload correctivo
- **WHEN** el preflight inicial admite los dos intentos estimados y el primer intento devuelve una salida inválida con uso observado mayor que su estimación, aún dentro del techo, que deja un saldo inferior al payload correctivo efectivo construido y a su salida máxima
- **THEN** el segundo intento no se envía, la ejecución falla con un error saneado y el consumo observado del primer intento queda registrado. En un caso separado, si el consumo observado supera un techo tras un último intento admitido, se rechaza el resultado sin publicarlo como éxito y se conserva la medición.

#### Scenario: Clasificación de cada intento
- **WHEN** un intento resulta en una respuesta vacía con consumo informado, una respuesta vacía sin consumo informado, una salida inválida medida, un acierto local de la caché de completions o un error de transporte
- **THEN** se registra, respectivamente, como enviado con consumo observado, enviado con consumo desconocido, enviado con consumo observado, acierto local sin envío ni coste de la solicitud, y enviado con consumo desconocido; tras un consumo desconocido no se envía otro intento.

#### Scenario: Sin reintentos implícitos ni fallback
- **WHEN** el proveedor fake de la selección, simulado en la frontera del SDK, devuelve un error transitorio
- **THEN** se produce exactamente una petición a ese proveedor, no hay reintento del SDK ni llamada al proveedor de respaldo, y los demás recorridos conservan su política de reintentos y fallback.

### Requirement: Redacción de excepciones en la telemetría
Antes de que cualquier exportador vea un span, SHALL eliminarse el mensaje, la traza y la descripción de estado de las excepciones registradas (conservando solo su tipo), incluidas las de las instrumentaciones automáticas (un error de PostgreSQL puede citar un parámetro SQL). Los spans de nodo SHALL NOT registrar la excepción, solo su tipo o su `kind` saneado. Un `LOGFIRE_TOKEN` en el entorno SHALL NOT habilitar la exportación sin `LOGFIRE_EXPORT_ENABLED=true`, y el Compose SHALL NOT redeclarar el token.

#### Scenario: Error con parámetro sensible
- **WHEN** una sentencia SQL instrumentada falla citando un parámetro
- **THEN** ningún atributo, evento ni descripción de estado exportados lo contiene.

### Requirement: Correlación de la traza con la petición
Cada ejecución efectiva del grafo SHALL producir un único span `graph.run` abierto durante todo `await ainvoke`, del que cuelgan (por `parent span id`) exactamente los cinco spans explícitos de nodo, y SHALL descender del span HTTP de la petición, de modo que HTTP, `graph.run` y los cinco nodos compartan el mismo Trace ID. La instrumentación de FastAPI y la configuración de Logfire SHALL realizarse al crear la aplicación (antes de construir la pila de middleware) y solo con la capacidad activa; el ciclo de vida de los recursos asíncronos (pool, grafo) SHALL permanecer en el `lifespan`, y la configuración SHALL ser idempotente (sin instrumentación duplicada). Un acierto de caché SHALL NOT crear `graph.run` ni hilo. Dos solicitudes independientes SHALL NOT mezclar trazas, thread IDs ni contextos. `graph.run` SHALL cumplir la redacción de excepciones y la propagación de errores y cancelaciones existentes. Los spans automáticos (HTTP, PostgreSQL, HTTPX) SHALL NOT contarse como spans de nodo. `graph.run` y sus cinco nodos SHALL llevar el mismo request ID generado por el servidor. Request ID, Trace ID y thread ID SHALL ser identificadores distintos y SHALL NOT derivarse unos de otros. La configuración de la telemetría es de proceso y su propiedad sigue el requisito «Exportación de telemetría denegada por defecto»; la instrumentación HTTP y el filtro de propagación son de aplicación: cada aplicación activa SHALL instrumentarse una sola vez aunque otra aplicación del mismo proceso ya haya configurado la telemetría, y una aplicación con la capacidad apagada SHALL NOT instrumentarse ni recibir el filtro.

#### Scenario: Traza de una petición completa
- **WHEN** una petición completa atraviesa el endpoint con el motor activo
- **THEN** existen el span HTTP, un `graph.run` descendiente suyo y cinco spans de nodo hijos de `graph.run`, todos con el mismo Trace ID, comprobado con los identificadores reales de span.

#### Scenario: Peticiones simultáneas
- **WHEN** dos peticiones sincronizadas con una barrera están dentro del grafo a la vez
- **THEN** cada una tiene su Trace ID, su request ID del servidor y su thread ID, y ningún span de una cuelga de la otra.

#### Scenario: Aplicaciones activas y apagadas en el mismo proceso
- **WHEN** coexisten dos aplicaciones activas con la misma política y una aplicación apagada
- **THEN** cada aplicación activa produce su span HTTP y su jerarquía completa sin instrumentación duplicada, y la aplicación apagada no produce span HTTP entrante propio ni `graph.run`, carece del filtro y conserva su comportamiento histórico. Se mantiene el ámbito de proceso de la instrumentación de librerías.

### Requirement: Telemetría sin datos de la petición
La instrumentación de FastAPI SHALL registrar un `request_attributes_mapper` restrictivo que descarte los argumentos validados del endpoint y los errores de validación (`fastapi.arguments.values` y `.errors`) sin mutar las estructuras recibidas, y SHALL mantener deshabilitada la captura de cabeceras. Antes de cualquier exportador, SHALL eliminarse la cadena de consulta y el fragmento de los atributos de URL y del mensaje de los spans HTTP. Ningún span, evento, estado, recurso ni carga OTLP serializada SHALL contener la transcripción, el cuerpo de la petición (válida o inválida), cabeceras o credenciales, parámetros de consulta, prompts, respuestas del proveedor, texto de referencias, parámetros SQL ni mensajes de excepción. SHALL conservarse la información segura necesaria para correlacionar (método, ruta, estado, duración, request ID, thread ID). Esta propiedad SHALL comprobarse con valores canario sintéticos sobre la aplicación real, buscándolos en todos los spans y en el payload OTLP, y la prueba SHALL fallar con la implementación que exportó el cuerpo de la petición. El request ID exportado SHALL ser un UUID generado por el servidor una sola vez por petición; ningún valor recibido en `X-Request-ID` SHALL llegar a la telemetría exportada, ni siquiera con un formato admitido. La cabecera `X-Request-ID` de la respuesta y la correlación local de logs SHALL conservar su contrato. Los campos exportables SHALL definirse por lista de permitidos y separarse de la correlación local: ningún dato arbitrario del cliente (segmentos de ruta concretos, `User-Agent`, `Host`, dirección del cliente, contexto de traza o baggage entrantes) SHALL exportarse en atributos, eventos, mensajes, recursos ni baggage de ninguna señal habilitada. El span HTTP SHALL identificar la ruta por su plantilla. En cada aplicación activa, las cabeceras de propagación de contexto y baggage SHALL retirarse de la vista de la petición que recibe su instrumentación ASGI ANTES de que esta extraiga el contexto, de modo que el contexto y el baggage recibidos no se adopten y el Trace ID lo genere el servicio; un hook que se ejecuta después de la extracción SHALL NOT ser la única defensa. La identidad del propagador global SHALL conservarse desde antes de configurar el SDK. Esta protección SHALL ser local a la aplicación activa: SHALL NOT modificar el propagador global del proceso, la inyección de contexto en llamadas salientes, las demás aplicaciones del proceso ni las cabeceras del contrato HTTP. SHALL NOT existir un puente de los logs locales hacia una señal exportada. Esta corrección SHALL NOT añadir exportadores.

#### Scenario: Petición con canarios
- **WHEN** la aplicación real atiende peticiones con canarios en cuerpo, cabeceras, consulta, prompts, referencias, SQL y excepciones
- **THEN** ningún canario aparece en los spans finalizados ni en la carga OTLP, y el span HTTP conserva método, ruta y estado.

#### Scenario: Canario en X-Request-ID
- **WHEN** una petición que alcanza el grafo envía un `X-Request-ID` con formato admitido que contiene un canario
- **THEN** el canario no aparece en ningún span finalizado ni en la carga OTLP serializada, la cabecera de respuesta conserva su contrato y `graph.run` y los cinco nodos llevan el mismo UUID generado por el servidor.

#### Scenario: Canarios en ruta, cabeceras de cliente y contexto entrante
- **WHEN** peticiones válidas, peticiones rechazadas con 422 y peticiones que fallan durante la ejecución llevan canarios en un segmento de ruta, `User-Agent`, `Host`, `traceparent`, `tracestate` y `baggage`
- **THEN** ningún canario aparece en atributos, eventos, mensajes, recursos, baggage ni payloads serializados de las señales habilitadas, el span HTTP usa la plantilla de ruta y el Trace ID no deriva del `traceparent` recibido.

#### Scenario: Propagación legítima no afectada
- **WHEN** la aplicación activa realiza una llamada HTTP saliente instrumentada durante una petición y en el mismo proceso existe otra aplicación
- **THEN** el propagador global es el mismo objeto que antes de configurar el SDK, la cabecera inyectada en la llamada saliente deriva del contexto generado por el servicio, las cabeceras del contrato HTTP llegan intactas al handler y la otra aplicación no recibe el filtro.

### Requirement: Exportación de telemetría denegada por defecto
El servicio SHALL controlar los destinos de red de su telemetría. Con `LOGFIRE_EXPORT_ENABLED=true` y un token propio, se permiten trazas y logs al destino nativo autorizado para ese proyecto o credencial y la validación del token por su ruta nativa. Sin ambas condiciones, SHALL NOT iniciarse validación nativa ni exportación. La configuración propia SHALL desactivar la medición operativa y la exportación de métricas. Un proxy con proveedor inerte es compatible.

Con la capacidad activa, el servicio SHALL comprobar las fuentes antes de su primer efecto. El control ambiental SHALL preceder cualquier importación directa o transitiva que las consuma, incluida la carga de `OTEL_PROPAGATORS`, y el control de archivos, proveedores, identidad del propagador y transporte SHALL completarse antes de configurar SDK, exportadores o instrumentación. SHALL rechazarse con error saneado, que nombra la fuente sin su valor, una variable `OTEL_*` o `LOGFIRE_*` fuera de la lista permitida (token, interruptor y selectores de exportador por señal con valor `none`), o una tabla `[tool.logfire]` o un archivo de credenciales en los directorios efectivos propios. La existencia del archivo SHALL comprobarse sin leerlo. El servicio SHALL fijar explícitamente sus directorios, modo de envío, token, opciones de servicio y recursos. Los atributos de recurso SHALL limitarse a las claves documentadas.

La validación nativa del token y la exportación SHALL usar el destino autorizado y un transporte que no pueda ser alterado por proxies, cambios de confianza TLS o autenticación de `requests` heredados del entorno. Las redirecciones fuera del destino autorizado SHALL impedirse antes de seguirlas. SHALL NOT crearse un proyecto de forma implícita al faltar el token. Solo una configuración instalada por el servicio con la misma política, incluido el proyecto o la identidad de su credencial, puede reutilizarse. Un proveedor global ajeno ya instalado, operativo o inerte, y una configuración conflictiva o no verificable SHALL provocar rechazo. El intento rechazado SHALL NOT instalar nuevos proveedores, modificar los preexistentes ni iniciar envíos. El rechazo SHALL propagarse desde `main.py` sin que lo absorba su manejo genérico.

El servicio SHALL conservar la identidad del propagador global y SHALL NOT modificar el entorno del proceso ni de otros procesos. La garantía cubre el arranque controlado con `uvicorn app.main:app`, sin autoinstrumentación previa al import. Con la capacidad apagada no se evalúa la política ni se configura o instrumenta la aplicación. Los destinos y credenciales de verificación SHALL ser sintéticos e inyectados en código, y sus controles positivos SHALL observar por separado cada señal y la validación nativa. La documentación SHALL reflejar los límites comprobados.

#### Scenario: Canal OTLP ambiental con la capacidad activa
- **WHEN** la aplicación se crea con el motor activo, `LOGFIRE_EXPORT_ENABLED` en cualquiera de sus valores y una variable `OTEL_EXPORTER_OTLP_*` que apunta a un sumidero local
- **THEN** la creación de la aplicación falla con el error saneado de la política antes de inicializar Logfire, ese intento no instala proveedores nuevos ni modifica los preexistentes, y el sumidero no recibe payloads del intento tras una espera acotada, mientras que un control positivo con un exportador inyectado explícitamente hacia el mismo sumidero sí recibe payloads tras vaciar los buffers.

#### Scenario: Fuentes alternativas de configuración
- **WHEN** con el motor activo hay selectores distintos de `none`, un `OTEL_PROPAGATORS` sintético, configuraciones de Logfire o directorios alternativos, credenciales de archivo, recursos ambientales o un proxy, confianza TLS o autenticación heredados para el transporte nativo
- **THEN** el intento se rechaza antes del primer efecto relevante, incluida la importación que cargue un selector o el envío de validación nativa. El error nombra la fuente sin su valor y ningún canario aparece en errores, logs ni payloads. Un control positivo sintético observa por separado la validación del token y el transporte OTLP por señal.

#### Scenario: Proveedor global ajeno
- **WHEN** ya hay un proveedor global de telemetría que no instaló el servicio antes de que este configure Logfire
- **THEN** el intento se rechaza y no instala proveedores, modifica el existente ni inicia envíos.

#### Scenario: Arranque válido y control por señal
- **WHEN** la aplicación arranca con el motor activo, `LOGFIRE_EXPORT_ENABLED=false`, sin fuentes ambientales y con un exportador en memoria inyectado explícitamente, y atiende peticiones que alcanzan el grafo
- **THEN** tras vaciar los buffers de cada señal no se abre ninguna conexión de exportación, no hay medición operativa ni exportación de métricas, aunque pueda existir un proxy inerte, el exportador en memoria recibe los spans redactados con claves de recurso de la lista documentada, y los controles positivos de trazas y de logs hacia un sumidero por la misma ruta de transporte sí reciben payloads.

#### Scenario: Reutilización propia y configuración conflictiva
- **WHEN** en el mismo proceso se crea una segunda aplicación activa con la misma política, o una con otra política, incluida otra credencial sintética para la misma URL regional
- **THEN** la primera reutiliza la configuración sin reconfigurar ni repetir la validación del token y solo instrumenta su HTTP entrante. El intento conflictivo se rechaza sin instalaciones ni envíos nuevos y sin afectar a la aplicación existente.

#### Scenario: Capacidad apagada
- **WHEN** el motor está apagado
- **THEN** no se evalúa la política, no se configura telemetría ni se instrumenta la aplicación, y el arranque y el comportamiento son los históricos conforme a la salvedad de salida del logger de `adaptive-estimation-flow`.

### Requirement: Snapshot efectivo y destino de la selección
Con la capacidad activa, cada solicitud adaptativa SHALL resolver una sola vez su configuración efectiva (snapshot), reutilizando la resolución que ya realiza su recorrido (el pipeline REST y SSE la resuelve antes de la ruta adaptativa, el recorrido de sesiones ya la fija y `from-transcript` la resuelve al entrar en el conductor), y SHALL fijarla con `request_settings` ANTES de calcular el espacio de nombres y de consultar la caché exacta o la idempotencia, durante toda la ejecución, incluidos los dos intentos de selección. La resolución, el cálculo del espacio de nombres y esas lecturas SHALL quedar dentro del plazo absoluto de la solicitud. Un cambio de overrides en Redis durante la ejecución SHALL aplicarse solo a la siguiente solicitud. El destino efectivo de la selección SHALL derivarse de ese snapshot respetando las responsabilidades de modelos y la precedencia vigente: un `GENERATION_MODEL` explícito prevalece; sin él, se usa el modelo primario efectivo, que incluye un override del primario conforme a la gestión de modelos en runtime. `AGENT_MODEL` SHALL conservar su papel en el agente manual de S12 y SHALL NOT decidir la selección del motor. La identidad del destino (proveedor resuelto con la misma regla que el wrapper, modelo solicitado, parámetros efectivos que recibe el adaptador y tarifa) SHALL ser la misma en el espacio de nombres, el preflight, la llamada, la caché de resultados y los registros, y el resultado SHALL distinguir el modelo solicitado, el destino efectivo y el snapshot reportado por el proveedor cuando exista. Ante un acierto se SHALL validar el ciclo de vida del destino de la estrategia conforme a la tabla de «Caché sin mezcla de estrategias». Ante un fallo de caché o un recorrido sin caché final, el destino de selección SHALL validarse con el registro, la tarifa y la base solo cuando el router elige LangGraph y antes de llamar. RAG conserva las reglas de su propio destino. Un destino retirado, incompatible, sin tarifa o sin base de cota SHALL producir un error saneado sin llamada de selección, sin fallback y sin sustituir el modelo. La utilización de los aciertos de la caché exacta y de la idempotencia se rige por la procedencia del requisito «Caché sin mezcla de estrategias» de `adaptive-estimation-flow`. Con la capacidad apagada, no se abre un snapshot adicional y la resolución, el espacio de nombres y las claves SHALL ser los históricos.

#### Scenario: Override cambiado entre intentos
- **WHEN** el override del modelo primario cambia en Redis entre el primer y el segundo intento de selección de una misma ejecución
- **THEN** ambos intentos usan el destino del snapshot inicial y la siguiente solicitud usa el nuevo.

#### Scenario: Una sola resolución por solicitud
- **WHEN** se cuentan las lecturas de overrides de una solicitud del pipeline REST, de una de sesiones y de una de `from-transcript`, con acierto y con fallo de caché, y el override cambia entre dos solicitudes
- **THEN** cada solicitud resuelve la configuración exactamente una vez y la segunda solicitud usa el override nuevo.

#### Scenario: Precedencia del modelo de selección
- **WHEN** existe un `GENERATION_MODEL` explícito y un override del primario, o solo el override del primario
- **THEN** la selección usa `GENERATION_MODEL` en el primer caso y el primario efectivo en el segundo, y `AGENT_MODEL` no interviene en ninguno.

#### Scenario: Destino retirado o tarifa desconocida
- **WHEN** el modelo de selección del snapshot está retirado o es incompatible según el registro de ciclo de vida, o carece de tarifa, y el router elige el motor
- **THEN** la ejecución se rechaza antes de cualquier llamada de selección con un error saneado, sin fallback ni sustitución de modelo.

#### Scenario: Solicitud RAG con destino de selección no utilizable
- **WHEN** el destino de selección no es utilizable y el router dirige la solicitud a RAG con un destino propio utilizable
- **THEN** la solicitud se atiende por RAG sin error atribuible al destino de selección.

#### Scenario: Identidad coherente
- **WHEN** se ejecuta una selección
- **THEN** el modelo y el proveedor del espacio de nombres, de la tarifa del preflight, del payload enviado, de la caché de resultados y de los registros coinciden, y el snapshot reportado figura por separado cuando existe.
