# Tasks

B00.1 entrega planificación. Todas las casillas representan trabajo posterior sujeto a autorización. Los bloques siguen el orden de dependencias y se pueden subdividir en sesiones de 30–45 minutos. Las pruebas dirigidas de cada bloque se ejecutan en Docker con fakes y un proyecto `verify-*` propio.

## 1. B01 · Estado, schemas y reducer

- [x] 1.1 Definir estado serializable, UUID, revisiones, decisiones discriminadas y campos de último valor. Probar round-trip, tipos estrictos, claves duplicadas, número máximo de tareas y distinción entre módulos omitidos y vacíos.
- [x] 1.2 Construir el reducer por (módulo, tarea) y helpers de consolidación. Probar actualización repetida, reemplazo por clave, llegada fuera de orden y entrada vacía.
- [x] 1.3 Separar horas derivadas, horas manuales y referencias. Probar totales, confianza y ratio para cero tareas, tarea sin análogo y edición sobre una tarea respaldada. Rechazar valores negativos, no finitos y campos protegidos.

## 2. B02 · Clasificador, estructura e interrupts

- [x] 2.1 Inyectar clasificador estructurado y adaptar estructura con mapa de esfuerzo. Verificar un Command a estructura, el brief transmitido y el payload efectivo para low, medium y high. Probar bloqueo F10 y regresión de la etapa histórica.
- [x] 2.2 Implementar ambos gates con interrupt antes de efectos. Con MemorySaver comprobar edición, omisión, lista vacía, rechazo de cada gate y ausencia de escrituras duplicadas tras resume. Probar schemas inválidos sin avanzar la revisión.
- [x] 2.3 Probar las ediciones permitidas en Gate 2 y actualizar los indicadores después del override. Añadir a la documentación ejemplos de ambas decisiones y cotejarlos con sus schemas.

## 3. B03 · Send, snapshot y recuperación

- [x] 3.1 Extraer la operación de horas por tarea que comparte el estimador existente. Comparar tareas, vecinos, rangos y orden con fakes para modo, reranking, modelos de síntesis, toggles y fallos. Mantener las pruebas previas de horas y síntesis.
- [x] 3.2 Conectar Send al reducer y al join. Con barreras y contadores verificar N ramas para N tareas, techo de concurrencia, un join, ruta de cero tareas y cero ramas para Gate 1 rechazado.
- [x] 3.3 Separar la fase de recuperación sobre el resultado inicial completo. Instrumentar llamadas para probar cero nuevas pasadas iniciales, una recuperación conjunta como máximo y preservación de tareas fundamentadas, incluso con contradicción o baja fiabilidad. Probar desalineación y descarte atómico ante límites. Ejecutar regresión del conductor histórico.
- [x] 3.4 Adaptar la continuación local del mismo agente en modo Refined. Con un fake del SDK verificar dos iteraciones y llamadas de herramienta correlacionadas, payloads con `store=False` y ausencia de `previous_response_id`. Ante un destino incompatible comprobar cero despachos. Contrastar el payload histórico en sus pruebas existentes.

## 4. B04 · Análisis, propuesta y composición

- [x] 4.1 Componer builder independiente, segundo Command, Analysis Agent y ReliabilityReport. Con fakes verificar las señales, el umbral estricto 0,35, el ratio determinista y el tratamiento de una cifra inventada por el LLM.
- [x] 4.2 Implementar el servicio de propuesta con revisión e informe validados, condición del nodo y reutilización por revisión. Con almacenamiento simulado probar rechazo previo, flag apagado, petición explícita posterior y coincidencia de cifras, alcance y referencias.
- [x] 4.3 Incorporar runner académico con `--memory --stub` y autoaprobación de dos gates. Ejecutarlo en Docker sin credenciales, con fakes para todas las operaciones externas. Verificar END, el mismo hilo, dos decisiones y un límite finito de recursión. Documentar el comando reproducible.

## 5. B05 · API, persistencia, presupuesto y lifecycle

