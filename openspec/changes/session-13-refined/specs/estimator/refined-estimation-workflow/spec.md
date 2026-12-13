# Spec Delta

## Purpose

Permitir que el operador académico revise y reanude una estimación multiagente persistente, con evidencia por tarea, control del consumo y observación privada del progreso.

## ADDED Requirements

### Requirement: R01 Activación independiente y compatibilidad

Refined SHALL usar un builder y estado propios, habilitación independiente apagada por defecto y dependencias asíncronas inyectadas. SHALL preservar el grafo de cinco nodos, contratos REST/SSE, configuración y cachés históricas. La propuesta comercial y la exportación de telemetría SHALL permanecer apagadas por defecto.

#### Scenario: Matriz de activación
- **WHEN** se combinan los dos interruptores de S13 y Refined con la configuración válida correspondiente
- **THEN** cada grafo responde solo por su camino, sin compartir resultados, y ambos apagados conservan el arranque histórico sin recursos LangGraph.

### Requirement: R02 API privada y estado del workflow

Las siete operaciones SHALL requerir la clave de estimación y la habilitación de Refined antes de leer estado o despachar trabajo. El servidor SHALL asignar un UUID estable como `estimation_id` y `thread_id`. SHALL proyectar estado de ejecución (`running`, `paused`, `completed`, `failed`), gate pendiente cuando corresponda y resultado de negocio (`validated` o `needs_review` cuando exista). La API SHALL limitarse a workflows de Refined.

#### Scenario: Inicio y lectura
- **WHEN** el operador usa `POST /v1/estimate/graph` y luego `GET /v1/estimate/graph/{id}/state`
- **THEN** recibe el mismo ID y la revisión de estructura pendiente. La representación especifica los campos de revisión sin volcar el checkpoint completo.

#### Scenario: Clave o workflow ajenos
- **WHEN** falta la clave válida, o un operador autorizado consulta un UUID desconocido o perteneciente solo a S13
- **THEN** la falta de clave produce 401 y el UUID desconocido para Refined produce 404. Con Refined deshabilitado ninguna operación accede a datos ni a proveedores.

### Requirement: R03 Clasificación, traspaso y estructura

El clasificador SHALL emitir complejidad low/medium/high y brief reformulado tipado en una clasificación lógica. Un Command SHALL entregar ambos a estructura. Esta SHALL reutilizar la generación de módulos y tareas sin horas y aplicar el mapa de esfuerzo por complejidad al destino efectivo validado por F10.

#### Scenario: Esfuerzo efectivo
- **WHEN** se ejercita cada nivel con un adaptador simulado
- **THEN** la estructura recibe el brief y el SDK recibe la opción configurada y admitida. Una combinación incompatible falla antes de caché de generación o llamada, sin sustituir el modelo.

### Requirement: R04 Interrupts y decisiones humanas

Cada gate SHALL ejecutar `interrupt()` antes de producir efectos o escribir estado y después escribir únicamente campos de último valor. Las decisiones SHALL ser tipadas, específicas del gate y validadas antes de consumirlo. La revisión de estructura SHALL aceptar la propuesta por omisión de módulos o usar exactamente la edición recibida, incluso vacía. Las claves aprobadas de tarea SHALL ser únicas.

#### Scenario: Rechazo o edición en Gate 1
- **WHEN** el operador rechaza, aprueba con módulos omitidos, o aprueba con una lista vacía explícita
- **THEN** el rechazo termina `completed / needs_review` sin estimación por tarea. La omisión conserva la estructura y la lista vacía toma la ruta de cero tareas.

#### Scenario: Gate 2 rechazado
- **WHEN** el operador rechaza la validación final, incluso si solicita propuesta
- **THEN** el workflow termina `completed / needs_review` sin llamada de propuesta.

### Requirement: R05 Fan-out acotado y consolidación idempotente

Por cada tarea aprobada SHALL emitirse un Send con identidad estable. El reducer SHALL combinar los resultados por clave (módulo, tarea), sin duplicados y con un estado final independiente del orden de llegada y de la agrupación de las actualizaciones. SHALL prevalecer la revisión mayor y un resultado de una revisión superada SHALL descartarse sin alterar el vigente. Dentro de una misma revisión, un replay con contenido canónico idéntico SHALL ser idempotente y dos resultados divergentes SHALL marcar la clave como conflicto (`TaskResultConflict`) sin que prevalezca ninguno ni se conserven los valores en pugna. Solo una revisión posterior SHALL superar esa marca. Una actualización con una clave repetida, mal formada o guardada bajo una clave ajena SHALL rechazarse. El fan-in SHALL consolidar una vez en orden de aprobación independientemente del orden de llegada y SHALL rechazar resultados faltantes, sobrantes, en conflicto o de otra revisión, rama o posición. SHALL existir un techo de tareas y un límite independiente de concurrencia. La invocación SHALL tener `recursion_limit` finito.

