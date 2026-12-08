# Design

## Context

La motivación y el alcance están en `proposal.md`. Este documento describe el estado observado en el árbol `01341efb…` (merge F10 `b027dd6`), que es la base del cambio. Las referencias de línea son de esa base. Abreviaturas: **LG**, delta `langgraph-orchestration`; **AD**, delta `adaptive-estimation-flow`.

### Historial de la formalización

| Hito | Resultado | Se conserva |
|---|---|---|
| Auditoría original de S13 (Codex, 2026-12-06, `a24f1c9`) | **PASSED WITH FINDINGS**, A1–A9 | Severidades originales (D06) |
| Formalización inicial (fase 2) | 5 artefactos, 22 tareas, strict 71/71 | — |
| Auditoría documental R1 (Codex) | **FAILED**: R01–R10; criterios 5 COMPLETE, 15 PARTIAL, 3 CONTRADICTORY | Resultado histórico |
| Primera remediación (P1–P6) | 6 archivos, 15 MODIFIED, 2 ADDED, 63 escenarios, 24 tareas, strict 71/71 | Huellas R2 en `proposal.md` |
| Auditoría documental R2 (Codex) | **FAILED**: R01–R10 = 1 RESOLVED (R06), 6 PARTIAL, 3 REGRESSION (R02, R03, R08); O01–O06 CONFIRMED; N01–N04 nuevos; criterios 9 COMPLETE, 7 PARTIAL, 7 CONTRADICTORY | Resultado histórico |
| Segunda remediación | B01–B06 aprobadas tras AI-05 | Huellas auditadas en R3 |
| Auditoría documental R3 (Codex) | **FAILED**: 11 AC COMPLETE, 8 PARTIAL y 4 CONTRADICTORY | R05, R06, N02 y N04 RESOLVED. G01 abierto en R3 |
| Corrección focalizada posterior a R3 | C01–C05 autorizadas por el propietario | Pendiente de auditoría independiente R4 por Claude Code |

La validación strict favorable no sustituye a ninguna auditoría. R01–R10, O01–O06 y N01–N04 son hallazgos de la formalización y no se confunden con A1–A9. `rollback.accredited=false` se mantiene.

### Causas de las contradicciones de R2

1. **Conservación literal sin conciliación.** La primera remediación conservó cada texto histórico como prefijo y añadió reglas. Así quedaron frases incompatibles en un mismo requisito o entre capacidades: el escenario «Cancelación» de cualquier etapa frente a las escrituras confirmadas, «ninguna llamada facturable» frente a una clasificación ya ejecutada, «sin cambios en la idempotencia» frente a la nueva procedencia. Ahora cada requisito MODIFIED se reescribe como un contrato completo, y cada ajuste de una frase histórica se justifica en «Ajustes normativos».
2. **Garantías atribuidas a mecanismos.** Se dio por supuesto que el namespace protegía el replay, que `AsyncExitStack` resistía la cancelación y que los bytes UTF-8 acotaban los tokens de cualquier proveedor. Ahora cada garantía nombra el mecanismo que la produce y la prueba que la observa, y se contrasta con el código y con las fuentes fijadas.
3. **Efectos de proceso tratados como locales.** El propagador global, `close_history` y `close_engine` afectan a todo el proceso. Ahora cada efecto declara su ámbito: proceso o aplicación.
4. **Fronteras de observación imprecisas.** El envío se marcaba antes del acierto local y el consumo se perdía con respuestas vacías. Ahora el envío y el consumo se observan en la frontera del SDK.

### Estado observado en la base

- **Recorridos que alcanzan el motor.**
  1. React → Go → `POST /api/v1/estimate` y `/api/v1/estimate/stream` (`app/api/project_estimations.py`) → `EstimationPipeline.run()` → `_run_adaptive()` (`app/domain/pipeline.py:191`) → `AdaptiveEstimationConductor.run()` → `_run_graph()`.
  2. `POST /api/v1/sessions/{id}/estimate` → `SessionEstimationService.estimate()`, que ya resuelve y fija la configuración dentro del plazo (`session_estimation.py:163-170`) → `_adaptive_draft()` → `conductor.run()`, sin la caché exacta del pipeline.
  3. `POST /v1/estimate/from-transcript` (`app/api/estimate.py`), que Go no expone, → `conductor.from_transcript()` con idempotencia propia.

  Todos exigen `ADAPTIVE_ESTIMATION_ENABLED`, `LANGGRAPH_ORCHESTRATION_ENABLED`, elegibilidad, clasificación `agent` y autorización stateful.
- **Resolución de configuración (N02).** `pipeline.run()` resuelve `effective_settings` una vez (`pipeline.py:156`), fuera de `within_deadline`, pero `_run_adaptive` no recibe esa copia. `namespace()` usa la configuración estática del conductor (`adaptive_estimation.py:385-421`). En `from_transcript`, `deadline_at` se toma al entrar (`:443`), pero el namespace y `idempotency.get` (`:449-451`) se ejecutan fuera de cualquier `timeout_at`. `request_settings` acepta `resolved=` para fijar una resolución hecha dentro de un plazo, y un bloque anidado reutiliza la exterior (`runtime_config.py:143-160`).
- **Idempotencia y lifecycle (O01).** La clave es `adaptive:<namespace[:24]>:<idempotency_key>` y el valor es un `Estimate` sin procedencia (`idempotency.py:39-58`). Una entrada no interpretable cuenta como ausencia. La retirada se decide por la fecha UTC (`lifecycle.py:146-160`), así que el mismo namespace puede seguir siendo alcanzable después de la retirada. `lifecycle.problem` devuelve `None` para un ID no registrado. En la caché exacta, `_valid` comprueba los modelos adaptativos con opciones vacías porque desconoce su endpoint (`pipeline.py:255-262`), y `executed_model` se fija con la configuración estática (`adaptive_estimation.py:696`).
- **Replay histórico.** `complexity-routing` «Compatibilidad de idempotencia» exige devolver la estimación original sin clasificador ni estrategias. F10 «Validación antes de usar el modelo efectivo» excluye las respuestas cacheadas de destinos retirados o incompatibles. Las dos reglas chocan en las especificaciones principales cuando el origen está retirado; ninguna de las dos prevé una excepción.
- **Telemetría (N01, O03, O04).** En la base:
  - `configure_observability` solo condiciona `send_to_logfire` y el token (`observability.py:115-128`). `main.py:88-93` absorbe cualquier excepción de configuración.
  - Instrumentación ASGI 0.65b0: `FastAPIInstrumentor.instrument_app` sustituye `build_middleware_stack` y devuelve `ServerErrorMiddleware(OpenTelemetryMiddleware(...))`. Los middlewares de `add_middleware` quedan por debajo. En `OpenTelemetryMiddleware.__call__`, la extracción y la creación del span ocurren en `_start_internal_or_server_span(context_getter=asgi_getter)`, antes de `server_request_hook`, y no hay parámetro para sustituir el getter.
  - Logfire 4.41.0:
    - Lee `[tool.logfire]` de `config_dir/pyproject.toml`, donde `config_dir` es el argumento, `LOGFIRE_CONFIG_DIR` o el directorio actual.
    - Lee `logfire_credentials.json` del directorio de datos (`data_dir` o `LOGFIRE_CREDENTIALS_DIR`, por defecto `.logfire`). Según la lectura de la fuente, ese archivo puede aportar el destino cuando no hay `base_url` explícito; se confirmará contra la versión fijada (tarea 3.1).
    - Añade exportadores OTLP desde el entorno aunque `send_to_logfire` sea falso.
    - Construye el recurso con `Resource.create`, `OTEL_RESOURCE_ATTRIBUTES`, `OTEL_SERVICE_NAME`, `LOGFIRE_RESOURCE_*` y detectores, y con atributos de plataforma por defecto (`host.*`, `os.*`, `process.runtime.*`, `service.instance.id` y `service.version` derivado de `git` si no se da).
    - Llama a `set_global_textmap` en cada inicialización. Con `metrics=False` usa un `NoOpMeterProvider`. `force_flush()` devuelve solo el resultado de las trazas.
    - `distributed_tracing=False` sigue siendo global, conserva la inyección y no retira el baggage.
  - El arranque controlado es `uvicorn app.main:app` (`Dockerfile:98`), sin autoinstrumentación. Go no envía `traceparent`, `tracestate` ni `baggage`, y ningún módulo de `app/` los lee.
