# Design

## Context

B00 comparó `Duberney02/master-ai-engineering@689f083c` con `LIDR-academy-temp/ai-engineering@c20b1717`. En el destino, `domain/graph/build.py:18` construye cinco nodos secuenciales. `domain/graph/context.py:82` mezcla ledger, dependencias y observadores en memoria. Refined necesita continuar desde una pausa confirmada en un proceso nuevo. Se trabajará con LangGraph 1.2.24 y el checkpointer PostgreSQL 3.2.1 fijados en `estimador-cag/uv.lock`.

El contrato principal está en `/api/v1/estimate` y su SSE en `/api/v1/estimate/stream`. La entrada RAG está en `/v1/estimate/from-transcript`. Los montajes en `app/main.py:146` y las pruebas de `tests/test_adaptive_integration.py` son la referencia para AC01.

## Goals / Non-Goals

El operador privado podrá iniciar, revisar y consultar el flujo sin mantener una petición o conexión PostgreSQL abierta durante la espera humana. Se preservan la autoría de las horas, la procedencia de las referencias y el saldo disponible al cruzar cada pausa. El proyecto comprende la API de Python y las pruebas académicas internas. Sigue vigente la frontera React → Go → Python para los clientes de aplicación.

## Decisions

| Decisión ratificada | Aplicación en el diseño |
|---|---|
| SR-D01 · Orquestación independiente | Segundo builder con estado tipado, nodos asíncronos y dependencias inyectadas desde `app/dependencies.py`. El builder de S13 sigue siendo el destino de sus consumidores. |
| SR-D02 · Activación | Interruptor independiente para Refined y otro para propuestas, ambos con valor inicial falso. Configuración en `app/config.py`. Cubrir los cuatro casos de activación S13/Refined. |
| SR-D03 · API interna | Las siete operaciones de R02, R08, R09 y R12 usan `require_estimate_key`, límites de petición y errores saneados. La clave compartida sirve al operador único. El registro Refined filtra UUID antes de consultar un checkpoint. |
| SR-D04 · Configuración efectiva | Resolver una vez opciones de retrieval y generación. Extraer de `generation/rag/task_hours.py:171` la lógica compartida de estimación y síntesis manteniendo orden, errores y procedencia. Guardar una lista explícita de opciones serializables. Revalidar autorización y compatibilidad de la tarea antes de reutilizar caché o cliente. |
| SR-D05 · Recuperación selectiva | Separar de `domain/task_recovery.py:330` la fase posterior a la estimación. La entrada histórica obtiene el resultado por `estimate_all()`. El join lo aporta desde el reducer y comprueba identidad, orden y cardinalidad antes de seleccionar. |
| SR-D06 · Análisis | Derivar en Python ratio respaldado, cobertura, falta de análogo, contradicciones y fiabilidad menor que 0,35. El LLM explica puntos débiles sobre esos datos. Mantener separadas procedencia de la evidencia y edición humana. |
| SR-D07 · Almacenamiento del proveedor | Reutilizar el agente y sus herramientas con una estrategia de continuación local exclusiva de Refined. El adaptador actual rechaza `previous_response_id` con `store=False` (`foundation/llm/responses.py:126`). La primera llamada también requiere un destino que admita el protocolo completo. Verificar argumentos, correlación de llamadas y respuestas de herramientas y elementos de contexto requeridos con el SDK simulado. Si falta soporte, fallar antes del despacho. El modo histórico conserva su contrato. |
| SR-D08 · Reanudación exclusiva | Usar una actualización condicional de la fila del workflow en PostgreSQL por UUID, gate, versión y estado pendiente. Los dos handlers llaman al mismo servicio. Validar, reclamar y registrar el identificador del intento en una transacción breve. |
| SR-D09 · Rechazos | Cada rechazo termina en `completed / needs_review`. El primer gate impide despachar ramas y el segundo impide generar una propuesta. |
| SR-D10 · Edición | En Gate 1 admitir nombres/descripciones de tareas y estructura editada. En Gate 2 admitir horas manuales finitas y no negativas por clave existente. Conservar horas derivadas y referencias originales. Proyectar el valor efectivo y su procedencia y recalcular los totales y los indicadores. |
| SR-D11 · Propuesta | Una revisión final inmutable identifica estimación e informe. Reservar en PostgreSQL una única generación por workflow y revisión para nodo y HTTP. Servir el resultado confirmado. Un intento en curso o incierto no genera un segundo despacho. |
| SR-D12 · Pool y paralelismo | Reutilizar el saver y el pool de la aplicación al activar cualquiera de los grafos. Mantener máximo 2 conexiones compartidas entre ambos en ese lifespan y el orden de adquisición y liberación. Configurar la concurrencia de Send por separado, con 8 como referencia de `MAX_CONCURRENT_SEARCHES`, sin subir el pool. |
| SR-D13 · Presupuesto | Usar un saldo persistente de workflow con reservas por intento y las primitivas existentes de tarifas, topes de salida, tokens y medición. Cada rama y cada reanudación comparten el mismo saldo. |
| SR-D14 · Actividad | Consumir `astream(stream_mode="updates")` en una tarea supervisada por el lifespan. Proyectar eventos por lista permitida y permitir polling HTTP. El saver es la fuente de la pausa y el estado confirmado. |
| SR-D15 · Continuidad | Separar checkpoint de grafo, control durable de ejecución y runtime reconstruible. Reconciliar tras reinicio o pérdida del ejecutor mediante revisión e intento, con recuperación de estado y bloqueo de efectos inciertos. |
| SR-D16 · Benchmark | Ensayar las tres modalidades sobre la misma estructura y los mismos resultados simulados. Publicar condiciones, repeticiones, tiempos de ramas, etapa y total y cocientes respecto a Send. Excluir espera humana. |

