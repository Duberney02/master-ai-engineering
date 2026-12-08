# Tasks

Todo se ejecuta en Docker, en proyectos Compose propios (`-p verify-s13r-<nombre>`), con:
- proveedores fake en la frontera del SDK o del transporte;
- PostgreSQL efímero cuya pertenencia al proyecto se comprueba;
- los controles H3 de F10;
- `HEAVY_LOCK` para las cargas pesadas, la guardia EXT4 y el bloqueo de salida externa;
- la interpolación de Compose, el entorno heredado y el dotenv de Python neutralizados.

No hay llamadas reales ni exportaciones externas, y la limpieza se limita a los recursos de los proyectos propios.

Clases de evidencia (ver `design.md`):
- **RED/GREEN:** la prueba reproduce el defecto concreto sobre `b027dd6` y pasa tras la corrección.
- **GREEN/GREEN:** la base ya satisface la propiedad observada.
- **Inspección:** revisión documental.

Si una prueba prevista como RED pasa sobre la base, se revisan primero el estímulo, el control positivo y la fuerza de la aserción. Solo si los tres son correctos y la base cumple la misma aserción se registra como GREEN/GREEN, con su justificación. Cada aserción se clasifica por separado. Cero envíos en baseline no acredita rechazo de arranque ni ausencia de instalaciones nuevas de un intento rechazado.

Referencias:
- **AC:** los criterios AC01–AC23 de este cambio.
- **T:** las decisiones técnicas de `design.md`.
- **R, O y N:** hallazgos de las auditorías documentales R1 y R2.

## 0. Preparación

- [x] 0.1 Registrar los resultados históricos, incluido FAILED de R3, el veredicto de la auditoría independiente R4 de C01–C05, la revisión AI-05 y la autorización expresa de implementación del propietario. Si alguna revisión pide cambios, actualizar los artefactos con `/openspec-update-change` antes de seguir. Verificación: referencias registradas y `openspec validate session-13-audit-remediation --strict` favorable.
- [x] 0.2 En un proyecto propio, ejecutar:
  - los controles H3 de F10 (`selftest`, `sentinels` y `topology`), la guardia EXT4, el bloqueo de salida y la comprobación de pertenencia del PostgreSQL efímero;
  - la línea base `api-test` sobre `b027dd6`.

  Conservar resultados y fallos históricos conocidos en `.verification/`. Verificación: controles favorables y recuento base registrado (R10).

## 1. Integridad y caché (A4; R05, R06; B04)

- [x] 1.1 Añadir a `tests/test_graph_s13.py` y `tests/test_adaptive_integration.py` las pruebas de status y su efecto en la caché exacta y en la idempotencia.
  - RED/GREEN, todos con referencias válidas suficientes:
    - componente desconocido;
    - componente duplicado por alias que además contiene un ID inexistente (se registran ambas infracciones y la fila descartada no aporta evidencia);
    - ID inexistente, repetido o ajeno.
  - RED/GREEN: gate degradado con confianza ya baja; discrepancia de la narrativa.
  - GREEN/GREEN: fallo fatal con error saneado; todas las condiciones satisfechas con `validated` y entrada escrita.
  - Verificación: los casos RED fallan sobre la base por la causa de A4 (AC10, AC11, AC12).
- [x] 1.2 Sembrar entradas `s13-v1` de resultados del motor y de RAG en la caché exacta y en la idempotencia, con el motor activo.
  - RED/GREEN: las semillas no se sirven y las nuevas entradas válidas se escriben y se sirven con `s13-v2` y su procedencia.
  - GREEN/GREEN: claves sin cambio con el motor apagado; ningún borrado de Redis.
  - Verificación: AC12, AC21.
- [x] 1.3 Implementar T16, T7 y `ENGINE_VERSION = "s13-v2"` (T9). Verificación: GREEN de 1.1 y 1.2, y `test_ac06_*` y `test_ac13_cache_namespace_*` en verde (AC10–AC12, AC21).
  - R2 (AC12): regresión dirigida de entradas `s13-v1` inaccesibles y aciertos `s13-v2` completos en ambos almacenes. La procedencia incompleta dentro de `s13-v2` se rige por 4.1.

