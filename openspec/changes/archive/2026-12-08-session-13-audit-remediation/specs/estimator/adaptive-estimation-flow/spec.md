# Spec Delta

## MODIFIED Requirements

### Requirement: Caché sin mezcla de estrategias
Para entradas elegibles, la caché exacta y la idempotencia de `from-transcript` SHALL usar un espacio de claves propio (prefijo `estimation:adaptive-v1:`; para la idempotencia, `adaptive:<espacio>:<clave>`). La caché semántica SHALL NOT usarse en la ruta adaptativa (ni consultarse ni escribirse): una similitud alta entre dos descripciones no garantiza el mismo alcance (un componente más o menos, otra integración) y la consulta se haría antes de que el router vea el alcance; la caché semántica del camino CAG histórico SHALL conservarse sin cambios. El espacio de nombres SHALL ser un resumen SHA-256 de: versión del contrato, modelo, versión y suma del prompt del clasificador, versión de la política de routing, modelo, esfuerzo, versión y suma del prompt (v2) y parámetros de búsqueda del agente, modelos del RAG (efectivo, generación, reformulación y juez), `top_k`, umbral y presupuesto de contexto, los parámetros efectivos de recuperación y de los controles de calidad (modo, reranking, gate, tolerancia, aumentación, síntesis), los parámetros de proyección y el contexto de autorización stateful. Cualquier cambio SHALL producir otra clave y la clave incluye la solicitud completa, de modo que solo una solicitud idéntica puede ser un acierto; un resultado del camino CAG SHALL NOT servirse como adaptativo ni al revés; las claves de entradas no elegibles SHALL conservarse. Un acierto válido SHALL servirse sin clasificar ni ejecutar el agente, se registrará como acierto de caché (no como ejecución nueva) y SHALL NOT omitir los guardrails (que se ejecutan antes) ni la validación de resultados cacheados. Solo se SHALL almacenar un resultado completo y no abstención: un fallo, una cancelación, una salida inválida, una estimación incompleta o una abstención (incluida la ausencia de alcance) SHALL NOT almacenarse como éxito. Con el motor LangGraph activo, el namespace SHALL calcularse con el snapshot de la solicitud antes de consultar la caché exacta o la idempotencia. Un resultado del motor con `needs_review` SHALL NOT almacenarse en ninguna de las dos. Cada entrada SHALL conservar estrategia, destino solicitado, destino efectivo que respondió y snapshot reportado cuando exista, con el proveedor, uso y opciones efectivas que correspondan a cada destino.

Para un acierto interpretable el sistema SHALL determinar el destino actual de la estrategia registrada a partir del snapshot, sin clasificar ni volver a resolver la configuración. SHALL comprobar localmente su ciclo de vida y, por separado, la validez y vinculación del origen con el destino solicitado. Para LangGraph el destino actual es `SelectionTarget`. Para RAG es el destino primario de su generación final y el origen puede incluir un fallback legítimo. Un ID ausente del registro conserva la validación vigente de F10. SHALL aplicarse en orden la tabla siguiente.

| Condición | Decisión normativa |
|---|---|
| Entrada corrupta que no permite interpretar el resultado | SHALL tratarse como ausencia según el comportamiento histórico. |
| Destino actual de la estrategia del acierto retirado o incompatible | SHALL terminar por la vía saneada de la ruta conforme a F10, sin servir el acierto, clasificar, generar, sustituir el ID ni activar fallback. |
| Acierto RAG con destino propio válido y origen completo, válido y vinculado | SHALL devolverse sin clasificar ni generar, aunque el destino LangGraph que no usó sea inválido. |
| Cualquier otro acierto con destino válido y origen completo, válido y vinculado al destino actual | SHALL devolverse sin clasificar, generar ni crear thread. |
| Caché exacta, origen retirado, incompatible, incompleto o incongruente, sin rechazo del destino en una fila anterior | SHALL descartarse el acierto y continuar como fallo de caché según la estrategia aplicable, validando su destino antes de usarlo. Si falta la estrategia, se determina por el routing normal tras descartar el acierto. |
| Idempotencia con un acierto interpretable restante que no es utilizable, incluida procedencia incompleta | SHALL terminar con error saneado, sin clasificar, ejecutar el grafo, llamar a un proveedor, activar fallback, sustituir el modelo ni reescribir la entrada. |

Para un replay no utilizable, la exclusión de F10 y de este requisito prevalece sobre la devolución de la estimación original de «Compatibilidad de idempotencia» de `complexity-routing`. Se conservan sus garantías de anterioridad a la clasificación y ausencia de clasificador, estrategia y llamadas al LLM. Con el motor apagado, caché, idempotencia, claves y validación de aciertos SHALL conservar el comportamiento histórico.