### Secuencia y datos de revisión

1. Clasificar y reformular con salida estructurada. Entregar a estructura mediante `Command(goto, update)` un brief convertible a `EstimationQuery` sin otra clasificación. El esfuerzo se resuelve por complejidad y se aplica en el adaptador a partir del snapshot. Estructura devuelve módulos y tareas sin horas.
2. Al llegar a Gate 1, ejecutar primero `interrupt()`. El servicio expone gate y versión solo una vez confirmada la pausa. El resume suministra `Command(resume=decision)`. El nodo escribe después solo decisiones y campos de último valor. El esquema distingue ausencia de `modules` de una lista vacía. Rechazar claves repetidas y excesos antes de consumir el gate. Reutilizar el techo de 150 tareas del servicio de horas con un caso explícito para cero.
3. Asignar la posición aprobada y un identificador opaco por rama. El reducer combina por (módulo, tarea): prevalece la revisión mayor, un replay idéntico es idempotente y dos resultados divergentes de una misma revisión marcan la clave como `TaskResultConflict`, que la consolidación rechaza (B01-R1, R05 enmendado en A01-R2 con autorización del propietario). El join recompone en orden aprobado independientemente de llegada o replay y acepta una actualización tardía solo de la revisión correspondiente. Con cero tareas se llega al mismo join sin búsqueda. El resultado de recuperación se consolida atómicamente y un segundo `Command` da paso a análisis.
4. Gate 2 sigue la misma regla de interrupt y versión. El cuerpo incluye `validated`, ediciones de horas por clave y `want_proposal`. Referencias, `has_match`, alcance, totales y estado son campos protegidos. Conservar las horas manuales en un campo separado. Para una tarea con evidencia y edición manual, distinguir que existe un análogo de que la cifra final proceda de él. El informe final identifica ambas procedencias. Construir y renderizar en código las cifras, el alcance y las referencias de la propuesta desde la revisión. Analysis y Proposal solo devuelven referencias tipadas a datos autorizados, sin texto libre, y una narrativa de análisis aceptada se invalida si cambian tras Gate 2 los datos que recibió el agente (A01-R1).

### Operaciones y errores

| Método y sufijo de `/v1/estimate/graph` | Efecto observable |
|---|---|
| POST raíz | Recibe la transcripción, asigna UUID y devuelve el primer gate confirmado. |
| POST `/{id}/resume` | Recibe gate, versión y decisión. Devuelve el siguiente gate o el resultado terminal. |
| GET `/{id}/state` | Devuelve la proyección persistida, la revisión y el gate consumible si existe. |
| POST `/stream` | Acepta inicio durablemente y devuelve 202 con el UUID para polling. |
| POST `/{id}/resume-stream` | Confirma la reclamación y devuelve 202 con el mismo UUID. |
| GET `/{id}/progress` | Devuelve estado y eventos recientes, incluidos contadores y fallo saneado. |
| POST `/{id}/proposal` | El POST expresa la solicitud explícita sobre la última revisión validada. El flag y el control de consumo se aplican igual que en el nodo. |

Los routers validan forma y delegan en el servicio. Una clave inválida produce 401. Con clave válida, la función deshabilitada se trata como indisponible para el operador (404). Una consulta por UUID desconocido devuelve 404. Una revisión obsoleta, un gate distinto o la falta de un gate consumible devuelve 409. Un cuerpo mal formado o una edición inválida del gate vigente devuelve 422 saneado sin eco del payload. Registrar por separado el fallo de una petición posterior de propuesta para conservar el resultado de negocio ya validado.

### Consistencia entre checkpoint y operaciones externas