## 2. Privacidad (A1; R02; B02)

- [x] 2.1 Ampliar la sonda de privacidad, `tests/test_privacy_s13.py` y `tests/test_trace_correlation_s13.py`, e inspeccionar que ningún handler lee `traceparent`, `tracestate` ni `baggage`.
  - RED/GREEN: canario con formato admitido en `X-Request-ID`.
  - RED/GREEN: canarios en un segmento de ruta, `User-Agent`, `Host`, `traceparent`, `tracestate` y `baggage`, en peticiones válidas, 422 y fallidas, buscados en spans, eventos, mensajes, recursos, baggage y OTLP serializado.
  - RED/GREEN: el mismo UUID de servidor en `graph.run` y en los cinco nodos.
  - GREEN/GREEN, en pruebas separadas:
    - jerarquía HTTP → `graph.run` → cinco nodos con IDs reales de span y cabecera `X-Request-ID` de la respuesta;
  - Propagación legítima: comparar la identidad del propagador antes de configurar y después de instrumentar, la inyección saliente, la extracción de otra aplicación y las cabeceras del contrato. Clasificar cada aserción por separado según la base.
  - Verificación: AC01 RED sobre la base; AC02 separado en jerarquía GREEN/GREEN y UUID RED/GREEN.
- [x] 2.2 Implementar T1 y T17: plantilla de ruta, eliminación de atributos derivados del cliente, filtro de propagación por aplicación envolviendo el `build_middleware_stack` instrumentado, sin cambiar el propagador global y sin puente de logs. Verificación: GREEN de 2.1, y pruebas de `request_id` y de contrato HTTP en verde (AC01, AC02, AC22).

## 3. Exportación denegada por defecto (A2; R01; B02)

- [x] 3.1 Montar sumideros sintéticos en el proyecto aislado y un contador por ruta, con espera acotada.
  - Controles positivos independientes para trazas, logs, métricas y validación nativa de token. Cada control usa su mismo transporte efectivo. Se vacían las señales por separado y no se usa el valor de retorno de `force_flush()` como evidencia.
  - Con motor activo y ambos valores de `LOGFIRE_EXPORT_ENABLED`, probar endpoints OTLP, selectores, configuración de archivos y directorios efectivos, credenciales sintéticas, recursos y detectores y `OTEL_PROPAGATORS` en un proceso fresco. Acreditar rechazo antes de la importación relevante o de la configuración, según la fuente.
  - En el transporte nativo sintético, observar el destino y la validación del token por separado de cada señal. Ejercitar proxy, CA y credenciales ambientales de Requests, y redirección sintética fuera del origen aprobado. Sin token, o con exportación apagada, observar cero validaciones y cero envíos.
  - Clasificación por aserción. RED/GREEN para el rechazo nuevo y para los envíos indebidos observados en baseline. GREEN/GREEN solo para obligaciones idénticas ya cumplidas, por ejemplo cero envíos al carecer de endpoint y autorización. Un proveedor ajeno inerte u operativo se conserva intacto tras el rechazo. Su presencia no es una prueba de exportación.
  - Verificación: registrar estímulo, positivo, versiones fijadas y resultados por aserción (AC03, AC04).
- [x] 3.2 Implementar T2 y T19. Aplicar la política antes de imports con efecto y antes de configurar, con el transporte y la identidad de autorización propios, y propagar el error saneado en `main.py`. Adaptar la sonda a OTLP serializado inyectado y verificar que el arranque versionado excluye autoinstrumentación. Ajustar el comentario de Compose sin cambiar su configuración operativa.
  - Verificación GREEN de 3.1: cada intento rechazado añade cero proveedores, deja intactos los preexistentes y no inicia validación ni envíos. Los controles positivos por ruta y señal siguen observables.
  - Arranque válido con exportación apagada: cero conexiones, sin medición operativa ni exportación de métricas aunque exista un proxy inerte, y spans redactados en memoria con claves de recurso documentadas.
  - Dos aplicaciones activas con la misma autorización reutilizan la configuración sin publicar otro proveedor ni repetir validación. Una credencial sintética distinta para la misma URL regional provoca rechazo. La aplicación apagada carece de span HTTP entrante propio y de filtro. Comparar propagador e inyección según 2.1.
  - Criterios: AC01–AC04, AC21.