#### Scenario: Sin colisión
- **WHEN** la misma solicitud elegible se cachea con el conductor activo
- **THEN** su clave difiere de la que generaría con el conductor apagado y cualquier cambio de modelo, prompt, política, recuperación, calidad, proyección o autorización la cambia.

#### Scenario: Alcance parecido pero distinto
- **WHEN** llega una transcripción con un componente más, un componente menos, otra integración o solo otro espaciado
- **THEN** no hay acierto de caché, se clasifica de nuevo y la caché semántica no se consulta.

#### Scenario: Acierto sin clasificación
- **WHEN** una solicitud elegible idéntica encuentra su resultado válido en la caché exacta
- **THEN** no se invoca al clasificador ni al agente, los guardrails se ejecutan antes y el acierto se registra con su capa.

#### Scenario: Resultados no exitosos
- **WHEN** la ejecución falla, se cancela antes de enviar una escritura, devuelve una salida inválida o incompleta, o termina en abstención
- **THEN** no se inicia una escritura de caché ni de idempotencia con ese resultado. Si la cancelación encuentra una escritura de un resultado completo ya enviada, se aplica «Persistencia compatible» a esa escritura y no se inicia la siguiente.

#### Scenario: Resultado del motor pendiente de revisión
- **WHEN** el motor LangGraph devuelve una estimación con estado `needs_review`
- **THEN** la respuesta de la solicitud conserva su contrato, no se escribe ninguna entrada en la caché exacta ni en la idempotencia y una solicitud idéntica posterior vuelve a ejecutarse.

#### Scenario: Acierto utilizable con el motor activo
- **WHEN** con el motor activo una solicitud idéntica encuentra en la caché exacta o en la idempotencia una entrada validada del mismo espacio de nombres con destino actual válido y procedencia completa, utilizable y vinculada a ese destino
- **THEN** se sirve sin clasificar ni ejecutar el grafo y sin crear un thread.

#### Scenario: Replay idempotente con origen no utilizable
- **WHEN** con un reloj fijado tras la fecha de retirada, la misma `idempotency_key` y el mismo espacio de nombres, existe una entrada idempotente cuyo modelo solicitado, destino efectivo o snapshot reportado está retirado, cuyas opciones son incompatibles con su modelo o cuya procedencia está incompleta
- **THEN** la respuesta es el error saneado de la ruta, no se invoca al clasificador, al grafo ni a ningún proveedor, no se sustituye el modelo y la entrada no se reescribe.

#### Scenario: Acierto de caché exacta con destino u origen no utilizable
- **WHEN** con el motor activo la misma solicitud encuentra una entrada en el mismo namespace, y se controla por separado que el destino actual siga siendo utilizable con origen retirado, incompatible o incompleto, o que el destino actual de la estrategia esté retirado o sea incompatible aunque el destino que respondió siga siendo utilizable
- **THEN** en el primer caso se descarta el acierto y se valida el destino de la estrategia aplicable antes de utilizarlo. En el segundo se devuelve el error saneado sin servir el acierto, clasificar, generar, sustituir el ID ni activar fallback.

#### Scenario: Acierto RAG legítimo
- **WHEN** el destino de selección LangGraph no es utilizable y una solicitud idéntica encuentra en la caché exacta o en la idempotencia una entrada de una ejecución RAG con destino propio válido y procedencia completa, utilizable y vinculada
- **THEN** la entrada se sirve sin clasificar y sin error atribuible al destino de selección.

### Requirement: Persistencia compatible
El historial SHALL guardarse con el mismo esquema y la misma ruta (`history.save`), sin migración; el modelo y las métricas SHALL corresponder a la estrategia ejecutada. Ningún resultado parcial SHALL persistirse si la solicitud se cancela o falla. SHALL distinguirse el almacenamiento de estimaciones reutilizables (caché exacta e idempotencia), el historial de negocio y el contexto conversacional: una estimación `needs_review` puede guardarse en el historial y en el contexto conversacional según su contrato, pero SHALL NOT reutilizarse como resultado validado. Cada escritura de un resultado completo SHALL tener su propia frontera. Antes de enviar la operación, la cancelación SHALL dejarla sin enviar e impedir las operaciones de negocio siguientes. Una vez enviada, cancelar la espera no la revierte y su confirmación queda incierta mientras no haya constancia del almacén. Una escritura completa confirmada antes de la cancelación se conserva. Si el almacén confirma después una operación ya enviada, se distingue esa confirmación posterior del estado que conocía la solicitud al cancelarse. Una escritura cuyo resultado no se puede establecer sigue incierta. SHALL NOT prometerse atomicidad entre Redis, PostgreSQL y la memoria del proceso. El retorno de `history.save` por sí solo no acredita persistencia. Las pruebas SHALL comprobar el acto de envío y el estado efectivo en el almacén.