- [ ] 5.1 Componer habilitaciones y recursos en el lifespan. Probar las cuatro combinaciones S13/Refined, pool compartido con máximo 2, setup idempotente, fallo de adquisición, cancelación, orden de cierre y aislamiento entre aplicaciones.
- [ ] 5.2 Implementar registro durable, reserva atómica por intento y liquidación idempotente. Probar en PostgreSQL efímero la carrera por el último saldo, intentos correctivos, embeddings, síntesis, recuperación y propuesta, tarifa desconocida y respuesta perdida. Comprobar el saldo después de un reinicio.
- [ ] 5.3 Montar inicio, resume bloqueante, estado y propuesta. Probar autenticación, flag, UUID, aislamiento de hilos S13, errores saneados, revisión persistida y deduplicación de propuestas concurrentes sin reejecutar el grafo. Documentar payloads, respuestas y estados.
- [ ] 5.4 Implementar la reclamación de ambos consumidores y recuperación del estado durable. Con dos conexiones independientes probar revisión inválida que permanece consumible, versión obsoleta, un único ganador y 409 del competidor. Reiniciar con una aplicación nueva en cada pausa y verificar referencias, opciones F10, datos y consumo.
- [ ] 5.5 Reconciliar trabajos que perdieron al ejecutor. Inyectar caídas entre reclamación, despacho, checkpoint, liquidación y publicación. Probar resolución acotada del estado running, preservación de reservas inciertas, ausencia de replay facturable y liberación de conexiones durante la espera humana.

## 6. B06 · Streaming interno y actividad

- [ ] 6.1 Montar inicio y resume asíncronos con 202 y polling de progreso. Probar con barreras la carrera HTTP real entre resume y resume-stream y que la reclamación está confirmada antes de 202. Probar fallo tras 202, cierre del trabajador y consulta posterior al reinicio.
- [ ] 6.2 Proyectar updates en un feed acotado con TTL, IDs opacos y contadores. Verificar orden observable, caducidad, límite de entradas y persistencia separada del estado terminal. Documentar límites del trabajo en segundo plano y de retención de checkpoints.
- [ ] 6.3 Instrumentar nodos y ramas con spans saneados. Probar solapamiento con observador local y usar centinelas en errores de proveedor, SQL, transcripción y decisión. Comprobar ausencia de contenido en logs, feed, spans y respuestas de error. Verificar exportación apagada por defecto.

## 7. B07 · Verificación integrada y documentación

- [ ] 7.1 Ejecutar E2E en Docker con FastAPI, PostgreSQL efímero, proveedores simulados y la fixture local `data/complexity_router/transcripts/c02_academic_complex.txt` (SHA-256 `cc8cd536db246b2d5b189e746c990927c8c4d71abab2eee91fe2dc8ef5303c35`). Acreditar START → Gate 1 → RESUME → Gate 2 → RESUME → END con igual UUID, ramas previstas, persistencia y trazas por nodo.
- [ ] 7.2 Comparar secuencial controlada, `estimate_all()` concurrente y Send en condiciones equivalentes. Registrar repeticiones, tiempos por rama, fan-out, join, recuperación, checkpointing y total sin espera humana, con `t_secuencial/t_send` y `t_estimate_all/t_send`. Declarar las condiciones y limitaciones de los stubs.
- [ ] 7.3 Ejecutar regresión y linters de cierre solicitados en Compose, comprendidos api-test, api-lint, web-test, web-lint, react-test y react-build. Verificar explícitamente REST/SSE existentes, capas, S13, F10 y Audit Remediation. Para evidencia reutilizada registrar SHA, archivos y diff que pruebe su vigencia. Registrar cualquier fallo sin ajustar expectativas para ocultarlo.
- [ ] 7.4 Completar la sección «Session 13 – Refined (multi-agent live flow)» del README de Python con diagrama Mermaid, endpoints, ambos resumes, capacidades portadas/omitidas y pruebas. Consolidar en `verification.md` resultados por AC, privacidad, costes, limitaciones y FAIL históricos. Comprobar los ejemplos contra los contratos ensayados. Revisar AGENTS.md solo si cambia la descripción arquitectónica compartida.

## 8. B08 · Cierre OpenSpec y publicación condicionada

- [ ] 8.1 Contrastar requisitos y evidencia AC01–AC20, incluidos pendientes y evidencia negativa. Verificar equivalencia de deltas y especificaciones sincronizadas, archivado y `openspec validate --all --strict`. Revisar diff y retirar únicamente recursos temporales propios tras respaldar la evidencia.
- [ ] 8.2 Verificar el estado de Git y el destino Duberney02/master-ai-engineering. Publicar la rama solo si existe autorización vigente para push y registrar su URL y SHA verificados. PR y merge requieren autorización posterior independiente.