## 4. Snapshot, procedencia y economía (A3, A5; R03, R04; B01, B03)

- [x] 4.1 RED/GREEN en `tests/test_graph_preflight_s13.py` y `tests/test_adaptive_integration.py`, con fakes de Redis y reloj fijado:
  - override del primario sin `GENERATION_MODEL`; override cambiado entre los dos intentos; precedencia de `GENERATION_MODEL` y `AGENT_MODEL` sin efecto;
  - contador de resoluciones de configuración en pipeline, sesiones y `from-transcript`, con acierto y con fallo de caché, y cambio de override entre dos solicitudes;
  - Redis bloqueado en la lectura de overrides, del namespace, de la caché exacta y de la idempotencia, con entrada existente y sin ella: `timeout` controlado dentro del plazo;
  - replay con reloj fijado tras la retirada, la misma `idempotency_key`, el mismo namespace y una entrada existente: error saneado, sin clasificación, grafo ni proveedor, y sin reescritura;
  - exacta con reloj fijado y el mismo namespace: destino vigente con origen retirado, incompatible o incompleto, que descarta y vuelve al flujo con destino comprobado. Caso separado con destino actual retirado o incompatible para la estrategia del acierto, que falla sin servir, clasificar, generar, sustituir el ID ni usar fallback. Usar una entrada RAG con primario retirado y fallback que respondió aún válido, y una entrada LangGraph cuyo modelo seleccionado ya no sea utilizable. Observar la validación de las opciones del destino actual;
  - sembrar fallbacks y snapshots reportados con opciones incompatibles o retirada, sin alterar el namespace. Distinguir entrada corrupta (ausencia) de replay interpretable con procedencia incompleta (rechazo sin efectos). Verificar acierto válido y acierto RAG independiente de un destino LangGraph sin uso;
  - destino retirado o sin tarifa cuando el router elige el motor en fallo de caché, y coherencia de identidad en namespace, preflight, payload, procedencia y registros.
  - R2 (AC08 y AC12): con una petición suspendida tras calcular la clave, cambiar los overrides de recuperación y calidad y completar una segunda petición. Comprobar los valores de ambas en LangGraph y RAG, con una sola lectura por petición. Sembrar procedencia sin uso en la misma clave y comprobar la regeneración en exacta y el rechazo saneado sin efectos en idempotencia. Evidencia RED/GREEN en `verification.md`.

  GREEN/GREEN: acierto RAG legítimo con el destino de selección no utilizable y solicitud RAG no rechazada. Verificación: los casos RED fallan sobre la base por la causa de A5 y O01 (AC08, AC12).
- [x] 4.2 Verificar T5, T6 y T18 con fakes por adaptador en la frontera del SDK o del transporte. Los casos de Anthropic que observan uso ejercitan el adaptador con fake aislado. La selección de producción para ese destino sigue cerrada.
  - Capturar los mensajes reales ASCII, acentos, CJK y emoji, además de vacío y máximos. Contrastar roles y los tres tokens de framing por mensaje y petición con la fórmula de T5. Usar la base exacta de `gpt-4o-mini` con reloj dentro de su vigencia, y después de la retirada comprobar su rechazo. Comprobar tarifas por millón, correctivo completo y `max_completion_tokens`.
  - Caso de saldo RG con preflight inicial admitido: inyectar uso de entrada observado superior a lo estimado, con salida dentro del límite. Elegir el dato según la desigualdad de T5, capturar el correctivo construido antes de la decisión de envío y afirmar cero peticiones del segundo intento. Para el exceso final (AC05), R1 acredita el rechazo con uso conservado en dos solicitudes consecutivas sobre el mismo almacén, sin persistir la completion ni reutilizar una entrada sembrada con la clave anterior.
  - Sin base o tarifa: cero llamadas de selección y de conteo externo, RAG atendido si su propio destino es utilizable.
  - Cubrir respuesta vacía con uso y sin uso, salida inválida medida, acierto local, error de transporte y cancelación tras recibir uso. Distinguir no enviado, acierto local, enviado y subtotal observado. Comprobar búsquedas y consumo en la salida real de `configure_logging("production", …)`.
  - Verificación: identificar la observación que falla en baseline, incluido el control positivo por destino. Criterios AC05, AC06 y AC09.