- **Privacidad (A1).** `request_id_middleware` reutiliza el `X-Request-ID` recibido si cumple `^[A-Za-z0-9._:-]{1,128}$` (`request_id.py:15-19`) y llega a `graph.run` y a los nodos por los contextvars (`adaptive_estimation.py:682`). El redactor solo procesa spans (`observability.py:60-91`).
- **Selección y consumo (A3, O02, N04).**
  - El preflight usa `ceil(caracteres/3)` y multiplica el prompt inicial (`nodes.py:211-225`, `estimation_agent.py:61,174`).
  - El segundo intento añade hasta 6.000 caracteres (`structured.py:24,73-77`) y un correctivo sin tope (`structured.py:35`).
  - `generate_from_messages` no admite `allow_fallback`, y los clientes usan `max_retries=settings.llm_retries` (`service.py:688,731`).
  - Los adaptadores lanzan un 502 ante una respuesta vacía después de recibir `response.usage` y antes de construir la `Completion` (`service.py:706-719,746-759`).
  - El wrapper devuelve un acierto local antes de llamar (`wrapper.py:272-274`) y espera `cache.set` antes de devolver una completion recibida (`wrapper.py:230-243`).
  - Las tarifas son por millón de tokens (`pricing.py:36-50`).
  - `ctx.graph_searches` solo se copia si `engine.run` termina bien (`adaptive_estimation.py:684`), y la cancelación se registra sin consumo (`:482-484`).
- **Logger operativo.** El formateador solo deja pasar `SAFE_FIELDS` (`logging_config.py:8-103,124`); `usage_by_stage`, `kind` y `cache_layer` se pierden en la salida real (por inspección; se confirmará con una prueba RED).
- **Integridad (A4).** `ReferenceSelector.select` construye `selection[planned.name] = …` (`reference_selection.py:96-101`), de modo que un repetido o un alias sobrescribe sin registrar nada. `validate_and_consolidate` (`nodes.py:274-276`) deduce la degradación de `confidence !=`.
- **Cancelación y confirmación (A6, O06).** `from_transcript` no vigila `http.disconnect` y su `except Exception` devuelve 502 (`estimate.py:53-55`). En sesiones, `commit()` actualiza los metadatos, muta la sesión en memoria con `record_turn` (síncrono, `session_estimation.py:304`), espera la compresión (`:307`) y después la ruta guarda el historial SQL (`sessions.py:283`) dentro de `complete_while_connected`. `history.save` confirma con `session.commit()` (`history.py:183`).
- **Lifecycle (A7, O05, N03).** El `lifespan` cierra después de `yield` sin `try/finally` (`main.py:65-70`). `_graph_engine` y `_checkpoint_resources` son globales de módulo (`dependencies.py:342-384`). `open_graph_resources` ya cierra el pool ante un fallo parcial (`:372-374`). `close_history` vacía el registro de historiales de todo el proceso (`dependencies.py:117-123`) y `close_engine` dispone el motor SQLAlchemy cacheado (`database.py:46-51`). Ambos son recursos de proceso. Docker concede por defecto 10 s entre SIGTERM y SIGKILL, y el Compose no fija `stop_grace_period`.
- **F10.** La identidad de la caché de completions incluye `store` y los límites efectivos (`wrapper.py:134-162`). El wrapper valida el ciclo de vida del destino antes de leer la caché o llamar (`wrapper.py:269-270`). Este cambio reutiliza esas piezas sin modificarlas.

## Goals / Non-Goals

**Goals:**
- Corregir A1–A4, A6, A7 y A9, y las partes vigentes de A5 y A8, con cambios locales en `estimador-cag` y comportamiento histórico con los interruptores apagados, salvo la variación declarada del logger operativo (T20).
- Acreditar cada criterio con la clase de evidencia que le corresponde, en Docker y con fakes.

**Non-Goals:**
- Medir la calidad semántica operativa; los fakes no son evidencia semántica.
- Crear un sistema económico general (F04).
- Sustituir o activar modelos, cambiar defaults, tarifas o `APPROVED_MODELS` (plan F10), o reabrir F10.
- Cambiar contratos REST o SSE, Go o React, o añadir endpoints o exportadores.
- Corregir defectos preexistentes con el motor apagado (por ejemplo, la vigilancia de desconexión de `from-transcript` sin el motor o la regla F10 del replay con el motor apagado).
- Introducir un gestor general de recursos o llamadas externas de conteo de tokens.

## Decisions

### Decisiones aprobadas por el propietario

| ID | Decisión | Hallazgos |
|---|---|---|
| D01 | A6 y A7 entran en este cambio, no se aplazan a F06 | A6, A7 |
| D02 | Request ID exportado: UUID generado por el servidor | A1 |
| D03 | Exportación de telemetría denegada por defecto. Ningún canal ambiental la habilita | A2 |
| D04 | Selección: hasta dos intentos estructurados, sin reintentos del SDK y sin fallback, solo en la selección LangGraph | A3 |
| D05 | Coherencia destino–modelo–tarifa reutilizando el lifecycle y la resolución de F10. Sin migraciones ni defaults | A5 (y A3) |
| D06 | Se conserva la severidad original y se distinguen severidad intrínseca, condiciones de explotación y exposición operativa | Todos |

| ID | Resolución (aprobada el 2026-12-07) | Dónde se aplica |
|---|---|---|
| P1 | Destinos ambientales bloqueados con Logfire activo o inactivo | T2 |
| P2 | Responsabilidades de modelos y precedencia F10; snapshot antes de las lecturas de caché | T3 |
| P3 | Estimación conservadora justificable, sin factor arbitrario | T5 |
| P4 | `s13-v2`, con su impacto en RAG adaptativo y los límites del rollback | T9 |
| P5 | Cerrada: D06 ya estaba aprobada | — |
| P6 | Fallo en cerrado antes de exportar; comportamiento histórico con LangGraph apagado | T2 |

| ID | Decisión de la segunda remediación (aprobada el 2026-12-07 tras AI-05) | Decisiones técnicas |
|---|---|---|
| B01 | Acierto utilizable por procedencia local para la caché exacta y la idempotencia; replay rechazado con error saneado; configuración resuelta una vez dentro del plazo | T3, T21 |
| B02 | Filtro de propagación por aplicación antes de la extracción ASGI; control de las fuentes efectivas; propiedad de la configuración del proceso | T2, T17, T19 |
| B03 | Base de cota por destino; rechazo sin base o sin tarifa; envío y consumo observados en la frontera del SDK | T4, T5, T6, T18, T20 |
| B04 | Infracciones detectadas antes de normalizar, también en las filas descartadas | T16, T7 |
| B05 | Fronteras de confirmación; turno conversacional; cierre acotado con prioridades; recursos compartidos con recuento | T10, T11, T12, T22 |
| B06 | Requisitos MODIFIED reescritos como contratos completos; evidencias reclasificadas solo tras revisar la prueba | Todas; sección «Estrategia de evidencia» |

C01–C05 precisan B01–B06 dentro de las dos capacidades autorizadas. C01 aplica la precedencia en AD y T3/T21. C02 concreta la base en T5/T18. C03 ajusta T1/T2/T17/T19/T20. C04 precisa T11/T22. C05 precisa las fronteras de T6/T10 y la observación de T15. La autorización de implementación sigue pendiente.

### Bloque 1 · Privacidad y exportación (A1, A2; B02)

**T1 (D02) · Dos identificadores con propósitos distintos.** Con la capacidad activa, el middleware genera un UUID de servidor (`server_request_id`) por petición y lo vincula al contexto junto al `request_id` actual.
- La telemetría (`graph.run`, nodos y cualquier atributo exportado) lee solo `server_request_id`.
- La cabecera `X-Request-ID` de la respuesta y el `request_id` de los logs locales conservan su contrato y la correlación con Go. Los logs no son una señal exportada (T17).
- Los logs locales pueden correlacionar con el UUID de servidor solo con la capacidad activa. Apagada, no se genera ni se añade ese campo y el identificador local y la cabecera histórica se conservan.
- *Descartado:* rechazar el `X-Request-ID` del cliente (rompe la correlación) y un hash con sal (sigue derivado del cliente).