#### Scenario: Resultado repetido, ramas desordenadas y cero tareas
- **WHEN** tres ramas completan fuera de orden y se vuelve a aplicar una actualización idéntica
- **THEN** hay tres filas únicas en orden aprobado y un solo join. Con cero tareas hay un join y cero búsquedas. Una clave duplicada en la edición se rechaza antes del fan-out.

#### Scenario: Revisión superada y resultados divergentes
- **WHEN** llega tarde un resultado de una revisión anterior, o dos resultados distintos de la misma revisión comparten clave, en cualquier orden
- **THEN** el resultado de la revisión anterior se descarta y se conserva el vigente. Los divergentes dejan la clave en conflicto, sin elegir valor, y la consolidación falla cerrada. Un resultado de una revisión posterior supera el conflicto.

### Requirement: R06 Configuración efectiva y recuperación conjunta

Refined SHALL fijar los parámetros efectivos de retrieval, modo, reranking, umbrales, síntesis, modelos y opciones por etapa en un snapshot serializable. SHALL reutilizarlo en ramas, join y reanudaciones y verificar la autorización y la compatibilidad vigentes antes de usar un destino. La recuperación SHALL recibir el resultado inicial consolidado y usar exclusivamente tareas sin análogo, según `estimator/selective-task-recovery`. El join SHALL entregar mediante Command la estimación consolidada al análisis.

#### Scenario: Paridad y una sola pasada
- **WHEN** se comparan la entrada concurrente existente y las ramas con las mismas tareas, snapshot y fakes, incluyendo un caso de rango contradictorio
- **THEN** coinciden horas, orden, vecinos, rangos y semántica de error. El join hace cero búsquedas iniciales adicionales. Las tareas fundamentadas conservan sus referencias y las derivaciones fallidas no se aplican parcialmente.

#### Scenario: Override o revocación durante la pausa
- **WHEN** cambian los overrides de runtime, la autorización o la compatibilidad F10 durante una revisión
- **THEN** se conserva el destino fijado y se rechaza el uso ya incompatible o no autorizado antes de servir su resultado cacheado o despachar una llamada.

### Requirement: R07 Fiabilidad y edición de horas

El ReliabilityReport SHALL identificar el ratio de tareas respaldadas, confianza, puntos débiles, falta de análogo, contradicción y fiabilidad inferior a 0,35. El sistema SHALL calcular indicadores cuantitativos y totales en código. Gate 2 SHALL aceptar únicamente ediciones de horas manuales sobre claves aprobadas y los campos de decisión. SHALL preservar evidencia y procedencia y actualizar informe y totales para la revisión final.

#### Scenario: Estimación humana sin análogo
- **WHEN** el operador aporta horas a una tarea sin análogo y valida la revisión
- **THEN** el total incluye las horas manuales, la tarea conserva su procedencia y el ratio respaldado no aumenta por esa edición. Un intento de cambiar referencias, totales, claves o estado produce 422 y conserva el interrupt.

#### Scenario: Señales del análisis
- **WHEN** una tarea fundamentada tiene rango contradictorio u obtiene fiabilidad inferior a 0,35
- **THEN** aparece la señal correspondiente sin seleccionarla para recuperación. El valor exacto 0,35 no activa por sí solo la señal de fiabilidad baja. Con cero tareas se informa un ratio de 0.

### Requirement: R08 Propuesta validada por revisión

La propuesta SHALL exigir habilitación de propuesta, revisión persistida validada e informe coherente con ella. El nodo y el endpoint SHALL compartir la operación y su presupuesto. El contenido SHALL preservar alcance, referencias y cifras validadas. La propuesta persistida SHALL reutilizarse para esa revisión.

#### Scenario: Validación sin solicitud de propuesta
- **WHEN** el operador valida Gate 2 con `want_proposal=false`
- **THEN** el workflow termina validado sin ejecutar el nodo de propuesta. Una solicitud posterior por el endpoint puede generar usando la revisión confirmada si la capacidad está habilitada y dispone de autorización y saldo.

#### Scenario: Nodo y petición independiente
- **WHEN** Gate 2 valida con `want_proposal=true`, o el operador solicita después `POST /v1/estimate/graph/{id}/proposal` sobre una revisión validada
- **THEN** se obtiene la propuesta de esa revisión sin volver a ejecutar el grafo. Peticiones concurrentes o repetidas originan como máximo una generación para la revisión. Con una revisión pendiente o rechazada se devuelve 409 sin generar.