- [x] 4.3 Añadir los parámetros aditivos `allow_fallback` y `sdk_retries` (T4) hasta ambos adaptadores y `correction_limit` (T18), con valores por defecto históricos.
  - RED/GREEN: un error transitorio en la frontera del SDK produce una sola petición, sin reintento ni fallback.
  - GREEN/GREEN: `test_resilient_generation.py`, `test_router_provider_payload.py`, `test_model_lifecycle.py`, router y crítico, y una prueba de que los demás recorridos conservan reintentos, fallback y correctivo.
  - Criterios: AC07, AC22.
- [x] 4.4 Implementar T3 (resolución única dentro del plazo y `SelectionTarget`), T21 (procedencia y acierto utilizable), T5 (`BoundBasis` y guardia de saldo), T6 (`AttemptObserver`, búsquedas y cancelación) y T20 (campos seguros). Verificación:
  - GREEN de 4.1 y 4.2;
  - RED/GREEN de R1 en AC05 para la admisión económica antes de escribir completions y el aislamiento de la clave anterior. GREEN/GREEN del acierto legítimo y de los controles históricos dirigidos. Evidencia en `verification.md`;
  - R2: fijar recuperación y calidad dentro del plazo y compartir la copia entre namespace, LangGraph y RAG. Persistir el uso de la respuesta final con estado medido, desconocido o acierto local en ambos almacenes. Evidencia dirigida de R2, R1 y el camino apagado en `verification.md`. Corrección final H3 (candidata 205): la caché de completions guarda `sent_payload` junto al modelo reportado. Así, un acierto local conserva en la exacta y en la idempotencia el destino solicitado y el modelo reportado. RED/GREEN en «Corrección final H3 y H5»;
  - coste desconocido como `None`;
  - ningún canario en la salida del logger;
  - GREEN/GREEN de `test_store_omitted_and_explicit_and_output_limits_are_part_of_the_completion_identity`;
  - criterios AC05–AC09 y AC18.

## 5. Cancelación y confirmación (A6; R07; B05)

- [x] 5.1 Añadir pruebas de cancelación.
  - RED/GREEN en ASGI con motor activo: `http.disconnect` durante proveedor, retrieval y las tres fronteras de `idempotency.set`. Comprobar llamada cancelada, 499 saneado, acto de envío y estado efectivo de Redis.
  - Obligatorio en el arnés Go↔Python sobre grafo activo: desconectar ante Go en REST y SSE durante la selección y alrededor de las escrituras exteriores que aplique cada recorrido (`exact_cache.set` y `history.save`). Comprobar la barrera de envío y observar el almacén con una lectura independiente. Incluir control con motor apagado. Clasificar por aserción tras verificar estímulo y control.
  - Prueba conjunta RG por recorrido aplicable: tras el retorno del conductor con uso observado, desconectar durante una escritura exterior. Afirmar en la misma ejecución su estado efectivo, ausencia de operaciones posteriores, exactamente un evento terminal de cancelación con el uso observado y cero eventos de éxito. Incluir confirmación anterior, posterior a la desconexión e incertidumbre sin confirmar a través de barreras.
  - Caracterización conversacional GG por estado histórico: antes de `record_turn`, después de este sin entrar a compresión, dentro del detector y del resumen y en las fronteras del SQL. La consulta o solicitud siguiente comprueba par, metadatos, retirados, anclas, resumen y `last_turn`; observar la cola internamente si el contrato HTTP no la expone. Distinguir `history.save=None` de SQL confirmado. Incluir el control conectado con agotamiento interno de compresión y los casos históricos de cancelación y `from-transcript` apagado.
  - Verificación: AC09, AC13, AC14, AC22.