## Trazabilidad de aceptación

Los identificadores conservan su significado original. R01–R13 corresponden al delta de workflow. «Recuperación» remite también al delta de `estimator/selective-task-recovery`.

| AC original | Requisito | Decisiones | Tareas y evidencia principal |
|---|---|---|---|
| AC01 · Grafo S13 original preservado | R01, R02 | SR-D01, SR-D02, SR-D03 | 5.1, 7.3 · matriz de activación y regresión histórica REST/SSE |
| AC02 · Classifier y Command | R03, R06 | SR-D01, SR-D04 | 2.1, 4.1 · salida estructurada y dos traspasos observados |
| AC03 · Mapping de reasoning effort | R03, R06 | SR-D04 | 2.1, 5.4 · tres niveles, payload y rechazo F10 |
| AC04 · Gate 1 | R04, R09 | SR-D08, SR-D09 | 2.2, 5.4 · interrupt, edición, aprobación y rechazo |
| AC05 · Fan-out dinámico | R05 | SR-D01, SR-D12 | 3.2 · N tareas, N ramas y concurrencia medida |
| AC06 · Fan-in | R05, R06 | SR-D05, SR-D12 | 3.2, 3.3 · una consolidación |
| AC07 · Reducer idempotente | R05 | SR-D01, SR-D10 | 1.2, 3.2 · claves únicas, replay y orden |
| AC08 · Cero tareas | R04, R05 | SR-D01, SR-D09 | 2.2, 3.2 · join sin búsqueda |
| AC09 · Recuperación reutilizada | R06, R11, Recuperación | SR-D04, SR-D05, SR-D07 | 3.1, 3.3, 3.4 · sin segunda pasada, selección y payload efectivos |
| AC10 · ReliabilityReport | R07 | SR-D06, SR-D10 | 1.3, 4.1 · métricas deterministas y puntos débiles |
| AC11 · Gate 2 | R04, R07 | SR-D08, SR-D09, SR-D10 | 2.2, 2.3, 5.4 · overrides válidos, totales y rechazo |
| AC12 · Proposal Agent | R08, R11 | SR-D10, SR-D11, SR-D13 | 4.2, 5.3 · revisión validada, endpoint independiente y deduplicación |
| AC13 · Persistencia PostgreSQL | R09, R10 | SR-D08, SR-D12, SR-D15 | 5.4, 5.5, 7.1 · reinicio en ambos gates con el mismo hilo |
| AC14 · Seguridad de resume | R02, R09 | SR-D03, SR-D08 | 5.3, 5.4, 6.1 · 422 sin consumo, 409 y carrera entre rutas |
| AC15 · Actividad y streaming | R02, R12 | SR-D03, SR-D14, SR-D15 | 6.1, 6.2 · 202, polling, TTL y fallo terminal |
| AC16 · Privacidad | R02, R11, R12, Recuperación | SR-D03, SR-D07, SR-D14 | 3.4, 6.3 · payload efectivo y centinelas en telemetría |
| AC17 · Presupuesto | R06, R08, R11 | SR-D04, SR-D11, SR-D13 | 5.2, 5.5 · reserva compartida, intento incierto y saldo tras reinicio |
| AC18 · Lifecycle | R01, R10 | SR-D02, SR-D12, SR-D15 | 5.1, 5.5, 6.1 · adquisición parcial, cancelación, liberación y reconciliación |
| AC19 · Benchmark | R13 | SR-D16 | 7.2 · tres modalidades y dos razones de tiempos |
| AC20 · Cierre | R01, R13 y ambos deltas | SR-D01, SR-D16 | 7.1, 7.3, 7.4, 8.1 · evidencias, suites, lint, documentación y strict |

### Entornos y permisos de verificación

V1 usa MemorySaver y fakes. V2 incorpora PostgreSQL efímero y V3 verifica FastAPI dentro de Docker. V4 compara con proveedores simulados. Antes de cargas pesadas comprobar almacenamiento, detenerse ante errores de E/S y serializar con `HEAVY_LOCK`. V6 cubre regresión y linters. V5, si se solicita después, necesita autorización específica de presupuesto, modelos, corpus, persistencia y exportación de telemetría. Registrar la ausencia de V5 como limitación semántica. Ningún test automatizado usará proveedores reales.