En una sesión, `record_turn` SHALL ser la confirmación lógica y síncrona del par y los metadatos en memoria, tras el borrador completo. La compresión y el guardado SQL son operaciones distintas. Con el turno confirmado y antes de iniciar la compresión, la siguiente solicitud ve el par y los metadatos nuevos, los retirados que `record_turn` haya encolado, las anclas y el resumen anteriores y el `last_turn` anterior o nulo. Si la desconexión interrumpe la compresión, la siguiente solicitud ve sus efectos síncronos ya realizados: la cola puede estar drenada, se conservan las anclas ya añadidas y el resumen mantiene su último valor publicado. Hasta que termine la observación del turno, `last_turn` sigue siendo el anterior o nulo. Después de observarlo, `last_turn` corresponde al turno nuevo, aunque el historial SQL esté sin enviar o incierto. La desconexión externa impide iniciar el guardado SQL si aún no se envió. Agotar internamente el plazo de compresión permite la degradación vigente y el guardado del resultado completo si la solicitud continúa conectada. Estas fronteras describen el comportamiento conversacional con ambos valores del interruptor.

#### Scenario: Cancelación
- **WHEN** el cliente se desconecta durante la ejecución del agente
- **THEN** no se escribe ninguna entrada de historial.

#### Scenario: Cancelación alrededor de una escritura
- **WHEN** el cliente se desconecta antes de enviar la escritura del historial o de la caché, mientras está enviada o después de confirmarse
- **THEN** en el primer caso la operación queda sin enviar, en el segundo queda incierta hasta que el almacén da constancia de su resultado y una confirmación posterior se distingue de la anterior, y en el tercero se conserva la escritura. Ningún caso permite iniciar la escritura siguiente tras la desconexión ni presentar un resultado parcial como confirmado.

#### Scenario: Cancelación en un turno de sesión
- **WHEN** el cliente de `/api/v1/sessions/{id}/estimate` se desconecta antes de `record_turn`, después de este y antes de entrar en compresión, durante el detector o el resumen, o en una frontera del historial SQL, y otra solicitud consulta la sesión
- **THEN** la consulta distingue el par y los metadatos, la cola de retirados, las anclas, el resumen y `last_turn` según la etapa alcanzada. El historial SQL queda sin enviar, incierto o confirmado de acuerdo con su propia frontera. El control con agotamiento interno de la compresión mantiene la degradación vigente y permite guardar el resultado completo si el cliente sigue conectado.

### Requirement: Registro por estrategia
Cuando la solicitud termina con éxito se SHALL emitir `estimate_strategy_completed` con la estrategia (`rag`, `agent`, `none` si no hay alcance estimable o `legacy_cag`), modelos, tokens (entrada, salida, razonamiento y caché sin sumar dos veces), duración, coste y, para el agente, iteraciones, tool calls, `stopped_reason` y `store`; un acierto de caché se registra con `cache_hit=true` y su capa, y una solicitud no elegible con `strategy=legacy_cag` y la razón de exclusión (sin contenido). Un fallo emite `estimate_strategy_failed` con su `kind` y el consumo ya realizado. El consumo SHALL registrarse por separado en `usage_by_stage`: `classification`, `retrieval` (llamadas del agente; los embeddings no los informa el recuperador, por lo que `measured=false`, coste desconocido), `agent_loop` o `rag_pipeline` (reformulación, generación y juez del RAG comparten el generador de la solicitud y se informan agregados con su número de llamadas) y `validation` (juez del gate del agente). Un coste desconocido SHALL registrarse como desconocido, no como cero. El presupuesto del agente SHALL NOT ser un límite total de la solicitud. Con el motor LangGraph activo, el registro por solicitud SHALL conservarse hasta la frontera que decide el resultado efectivo del recorrido, incluidas las escrituras exteriores del pipeline, de idempotencia o de historial que le correspondan. Esa frontera SHALL emitir exactamente un evento terminal de éxito, fallo o cancelación según el desenlace y contrato de la ruta, con las búsquedas completadas y los intentos enviados, consumo observado y parte desconocida según «Límites económicos antes y después de la llamada». El conductor SHALL NOT emitir éxito antes de esa frontera. Con el motor apagado se conservan la ubicación, los eventos y los valores históricos. Los campos acotados de estrategia, capa, `kind`, razón de exclusión y consumo SHALL aparecer en la salida real del logger operativo, sin contenido de la solicitud. Ampliar la lista de campos seguros del formateador es la única variación de este requisito con el motor apagado: no cambia qué eventos se emiten ni sus valores, solo evita que la salida descarte campos que ya se emitían.