- [x] 5.2 Implementar T10 con el propietario exterior del registro de T6 y las fronteras de cada escritura. Preservar la traducción interior a 502, el 499 del helper y el apagado histórico. Verificar GREEN de 5.1 y las pruebas existentes de desconexión REST/SSE (AC09, AC13, AC14, AC22).

## 6. Lifecycle y recursos (A7; R08; B05)

- [x] 6.1 Inventariar los consumidores de `_graph_engine`, `_checkpoint_resources`, `_configured_export`, `close_history` y `close_engine` (incluido `tests/_trace_probe.py`). Verificar siempre el estado de los recursos.
  - RED/GREEN: salida excepcional, fallo de un cierre con otros pendientes, expiración de un cierre bloqueado, cancelación original y cancelación adicional. Aislar el reloj y observar el presupuesto total desde el inicio, sus cuotas, los intentos restantes y el propietario de cualquier cierre pendiente. Comprobar error original si no hubo cancelación, prioridad de la cancelación y registro saneado de cierres no confirmados. Repetir para fallo durante la adquisición parcial, incluido `setup()`; conservar el control histórico GG de cierre normal tras fallo parcial.
  - RED/GREEN con barreras: dos aplicaciones activas y pareja activa/apagada, con historial y retrieval después de salir una. Caso adicional: la nueva arranca mientras permanece bloqueado el cierre del último propietario. Verificar que espera o adquiere referencias separadas y que tras liberar el cierre anterior conserva historial y retrieval. Comprobar que la disposición solo afecta al dueño saliente.
  - GREEN/GREEN: dos ejecuciones con `asyncio.Barrier` en PostgreSQL efímero.
  - Prueba conjunta: el fallo de checkpoint posterior al uso observado comprueba a la vez `graph_persistence`, ausencia de historial, caché e idempotencia y consumo observado en el logger real.
  - R4 (H6): la prueba conjunta recorre `POST /api/v1/estimate` con historial SQL real y comprueba en la misma ejecución el 502 saneado, la ausencia de escrituras de negocio (exacta, semántica, idempotencia y fila SQL) y el terminal único con consumo en el logger de producción. GREEN/GREEN en `verification.md`.
  - R4 (H5): RED/GREEN del orden de cierre según la adquisición efectiva, con historial y retrieval creados en la primera solicitud después del checkpoint.
  - Corrección final H5 (candidata 205): RED/GREEN con lifespans solapados. Historial y retrieval se adquieren durante `saver.setup()`, después de abrir el pool del checkpoint. Evidencia en `verification.md`, «Corrección final H3 y H5».
  - Verificación: AC15–AC17.
- [x] 6.2 Implementar T11, T12, T22 y T19 con coordinación del alta y última salida, supervisión acotada y propiedad de cierres pendientes. Conservar el pool de una a dos conexiones y los límites globales. Los cierres siguen el orden inverso de la adquisición efectiva registrada al crear cada pool (R4, H5). La marca del checkpoint se toma al abrir su pool, antes de `saver.setup()`, y no al retornar la fábrica (corrección final H5). Verificar GREEN de 6.1, `test_graph_postgres_s13.py` y `test_layer_dependencies.py` sin excepciones nuevas (AC15–AC17, AC21).

## 7. Documentación y atributos (A8, A9; R09)