**T2 (D03, P1, P6, B02, C03) · Política de fuentes efectivas y propiedad de la configuración.**
- *Control antes de importar.* La composición activa resuelve el interruptor con la configuración del servicio y aplica la política ambiental desde un módulo sin dependencias de telemetría, antes de importar directa o transitivamente Logfire/OTel. El inventario incluye `main.py`, `observability.py`, `dependencies.py` y los módulos del grafo. Se difieren los imports de instrumentación y grafo que hoy ocurren antes del guardia. El camino apagado conserva su conducta observable sin depender de esos imports. OTel 1.44.0 carga `OTEL_PROPAGATORS` al importar `opentelemetry.propagate`; consultar la política después de ese import es demasiado tarde. El arranque controlado sigue siendo `uvicorn app.main:app`, sin autoinstrumentación previa.
- *Entorno y archivos.* Se rechaza toda variable con prefijo `OTEL_` o `LOGFIRE_` salvo `LOGFIRE_TOKEN`, `LOGFIRE_EXPORT_ENABLED` y `OTEL_{TRACES,METRICS,LOGS}_EXPORTER=none`. Se fijan `config_dir` y `data_dir` propios. Se rechaza la tabla `[tool.logfire]` o un archivo de credenciales en esos directorios efectivos. Se comprueba solo la presencia de las credenciales. Logfire 4.41.0 puede obtener de ellas `logfire_api_url` incluso con un token explícito.
- *Transporte nativo.* Solo se pasa `send_to_logfire=True` con interruptor de exportación y token propio no vacío, como credencial única. Sin ambas condiciones se pasa `False`, sin validación ni alta implícita de proyecto. Se fija el origen HTTPS nativo aprobado que corresponde a la credencial para OTLP y a la comprobación nativa independiente del token. El preflight del arranque activo rechaza fuentes no autorizadas de `requests` 2.34.2: proxies ambientales efectivos, incluidas variantes de mayúsculas/minúsculas, `REQUESTS_CA_BUNDLE` y `CURL_CA_BUNDLE`, `NETRC` y presencia de `.netrc` o `_netrc` en el directorio personal efectivo, sin leerlos. El arranque controlado mantiene ese entorno durante el proceso. Para impedir redirecciones a otro origen puede usarse el `server_response_hook` de Logfire, instalado en las sesiones de validación nativa y de exportación. Requests ejecuta el hook antes de seguir la redirección. El guardia sanea el error y el control sintético observa que no se abre la segunda conexión.
- *Propiedad y propagador.* Tras el control ambiental y antes de configurar, se inspeccionan los getters globales. Se distinguen los proxies iniciales de OTel, los proveedores propios ya registrados (incluido su proxy de métricas inerte) y los ajenos ya instalados, sean inertes u operativos. Ante configuración ajena o no verificable se rechaza sin tocarla. Se captura el propagador original antes de configurar. En 4.41.0, `distributed_tracing=True` conserva el objeto si no es un envoltorio que el SDK desmontaría. Ese estado incompatible se rechaza antes de configurar. Se verifica identidad exacta tras configurar e instrumentar. El filtro de T17 es la defensa de entrada. Si los campos que extrae el propagador se solapan con cabeceras del contrato HTTP, la composición se rechaza antes de configurar, conservando el propagador existente.
- *Configuración y reutilización.* Pasar explícitamente token, modo de envío, destino cuando se autorice, directorios, nombre, versión y entorno del servicio, `metrics=False`, `console=False`, `inspect_arguments=False` y procesadores. Solo se reutiliza una configuración propia con la misma política efectiva y la misma autorización de proyecto o identidad de credencial. La comparación es interna y los diagnósticos jamás exponen el token ni su huella. Otra credencial en la misma región es conflicto; el intento rechazado no instala proveedores ni inicia validación o exportación y no afecta a los que ya existían.
- *Recursos y salida.* Se permiten las claves documentadas `service.*`, `telemetry.sdk.*`, `deployment.environment.name` (sustituto oficial de `deployment.environment`, aceptado por el propietario el 2026-12-08), `process.runtime.*`, `host.name`, `host.arch`, `os.*` y `service.instance.id`. Sin métricas operativas ni exportador de métricas se admite un proveedor inerte. `ObservabilityPolicyError` nombra la fuente sin su valor y se propaga desde `main.py`. Sin capacidad activa se conserva el camino histórico sin política, configuración ni instrumentación. No se mutan variables de proceso.
- *Fuentes fijadas:* [carga de propagadores de OTel 1.44.0](https://github.com/open-telemetry/opentelemetry-python/blob/v1.44.0/opentelemetry-api/src/opentelemetry/propagate/__init__.py#L101), [Logfire 4.41.0, credenciales, configuración global y validación](https://github.com/pydantic/logfire/blob/v4.41.0/logfire/_internal/config.py), [hook de Logfire](https://github.com/pydantic/logfire/blob/v4.41.0/logfire/_internal/server_response.py) y [sesiones de Requests 2.34.2](https://github.com/psf/requests/blob/v2.34.2/src/requests/sessions.py).

**T17 (D02, B02) · Frontera de privacidad por lista de permitidos.**
- *Spans explícitos:* solo los atributos de T1 y T15, más identificadores del motor, cardinalidades, estado y `failure_kind`.
- *Spans HTTP:* el redactor conserva el método, `http.route`, el código de estado y la duración. Sustituye la ruta concreta por la plantilla en los atributos de URL y en el mensaje, y elimina `User-Agent`, `Host`, la dirección y el puerto del cliente y cualquier otro atributo derivado de la petición que no esté permitido.
- *Contexto entrante (O03).* Después de instrumentar una aplicación activa, el servicio envuelve el `build_middleware_stack` instrumentado de esa aplicación con un filtro ASGI puro. El filtro entrega a la pila una copia del `scope` sin las cabeceras de propagación: `traceparent`, `tracestate`, `baggage` y los campos (`fields`) del propagador global vigente en el momento de la petición. Queda fuera de `ServerErrorMiddleware` y de `OpenTelemetryMiddleware`, así que actúa antes de la extracción.
  - El filtro conserva desde antes de configurar la identidad del propagador (T2), la inyección saliente de `instrument_httpx` desde el contexto del servicio y la extracción legítima de las demás aplicaciones.
  - Las cabeceras del contrato HTTP (`X-Request-ID`, autenticación, tipo de contenido) pasan intactas. Ningún handler lee las de propagación (inspección en 2.1).
  - `server_request_hook` no es la defensa principal, porque se ejecuta después de la extracción.
- *Baggage:* el servicio no lo fija y, al no extraerse, no entra en el contexto. El redactor elimina además cualquier atributo procedente de baggage.
- *Logs:* sin puente hacia la señal de logs de OpenTelemetry. Los logs locales pueden llevar el `request_id` del cliente.
- *Métricas:* desactivadas (T2). No se añaden exportadores.
- *Descartado:* un propagador global vacío (R2·O03: efecto de proceso, desactiva la inyección y alcanza a otras aplicaciones), `distributed_tracing=False` (global y conserva el baggage) y `add_middleware` (queda por debajo de la extracción).

**T19 (R08, B02, C03) · Telemetría de proceso e instrumentación de aplicación.**
- `configure_observability(settings)` es de proceso: aplica la política de T2 en cada llamada, inicializa una vez y reutiliza solo con la misma identidad de política y autorización. La política que puede afectar a imports se aplica antes de cargar las dependencias.
- `instrument_app(app)` es de aplicación: instrumenta FastAPI y aplica el filtro de T17 una sola vez, con una marca en `app.state`, y solo con el motor activo.
- `_configured_export` deja de impedir que se instrumente una segunda aplicación activa.
- *Límite documentado:* las instrumentaciones de librerías (httpx, asyncpg, psycopg) son globales del proceso. Si una aplicación apagada convive con otra activa, puede generar spans de esas librerías, que siguen la política y el redactor y no contienen datos de la petición. La aplicación apagada no se instrumenta: no tiene span HTTP entrante propio, `graph.run` ni filtro. La operación normal es una aplicación por proceso.

### Bloque 2 · Snapshot, procedencia y economía (A3, A5; B01, B03)

**T3 (D05, P2, B01) · Snapshot resuelto una vez y destino de la selección.**
- *Una sola resolución (N02).* Con el motor activo, cada recorrido resuelve la configuración una sola vez:
  - *Pipeline:* `run()` resuelve con `within_deadline(effective_settings(...), deadline_at)` y fija la copia con `request_settings(self.settings, resolved)` alrededor del resto de la solicitud. `_run_adaptive` y el conductor la reutilizan por anidación.
  - *Sesiones:* ya fija su snapshot dentro del plazo.
  - *`from_transcript`:* resuelve al entrar, dentro de `timeout_at(deadline_at)`, que cubre también `namespace()` y `idempotency.get`.

  `namespace()` lee la configuración fijada (`effective_settings` devuelve la copia) y no la estática. Con el motor apagado, `run()` conserva su resolución actual sin plazo y `namespace()` usa la configuración estática.
- *Precedencia:* `model = snapshot.generation_model or snapshot.effective_model()`. `AGENT_MODEL` no interviene.
- *Identidad:* `SelectionTarget(provider, model, params, price, bound_basis)` inmutable. El proveedor sale de `provider_for_model(model, snapshot.llm_provider)`. Los parámetros son los que recibe el adaptador (opciones, límite de salida y `store=False`). La tarifa sale de `resolve_price`, y la base de cota, de T5.
- *Uso:* la misma identidad alimenta el campo `engine` del namespace, el preflight, el `model=` de la llamada, la procedencia de T21, los spans y los registros. El resultado distingue el modelo solicitado, el destino efectivo (que coincide con el solicitado porque la selección no tiene fallback) y el snapshot reportado (`Completion.model`).
- *Validación:* ante un acierto, T21 valida el destino actual de la estrategia registrada antes de servirlo. Ante un fallo de caché o una solicitud sin caché final, dentro de `_run_graph` se valida antes de `graph.ainvoke` y solo cuando el router eligió el motor. Usa `lifecycle.problem(provider, model, "text", params)`, la tarifa y la base. Los errores saneados son `graph_selection_target_unusable`, `graph_budget_unknown_price` y `graph_budget_unknown_bound`: sin fallback ni sustitución. Una solicitud RAG no se rechaza por esta validación.
- *Entre intentos:* los dos intentos usan el mismo `SelectionTarget`.

**T21 (B01, C01) · Procedencia y acierto utilizable.**
- Los campos de `CachedEstimation` y el sobre `{estimate, provenance}` siguen siendo aditivos bajo `s13-v2`; con el motor apagado persiste el valor histórico. Se registra la estrategia y cada destino solicitado, efectivo y reportado, con su proveedor, uso y opciones aplicables. RAG registra la generación final real, incluido su fallback si lo hubo. No se reconstruye su origen a partir de datos estáticos.
- Se aplica la tabla normativa de AD «Caché sin mezcla de estrategias». Un acierto interpretable se vincula al destino solicitado vigente de su propia estrategia, a partir del mismo snapshot. Primero se valida el destino actual con `lifecycle.problem` y las opciones efectivas de esa estrategia. Después se valida el origen por separado, incluida su vinculación y el snapshot reportado si existe. Se conserva el tratamiento F10 de un ID no registrado. La validación es local y previa a clasificación y generación.
- Si el destino es válido y el origen no, se descarta la exacta como ausencia. Si el destino está retirado o es incompatible, el rechazo saneado precede a cualquier decisión de regenerar, sin clasificar ni generar. Si falta la estrategia, la exacta se descarta y el destino se comprueba al determinar el recorrido. RAG solo depende de sus destinos.
- Un replay idempotente interpretable y no utilizable devuelve `AdaptiveEstimationError` traducido al 502 saneado histórico de la ruta, sin clasificar, generar, reescribir ni sustituir el ID. Una entrada corrupta conserva el tratamiento histórico de ausencia. La precedencia expresa de AD conserva las demás garantías de `complexity-routing` y solo se aplica con el motor activo. El namespace queda intacto, y la retirada por fecha sigue obligando a revalidar incluso con la misma clave.

**T4 (D04, B03) · Generador de selección sin reintentos ni fallback.** `generate_from_messages` recibe los parámetros aditivos `allow_fallback: bool = True` y `sdk_retries: int | None = None`, que viajan hasta ambos adaptadores. Con los valores por defecto el comportamiento es el histórico. El conductor construye el generador de selección con `allow_fallback=False` y `sdk_retries=0`. El juez y la clasificación conservan su política. Los reintentos se fijan por llamada (`with_options(max_retries=…)` o el constructor del cliente local de cada llamada), sin alterar clientes compartidos.

**T5 (D04, P3, B03, C02) · Base por destino y guardia de saldo.** `BoundBasis` se indexa por proveedor e ID exacto. La siguiente entrada es justificable documentalmente el 2026-12-07.

| Campo | Base exacta |
|---|---|
| Destino y modalidad | `openai / gpt-4o-mini`, Chat Completions de texto con `store=False`, mensajes con los campos `role` y `content`, dos mensajes iniciales y hasta dos añadidos. Sin `name`, tools, esquema nativo ni contenido multimodal. Se validan por lifecycle las opciones efectivas. |
| Tokenizador y margen de contenido | `o200k_base` según la asignación de [tiktoken 0.14.0](https://github.com/openai/tiktoken/blob/0.14.0/tiktoken/model.py). Para texto Unicode codificable, `U(s)=bytes_UTF8(s)` es un máximo del conteo del BPE ordinario de ese texto: cada token aporta al menos un byte. La diferencia entre bytes y tokens es el margen explícito y reproducible de contenido y roles. Se cuentan los textos que recibe el servicio, no los escapes del JSON de transporte. |
| Roles y framing | Se presupuestan `system=6`, `user=4` y `assistant=9` por sus bytes UTF-8, además de `O_msg=3` por mensaje y `O_req=3` por petición. Son los costes fijos de la estimación de [OpenAI Cookbook, sección 6](https://developers.openai.com/cookbook/examples/how_to_count_tokens_with_tiktoken), que aplica al alias el caso `gpt-4o-mini-2024-07-18` y cuenta también los valores de rol. El Cookbook no garantiza el framing del servidor. No se añade un factor arbitrario ni se presenta el margen de bytes como garantía de una envoltura futura. |
| Correctivo y salida | Se reutiliza el máximo vigente de 6.000 caracteres Unicode de respuesta previa como máximo también del correctivo completo, con la plantilla intacta (T18). El límite en el SDK es `max_completion_tokens=4000` por intento, que incluye cualquier razonamiento que el proveedor cuente dentro de ese límite. Si el formato del payload excede los supuestos, se rechaza antes de llamar. |
| Vigencia y tarifa | El registro F10 marca la retirada del alias y del snapshot el **2027-01-14**. Desde esa fecha el candidato queda excluido. El ejemplo versionado ya ofrece 0,15 USD de entrada y 0,60 USD de salida por millón para el alias. Solo se utiliza la tarifa configurada que devuelva `resolve_price`; por defecto `model_prices` está vacío. Esta entrada no autoriza activación ni uso, y no cubre otros IDs. |

Para los mensajes iniciales, `B1=3+Σ(3+U(role)+U(content))` incluye system y user. Para el peor caso del segundo intento, `B2max=B1+(3+9+4·6000)+(3+4+4·6000)=B1+48019`. Para el segundo payload efectivo, se recalcula `B2` con los dos cuerpos reales. El preflight previo considera `B1+B2max+2·L` con `L=4000` y el coste `token_cost_usd(price, B1+B2max, 2·L)`. La unidad es USD por millón de tokens. La entrada del preflight y del saldo prospectivo se valora sin descuento de caché.

Antes del envío se comprueban tokens y coste esperados contra el techo menos uso observado. Tras cada respuesta se comprueba el uso efectivo acumulado contra ambos techos, incluido el último intento. Si preparó una corrección, se observa su payload construido antes de decidir el siguiente envío. Si falta parte del consumo necesario, no se envía otro intento. El subtotal ya observado se conserva, aunque supere la estimación o el techo. El caso sintético de saldo fija un techo `K` que admite `B1+B2max+2·L`, y un uso efectivo inicial `U1` tal que `K-(B2+L)<U1≤K`. Entonces el primer envío es admisible, mientras el correctivo real no cabe. Se inyecta la discrepancia en uso de entrada, como prueba defensiva ante framing real superior al estimado, sin superar artificialmente el límite de salida. Otro caso acredita rechazo por uso acumulado superior al techo después de un envío admisible.

Sin tarifa o base aplicable se rechaza antes de cualquier llamada de selección. Anthropic sigue sin base justificable y no se llama a su servicio de conteo. Clasificación, recuperación, juez, RAG y demás recorridos conservan su política. Si vence el único destino documentado y no hay otro vigente con base y tarifa, la selección queda cerrada; la revisión de un candidato distinto exige su autorización propia.

**T6 (B03) · Observación del envío y del consumo en la frontera del SDK.** Un observador de intento (`AttemptObserver`, una `ContextVar` cuyo valor por defecto es `None`) solo lo fija la guardia de selección. Sin él, ningún adaptador cambia.
- *Envío:* `_call_openai` y `_call_anthropic` notifican `dispatched` inmediatamente antes de `client.*.create`. Ese punto está después de la lectura de la caché de completions del wrapper, así que un acierto local nunca se marca como enviado. Si el wrapper devuelve `cache_hit=True` sin `dispatched`, el intento es `local_hit`: los tokens históricos de la entrada se registran aparte y no suman coste a la solicitud.
- *Consumo:* inmediatamente después de recibir la respuesta, antes de comprobar si el texto está vacío y antes de que el wrapper espere `cache.set`, se notifica `observed(input, output, reasoning, cached, reported_model)` cuando `usage` existe. Así, una respuesta vacía con `usage` o una salida inválida conservan su consumo.
- *Desconocido:* un intento con `dispatched` sin `observed` (error de transporte, respuesta sin `usage` o cancelación antes de la respuesta).
- *Parcial:* el estado de la etapa combina el subtotal observado con el número de intentos desconocidos.
- *Ámbito:* el registro vive en el contexto de la solicitud del conductor y sobrevive a fallos y cancelaciones.
- `RunContext.search_calls` se incrementa al completar cada búsqueda, y el conductor lo copia a `ctx.graph_searches` en un `finally` de `_run_graph`.
- Con el motor activo, `run()` aporta estado y consumo al contexto de la solicitud y propaga el desenlace sin emitir un terminal anticipado. El propietario exterior de la solicitud conserva el registro hasta el punto de emisión único de T10. Con el motor apagado el conductor conserva sus emisores y valores históricos.
- Un coste no medido queda como `None` y nunca como cero.

**T18 (R04) · Corrección acotada.** `generate_structured` recibe `correction_limit: int | None = None`. Con `None` el comportamiento es el histórico. Solo `ReferenceSelector` activa el límite. Para dejar el mensaje completo en hasta 6.000 caracteres Unicode (el mismo límite ya usado para la respuesta previa), se resta la longitud fija de la plantilla antes de truncar el detalle y se conserva la instrucción final. Una prueba GREEN/GREEN lo demuestra para el router y el crítico.

**T20 (R04, B06) · Salida real del logger operativo.** Se añaden a `SAFE_FIELDS` los campos acotados que exige el contrato de registro: `usage_by_stage`, `kind`, `cache_layer`, `eligibility_reason` y los contadores de la selección. La salida solo conserva campos acotados. Con el motor apagado se preservan los campos, valores y eventos emitidos de la base, incluido el `request_id` local, y se recuperan en la salida los campos seguros antes descartados. La comparación diferencial en `configure_logging("production", …)` comprueba los campos incorporados, los canarios ausentes y la ausencia de `server_request_id` nuevo con el motor apagado.

### Bloque 3 · Integridad y caché (A4; B04)

**T16 (R05, B04) · Infracciones antes de normalizar.** `ReferenceSelector.select` recorre `parsed.components` en orden y, antes de construir el diccionario por nombre canónico, hace lo siguiente para cada entrada:
- registra `unknown` si el nombre no resuelve;
- si el nombre canónico ya apareció, también mediante otro alias, la registra como `duplicate` y la marca como descartada;
- verifica sus IDs, también los de una entrada descartada, y registra las referencias inexistentes, repetidas, no asociadas o ya asignadas;
- solo asigna referencias desde las entradas no descartadas.

`SelectionResult` incluye `duplicate_components` y las referencias de las entradas descartadas. `generate_estimate` añade a `errors` `selection_unknown_components:N`, `selection_duplicate_components:N` y `selection_discarded_references:N`. Así se cumple la obligación de registrar todas las infracciones sin asignar evidencia de las filas descartadas.

**T7 · Status con precedencia explícita.**
1. *Fatal:* `quality_rejected` y los demás `GraphFailure` y `StructuredOutputError` producen un error saneado.
2. *`needs_review`:* cuando hay un error con prefijo `selection_`, `narrative_discrepancies`, `gate_report.totals.degraded`, `status != "complete"` o abstención.
3. *`validated`:* en cualquier otro caso.

No se infiere de la confianza.

**T8 · Tres almacenes.**
- *Estimaciones reutilizables* (caché exacta e idempotencia): solo `validated`, con la procedencia de T21.
- *Historial de negocio:* guarda el resultado devuelto, también `needs_review`.
- *Contexto conversacional:* conserva el borrador según su contrato.

La caché de completions (F10) no cambia.

**T9 (P4) · `s13-v2`.** `ENGINE_VERSION` pasa a `s13-v2`. El cambio sigue la regla de LG: cambian la cacheabilidad y la procedencia guardada. Como el campo `engine` está en todo el namespace adaptativo con el interruptor activo, también quedan inalcanzables las entradas RAG anteriores. Con el interruptor apagado las claves no cambian. No se borra nada; las entradas caducan por TTL. R06 se conserva resuelto.

### Bloque 4 · Cancelación y confirmación (A6; B05)

**T10 (R07, B05, C05) · Desconexión, confirmación y registro terminal.**
- *Frontera HTTP:* en `from-transcript` activo, la corrutina interior traduce los fallos al 502 saneado y se pasa a `complete_while_connected` fuera del `except Exception`. El 499 del helper se mantiene. Con el interruptor apagado se conserva el comportamiento de la ruta.
- *Frontera de cada escritura:* el envío se observa en la operación del almacén, no al invocar `history.save` ni al entrar en el wrapper de Redis. Las barreras distinguen antes del envío, después del envío sin constancia y después de confirmación. Un `history.save` que devuelve `None` no prueba commit. La prueba utiliza una lectura independiente de PostgreSQL o Redis para clasificar el resultado y distingue confirmación anterior, posterior e incertidumbre remanente. Tras la desconexión se impide iniciar operaciones de negocio adicionales. No se infiere reversión ni se exige una transacción entre almacenes.
- *Sesión:* `record_turn` publica par, contador y metadatos de forma síncrona. Se conserva la audiencia actualizada con la misma secuencia sin suspensión. Si la cancelación sucede antes de entrar a compresión, quedan en cola los retirados y siguen el resumen, anclas y `last_turn` anteriores. Durante la compresión, `drain_retired` puede haber vaciado la cola, las anclas añadidas se conservan y el resumen solo cambia si fue publicado. El turno nuevo se observa por `last_turn` solo tras `_observe_turn`, antes del SQL. La siguiente solicitud ve ese estado bajo las reglas de ventana. El agotamiento interno del tiempo puede omitir o degradar la compresión y permitir el guardado si la conexión sigue abierta. Una desconexión externa impide el guardado aún no enviado.
- *Evento terminal:* el propietario del recorrido, REST/SSE, sesiones o `from-transcript`, mantiene el contexto de T6 hasta cerrar las operaciones del recorrido. Usa el desenlace efectivo del helper de desconexión o del generador SSE y el contrato de la ruta, tras las escrituras exteriores aplicables y su tratamiento de errores. Emite una sola vez éxito, fallo o cancelación, incluso si el conductor ya retornó. El conductor aporta el resultado de ejecución y su uso, sin emitir éxito prematuro. Un fallo de SQL que el contrato trata como degradación conserva esa semántica. El evento no supone entrega al socket ni certeza duradera que la ruta no observó. El comportamiento del registro apagado conserva la frontera y campos históricos de T20.

### Bloque 5 · Lifecycle y recursos (A7; B05)

**T11 (R08, B05, C04) · Limpieza acotada.**
- *Adquisición y propiedad:* el `lifespan` registra cada recurso cuando la fábrica lo devuelve. Cada fábrica, incluida la que abre el pool y ejecuta `setup()`, supervisa la liberación de lo parcialmente adquirido si falla antes. Una misma salida por fallo comparte el plazo con la limpieza anidada, aunque el primer cierre empiece en una fábrica que aún no ha devuelto el recurso.
- *Presupuesto:* plazo absoluto monotónico de **9 s desde la entrada de cada operación de limpieza**, incluidas las de adquisición parcial. Se retiene el presupuesto interno nominal anterior, independiente del plazo de parada. Se toma el tiempo restante antes de cada cierre en orden inverso y se divide entre los cierres pendientes más una cuota de coordinación y registro. Un cierre interno divide su propia cuota, sin renovar el plazo. Con saldo se inician todos los cierres pendientes. Un cierre sin saldo, bloqueado o interrumpido queda sin confirmar y se distingue si llegó a iniciarse. El timeout nativo de Psycopg no excede su cuota.
- *Cancelación y excepciones:* se retiene la cancelación original o la primera recibida, incluso con cancelaciones adicionales. Las esperas del supervisor son acotadas por el plazo común. Tras intentar los cierres que quedan, prevalece la cancelación, luego la excepción original y, sin ellas, el error de limpieza saneado. Se registra qué recurso se cerró, falló, quedó pendiente o sin confirmar, y se consume de forma segura cualquier resultado de tarea pendiente. El trabajo pendiente pertenece a la fábrica o generación que adquirió ese recurso. Queda aislado de recursos que puedan volver a adquirirse y no prolonga la espera del llamante indefinidamente.
- *Elección delegada:* una tarea supervisada de cierre con espera monotónica independiente es viable para operaciones asíncronas. La implementación debe demostrar las cancelaciones y la propiedad con la tarea 6.1. `uncancel()`, `shield()`, `wait_for()` y `AsyncExitStack` no garantizan por sí solos el plazo, el cierre ni la preservación de excepciones.
- *Relación con el contenedor:* el plazo de 9 s empieza en el cleanup, después del drenaje que ejecuta Uvicorn 0.52.4 en una parada normal. El Dockerfile no configura su espera de parada ni Compose fija `stop_grace_period`. Una parada forzosa puede impedir que se inicie o termine la limpieza. Se conservan los timeouts globales.

**T12 (R08) · Propiedad por aplicación.**
- `open_graph_resources` devuelve un `GraphRuntime(engine, resources)` sin tocar globales. El `lifespan` lo guarda en `app.state.graph_runtime` y conserva `app.state.estimation_graph` como alias.
- `get_adaptive_conductor`, `get_pipeline` y `get_session_estimator` aceptan el `Request` y toman el motor de `request.app.state`. Sin `Request`, el conductor no tiene motor.
- Se eliminan `_graph_engine` y `_checkpoint_resources` como fuente. Las fábricas siguen en `dependencies.py`, el dominio no conoce `app.state` y solo `api/` importa `dependencies`.
- La tarea 6.1 inventaría los consumidores que hay que adaptar (`tests/_trace_probe.py:52-54` y otros).
- El pool de una a dos conexiones se conserva.

**T22 (N03, B05, C04) · Alta, salida y disposición de recursos de proceso.**
- Se conserva el recuento de lifespans. Alta y última salida coordinan la transición entre la generación utilizable y la que se está cerrando. La última salida toma posesión de las referencias precisas que va a disponer antes de cualquier espera. Solo después puede publicarse la siguiente generación de recursos.
- La implementación puede desacoplar las referencias existentes de los registros y cachés antes de esperar los cierres, o serializar la transición con espera acotada y rechazo saneado si no puede publicar recursos seguros. Un cierre sobre referencias separadas no toca el registro de historiales, el motor o el sessionmaker de la generación nueva. Con un solo propietario se conserva el punto histórico de inicio de cierre. Se usan primitivas locales, sin gestor general.
- La prueba con barreras inicia un alta mientras la última salida mantiene un cierre pendiente. Verifica que el alta espera o adquiere referencias distintas, que puede consultar historial y recuperar datos tras liberar el cierre anterior, y que cada disposición afectó solo a sus propios recursos. También se preservan los dos casos de supervivencia con aplicaciones ya activas.

**T13 · Concurrencia y persistencia.**
- *Solapamiento de ejecuciones:* un `asyncio.Barrier(2)` en el generador fake de selección, sobre PostgreSQL efímero, comprueba que no se mezclan threads, estados, registros de consumo, request IDs ni trazas.
- *Solapamiento de aplicaciones:* barreras en los lifespans de ambas parejas (dos activas, y una activa con otra apagada). La superviviente consulta el historial y recupera datos después de cerrar la otra.
- *Fallo de checkpoint:* se inyecta tras un intento con consumo observado. Una misma prueba comprueba a la vez el error saneado, la ausencia de historial, caché e idempotencia y el consumo observado en la salida real del logger.

### Bloque 6 · Documentación y conformidad (A8, A9)

**T14 (R09) · Documentación** (`estimador-cag/ARCHITECTURE.md`):
- tabla de autorizaciones con finalidad, estado, vigencia y evidencia;
- capacidades aceptadas frente a no acreditadas;
- el `store=False` efectivo (solo OpenAI) frente a los checkpoints locales y los permisos agotados;
- la clasificación con `store=False` también cuando la solicitud termina en RAG;
- la política de T2, T17 y T19 y la del arranque controlado;
- la procedencia de T21;
- la base de cota de T5 y su ausencia para Anthropic;
- los recorridos.

También se ajusta el comentario de `docker-compose.yml:37`. Los datos históricos no se tocan.

**T15 (R09, B03) · Atributos seguros por nodo.**
- *`generate_estimate`:* `selection_provider`, `selection_model`, `selection_reported_model` (si existe), `selection_attempts_sent`, `selection_local_hits`, `selection_input_tokens`, `selection_output_tokens`, `selection_usage_state` (`known`, `partial` o `unknown`) y `selection_cost_usd` solo con el consumo `known`. Con `partial`, el coste observado figura como `selection_cost_observed_usd`. Los atributos se fijan también en la rama de error o cancelación.
- *`validate_and_consolidate`:* `judge_status` (`skipped`, `executed` o `failed`) y, si se invocó, `judge_model` y consumo. El generador del juez en el grafo lleva un observador de validación separado de la guardia de selección. Marca la invocación y registra respuesta y usage en el adaptador antes de la validación o la caché. Conserva el intento y su destino si `review_assembled` atrapa el fallo y repite el gate solo con anclas. Si el intento no produjo medición, señala uso desconocido. Se comprueban ambos fallos (medido y sin medir) sin aplicar al juez los límites ni la política de retries de selección.

## Reconciliación documental posterior a R3

La corrección propuesta queda pendiente de R4 independiente. «Conservado» identifica resultados históricos de R3.

| ID | Estado en R3 | Corrección y evidencia exigida |
|---|---|---|
| R01 | PARTIAL | C03 · LG Exportación, T2/T19, 3.1–3.2. Control antes del import, transporte nativo y pruebas por señal. |
| R02 | PARTIAL | C03 · LG Telemetría y Correlación, T1/T2/T17, 2.1–2.2. Identidad previa a configuración, filtro ASGI y coexistencia. |
| R03 | PARTIAL | C01 · AD Caché y LG Snapshot, T3/T21, 4.1/4.4. Destino y origen, reloj, misma clave y rechazo sin clasificar. |
| R04 | PARTIAL | C02 · LG Límites, T5/T6/T18, 4.2–4.4. Base exacta, correctivo efectivo, saldo y exceso observado. |
| R05 | RESOLVED | Conservado · LG Selección/Calidad, T16/T7, 1.1/1.3. Dos infracciones registradas y fila sin evidencia. |
| R06 | RESOLVED | Conservado · LG Thread ID y AD Identidad, T8/T9, 1.1–1.3. s13-v2, historial y claves apagadas. |
| R07 | PARTIAL | C05 · AD Persistencia/Plazo y LG Cancelación, T10, 5.1–5.2. 499, Go→Python, frontera por escritura y evento terminal. |
| R08 | PARTIAL | C04/C03 · LG Checkpoints/Correlación, T11/T12/T22/T19, 6.1–6.2. Plazo común, propietario y alta durante último cierre. |
| R09 | PARTIAL | C05 · LG Observabilidad/Autorizaciones, T14/T15, 7.1–7.3. Uso del juez fallido antes de que lo absorba el gate. |
| R10 | PARTIAL | C03 · LG Exportación/Correlación, 2.1/3.1/8.2. Clase por aserción y jerarquía separada del UUID. |
| O01 | Persiste parcialmente | C01 · AD Caché, T21, 4.1. Precedencia F10 y validación separada de destino y origen. |
| O02 | Persiste parcialmente | C02 · LG Límites, T5/T18, 4.2. Base exacta, roles, framing y margen. |
| O03 | Persiste parcialmente | C03 · LG Propagación legítima, T2/T17, 2.1–2.2. Identidad previa y extracción local. |
| O04 | Persiste parcialmente | C03 · LG Arranque válido/Reutilización, T2/T19, 3.1–3.2. Proxy inerte y proveedores preexistentes intactos. |
| O05 | Persiste parcialmente | C04 · LG Checkpoints, T11, 6.1. Plazo absoluto en adquisición parcial y pendientes bajo supervisión. |
| O06 | Persiste parcialmente | C05 · AD Caché/Persistencia/Plazo/Registro, T10, 5.1. Cancelación por escritura y plazo de compresión. |
| N01 | PARTIAL | C03 · LG Fuentes alternativas/Reutilización, T2, 3.1–3.2. Directorios, entorno de Requests y validación nativa. |
| N02 | RESOLVED | Conservado · LG Resolución única y AD Lecturas previas bloqueadas, T3, 4.1/4.4. |
| N03 | PARTIAL | C04 · LG Lifespans solapados, T22, 6.1–6.2. Alta durante el cierre y supervivencia de historial y retrieval. |
| N04 | RESOLVED | Conservado · LG Clasificación de cada intento, T6, 4.2/4.4. Envío y medición separados. |
| V01 | PARTIAL | C02 · T5/T18, 4.2. Base exacta de un destino vigente al fechar la revisión, con prueba de caducidad. |
| V02 | CONFIRMED | C01 · AD Caché, T3/T21, 4.1. Destino, origen, replay, corrupción y RAG. |
| V03 | PARTIAL | Riesgo delegado · C04, T11, 6.1. Cancelación adicional, prioridad y propiedad de los trabajos pendientes. |
| V04 | CONFIRMED | C04 · LG Checkpoints, T11, 6.1. Presupuesto propio desde la entrada, separado del shutdown. |
| V05 | CONFIRMED | C05 · AD Persistencia/Plazo, T10, 5.1. Consulta siguiente, SQL independiente y plazo interno. |
| V06 | PARTIAL | C03 · LG Exportación/Telemetría, T2/T17/T19, 2.1/3.1–3.2. Import, propagador, autorización y transporte. |
| G01 | Abierto | C05 · AD Consumo ante fallo o cancelación, T6/T10, 5.1–5.2. Escritura exterior, almacén y terminal único. |

## Ajustes normativos y conservación de garantías

| Requisito | Frase histórica ajustada | Ajuste | Garantía conservada | Justificación |
|---|---|---|---|---|
| LG «Límites económicos…», escenario «Peor caso previo» | «no se realiza ninguna llamada facturable» | «ninguna llamada de selección» | El rechazo previo impide toda llamada de la etapa que acota el requisito | La clasificación y el retrieval preceden a la selección y pueden ser facturables; el texto histórico ya se refería a «sin llamar al proveedor» en la selección |
| AD «Plazo único…» y «Resultados no exitosos» | «durante cualquier etapa … no se escribe historial ni caché» | Separar ejecución y frontera de cada escritura | No empiezan operaciones tras desconexión. Se conserva la confirmación anterior y se distingue la posterior de la incertidumbre | Contrato SSE y frontera real de Redis y PostgreSQL |
| AD «Delegación…» | «SHALL NOT haber … cambios en … la idempotencia, los plazos, la cancelación, la persistencia de negocio» | Se añaden las precisiones expresas, solo con el interruptor activo | Con el interruptor apagado todo es idéntico; con él activo no hay fallback ni cambios no enumerados | Sin la salvedad, el requisito contradiría la procedencia, la desconexión y el plazo aprobados |
| AD «Caché sin mezcla…» y precedencia | «devolver la estimación original» (`complexity-routing`) | Tabla por destino y origen y rechazo del replay interpretable no utilizable | Sin clasificador, estrategia ni llamadas al LLM en replay rechazado | Solo el origen inválido con destino válido da paso ordinario al fallo de exacta |
| AD «Registro…» | Comportamiento del logger con el motor apagado | La salida deja de descartar campos seguros ya emitidos | Eventos, valores, contratos y claves históricos | Única forma de que el contrato de registro sea observable en la salida real; declarado como impacto aceptado |
| LG «Checkpoints…» | Tres cierres de hasta 3 s | Plazo interno de 9 s desde la entrada | Cierres y pendientes bajo titularidad explícita, con prioridad | Uvicorn drena antes del lifespan y Docker puede forzar parada |

Se mantienen los requisitos y escenarios existentes de los deltas. «Degradación explícita sin cambio de confianza» conserva la cobertura de discrepancia narrativa, con su caso propio en la tarea 1.1.

## Risks / Trade-offs

- [Otra fuente de configuración no prevista podría crear exportadores] → La lista de permitidos cubre también las variables futuras, la configuración explícita elimina los valores por defecto y la prueba usa sumideros con control positivo por señal.
- [El fallo cerrado impide arrancar con variables `OTEL_` o `LOGFIRE_` heredadas, incluidas las inocuas] → Es lo deseado con el motor activo (P6); con el motor apagado no cambia nada.
- [La ruta nativa puede cargar credenciales y validar tokens aparte] → T2 limita sus fuentes y 3.1 observa esa ruta con transporte sintético.
- [Una selección dirigida a Anthropic queda rechazada] → Consecuencia de B03 sin una base justificable. El motor está apagado y RAG no cambia. Una base futura requerirá aprobación expresa.
- [La estimación de OpenAI depende del framing y del calendario de retirada] → T5 documenta el margen de bytes, exige comprobación posterior y rechaza el candidato tras la retirada.
- [El filtro de propagación impide la trazabilidad distribuida entrante] → Es lo pretendido (D02). La inyección saliente se conserva.
- [Una cancelación adicional o un cierre no cooperativo puede dejar trabajo pendiente] → T11 define propietario, plazo y prioridad. La prueba 6.1 acredita el mecanismo elegido.
- [Sin reintentos del SDK, la selección falla más ante errores transitorios] → Aceptado por D04.
- [La procedencia añade campos a las entradas adaptativas] → Campos aditivos con valores por defecto vacíos y un sobre de idempotencia solo bajo `s13-v2`; con el motor apagado no cambian.
- [El replay rechazado devuelve 502 a un cliente que repite una clave] → Es el error saneado vigente de la ruta; no se fabrica un resultado de un destino retirado.
- [Ampliar `SAFE_FIELDS` podría filtrar contenido] → Solo identificadores y números, con una prueba de canarios sobre la salida real.
- [Las pruebas concurrentes pueden ser inestables] → Barreras y eventos, no tiempos, con `HEAVY_LOCK`.

## Migration Plan

- No hay migración de datos ni limpieza de Redis. Con los interruptores apagados, el despliegue solo cambia la salida del logger (T20).
- **Impacto de `s13-v2`:** con el motor activo, ninguna entrada adaptativa anterior de la caché exacta ni de la idempotencia vuelve a servirse, tampoco las RAG. Las nuevas entradas llevan procedencia. Con el motor apagado, ningún cambio.
- **Rollback:** revertir restaura `s13-v1`. Las entradas `s13-v2` dejan de alcanzarse y las `s13-v1` vivas volverían a ser alcanzables sin procedencia (defectos A4 y O01). Un rollback con el motor activo exige mantenerlo apagado hasta que caduquen. Revertir no reconstruye checkpoints ni historial.
- `rollback.accredited=false` se conserva. No se activa LangGraph, Logfire ni ningún modelo.

## Estrategia de evidencia (planificada, no ejecutada)

### Clases

- **RED/GREEN:** la prueba nueva reproduce el defecto concreto sobre `b027dd6` y pasa tras la corrección.
- **GREEN/GREEN:** la base ya satisface la propiedad que la prueba observa; pasa antes y después.
- **Inspección:** requisito documental contrastado con el código y las evidencias.
- **Strict:** `openspec validate --all --strict`.
- **Auditoría independiente:** condición de aceptación posterior.

Si una prueba prevista como RED pasa sobre la base, no se reclasifica automáticamente. Primero se comprueban el estímulo (que la condición se produce), el control positivo (que el observador detecta la propiedad cuando existe) y la fuerza de la aserción. Solo si los tres son correctos y la base cumple la misma aserción se registra como GREEN/GREEN, con la justificación en `verification.md`. Se clasifica por aserción. Cero envíos de la base no acredita el nuevo rechazo ni la ausencia de instalaciones de un intento. En caso contrario, se corrige la prueba.

### Clasificación por criterio

| AC | Contrato y escenario | Tarea | Clase y evidencia prevista |
|---|---|---|---|
| AC01 | LG Telemetría · Canarios y propagación | 2.1–2.2, 3.1 | RED/GREEN de exposición y preimportación. Canarios en petición, 422, fallos, recursos, baggage y OTLP. |
| AC02 | LG Correlación · Traza completa y LG Telemetría · UUID | 2.1–2.2 | GREEN/GREEN de jerarquía con IDs reales. RED/GREEN separado del UUID común a los seis spans. |
| AC03 | LG Exportación · Canal, fuentes, proveedor ajeno y reutilización | 3.1–3.2 | RED/GREEN de rechazo nuevo y envíos indebidos reproducidos. GREEN/GREEN de cero envíos ya cumplidos. Positivos por señal y validación nativa. |
| AC04 | LG Exportación · Arranque válido | 3.1–3.2 | GREEN/GREEN de spans redactados en memoria y cero conexiones. RED/GREEN de medición desactivada. Proxy inerte admisible. |
| AC05 | LG Límites · Peor caso Unicode y destino sin base | 4.2/4.4 | RED/GREEN de payload, roles, framing, tarifa, rechazo sin base o tarifa y exceso efectivo posterior. |
| AC06 | LG Límites · Segundo intento con payload correctivo | 4.2/4.4 | RED/GREEN de preflight admitido, uso observado y correctivo construido que no cabe. Cero envíos del segundo intento. |
| AC07 | LG Límites · Sin reintentos ni fallback | 4.3 | RED/GREEN de petición única en transporte SDK. GREEN/GREEN de demás recorridos. |
| AC08 | LG Snapshot y AD Caché · Resolución única, exacta, replay y RAG | 4.1/4.4 | RED/GREEN de snapshot, Redis, destino y origen por separado con mismo namespace, clave, reloj, opciones y modelo reportado. GREEN/GREEN de RAG no afectado y datos corruptos históricos. |
| AC09 | AD Registro y LG Límites · Consumo ante fallo y clasificación | 4.2/4.4, 5.1–5.2 | RED/GREEN de uso vacío conocido/desconocido, acierto local y transporte. Escritura exterior, estado y terminal único con uso observado en la misma prueba. |
| AC10 | LG Selección y Calidad · Alias duplicado con ID inválido | 1.1/1.3 | RED/GREEN de desconocido, duplicado y referencias inválidas con evidencia suficiente, incluidas dos infracciones en la misma fila. |
| AC11 | LG Calidad · Degradación explícita | 1.1/1.3 | RED/GREEN de gate degradado con confianza ya baja y discrepancia de narrativa. |
| AC12 | AD Caché e Identidad · Revisable y versión anterior | 1.1–1.3 | RED/GREEN de needs_review no reutilizable, semillas s13-v1 inaccesibles en ambos almacenes incluido RAG y acierto válido s13-v2. |
| AC13 | LG Cancelación · from-transcript con proveedor pendiente | 5.1–5.2 | RED/GREEN de http.disconnect, 499, liberación y ausencia de escritura no enviada. |
| AC14 | AD Persistencia/Plazo · Escrituras y turno de sesión | 5.1–5.2 | RED/GREEN de defectos y GREEN/GREEN de fronteras históricas. Redis, SQL, consulta siguiente y plazo interno de compresión. |
| AC15 | LG Checkpoints · Fallos, cancelaciones y expiración | 6.1–6.2 | RED/GREEN de plazo común, prioridad, cuotas y pendientes. GREEN/GREEN del cierre normal tras fallo parcial. |
| AC16 | LG Checkpoints y Correlación · Lifespans solapados | 3.2, 6.1–6.2 | RED/GREEN de propiedad, historial y retrieval en superviviente y alta durante cierre. GREEN/GREEN de dos ejecuciones con barrera. |
| AC17 | LG Cancelación · Fallo de persistencia | 6.1–6.2 | Mismo fallo de checkpoint: saneamiento y estado (GREEN/GREEN donde ya se cumpla) y uso observado (RED/GREEN). |
| AC18 | LG Almacenamiento remoto · Identidad según store | 4.4 | GREEN/GREEN de `test_store_omitted_and_explicit_and_output_limits_are_part_of_the_completion_identity` sin modificar. |
| AC19 | LG Autorizaciones y almacenamiento remoto · Estado documental | 7.3 | Inspección de arquitectura, autorizaciones, fuentes y clasificación previa a RAG. |
| AC20 | LG Observabilidad · Uso observado y juez fallido | 7.1–7.2 | RED/GREEN de atributos seguros, juez fallido con/sin medición antes de degradar a anclas y subtotal parcial. |
| AC21 | AD Delegación/Registro y LG Exportación · Apagado | 1.2, 2.1, 3.2, 8.1 | GREEN/GREEN de claves, eventos y valores históricos. RED/GREEN de campos seguros recuperados en salida y UUID en los spans activos. Sin UUID nuevo en logs apagados. |
| AC22 | LG Cancelación · Frontera pública con grafo activo | 4.3, 5.1–5.2, 8.1 | Go→Python obligatorio REST/SSE, barreras, liberación, persistencia y apagado. Clases por aserción, más capas, F10 y regresión. |
| AC23 | Puertas de aceptación y cierre | 8.2–8.3 | Strict y auditoría independiente de implementación. |

### Entorno de ejecución futuro

- Docker con proyectos propios `-p verify-s13r-<nombre>`, `HEAVY_LOCK` para las cargas pesadas, controles H3 (`selftest`, `sentinels`, `topology`), guardia EXT4, bloqueo de salida y PostgreSQL efímero con comprobación de pertenencia.
- Neutralización de la interpolación de Compose, del entorno heredado y del dotenv de Python. Los controles positivos usan la misma ruta de transporte que se quiere observar.
- Proveedores fake en la frontera del SDK, sin llamadas reales ni exportaciones externas. Los fakes no acreditan calidad semántica.
- Resultados en `.verification/` y un único `verification.md` que consolida las clases de evidencia. La limpieza se limita a los recursos propios.

## Autorrevisión de coherencia

| Requisito | Garantía histórica | Precisión | Positivo | Negativo | Apagado | Relacionados | Evidencia |
|---|---|---|---|---|---|---|---|
| LG Selección | Sin cifras del modelo; descarte de referencias | Infracciones también en filas descartadas | — | Alias duplicado con ID inválido | Sin cambio (solo motor) | LG Calidad | AC10 |
| LG Calidad | `validated`/`needs_review`/error | Precedencia explícita | Todas satisfechas | Infracción, degradación, fatal | Sin cambio | AD Caché | AC10–AC12 |
| LG Checkpoints | Pool 1–2, cierre seguro, nada apagado | Propiedad, recuento, cierre acotado, prioridades | Ciclo de vida | Fallo, cancelación, expiración, parcial | Apagada sin recursos ni motor | LG Correlación | AC15, AC16 |
| LG Thread ID | Thread nuevo, identidad en caché | Versión por cacheabilidad y procedencia | Nueva versión servida | `s13-v1` no servida | Claves históricas | AD Identidad | AC12, AC16, AC21 |
| LG Observabilidad | Cinco spans sin contenido | Consumo observado, parcial, juez fallido | Consumo medido | Fallo posterior, desconocido | Sin Logfire | LG Límites | AC20 |
| LG Autorizaciones | Interruptor apagado por defecto | Estado documental | Documentación | — | Idéntico a S12 | — | AC19, AC21 |
| LG Cancelación | Sin resultado parcial; errores saneados | 499, fronteras, Go→Python | — | Proveedor, retrieval, frontera, checkpoint | `from-transcript` sin cambio | AD Persistencia, Plazo | AC13, AC14, AC17, AC22 |
| LG Almacenamiento | `store=False` explícito | Documentación RAG | Payload | Identidad por `store` | Payloads ajenos sin cambio | — | AC18 |
| LG Límites | Preflight y consumo medido | Base por destino, categorías, solo selección | Dentro de techo | Unicode, sin base, saldo, transporte | Otros recorridos sin cambio | LG Snapshot, Observabilidad; AD Registro | AC05–AC07, AC09 |
| LG Telemetría | Mapper, consulta, canarios | UUID de servidor, filtro por aplicación | Propagación saliente | Canarios | Sin instrumentación | LG Correlación, Exportación | AC01, AC02 |
| LG Correlación | Jerarquía HTTP→graph.run→nodos | Proceso frente a aplicación | Traza completa | Simultáneas | App apagada sin span | LG Exportación | AC02, AC16 |
| LG Exportación (ADDED) | — | Fuentes, propiedad, arranque controlado | Arranque válido por señal | OTLP, alternativas, ajeno, conflictivo | Sin política | LG Telemetría, Correlación | AC03, AC04, AC21 |
| LG Snapshot (ADDED) | — | Una resolución, destino, validación | Precedencia, coherencia | Retirado, sin tarifa, override | Sin snapshot adicional | AD Caché, Plazo; LG Límites | AC08 |
| AD Caché | Claves, sin semántica, solo éxitos | Procedencia y precedencia de replay | Acierto utilizable, RAG legítimo | Replay rechazado, exacta descartada | Validación histórica | `complexity-routing`, F10, LG Snapshot | AC08, AC12, AC21 |
| AD Persistencia | Mismo esquema, sin parcial | Fronteras, turno | Confirmada conservada | No enviada, incierta | Frontera vigente | LG Cancelación; http-streaming | AC14 |
| AD Registro | Un evento, etapas, desconocido no cero | Cancelación con consumo, logger real | Consumo por etapa | Fallo o cancelación | Eventos históricos; salida ampliada declarada | LG Límites | AC09, AC21 |
| AD Identidad | Motor en el namespace solo activo | Destino en la identidad; no sustituye a la procedencia | Sin mezcla | Versión anterior | Claves idénticas | AD Caché | AC12, AC21 |
| AD Plazo | 570 s desde la entrada, sin reinicio | Snapshot y lecturas dentro; cancelación por fronteras | Plazo compartido | Lecturas bloqueadas, cancelación | Sin cambio | AD Persistencia; LG Snapshot | AC08, AC14 |
| AD Delegación | Sin cambios ni fallback | Salvedades enumeradas | Motor activo | — | Bucle manual idéntico | Todos los AD | AC21, AC22 |