#### Scenario: Un evento
- **WHEN** termina una solicitud
- **THEN** se registra exactamente un evento terminal para el desenlace, con la estrategia si ya se conoce.

#### Scenario: Consumo por etapa
- **WHEN** termina una ejecución del agente
- **THEN** el evento separa la clasificación, el bucle del agente y la validación, y la suma coincide con las métricas persistidas.

#### Scenario: Consumo ante fallo o cancelación
- **WHEN** con el motor activo la ejecución falla o se cancela después de completar búsquedas y enviar un intento, incluida una desconexión durante la escritura exterior tras devolver el conductor
- **THEN** la salida real del logger operativo contiene un único evento terminal, con su `kind` o cancelación y el consumo por etapa, sin perder el subtotal observado ni convertir lo desconocido en cero. En el caso de escritura exterior, la misma prueba observa el estado efectivo del almacén y la ausencia de un éxito previo.

#### Scenario: Salida del logger con el motor apagado
- **WHEN** con el motor apagado termina, falla o se cancela una solicitud adaptativa
- **THEN** los eventos emitidos y sus valores son los históricos, la salida real del logger incluye los campos seguros ya emitidos, sin añadir `server_request_id` y sin canarios de la solicitud.

### Requirement: Identidad del motor en la caché adaptativa
El espacio de nombres de la caché adaptativa SHALL incorporar el motor (`manual` o `langgraph`) y su versión solo cuando el motor LangGraph está habilitado; con él apagado, las claves SHALL ser idénticas a las anteriores. Un resultado del agente manual SHALL NOT servirse como de LangGraph ni al revés, y un acierto válido SHALL NOT crear un thread. Con el motor habilitado, la identidad SHALL incluir también la identidad del destino efectivo de la selección (proveedor, modelo, parámetros y tarifa) tomada de la configuración fijada para la solicitud. La identidad del espacio de nombres SHALL NOT sustituir la validación de procedencia de los aciertos del requisito «Caché sin mezcla de estrategias»: un mismo espacio de nombres puede seguir siendo alcanzable después de que un modelo de su procedencia se retire. Como esa identidad forma parte del espacio de nombres que se calcula antes del routing, un cambio de versión del motor SHALL volver inalcanzables las entradas anteriores de la caché exacta y de la idempotencia producidas con el motor habilitado, también las de solicitudes que terminaron en RAG; las entradas no se borran y caducan por su TTL.

#### Scenario: Sin mezcla de motores
- **WHEN** la misma solicitud se cachea con cada motor
- **THEN** las claves difieren y no se sirven entre sí.

#### Scenario: Entradas de la versión anterior
- **WHEN** con el motor habilitado existen entradas de la versión anterior en la caché exacta y en la idempotencia, de resultados del motor y de resultados RAG
- **THEN** ninguna se sirve, no se borra ninguna y, con el motor apagado, las claves históricas siguen sirviéndose igual.