- [x] 7.1 RED/GREEN en `tests/test_observability_s13.py`:
  - destino y consumo de la selección en el span de `generate_estimate`;
  - consumo observado conservado tras un fallo de validación, de caché o una cancelación posterior;
  - consumo parcial sin coste cero;
  - juez omitido, ejecutado, invocado con fallo anterior a observar usage e invocado con fallo posterior a observarlo. Verificar que el gate vuelve al control por anclas y que el modelo, la invocación y el subtotal observado o desconocido se preservan en el span;
  - R3 (H4): juez con fallback por fallo transitorio del primario, con el SDK real sobre transporte sintético. Se conservan los dos envíos del adaptador y el consumo se agrega como conocido, desconocido o parcial, sin declarar total un subtotal parcial. Evidencia RED/GREEN en `verification.md`.

  Verificación: fallan sobre la base (AC20).
- [x] 7.2 Implementar los atributos de T15 con dos registros acotados. Usar T6 para selección y el observador independiente del adaptador del juez para validación. El observador conserva cada envío del adaptador y el juez los agrega todos (R3). Verificación: GREEN de 7.1, y redacción y canarios en verde (AC20, AC09, AC01).
- [x] 7.3 Inspección: actualizar `estimador-cag/ARCHITECTURE.md` según T14, sin alterar datos ni evidencias históricas.
  - Autorizaciones con finalidad, estado, vigencia y evidencia.
  - Capacidades aceptadas frente a no acreditadas.
  - `store=False` frente a checkpoints locales y permisos agotados.
  - Clasificación previa a la estrategia.
  - Recorridos.
  - Política de exportación y arranque controlado.
  - Procedencia de los aciertos.
  - Base de cota y su ausencia para Anthropic.

  Verificación: revisión cruzada registrada en `verification.md` (AC19).

## 8. Verificación integrada y cierre

- [x] 8.1 GREEN/GREEN con los interruptores apagados: `api-test`, `api-lint`, y regresión de frontera `web-test`, `react-test` y el arnés de integración Go↔Python según impacto, comparando con la línea base de 0.2. Comparar el evento y valores históricos del logger con ambas versiones apagadas (GG) y, por separado, el cambio de salida de T20 (RG): reaparecen exclusivamente los campos seguros que ya se emitían, se conserva el identificador local y no aparece `server_request_id`. En la prueba activa 2.1 aparece únicamente el UUID de servidor en los spans de grafo. Verificación: sin regresiones atribuibles (AC21, AC22). La evidencia integrada acreditada corresponde a la candidata 239, que incluye R1–R4, la corrección final H3 y H5 y la corrección de `test_trace08` (manifiesto `239`/`251`, registros `240`–`252` en `verification.md`). Supersede a la candidata 205. La candidata 222 no acreditó por el fallo intermitente de `test_trace08`.
- [x] 8.2 Consolidar en un único `verification.md`:
  - las evidencias por clase y la justificación de toda prueba prevista como RED que se registre como GREEN/GREEN;
  - la trazabilidad R01–R10, O01–O06, N01–N04, V01–V06 y G01 → C01–C05, A1–A9 y AC01–AC23;
  - las limitaciones: los fakes no acreditan calidad semántica; la base de OpenAI es una estimación conservadora documentada; Anthropic no tiene base.

  Después, retirar los recursos temporales propios. Verificación: trazabilidad completa y sin residuos Docker propios.
- [x] 8.3 Ejecutar `openspec validate --all --strict` y solicitar la auditoría independiente de Codex sobre la implementación. Verificación: validación favorable y veredicto satisfactorio registrado (AC23). La auditoría de la candidata 239 dio PASSED WITH FINDINGS, con H1–H6 resueltos. La corrección de P2 (sonda `_trace_probe.py`, manifiesto `262`) y la validación estricta (`261`, 71/0) están registradas en `verification.md`, sección 8.3.
- [x] 8.4 Con autorización del propietario, sincronizar los deltas, archivar el cambio, publicar la rama y abrir el PR hacia `master`. Verificación: CI en verde y merge autorizado por el propietario. Con la autorización de AI-07 se verificó la candidata 262 y se sincronizaron los deltas con equivalencia comprobada. El cambio se archivó con validación estricta antes y después (`verification.md`, sección 8.4) y se publicó la rama con su PR. El estado de la CI y el merge se resuelven en el PR y quedan a cargo del propietario.