- **Estado durable.** Guardar UUID, tipo de workflow, versión, estructura aprobada, decisiones mínimas, referencias y resultados, snapshot de opciones, reservas y gasto confirmado. Reconstruir clientes, autorización efectiva, observadores y conexiones desde el composition root. Excluir credenciales y objetos de ejecución del estado. Documentar acceso y retención de las revisiones privadas, incluida la transcripción presente en checkpoints anteriores.
- **Propiedad de ejecución.** Una transacción reclama la revisión y asigna un identificador de ejecución. Un segundo escritor comprueba esa revisión y titularidad antes de avanzar o publicar. Señal de vigencia acotada y reconciliación al arrancar y durante el servicio distinguen un ejecutor activo de uno perdido. Nunca mantener la transacción abierta durante una llamada externa o una pausa. Las mismas reglas cubren solicitud bloqueante y ejecución asíncrona.
- **Ventana entre escrituras.** El saver y el registro de control pueden confirmar en instantes diferentes. Publicar `paused` solo cuando el checkpoint contenga el interrupt correspondiente. Si el checkpoint alcanzó el siguiente gate o END antes de actualizar el registro, reconstruir su proyección idempotentemente. Si solo quedó la reclamación o un intento incierto y no existe avance confirmado, registrar fallo saneado y conservar reservas inciertas. Una decisión consumida no se vuelve a aceptar. Verificar estas ventanas con fallos inyectados.
- **Reserva por intento.** Dentro de la misma transacción verificar el saldo del workflow y la unicidad de (operación lógica, revisión, rama, intento). Reservar el peor caso antes de permitir tráfico. Incluir los intentos correctivos estructurados y controlar o deshabilitar reintentos ocultos del SDK. Liquidar una vez con uso medido, liberar excedente confirmado y mantener la reserva ante una respuesta perdida. Un coste desconocido o una liquidación superior a la cota detiene nuevos despachos y deja evidencia del consumo conocido. Los límites técnicos no conceden autorización económica.
- **Observabilidad.** Adaptar `domain/graph/nodes.py:124` para registrar un span por ejecución de nodo, distinguir pausa de fallo y aceptar actualizaciones `Command`. Registrar solo identificadores opacos, nodo, etapa, duración, resultado y contadores acotados. Obtener el estado final de PostgreSQL aunque el historial de actividad haya expirado. El cierre drena o cancela las tareas supervisadas antes de liberar recursos dentro del plazo total de limpieza.
- **Dependencias.** Inyección asíncrona desde `dependencies.py`, montaje en `main.py` y schemas de API tipados. Respetar la dirección de imports entre dominio, generación y persistencia. Los handlers no construyen clientes, políticas ni agentes. Reutilizar almacenamiento del homelab únicamente a través de las dependencias del servicio y usar PostgreSQL efímero en pruebas.

## Risks / Trade-offs

| Riesgo | Tratamiento y evidencia |
|---|---|
| Pausa reproducible y llamada externa incierta | Probar caída antes y después de reclamar, despachar, liquidar y confirmar el checkpoint. La idempotencia del reducer solo cubre el estado. |
| Replay de herramientas o pérdida de contexto con `store=False` | Comprobar en B03 payloads completos de dos iteraciones con fake del SDK. Ante incompatibilidad usar el fallo cerrado de SR-D07 y conservar el bloqueado en la evidencia. |
| Datos sensibles en errores de validación, eventos o trazas | Probar centinelas en rutas síncronas, asíncronas y fallos de proveedor o PostgreSQL. La exportación requiere autorización separada. |
| Lentitud con pool de dos conexiones | Medir esperas, ramas y overhead bajo igual carga. Un resultado más lento sigue siendo evidencia válida de SR-D16. |
| Confundir evidencia funcional y semántica | Mantener el FAIL de recuperación efectiva de S12 y las limitaciones de S13, F10 y Audit Remediation. Fakes y benchmark no acreditan calidad real ni disponibilidad de un modelo. |

## Migration Plan

Implementar B01–B08 según las tareas, con ambas capacidades nuevas apagadas. El esquema auxiliar de Refined debe ser aditivo, idempotente y aislado de hilos históricos. Validar en un proyecto Compose propio. Para retirar actividad, cerrar la admisión y drenar o reconciliar trabajos antes de apagar Refined. Conservar checkpoints y contabilidad conforme a la política académica. No reutilizar autorizaciones históricas de gasto, retención o telemetría.

## Open Questions

Las dieciséis decisiones están ratificadas. Quedan por medir en B05–B07 la concurrencia apropiada dentro de la cota, los plazos de reconciliación, el tamaño y TTL del feed y el overhead de checkpointing. Documentar los valores elegidos y probar sus límites. La viabilidad de continuación local se comprueba con el lock del destino y el criterio de bloqueo de SR-D07. Una incompatibilidad que exija cambiar el contrato o ampliar alcance se eleva al propietario antes de continuar.