### Requirement: Plazo único por solicitud
El conductor SHALL fijar un plazo absoluto por solicitud (`ADAPTIVE_REQUEST_DEADLINE_SECONDS`, 570 s por defecto, máximo 590 s) por debajo de los 600 s de las operaciones largas de Go y los 615 s de Nginx para estas rutas. El plazo SHALL empezar en la entrada de la solicitud (`start_deadline`) y cubrir los guardrails, las consultas de caché, la espera del cerrojo de sesión, la clasificación (con su intento de corrección), la recuperación, el bucle del agente o el pipeline RAG, el ensamblado, los controles de calidad y la proyección; un plazo externo (`deadline_at`) SHALL poder solo acortar el presupuesto, nunca ampliarlo. Quedan fuera del plazo solo la persistencia y la serialización, dentro del margen que reste hasta el límite de Go (30 s con el valor por defecto). La moderación de los guardrails y la espera del cerrojo de sesión SHALL acotarse por el mismo plazo (`check_input` lo toma al entrar en una solicitud en streaming y `run` lo reutiliza sin reiniciarlo; la firma de `check_input` SHALL NOT cambiar); en un turno adaptativo, la llamada de metadatos y la compresión posteriores SHALL acotarse por el mismo plazo: la compresión se omite si el plazo ya se agotó (los turnos retirados quedan en cola) y, si expira durante ella, se degrada como un fallo de resumen existente. La compresión del camino CAG SHALL NOT cambiar. El agente SHALL recibir el tiempo restante (`remaining_seconds`) y `AGENT_MAX_SECONDS` solo SHALL poder acortarlo, nunca reiniciar el plazo. Los límites por llamada SHALL conservarse y los plazos de plataforma SHALL NOT modificarse para que una prueba pase. Agotar el plazo SHALL ser un error controlado (`timeout`) sin fallback, salvo la omisión o degradación de la compresión posterior a un turno completo descrita en este requisito; la cancelación SHALL propagarse sin llamadas ni escrituras posteriores durante la clasificación, la búsqueda, el bucle y la validación. La configuración SHALL rechazar `AGENT_MAX_SECONDS` mayor o igual que el plazo. La duración real frente a este plazo con modelos reales SHALL medirse en el grupo 10. Con el motor LangGraph activo, la resolución de la configuración efectiva, el cálculo del espacio de nombres y las lecturas de la caché exacta y de la idempotencia SHALL quedar dentro del plazo; en `from-transcript` el plazo empieza al entrar en el conductor, antes de esas operaciones. Una desconexión durante o después de una escritura SHALL impedir las operaciones de negocio siguientes, incluidas llamadas y escrituras. Cada operación ya enviada se clasifica con las fronteras de «Persistencia compatible».

#### Scenario: Plazo compartido
- **WHEN** la clasificación consume parte del plazo
- **THEN** el agente solo dispone del resto, aunque `AGENT_MAX_SECONDS` sea mayor.

#### Scenario: Plazo desde la entrada
- **WHEN** los guardrails o la espera del cerrojo consumen parte del plazo
- **THEN** la clasificación y el agente solo disponen del resto.

#### Scenario: Moderación, cerrojo y compresión
- **WHEN** la moderación, la espera del cerrojo o la compresión consumen el plazo
- **THEN** si se agota en moderación o cerrojo, la solicitud termina con `timeout` controlado, sin nuevas llamadas ni escrituras. Si se agota al llegar a la compresión o durante ella, esta se omite o se degrada conforme a «Persistencia compatible», sin reiniciar el plazo.

#### Scenario: Cancelación
- **WHEN** el cliente se desconecta durante cualquier etapa de la ejecución, antes de que se envíe la primera escritura de su resultado
- **THEN** la ejecución se cancela, no se hacen más llamadas y no se escribe historial ni caché.

#### Scenario: Lecturas previas bloqueadas con el motor activo
- **WHEN** con el motor activo la lectura de overrides, el cálculo del espacio de nombres o la lectura de la caché exacta o de la idempotencia se bloquea en Redis, con una entrada existente o sin ella
- **THEN** la solicitud termina con el error controlado `timeout` dentro del plazo, sin clasificar, sin llamadas de selección y sin escrituras.

### Requirement: Delegación opcional en el motor LangGraph
Con `langgraph_orchestration_enabled` activo, la autorización stateful presente y una estimación que el Complexity Router clasifica como `agent`, el conductor SHALL delegar en el motor LangGraph entregándole la clasificación ya obtenida. Con el interruptor apagado SHALL ejecutarse el Agent Loop manual sin cambios. SHALL NOT haber fallback silencioso entre motores, selector manual de estrategia ni cambios en la ruta RAG, la ruta CAG, Actor–Critic–Boss, la elegibilidad, la continuidad entre turnos, los guardrails, la autorización, la idempotencia, los plazos, la cancelación, la persistencia de negocio ni la proyección determinista, salvo las precisiones que, solo con el interruptor activo, establecen expresamente los requisitos «Caché sin mezcla de estrategias», «Persistencia compatible», «Registro por estrategia», «Identidad del motor en la caché adaptativa» y «Plazo único por solicitud» y la capacidad `langgraph-orchestration`: procedencia de los aciertos, desconexión de `from-transcript`, configuración fijada dentro del plazo y registro del consumo. Los contratos REST y SSE SHALL conservarse.

#### Scenario: Estimación compleja con el motor activo
- **WHEN** el router elige `agent` y el interruptor y la autorización están activos
- **THEN** el conductor ejecuta el grafo y devuelve el `Estimate` y la proyección existentes.

#### Scenario: Interruptor apagado
- **WHEN** `LANGGRAPH_ORCHESTRATION_ENABLED` es `false`
- **THEN** se usa el bucle manual de S12 y el comportamiento observable es idéntico salvo la salida de campos seguros ya emitidos que declara «Registro por estrategia».