### Requirement: R09 Consumo exclusivo del interrupt

Las dos rutas de resume SHALL reclamar atómicamente en PostgreSQL el interrupt efectivo por workflow, gate y versión. La ruta asíncrona SHALL confirmar la reclamación antes de responder 202. El estado tipado y la vigencia del interrupt SHALL validarse dentro de la decisión de consumo.

#### Scenario: Dos consumidores y decisión inválida
- **WHEN** compiten `POST /v1/estimate/graph/{id}/resume` y `POST /v1/estimate/graph/{id}/resume-stream` para la misma revisión válida
- **THEN** un único consumidor avanza y el otro recibe 409. Una versión obsoleta, un duplicado o una ejecución sin gate consumible produce 409. Una decisión mal formada para el gate vigente produce 422 sin consumirlo. El resume síncrono devuelve el siguiente gate o el estado terminal.

### Requirement: R10 Persistencia, reconciliación y lifecycle

Una pausa confirmada SHALL sobrevivir al reinicio en PostgreSQL de IA y liberar los recursos de operación durante la espera. El pool de checkpoints SHALL mantener máximo dos conexiones y semántica de adquisición, cierre y cancelación de Audit Remediation. Tras una interrupción SHALL reconciliarse checkpoint, revisión y ejecución en un plazo acotado, conservando el saldo y evitando replay facturable automático.

#### Scenario: Reinicio entre revisiones o en una operación incierta
- **WHEN** una instancia nueva arranca tras cada pausa confirmada o después de un despacho sin confirmación
- **THEN** la pausa se puede reanudar con el mismo UUID, datos y saldo. El trabajo incierto queda observable con su reserva pendiente, sin quedar en running indefinidamente ni volver a facturar por reconciliación.

### Requirement: R11 Presupuesto compartido y almacenamiento remoto

Antes de cada intento facturable SHALL reservarse atómicamente en almacenamiento persistente el peor caso autorizado, incluyendo clasificación, embeddings, síntesis, correcciones, recuperación, análisis y propuesta. Se contabilizarán intentos con identidad estable, consumo confirmado y reservas inciertas a través de todas las ramas y resumes. Precio, consumo o compatibilidad desconocidos SHALL cerrar el paso a llamadas sin cota. Refined SHALL enviar `store=False` explícito en todas las llamadas aplicables de OpenAI, incluida recuperación, y comprobar el payload efectivo.

#### Scenario: Carrera por el último saldo
- **WHEN** dos ramas intentan gastar el último saldo disponible, o una corrección o propuesta independiente excedería lo restante
- **THEN** solo se despachan los intentos cubiertos. Tras un reinicio, el gasto confirmado y las reservas pendientes siguen descontándose y un resultado repetido no liquida dos veces.

### Requirement: R12 Actividad privada y polling

`POST /v1/estimate/graph/stream` y el resume asíncrono SHALL devolver 202 y ejecutar `astream` en modo updates. `GET /v1/estimate/graph/{id}/progress` SHALL devolver estado y eventos acotados en cantidad y tiempo, incluidos nodo, identificador opaco de rama, contadores y causa saneada cuando falle. El TTL del feed SHALL ser independiente de la retención de checkpoints. Spans y logs SHALL conservar la política de Audit Remediation.

#### Scenario: Ramas simultáneas, fallo y caducidad
- **WHEN** dos ramas se solapan, una operación falla con texto sensible y luego expira el feed
- **THEN** el operador puede distinguir las ramas y el fallo. Tras la caducidad puede consultar el estado persistido. Actividad, spans y logs excluyen nombres de tareas, transcripciones, decisiones completas, cuerpos, credenciales y excepciones crudas.

### Requirement: R13 Evaluación y límites de evidencia

La evaluación SHALL reproducir las dos pausas, ambos resumes y END con la transcripción compleja de B00 y fakes. El benchmark SHALL comparar secuencial controlada, `estimate_all()` concurrente y Send en condiciones equivalentes, con medidas por etapa y totales, excluyendo espera humana. SHALL distinguir la evidencia offline, persistencia real en PostgreSQL efímero y cualquier demostración real autorizada aparte.

#### Scenario: Comparación reproducible
- **WHEN** se ejecutan las tres modalidades con estructura, corpus, modelos, parámetros, síntesis y criterios idénticos
- **THEN** se documentan tiempos de ramas, fan-out, checkpointing, recuperación, total y ambas razones de tiempos. Se acepta cualquier resultado medido. Los resultados con stubs no acreditan calidad semántica ni revierten el FAIL histórico de recuperación.
