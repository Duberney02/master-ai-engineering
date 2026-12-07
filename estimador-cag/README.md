# Software Estimation CAG API

FastAPI backend que genera estimaciones iniciales de proyectos de software con
OpenAI o Anthropic. Ofrece dos flujos:

- **Estimación estructurada** (`POST /api/v1/estimate`): una descripción breve más
  tipo de proyecto, nivel de detalle y formato de salida. El prompt se renderiza
  desde plantillas Jinja2 versionadas (`app/foundation/prompts/estimation/<versión>/`).
- **Estimación desde transcripción** (`POST /api/v1/transcription/estimate` y
  `/stream`): parte de una reunión con el cliente y usa CAG (Context-Augmented
  Generation) con ejemplos históricos.

## ¿Qué es CAG en este proyecto?

CAG inyecta ejemplos históricos de estimaciones **directamente dentro del prompt
del LLM** — sin embeddings, sin vector stores, sin recuperación semántica.
El modelo recibe toda la información de contexto en una sola llamada.

## Arquitectura

### Estimación estructurada

```
POST /api/v1/estimate?prompt_version=v3        ← EstimationPipeline inyectado con Depends
       │
       ▼
EstimationRequest (app.domain.schemas: description, project_type, detail_level,
                   output_format, reference_projects?)
       │
       ▼
1. Guardrails de entrada (PII, prompt injection, moderación)  → 400 {reason, message}
2. Caché exacta (Redis)            ┐ cached=true
3. Caché semántica (redisvl)       ┘ filtrada por versión/tipo/detalle/formato
4. render_estimation_prompt(request, version)   ← app/foundation/prompts/estimation/<versión>/*.j2
5. generate_from_prompts(system, user)          ← wrapper: caché, reintentos, fallback, costes
6. Validación de negocio + corrección automática (suma de costes, "Out of scope:")
7. Filtro de fuera de alcance → almacenamiento en ambas cachés
       │
       ▼
EstimationResponse {result: EstimationResult, prompt_version, cached}
```

### Caché y validación

Solo se guardan en caché respuestas **válidas**: la caché de completions del paso 5 recibe del pipeline un criterio
de aceptación (la validación de negocio) y no almacena el texto que no lo cumple. Así, el reintento de corrección
vuelve a invocar al modelo en lugar de recibir de la caché la misma respuesta inválida, y las entradas inválidas que
ya existieran en Redis se ignoran y se sobrescriben solas; no hace falta vaciar la caché.

### Transcripciones largas

`description` admite hasta **80 000 caracteres** (≈20 000 tokens). Los guardrails evalúan el texto completo y la
moderación lo envía por tramos de 30 000 caracteres. Por encima de `SEMANTIC_CACHE_MAX_CHARS` (8 000 por defecto)
la caché semántica se omite —los embeddings tienen un límite de tokens y truncar daría aciertos falsos—; la caché
exacta sigue funcionando. Una transcripción larga tarda más: los clientes muestran indicador y temporizador.

### Historial de estimaciones

Con `DATABASE_URL` (PostgreSQL, p. ej. `postgresql+asyncpg://usuario:clave@host:5432/db`) cada estimación completada
(generada o servida desde caché) se guarda con descripción, opciones, resultado JSON, versión de prompt, procedencia
de caché y fechas. La tabla `estimations` se crea sola. Sin `DATABASE_URL` el historial queda desactivado y un fallo
al guardar nunca rompe la estimación.

```bash
curl "http://localhost:8000/api/v1/estimations?limit=10"   # últimas N (1–50), más reciente primero, sin la descripción completa
curl "http://localhost:8000/api/v1/estimations/42"        # registro completo; 404 si no existe
```

Sin historial disponible ambos responden `503 {"detail": "History is not configured" | "History is unavailable"}`.

### Estimación desde transcripción

```
POST /api/v1/transcription/estimate
       │
       ▼
EstimationRequest (app.domain.schemas.estimation: transcripción + opciones validadas)
       │
       ▼
generate_estimation(transcription, GenerationOptions)
       ├── [two_phase] fase 1: extracción de requisitos (llamada async)
       ├── build_system_prompt()   ← ejemplos CAG (n, formato) + limpieza opcional
       ├── _call_openai()   o   _call_anthropic()   (clientes asíncronos)
       └── LLMEstimationResult (tokens y finish_reason por fase)
       │
       ▼
evaluate_estimation()   ← evaluación estructural (regex, sin LLM), opcional
       │
       ▼
EstimationResponse (JSON)
```

### Conversación con memoria (sesiones)

Las estimaciones pueden agruparse en una **conversación**: la API recuerda los turnos recientes y los hechos del
proyecto, y acepta documentos adjuntos. El contrato de resultado es el mismo (`EstimationResult`).

```
POST /api/v1/sessions                              → 201 {"session_id": "<UUID v4>"}
POST /api/v1/sessions/{session_id}/estimate        (multipart/form-data)
       │   transcript          texto del turno (opcional si hay adjuntos)
       │   attachments         0..5 archivos PDF (.pdf) o Word (.docx), de hasta 10 MB
       │   project_type, detail_level, output_format   (como /api/v1/estimate; project_type es obligatorio)
       │   reference_projects  lista JSON opcional · tier opcional (executive|pm|developer|default)
       │   prompt_version      opcional (por defecto CONVERSATION_PROMPT_VERSION = v4)
       ▼
1. Adjuntos → extracción local (pypdf / python-docx) → "--- attachment: nombre.pdf ---" + texto
2. Guardrails de entrada sobre el texto combinado (PII, prompt injection, moderación)  → 400 {reason, message}
3. Audiencia: `tier` explícito o reglas ordenadas sobre la transcripción y los metadatos
4. Mensajes: system prompt (+ resumen acumulativo) + anclas + turnos recientes + mensaje actual
5. LLM con validación y corrección automática (mismas reglas que /api/v1/estimate)       → 502 si se agotan los intentos
6. Segunda llamada al LLM, con un prompt específico, que devuelve los metadatos actualizados (JSON validado)
7. Se confirma el turno (historial + metadatos + audiencia), se ejecuta la política de compresión de la memoria y
   se guarda en el historial PostgreSQL (con su conversation_id y el snapshot de metadatos) si está activo
       ▼
{result, prompt_version, project_metadata, turn_count, max_turns, audience, audience_rule, metrics, estimation_id, ...}

GET  /api/v1/sessions/{session_id}                 → estado de la sesión (sin llamar al LLM)
POST /api/v1/sessions/{session_id}/estimate-acb    → mismo contrato que /estimate + traza de auditoría (ver más abajo)
```

```bash
SID=$(curl -s -X POST http://localhost:8000/api/v1/sessions | python -c "import sys,json; print(json.load(sys.stdin)['session_id'])")
curl -s -X POST "http://localhost:8000/api/v1/sessions/$SID/estimate" \
  -F "transcript=Portal Orion para pedidos y facturas, con FastAPI y PostgreSQL." \
  -F "project_type=web_saas" -F "detail_level=medium" -F "output_format=phases_table" \
  -F "attachments=@requisitos.pdf" -F "attachments=@alcance.docx"
```

Errores: `404` sesión desconocida o caducada, `413` adjunto/texto demasiado grande (o más de 5 adjuntos),
`415` adjunto que no es PDF/Word o cuyo contenido no corresponde a su extensión, `422` parámetros inválidos, texto
combinado de menos de 20 caracteres, PDF cifrado/escaneado/corrupto. Una estimación fallida **no modifica** la sesión.
Las peticiones concurrentes de una misma sesión se procesan una tras otra.

**Ventana deslizante.** `ConversationHistory` guarda pares completos usuario+asistente (un turno) y descarta los más
antiguos al superar `MAX_TURNS` (6 por defecto; `SESSION_MAX_TURNS`). El system prompt no forma parte de los pares:
se conserva siempre y se regenera en cada llamada con los metadatos vigentes. Al enviar un turno, el modelo ve como
máximo `MAX_TURNS` turnos contando el actual (`MAX_TURNS - 1` previos), de modo que nunca se supera la ventana.

**Volatilidad aceptada.** Las sesiones viven en un diccionario del proceso (`app/generation/conversation/sessions.py`), sin base de
datos ni Redis: son contexto auxiliar, no un registro (las estimaciones completadas ya se guardan en el historial
PostgreSQL). Se pierden al reiniciar el servicio y no se comparten entre procesos o réplicas, así que la API debe
ejecutarse como un único proceso (como hace Docker Compose). El crecimiento está acotado por `SESSION_MAX_COUNT`
(200; se expulsa primero lo caducado y luego lo menos reciente), `SESSION_TTL_SECONDS` (6 h de inactividad) y la
ventana de turnos. Los clientes detectan el `404` y abren una conversación nueva.

#### Memoria con resumen acumulativo y anclas

Lo que sale de la ventana reciente no se pierde sin más. Tras completar cada turno, una **política de compresión**
(`app/generation/conversation/compression.py`) trabaja con los turnos que acaban de salir de la ventana:

- Los pares usuario/asistente con **compromisos relevantes** (contrato, alcance cerrado, presupuesto acordado, fecha
  límite, restricción legal o regulatoria) pasan a ser **anclas**: se conservan literalmente, fuera de la ventana y
  hasta un máximo de 8 (se descarta la más antigua). No cuentan para `MAX_TURNS`.
- El resto se combina con el **resumen anterior** mediante una llamada al LLM (`SUMMARY_MODEL`) y sustituye al resumen.
  Si el resumidor falla o devuelve vacío, se conserva el resumen anterior y la estimación no falla.
- Los mensajes del estimador se componen con `compose_messages` (`app/generation/conversation/context.py`): prompt de sistema
  actualizado (con el resumen en un bloque `<conversation_summary>` de datos) + anclas + turnos recientes + mensaje actual.

Las tres piezas son independientes: la **estructura** (`ConversationHistory`), el **detector** (`app/generation/conversation/anchors.py`) y
la **política**. El detector es heurístico (`ANCHOR_DETECTION_MODE=heuristic`, reglas con nombre `contract`,
`closed_scope`, `agreed_budget`, `deadline`, `legal_regulatory`; solo evalúa el mensaje del usuario) o por LLM
(`llm`, con las reglas como respaldo si falla). Se registra el nombre de las reglas que identificaron cada ancla
(`anchor_detected`), nunca el texto. La memoria sigue siendo del proceso: no se persiste ni se restaura al reiniciar.
Lo que sí se persiste (si hay `DATABASE_URL`) es cada estimación con su `conversation_id` y el snapshot de metadatos
(`EstimationHistory.latest_for_conversation`); las bases creadas antes reciben las columnas nuevas automáticamente.

#### Audiencia (`tier`) y prompt v4

La audiencia decide el enfoque del prompt **v4**: `executive` (riesgos, síntesis, lenguaje accesible), `pm` (hitos,
entregables, dependencias), `developer` (tecnologías, integraciones, supuestos técnicos) y `default`. Se resuelve con
reglas ordenadas (`app/domain/audience.py`): confidencialidad o contexto regulatorio → `executive`; al menos 3
términos técnicos distintos (contando las tecnologías de los metadatos) → `developer`; equipo de 5 o menos en los
metadatos → `pm`; si no, `default`. El parámetro `tier` **prevalece** sobre las reglas (`audience_rule = "explicit"`).
La sesión conserva la última audiencia y la regla (`GET /api/v1/sessions/{id}` → `last_audience`, `last_audience_rule`).
`GET /sessions/{id}` devuelve además `recent_message_count`, `max_turns`, `project_metadata`, `anchored_message_count` y
`summary_length`. Cambio de comportamiento: el prompt por defecto de las sesiones es ahora `v4`
(`CONVERSATION_PROMPT_VERSION=v3` o `prompt_version=v3` conservan el anterior); `/api/v1/estimate` sigue en `v3`.

#### Estimación revisada: Actor–Critic–Boss (`estimate-acb`)

`POST /api/v1/sessions/{id}/estimate-acb` acepta el mismo formulario que `/estimate` y ejecuta:

1. **Actor** — genera la estimación (mismas validaciones y corrección automática).
2. **Crítico** — un revisor independiente (`CRITIC_MODEL`, plantillas `auxiliary/critic/v1`) recibe transcripción,
   metadatos, audiencia y estimación y devuelve un `CriticFeedback` (veredicto `accept` / `needs_iteration` / `reject`,
   defectos con categoría, severidad, campo, descripción y corrección, y confianza). `needs_iteration` exige un defecto
   `critical` o `major`; `reject` exige explicación. No recibe la sesión: no puede modificarla.
3. **Boss** — decide **en código** (sin LLM): aceptar; regenerar incorporando el feedback al prompt (hasta
   `BOSS_MAX_ITERATIONS` generaciones, 3 por defecto); o devolver el último borrador **con reservas** si se rechaza o se
   agotan las iteraciones. Si el crítico falla, se devuelve el borrador con reservas, no un error.

La sesión guarda **un solo turno** (el resultado final) y el historial PostgreSQL, una sola estimación. La respuesta
añade `audit_trace`: por iteración `{iteration, critic_verdict, critic_confidence, defects{critical,major,minor,categories},
boss_decision}`, más `total_iterations`, `final_decision` (`accepted` | `returned_with_reservations`) y `reservations`.
Coste: como mínimo una llamada de revisión extra por estimación.

#### Evaluación de referencia

`evals/` contiene un dataset versionado de 16 casos (`evals/datasets/reference_v1.json`: SaaS, móvil, herramientas
internas, pipelines, entradas vagas, adversariales, regulatorias y plazos exigentes), tres métricas deterministas
(`schema_adherence`, `cost_bounds`, `content_recall`) y un runner. Cada caso usa una sesión nueva; el proceso termina con
código 1 si algún caso no aprueba (2 si el uso es incorrecto):

```bash
# desde la raíz del repositorio. `api-eval` es OFFLINE (red interna, sin proveedores): sirve para --list y para los casos que
# rechazan los guardrails locales.
docker compose -f docker-compose.verify.yml run --rm api-eval --list
# Con un proveedor real (COSTE; solo con la autorización expresa del propietario) se usa el servicio `api-eval-authorized`
# (perfil `authorized`: se activa al invocarlo por su nombre), con salida a internet; exporta antes su clave (OPENAI_API_KEY o ANTHROPIC_API_KEY) y no uses `env -i`:
docker compose -f docker-compose.verify.yml --profile authorized run --rm -e OPENAI_API_KEY api-eval-authorized --mode actor --limit 4     --output /app/evals/reports/actor.json
docker compose -f docker-compose.verify.yml --profile authorized run --rm -e OPENAI_API_KEY api-eval-authorized --mode acb --case saas-01
```

Sin clave real (la del servicio es ficticia) los casos que llegan al proveedor terminan en error y el proceso devuelve 1;
el caso adversarial `adversarial-01` lo rechazan los guardrails locales y aprueba sin red. `evals/reports/` está ignorado por git.

El reporte JSON incluye por caso `latency_ms`, `metrics`, `passed`, `estimation`, `prompt_version` y `acb_final_decision`,
además de los errores y de los totales (`evaluated`, `passed`, `failed`, `errors`). Los rangos del dataset son una primera
calibración: conviene revisarlos con una ejecución real. La evaluación estructural previa (`evaluation.py`) no cambia.

#### Stress test del CAG (`evals/stress/`)

Mide dónde degrada la memoria conversacional (ventana + resumen + anclas) al crecer los turnos y los adjuntos, como
baseline para comparar con RAG. No cambia el CAG: lo observa.

- **Observación por turno**: cada turno confirmado emite el evento structlog `turn_observed` (`turn_index`, `session_id`,
  `enriched_transcript_chars`, `attachments_total_chars`, `messages_in_window`, `anchors_count`, `summary_chars`,
  `tokens_in`, `tokens_out`, `cost_usd`, `latency_ms`, `cache_hit_kind`, `last_resolved_tier`; sin texto de la
  conversación) y deja la misma observación en `GET /api/v1/sessions/{id}` como `last_turn`. Con `?include_memory=true`
  el estado añade `summary` y `anchors` (texto del usuario), que el stress test necesita para medir la deriva de memoria.
- **Escenarios** (`scenarios.py`): `growing`, `pivot` y `contradiction`, de 20 turnos, con checkpoints N = 1, 3, 6, 10 y 20.
  **Adjuntos** (`fixtures/build_pdfs.py`): PDFs deterministas de ~5, 20, 50 y 100 KB que el runner regenera (no se versionan).
- **Métricas** (`metrics.py`, reutilizan `MetricResult`): `LatencyBudgetMetric` (presupuesto por defecto 30 000 ms por turno),
  `CostBudgetMetric` (0,01 USD por turno) y `MemoryDriftMetric` (hecho presente en resumen, anclas o metadatos; coincidencia
  exacta sin distinguir mayúsculas). Los presupuestos se cambian con `--latency-budget-ms` y `--cost-budget-usd`.

```bash
# desde estimador-cag/, con el servidor en marcha y el proveedor de .env (un único modelo durante toda la medición)
uv run python -m evals.stress.run --http http://localhost:8000 --scenarios growing,pivot,contradiction \
    --attachment-sizes 0,5,20,50,100 --repeats 3 --workers 4 --output evals/stress/results.csv
uv run python -m evals.stress.report        # REPORT.md desde el CSV (el análisis en prosa es evals/stress/analysis.md)
```

Sin `--http` el runner usa la aplicación en proceso. El baseline medido está en
[`evals/stress/REPORT.md`](./evals/stress/REPORT.md) y [`evals/stress/results.csv`](./evals/stress/results.csv).

Evaluación de librerías (Instructor, LiteLLM) y decisión de no adoptarlas por ahora:
[`docs/evaluacion-instructor-litellm.md`](./docs/evaluacion-instructor-litellm.md). La primitiva propia basada en Pydantic es
`app/foundation/llm/structured.py`.

#### Estrategia de adjuntos: extracción local frente a envío directo al proveedor

Los PDF y Word se **leen en el propio servicio** (`pypdf` y `python-docx`) y su texto se añade a la transcripción
entre un separador `--- attachment: <nombre> ---` y un cierre `--- end attachment ---`, en el orden recibido. Los
archivos no se envían al proveedor del LLM. El texto de cada adjunto se recorta a `MAX_ATTACHMENT_CHARS` (60 000 por
defecto); un PDF cuyas páginas no se pueden leer todas conserva las legibles, y un adjunto que se abre pero no tiene
texto (p. ej. un PDF escaneado) se omite sin error (un documento corrupto o cifrado sigue siendo 422).
Motivos de la decisión:

- **Un único camino de seguridad**: el texto extraído pasa por los mismos guardrails (PII, prompt injection,
  moderación), el mismo límite de 80 000 caracteres y la misma caché que una transcripción pegada. Un archivo enviado
  tal cual al proveedor llegaría al modelo sin inspección local.
- **Independencia del proveedor**: funciona igual con OpenAI y Anthropic y con el *fallback* entre ambos; los
  formatos y límites de archivos nativos difieren entre proveedores y modelos y cambian con el tiempo.
- **Privacidad y coste previsibles**: el documento completo no sale de la infraestructura propia y solo se paga por
  los tokens de texto que se envían; el servicio decide qué se envía.
- **Determinismo y pruebas**: la extracción es una función local verificable sin llamar a ninguna API.

El precio es que se pierde lo que no es texto (imágenes, diagramas, tablas escaneadas): un PDF sin capa de texto se
rechaza con `422` en lugar de enviarse a un modelo con visión. Defensas: tamaño y número de adjuntos, comprobación de
la firma del archivo (no solo la extensión), tope de páginas (200) y de tamaño descomprimido de los `.docx`, rechazo
de PDF cifrados, nombre de archivo saneado (no puede falsificar un separador) y extracción fuera del bucle de eventos.

### Ingesta de datos (sesión 6)

Subsistema de ingesta independiente del flujo de estimación (`app/ingestion/`, `app/foundation/persistence/`). **No** es un
pipeline RAG: no indexa los documentos, no genera embeddings y la limpieza y la seudonimización son utilidades que el
orquestador no ejecuta. Todo se ejecuta en Docker (desde la raíz del repositorio):

| Capacidad | Módulo | Cómo usarla |
|---|---|---|
| Viabilidad CAG y recomendación `CAG`/`Hybrid`/`RAG` | `app/ingestion/architecture.py` | `docker compose exec estimador-cag python -m app.ingestion.architecture` |
| Catálogo versionado y auditable (3 fuentes) | `app/ingestion/catalog/`, `data/catalog/catalog.yaml` | `… python -m app.ingestion.catalog.loader data/catalog/catalog.yaml` · `… python -m app.ingestion.catalog.inspect data/seed` |
| `Document`, cargador y parsers JSON/TXT | `app/ingestion/{documents,loaders,parsers}/` | vía la API de ingesta |
| Limpieza y validación de presupuestos (pandas + Pandera) | `app/ingestion/cleaning/` | `… python scripts/demo_cleaning_s06.py` |
| Detección de PII (Presidio + `es_core_news_md`) y seudonimización consistente (HMAC + Faker) | `app/ingestion/pii/` | `… python scripts/demo_pii_s06.py` |
| Trabajos de ingesta y mappings en PostgreSQL | `app/foundation/persistence/`, `alembic/` | migraciones al arrancar la API |
| Comprobación de entorno | `scripts/preflight_s06.py` | `… python scripts/preflight_s06.py` |

API de seguimiento (`202` + sondeo; solo estos dos endpoints):

```sh
curl -X POST localhost:8000/api/v1/ingestion/runs -H 'content-type: application/json' -d '{"source_name":"presupuestos_json"}'
curl localhost:8000/api/v1/ingestion/jobs/<job_id>
```

`404` para fuentes o trabajos desconocidos y `400` para fuentes `review` o `exclude`; los estados son
`pending → running → completed | failed`. Las fuentes `transcripciones_txt` (revisión) y `rate_card_xlsx` (excluida) no
se ingieren; la excluida no se promueve automáticamente.

Ajustes (`.env.example`): `CATALOG_PATH`, `INGESTION_DATA_ROOT`, `PRESIDIO_SPACY_MODEL`, `PSEUDONYM_FAKER_LOCALE`,
`PSEUDONYM_HASH_SALT` (cámbiala fuera de desarrollo) y `MAX_ATTACHMENT_CHARS`. La seudonimización **no es reversible**:
la tabla `pseudonym_mappings` guarda el tipo de entidad, el HMAC del valor y el seudónimo, nunca el original, y `forget`
solo elimina el mapping. Limitaciones heredadas de la referencia: las entidades solapadas que detecta Presidio no se
resuelven (un código de cliente puede recibir un seudónimo de persona), y `strict=True` del esquema de Pandera cuenta
las columnas adicionales del registro como fallo de comprobación.

#### Metadatos del proyecto: llamada adicional al LLM frente a heurística

`ProjectMetadata` recoge `project_name`, `assumed_team_size`, `mentioned_technologies` y `agreed_scope`. El system
prompt incluye un bloque `<project_metadata>` con los hechos conocidos (vacío en la primera llamada; se omite en
`/api/v1/estimate`). Tras cada estimación válida, una **segunda llamada al LLM** con un prompt específico
(`app/foundation/prompts/sessions/`) recibe los metadatos actuales, el mensaje del usuario y la estimación, y devuelve un
objeto JSON que se valida con el modelo Pydantic; el código lo fusiona con lo ya conocido (las listas se unen sin
duplicados, un valor nuevo no nulo sustituye al anterior y nunca se borra un hecho). Si la llamada falla o su JSON no
es válido, la estimación se devuelve igualmente y los metadatos anteriores se conservan.

Se eligió esto frente a una heurística (regex o lógica básica sobre la respuesta del LLM) porque:

- **La información está en lo que dice el usuario, no en la estimación**: la respuesta del modelo es un JSON de fases
  y costes que casi nunca nombra el proyecto, el tamaño del equipo o las tecnologías; una heurística sobre ese texto
  no tiene de dónde extraerlos, y sobre la transcripción tendría que reconocer nombres propios, cifras escritas de
  mil formas («seremos unos cinco», «equipo de 4 devs») y tecnologías sin un catálogo cerrado.
- **Entiende matices y correcciones** («al final no usaremos Kafka», «el equipo crece a seis»), que un patrón fijo
  interpreta mal o ignora; el modelo recibe los hechos actuales y devuelve el estado actualizado.
- **Contrato verificable**: la salida es JSON validado con límites estrictos, no texto parseado con expresiones
  frágiles que fallan en silencio ante cualquier variación de redacción o de idioma.
- **Robusto al formato**: un cambio de plantilla o de modelo no rompe la extracción, mientras que las regex dependen
  de la redacción exacta.

El coste es una llamada corta adicional (latencia y tokens, contabilizados en `metrics`) y que la extracción puede
equivocarse. Se mitiga acotándola: prompt breve, `max_tokens` bajo, instrucción de extraer solo afirmaciones
explícitas, fusión determinista en código y tolerancia a fallos. Como los metadatos los produce el LLM a partir de
texto del usuario y se reinyectan en el system prompt, se normalizan (una línea, sin `<`, `>` ni comillas
invertidas, longitudes acotadas) y el prompt los marca como datos y no como instrucciones.

### Modelos del LLM en tiempo de ejecución (sesión 7)

Los modelos se pueden cambiar sin editar `.env` ni reiniciar. `Settings` sigue siendo el valor por defecto; los
*overrides* viven en un hash de Redis (`estimator:runtime_config`), de modo que sobreviven a reinicios y se comparten
entre procesos. Si Redis cae, la lectura vuelve a los valores de `.env`; una escritura que no se puede guardar
responde `503`. Requiere `REDIS_URL`.

Knobs: `primary_model`, `fallback_model`, `critic_model`, `metadata_model`, `summary_model` (resumen y compresión),
`propositional_chunker_model` y `contextual_chunker_model`. El modelo de embeddings **no** es configurable: cambiarlo
invalidaría los vectores guardados. El catálogo seleccionable es `AVAILABLE_MODELS` y la API devuelve solo los modelos
cuyo proveedor tiene clave.

```bash
curl -s http://localhost:8000/api/v1/config/models      # por knob: effective, default, overridden
curl -s -X PUT http://localhost:8000/api/v1/config/models -H "Content-Type: application/json" \
  -d '{"models": {"primary_model": "gpt-4o", "critic_model": null}}'   # parcial y todo-o-nada; null restablece
```

Errores del `PUT`: `422` knob desconocido, modelo fuera del catálogo o chunker con un modelo de otro proveedor; `400`
falta la clave del proveedor (el mensaje nombra la variable); `503` almacén no disponible. Cada cambio deja el log
`runtime_config_changed` (`key`, `old_effective`, `new_value`, `reset`). La API no tiene autenticación, como el resto de
rutas: protégela con la red o un proxy en despliegues reales.

Cada solicitud resuelve los modelos **una vez al empezar** y usa esa copia hasta el final; el cambio aplica desde la
siguiente. Cambiar el primario cambia también el proveedor según el nombre del modelo (`claude*` → Anthropic, `gpt*` →
OpenAI) y suplanta a `ESTIMATOR_MODEL`. El **fallback** es independiente: si el primario efectivo falla de forma
reintentable se intenta el fallback efectivo (`FALLBACK_MODEL` o su override); sin fallback no hay segundo intento. Las
cachés exacta y semántica separan sus entradas por modelo, así que un cambio nunca sirve una respuesta generada por otro.

### Pipeline mínimo de embeddings (sesión 7)

`app/generation/rag/` (chunking + embeddings) trocea presupuestos históricos normalizados (un chunk por componente, con el contexto del
presupuesto en el texto y los metadatos aparte), los vectoriza con `text-embedding-3-small` (1536 dimensiones, lotes de
100, hasta tres reintentos de 1, 2 y 4 s ante `RateLimitError`) y los devuelve por HTTP con estadísticas. Los vectores
viven solo en memoria. El coste es una estimación con la tarifa fija `PRICE_PER_MILLION_TOKENS_USD` (0,02 USD por
millón de tokens, variable en el tiempo). Resultados del sanity check: `app/generation/rag/SANITY_CHECK.md`.

Requiere `OPENAI_API_KEY` en `.env` (nunca en el repositorio).

```bash
# Desde estimador-cag/: construir y levantar (API en http://localhost:8000, Swagger en /docs)
docker compose build estimador-cag
docker compose up -d estimador-cag
```

Si el puerto 8000 está ocupado por otro stack, publica otro puerto con un override temporal
(p. ej. `ports: !override ["8010:8000"]` en un segundo archivo `-f`).

**Endpoints** `POST /embeddings/ingest` (ingesta persistente) y `POST /search` (búsqueda semántica): ver la sección
siguiente. `POST /embeddings/compare` compara estrategias de chunking sin persistir nada.

### Persistencia vectorial y búsqueda semántica (sesión 8)

Cada presupuesto se guarda como un `document` más sus `chunks` (uno por componente, con embedding
`text-embedding-3-small`, 1536 dimensiones) en PostgreSQL + pgvector (`pgvector/pgvector:pg17`, esquema bajo Alembic:
`alembic/versions/0002_pgvector_documents_chunks.py`). La búsqueda ordena por distancia coseno y, desde la migración
`0003_hnsw_indexes.py`, la sirve un índice HNSW halfvec (ver [Sesión 08 en vivo](#sesión-08-en-vivo--indexación-vectorial-y-operación)).

```bash
docker compose up -d --build                                            # API + PostgreSQL con pgvector (migraciones al arrancar)
docker compose exec estimador-cag python scripts/ingest_corpus.py   # ingesta los 15 presupuestos de ejemplo
docker compose exec estimador-cag python scripts/query_examples.py  # 5 consultas; salida de referencia: output_examples.txt
# (exec, no run: el contenedor de `run` también responde al alias del servicio y no alcanzaría la API)
```

`POST /embeddings/ingest` recibe `{"source_path", "document_type", "content": <JSON del presupuesto>}` y responde `200`
`{"document_id", "chunks_created", "embedding_dimension", "ingestion_time_ms"}`, `409`
`{"detail": "Document already ingested", "document_id"}` si el `source_path` ya existe, `422`, `503` (sin `DATABASE_URL`)
o `500` genérico (detalle en el log). Todo ocurre en una transacción: si el embedder falla no queda ningún `document`.
`POST /search` recibe `{"query", "k"}` (1–50, por defecto 5) y devuelve `results` con `chunk_id`, `document_id`,
`chunk_type`, `content`, `distance` y `metadata`, de menor a mayor distancia.

**Por qué este diseño**

- **Dos tablas, no una.** `documents` guarda una vez lo que es del presupuesto (ruta, tipo, metadatos) y `chunks` lo
  que es del fragmento. Una sola tabla repetiría la metadata del documento en cada chunk, no permitiría una clave
  única por `source_path` y borrar un presupuesto exigiría limpiar filas a mano. Con la FK `ON DELETE CASCADE` la base
  garantiza integridad referencial: no hay chunks huérfanos y borrar el documento borra sus chunks.
- **Metadata en JSONB.** Lo estable y tipado (`source_path`, `document_type`, `chunk_type`, fechas) son columnas, con
  su tipo, sus `NOT NULL` y sus índices. Lo variable (sector, tecnología, año, complejidad…) cambia con el corpus y
  vive en `metadata JSONB`; el índice GIN (`ix_chunks_metadata_gin`) deja preparados los filtros futuros sin una
  migración por cada atributo nuevo.
- **`cosine_distance` (`<=>`), no L2 ni producto interno.** Los embeddings de OpenAI van normalizados, así que el
  coseno y el producto interno ordenan igual, pero el coseno es la convención en RAG y no depende de la norma. L2
  también ordena igual con vectores unitarios, pero su escala no es interpretable como similitud. Además `<=>`
  coincide con las clases de operadores `vector_cosine_ops`/`halfvec_cosine_ops` de los índices HNSW: si la consulta
  usara otro operador, Postgres ignoraría el índice y haría *sequential scan* sin avisar.
- **(d) Índice HNSW halfvec, medido antes de adoptarlo.** La Sesión 8 empezó sin índice a propósito: el *sequential
  scan* (exacto, sin parámetros) fue la línea base (≈ 767 ms de media con 30 052 chunks). Con los datos en la mano se
  añadió HNSW (`m=16`, `ef_construction=128`) sobre la *expresión* `embedding::halfvec(1536)`: baja a ≈ 3.7 ms, el
  índice ocupa el 50 % del de `vector` (117 MB frente a 235 MB) y el top-5 es idéntico (overlap 1.00). La columna sigue
  en full precision; solo el índice usa media precisión. HNSW en lugar de IVFFlat porque no necesita entrenarse con
  datos previos ni reentrenarse al crecer el corpus. Siguen fuera de alcance los filtros por metadata y la búsqueda
  híbrida. Detalle de la medición en [`docs/session-08-ef-search.md`](docs/session-08-ef-search.md).
- **`vector(1536)` fijo.** pgvector necesita la dimensión en el tipo para validar las inserciones y construir índices;
  es la de `text-embedding-3-small`. Cambiar de modelo o de dimensión implica una migración (y re-embeber), y la API
  rechaza vectores de otra dimensión en lugar de guardarlos mal.
- **`embedding` nulable.** Permite guardar el chunk antes de vectorizarlo, reintentar o re-embeber con otro modelo sin
  perder el texto. La búsqueda ignora los chunks sin vector.

### Sesión 08 en vivo — Indexación vectorial y operación

Índices HNSW versionados con Alembic (`0003_hnsw_indexes.py`, `CREATE INDEX CONCURRENTLY`), `/search` alineado con el
índice halfvec y herramientas para medir, comparar y operar. Todo se ejecuta en Docker, desde la raíz del repo.

**Regla clave: la expresión del `ORDER BY` debe ser exactamente la del índice.** `/search` ordena por
`CAST(chunks.embedding AS HALFVEC(1536)) <=> :q` (`halfvec_embedding()` en `models.py`), que es la expresión de
`chunks_embedding_halfvec_idx` (`halfvec_cosine_ops`). Con otro cast, otro operador (`<->`, `<#>`) u otra clase de
operadores Postgres ignora el índice **sin error ni aviso**.

**Scripts** (`docker compose run --rm estimador-cag python scripts/<script>`; necesitan `OPENAI_API_KEY` para embeber
las 5 queries una sola vez, fuera de los tiempos):

| Script | Qué hace |
|--------|----------|
| `measure_baseline_s08.py` | Latencia SQL de las 5 queries (1 calentamiento + 2 mediciones); se ejecuta antes y después del índice. Imprime el literal vector de la query 1 para `psql`. |
| `sweep_ef_search_s08.py` | Barre `hnsw.ef_search` en [10, 20, 40, 80, 120, 200]: latencia y recall@5 frente al top-10 exacto; ★ en el menor valor con recall ≥ mejor − 0.005. |
| `compare_indexes_s08.py` | Índice `vector` frente a `halfvec` (forzados por expresión, verificados con `EXPLAIN`): top-5, overlap y latencias. Falla con mensaje claro si falta un índice. |
| `report_index_sizes_s08.py` | Índices de `chunks`: tipo, tamaño, `idx_scan`, `last_idx_scan`. |
| `insert_synthetic_chunks_s08.py [N]` | Inserta `N` chunks sintéticos (por defecto 100; `30000` para medir) bajo `document_type='synthetic_test'`. Idempotente en el documento. |

**Snippets SQL** (`docker compose exec -T postgres psql -U estimator -d estimator < estimador-cag/scripts/sql_s08/<archivo>`),
en el orden de la demo:

| # | Archivo | Qué muestra |
|---|---------|-------------|
| 1 | `01_create_hnsw.sql` | Estado previo, `CREATE INDEX CONCURRENTLY` HNSW `vector_cosine_ops` (m=16, ef_construction=128) y tamaños. |
| 2 | `02_test_antipatron.sql` | `EXPLAIN ANALYZE` con `<=>` (Index Scan) frente a `<->` (Seq Scan) y el `idx_scan` que lo delata. |
| 3 | `03_create_halfvec.sql` | Índice halfvec, comparación de tamaños (≈ 50 %) y `EXPLAIN` con la expresión casteada. |
| 4 | `04_monitoring_queries.sql` | Monitorización: `pg_stat_user_indexes`, filas vivas/muertas, operator class de cada índice. |
| 5 | `05_maintenance_cycle.sql` | `ANALYZE` → `VACUUM` → `REINDEX INDEX CONCURRENTLY` (fuera de transacción). |
| 99 | `99_revert_live_session.sql` | Reversión idempotente (`-v keep_synthetic=N`, `-v drop_indexes=1`). |

`01` y `03` usan `IF NOT EXISTS`: la migración `0003` ya crea esos índices. `99` conserva por defecto los índices de la
migración (para no desalinear la base de `alembic_version`); borra los sintéticos extra, el override
`ALTER DATABASE estimator RESET hnsw.ef_search`, y hace `pg_stat_reset()` + `ANALYZE`. Para quitar también los índices,
`alembic downgrade 0002` (o `-v drop_indexes=1` y luego `downgrade 0002 && upgrade head`).

**Consulta canónica de monitorización**

```sql
SELECT schemaname, relname AS tabla, indexrelname AS indice, idx_scan, last_idx_scan,
       pg_size_pretty(pg_relation_size(indexrelid)) AS tamano
FROM pg_stat_user_indexes
WHERE relname = 'chunks'
ORDER BY pg_relation_size(indexrelid) DESC;
```

**Diagnóstico de `idx_scan = 0`.** Un índice vectorial que existe pero nunca se usa casi siempre significa que el
`ORDER BY` no coincide: operador distinto (`<->`/`<#>` frente a `<=>`), cast ausente o diferente (`embedding <=> q`
no usa el índice sobre `embedding::halfvec(1536)`), dimensión distinta o clase de operadores incorrecta. Se confirma con
`EXPLAIN` (debe decir `Index Scan using …`) y comparando `pg_stat_user_indexes` antes y después de lanzar la query.
Otras causas: tabla pequeña (el planner prefiere Seq Scan; con ~30 000 filas el coste del índice también depende de
`ef_search`, ver `docs/session-08-ef-search.md`) o estadísticas obsoletas (`ANALYZE chunks`).

**Flags de tuning del Compose** (servicio `postgres`): `shm_size: 1gb` (los builds HNSW paralelos usan memoria
compartida) y `-c shared_buffers=512MB -c effective_cache_size=1536MB -c work_mem=64MB -c maintenance_work_mem=512MB
-c max_parallel_maintenance_workers=2`. Son valores **conservadores de desarrollo**; en producción escalan con la RAM
(`shared_buffers` ≈ 25 %, `effective_cache_size` ≈ 75 %, y `maintenance_work_mem` suficiente para que el grafo quepa en
memoria al construir). `HNSW_EF_SEARCH` (1–1000, por defecto 40) se aplica con `SET LOCAL hnsw.ef_search` en cada búsqueda.

**Orden de ejecución recomendado**

1. `docker compose up -d --build` y `SHOW shared_buffers;` (512MB). Ingesta: `scripts/ingest_corpus.py`.
2. Corpus grande y **baseline sin índice**: `alembic downgrade 0002_pgvector_documents_chunks`,
   `insert_synthetic_chunks_s08.py 30000` y `measure_baseline_s08.py`.
3. `alembic upgrade head` (crea los índices HNSW; `alembic check` sin diferencias).
4. **Baseline con índice**: `measure_baseline_s08.py`.
5. **Barrido**: `sweep_ef_search_s08.py` → fija `HNSW_EF_SEARCH`.
6. **Comparación**: `compare_indexes_s08.py`.
7. **Informe**: `report_index_sizes_s08.py` y `sql_s08/04_monitoring_queries.sql`.
8. **Mantenimiento**: `sql_s08/05_maintenance_cycle.sql`; al terminar, `sql_s08/99_revert_live_session.sql`.

### RAG de estimación fundamentada (sesión 9)

Cierra el ciclo que la Sesión 8 dejó en una lista de chunks: **transcripción → reformulación → recuperación filtrada →
ensamblado → generación con citas**. Todo vive en `app/generation/rag/` (ver `ARCHITECTURE.md`, §5).

| Endpoint | Clave (`X-API-Key`) | Límite por clave | Qué hace |
|---|---|---|---|
| `POST /v1/retrieval/search` | `RETRIEVAL_API_KEY` | 120/min | k-NN con umbral de distancia y filtros (`sectors`, `project_year_min/max`, `chunk_types`) |
| `POST /v1/estimate/from-transcript` | `ESTIMATE_API_KEY` | 10/min | transcripción → estimación en jornadas-ingeniero, con fuentes, supuestos y confianza |
| `POST /v1/estimate/stages/{reformulate,retrieve,assemble,generate}` | `ESTIMATE_API_KEY` | 30/min cada una | las mismas etapas, sin estado, para inspeccionar los artefactos intermedios |

- **Claves**: dos claves independientes, comparadas en tiempo constante; una no abre el otro router. Sin clave
  configurada el router responde `401` a todo (con `WWW-Authenticate: X-API-Key`). Defínelas en `.env`.
- **Rate limiting** (slowapi, en memoria del proceso, por clave o por IP si no hay clave): al superar el límite,
  `429` con `Retry-After: 60` y `{"detail", "limit", "retry_after_seconds"}`. No se comparte entre workers.
- **`X-Request-ID`**: toda respuesta lo lleva (el recibido o un UUID nuevo) y los logs de cada etapa
  (`rag_stage_started/completed/failed`, con `stage` y `duration_ms`) llevan el mismo `request_id`.
- **Soft-fail**: si ningún chunk queda por debajo de `RETRIEVAL_DISTANCE_THRESHOLD`, la búsqueda devuelve `200` con
  `low_confidence=true` y la estimación devuelve `confidence="insufficient"` sin llamar al generador.
- **Fundamentación**: cada chunk va en un `<source id=…>`; si la estimación cita un id que no estaba en el contexto se
  reintenta una vez y, si persiste, la confianza baja a `low`. Una estimación `insufficient` con cifras se repara una vez
  y, si persiste, la respuesta es `502`.
- **Idempotencia**: con `idempotency_key`, la misma petición dentro de `IDEMPOTENCY_TTL` devuelve la estimación guardada
  sin llamar al LLM (Redis con `REDIS_URL`; memoria en otro caso).
- **Ajustes**: `REFORMULATION_MODEL` y `GENERATION_MODEL` (sin valor, el modelo primario), `RETRIEVAL_TOP_K` (10),
  `RETRIEVAL_DISTANCE_THRESHOLD` (0.6), `MAX_CONTEXT_TOKENS` (16384), `IDEMPOTENCY_TTL` (86400). Ver `.env.example`.
- `POST /search` (Sesión 8) sigue igual, sin clave, para el Chunking Lab y las demos.

Con el stack raíz levantado (`docker compose up -d --build`) y las claves en `estimador-cag/.env`:

```bash
# Corpus: presupuestos de ejemplo (S8) y corpus de tareas históricas (S9, chunk_type=historical_task). Ambos son
# idempotentes: repetirlos no duplica nada (409 = ya ingestado).
docker compose exec estimador-cag python scripts/ingest_corpus.py
docker compose exec estimador-cag python scripts/build_task_corpus.py --ingest

# Recuperación filtrada
curl -s -X POST http://localhost:8000/v1/retrieval/search \
  -H "X-API-Key: $RETRIEVAL_API_KEY" -H "Content-Type: application/json" \
  -d '{"query_text": "payments platform with KYC onboarding for finance", "top_k": 5, "sectors": ["finance"]}'

# Estimación fundamentada (idempotente con idempotency_key)
curl -s -X POST http://localhost:8000/v1/estimate/from-transcript \
  -H "X-API-Key: $ESTIMATE_API_KEY" -H "Content-Type: application/json" -H "X-Request-ID: demo-001" \
  -d '{"transcript": "Cliente: necesitamos una plataforma de pagos B2B para bancos alemanes, con onboarding KYC, integración con SAP y cumplimiento PSD2. El equipo interno es pequeño y queremos salir en seis meses.", "idempotency_key": "demo-001"}'

# Etapa a etapa: cada salida es la entrada de la siguiente
curl -s -X POST http://localhost:8000/v1/estimate/stages/reformulate \
  -H "X-API-Key: $ESTIMATE_API_KEY" -H "Content-Type: application/json" \
  -d '{"transcript": "Cliente: necesitamos una plataforma de pagos B2B para bancos alemanes, con onboarding KYC, integración con SAP y cumplimiento PSD2."}'
```

`retrieve` recibe el `search_text` de `reformulate` como `query_text`; `assemble` recibe `{"chunks": [...]}` y devuelve
`context_block`, `kept_chunks`, `dropped_count` y `token_count`; `generate` recibe `{"context_block", "query",
"kept_chunks"}` y devuelve la estimación, `fabricated_source_ids`, `coherent` y, desde la Sesión 11, `citation_report`
(sin reintentos automáticos).

### Recuperación avanzada y horas por tarea (sesión 10)

La Sesión 9 recupera solo por vectores, de una sola colección y con la consulta tal cual. La Sesión 10 ataca los fallos
que quedan (consultas multi-tema, identificadores léxicos diluidos por el embedding, la colección dominante inundando el
top-k, precedentes obsoletos) y añade las horas por tarea. Todo vive en `app/generation/rag/` (`retriever.py`,
`retrieval/`, `task_hours.py`, `structure.py`) y es **aditivo**: con los valores por defecto, `POST /v1/retrieval/search`
responde exactamente igual que en la Sesión 9.

| Endpoint | Clave (`X-API-Key`) | Límite por clave | Qué hace |
|---|---|---|---|
| `POST /v1/retrieval/search` | `RETRIEVAL_API_KEY` | 120/min | ahora acepta `search_mode` (`vector`\|`hybrid`) y `rerank` opcionales |
| `POST /v1/retrieval/advanced-search` | `RETRIEVAL_API_KEY` | 120/min | multi-índice: *routing*, transformación de consulta, filtros duros, fusión, *rerank* y *decay*, con diagnóstico |
| `GET`/`PUT /api/v1/config/retrieval` | — | — | parámetros de recuperación en runtime (Redis), como `/api/v1/config/models` |
| `POST /v1/estimate/stages/structure` | `ESTIMATE_API_KEY` | 30/min | módulos → tareas del brief **sin horas** (`engineer_days` nulo) |
| `POST /v1/estimate/tasks/hours` | `ESTIMATE_API_KEY` | 30/min | horas por tarea por consenso ponderado de tareas históricas |

#### Modos de búsqueda: `vector`, `hybrid` y `rerank`

- **`vector`** (por defecto): k-NN de la Sesión 9.
- **`hybrid`**: añade una rama léxica (columna `content_tsv` generada + índice GIN, migración `0004`) y la fusiona con la
  vectorial mediante **Reciprocal Rank Fusion** (`RRF_K`, 60). Un chunk que solo aporta la rama léxica (un identificador
  literal como `ZX9000`) entra en la fusión; el umbral de distancia sigue aplicándose a la rama vectorial. La rama léxica
  une los lexemas con OR y usa la configuración de texto `english` (el corpus de ejemplo está en inglés; cambiarla toca la
  migración `0004` y `FTS_REGCONFIG` en `foundation/persistence/models.py`).
- **`rerank=true`** (*recall-then-rerank*): se recuperan `RETRIEVAL_RECALL_TOP_K` candidatos (50) y un cross-encoder
  multilingüe (`RERANKER_MODEL`, `sentence-transformers`) devuelve los `RERANK_TOP_N` mejores (5) con su `relevance_score`.
  El modelo se carga en el **primer** uso (descarga los pesos) y nunca con el reranking apagado; corre en un hilo para no
  bloquear el event loop. `torch` se instala en su build CPU (la imagen crece, pero no trae CUDA).
- **Precedencia** de `search_mode` y `rerank`: campo de la petición → override de runtime → `Settings`. La estimación
  fundamentada (`from-transcript` y `stages/retrieve`) usa los valores de runtime/configuración.

#### Búsqueda avanzada multi-índice

El corpus se organiza en tres **colecciones** con sus propios metadatos: `budget` (tabla `chunks`, que **conserva su
nombre** y su contrato con `POST /search`), `transcript` (`transcript_chunks`: `transcript_id`, participantes,
`meeting_date`) y `technical_doc` (`technical_doc_chunks`: `doc_id`, `version`). Las tablas nuevas (migración `0005`) no
tienen índice HNSW todavía (Sesión 11). Todo chunk devuelto lleva `collection`, `source_id` y, si existe, `document_date`.

`POST /v1/retrieval/advanced-search` ejecuta, en este orden («lo barato y excluyente, al principio; lo caro y fino, al
final; lo blando, al cierre»): transformación de consulta → *routing* → filtros duros → búsqueda híbrida → fusión →
*rerank* → *decay* temporal → top-k. Cada etapa se activa por separado (campos `search_mode`, `rerank`, `routing_enabled`,
`query_transform_enabled`, `temporal_decay_enabled`, con la misma precedencia).

- **Routing en cascada** (cada decisión se registra con nivel y motivo): `explicit` (la petición nombra `collections`;
  no se clasifica nada) → `rules` (vocabulario determinista) → `classifier` (LLM con salida estructurada, 1 a
  `ROUTER_MAX_TARGETS` colecciones y un motivo) → `fallback` (todas las colecciones, si el clasificador falla o el
  *routing* está deshabilitado).
- **Transformación de consulta**: una heurística sobre longitud y estructura elige `direct` (consultas cortas), `expand`
  (reformulaciones de la misma intención, fusionadas por **RRF**) o `decompose` (una subconsulta por tema, fusionadas por
  ***round-robin*** para cubrir cada tema), con un máximo de `QUERY_MAX_SUBQUERIES` (4). Ante un fallo del LLM degrada a
  `direct`.
- **Filtros duros** (`technologies`, `sectors`, `min_date`, `doc_version`) dentro de la consulta SQL de cada colección que
  los entiende. Un filtro que vacía una colección se ve en `cardinality` (0), no como un vacío silencioso.
- **Decay temporal**: tras el *rerank*, la puntuación de cada finalista se multiplica por
  `0.5 ** (edad_días / TEMPORAL_DECAY_HALF_LIFE_DAYS)` (900); los chunks sin fecha conservan su puntuación. Apagado por
  defecto: actívalo solo con evidencia.
- **Diagnóstico** en la respuesta: `routing` (`level`, `targets`, `reason`), `technique`, `subqueries` y `cardinality`
  (candidatos por colección tras los filtros duros). Errores: `401`, `422`, `429` y `502` genérico (`500` sin embeddings).

#### Configuración de recuperación en runtime

`GET /api/v1/config/retrieval` devuelve, por parámetro (`search_mode`, `rerank`, `routing_enabled`,
`query_transform_enabled`, `temporal_decay_enabled`, `task_hours_top_k`, `task_hours_distance_threshold` y, desde la
Sesión 11, los *toggles* de calidad: `hallucination_gate_enabled`, `hallucination_numeric_tolerance`,
`augmentation_enabled`, `augmentation_compress`, `augmentation_reorder`, `synthesis_enabled`,
`synthesis_contradiction_threshold`), su valor
`effective`, su `default` y si está `overridden`, más el `reranker_model`. `PUT` es parcial y todo o nada: una clave
ausente no cambia, `null` restablece el valor por defecto, un valor desconocido o fuera de rango es `422` y un Redis
caído es `503`. Los overrides viven en un hash de Redis **aparte** del de los modelos y valen desde la siguiente
recuperación, sin reiniciar.

#### Horas por tarea

La estructura y las horas se separan: el LLM propone **módulos y tareas sin horas** y las horas salen del corpus
histórico (`chunk_type="historical_task"`, ver `scripts/build_task_corpus.py`) por búsqueda vectorial.

- `POST /v1/estimate/stages/structure` recibe el brief reformulado (`query`, la salida de `reformulate`) y devuelve módulos
  y tareas con `engineer_days: null` en todas. Es una descomposición libre: sin recuperación ni citas.
- `POST /v1/estimate/tasks/hours` recibe módulos con tareas (la respuesta de `structure` sirve tal cual; máx. 150
  tareas) y, por tarea, busca los `task_hours_top_k` vecinos (5) por debajo de `task_hours_distance_threshold` (0.45).
  Las horas son el **consenso ponderado por la inversa de la distancia**; la **fiabilidad** es `cercanía × acuerdo`
  (1 − dispersión relativa de las horas vecinas), en `[0, 1]`; también devuelve los vecinos usados. Una tarea sin vecino
  bajo el umbral vuelve con `has_match=false` y sin horas: una bandera roja para que la persona aporte el número.

#### Corpus y evaluación

```bash
# Colecciones nuevas: transcripciones y documentación técnica (idempotente por source_path: repetirlo no duplica).
docker compose exec estimador-cag python scripts/ingest_corpus.py
docker compose exec estimador-cag python scripts/build_task_corpus.py --ingest
docker compose exec estimador-cag python scripts/build_multi_index_corpus.py

# precision@k y latencia por configuración nombrada (A–H) sobre evals/golden_retrieval.json
docker compose -f docker-compose.verify.yml run --rm --entrypoint python api-test scripts/eval_retrieval_s10.py --configs A B D H
```

`evals/golden_retrieval.json` tiene consultas de un solo índice (Q1–Q5) y consultas que cruzan colecciones (Q6–Q8), cada
una con sus `relevant_source_ids` y distractores deliberados. Un chunk es relevante si su `source_id` está en ese
conjunto; `eval_retrieval_s10.py` imprime una fila por configuración (vector, híbrido, con/sin *rerank*, *routing*,
transformación, *decay* y pipeline completo) con precision@k media y latencia media, y el desglose por consulta. La
evaluación necesita embeddings y claves reales y el stack con los tres corpus ingestados (`api-test` con `DATABASE_URL`
y `OPENAI_API_KEY` reales apuntando al stack).

Con el stack raíz levantado y las claves en `estimador-cag/.env`:

```bash
# Híbrido + rerank por petición (sin campos, manda el runtime y luego Settings)
curl -s -X POST http://localhost:8000/v1/retrieval/search \
  -H "X-API-Key: $RETRIEVAL_API_KEY" -H "Content-Type: application/json" \
  -d '{"query_text": "legacy gateway adapter ZX9000 settlement", "top_k": 5, "search_mode": "hybrid", "rerank": true}'

# Búsqueda avanzada: filtros duros y etapas a medida
curl -s -X POST http://localhost:8000/v1/retrieval/advanced-search \
  -H "X-API-Key: $RETRIEVAL_API_KEY" -H "Content-Type: application/json" \
  -d '{"query_text": "What did the client say about the Stripe Connect checkout and how much did vendor payouts cost?", "min_date": "2023-01-01", "temporal_decay_enabled": true}'

# Activar híbrido en caliente (parcial; null restablece) y leer el estado
curl -s -X PUT http://localhost:8000/api/v1/config/retrieval \
  -H "Content-Type: application/json" -d '{"search_mode": "hybrid", "rerank": null}'
curl -s http://localhost:8000/api/v1/config/retrieval

# Estructura sin horas y, después, horas por tarea
curl -s -X POST http://localhost:8000/v1/estimate/stages/structure \
  -H "X-API-Key: $ESTIMATE_API_KEY" -H "Content-Type: application/json" \
  -d '{"query": {"function": "B2B payments marketplace with KYC onboarding", "technologies": ["stripe", "sap"], "sector": "finance", "scale": "large", "country": "DE", "regulations": ["PSD2"], "constraints": []}}'
curl -s -X POST http://localhost:8000/v1/estimate/tasks/hours \
  -H "X-API-Key: $ESTIMATE_API_KEY" -H "Content-Type: application/json" \
  -d '{"modules": [{"name": "Compliance", "tasks": [{"name": "KYC onboarding", "description": "Identity verification flow"}]}]}'
```

`tests/test_docs_examples_s10.py` ejecuta estos mismos `curl` contra la aplicación (con recuperador, LLM y Redis falsos)
para que la documentación no se desincronice de los contratos.

### Calidad de la generación (sesión 11)

Una cita a un chunk real no garantiza que la cifra esté respaldada, un promedio de vecinos que se contradicen oculta la
incertidumbre y el corpus no puede crecer sin volver a ingestar. La Sesión 11 lo ataca con seis piezas, todas en
`app/generation/rag/` (ver `ARCHITECTURE.md`, §5). **Los *toggles* de calidad están apagados por defecto** (cuestan
latencia o alteran el contexto): se encienden con `.env` o en caliente con `PUT /api/v1/config/retrieval`.

| Pieza | Qué hace | Cómo se activa |
|---|---|---|
| Citas por línea | Cada tarea lleva `grounded` y `sources` (`chunk_id`, `document_id`, `evidence` literal) | siempre |
| Gate de alucinaciones | Ancla numérica + juez LLM (una llamada por estimación); una línea `degraded` rebaja la confianza a `low` | `HALLUCINATION_GATE_ENABLED` |
| Aumentación del contexto | Compresión extractiva y reordenación de bordes, sin LLM | `AUGMENTATION_ENABLED` (+ `_COMPRESS`, `_REORDER`) |
| Rango de horas | `hours_range` cuando los vecinos de una tarea se contradicen | `SYNTHESIS_ENABLED` |
| Expansión del corpus | `POST /embeddings/index/runs` amplía el corpus en segundo plano; HNSW en las tres colecciones | siempre |
| Evaluación | RAGAS sobre un *golden set*, línea base y *gate* de regresión | scripts (no `pytest`) |

#### Citas por línea y gate de alucinaciones

- **Contrato**: cada tarea de la estimación lleva `grounded` y `sources`. Con `grounded=true` cita al menos una fuente y
  trae `engineer_days`; con `grounded=false` («el contexto no respalda esta tarea») no lleva fuentes y `engineer_days` es
  `null`. Una violación hace que `generate_structured` pida la corrección. Cada `<source>` del contexto expone `id` y
  `document_id`. **Cambio de contrato (aditivo)**: la tarea gana `grounded` y `sources`, y `engineer_days` puede ser `null`;
  la lista global `sources` de la estimación no cambia.
- **Informe de citas**: `POST /v1/estimate/stages/generate` devuelve además `citation_report` (por línea `grounded`,
  `dangling` —cita un chunk que el modelo no vio— o `insufficient`, con totales y las listas `verified_citations` y
  `dangling_citations`). El pipeline completo reintenta una vez ante citas colgantes (por línea o globales) y, si persisten,
  baja la confianza a `low`; la etapa `generate` solo informa.
- **Ancla numérica**: horas históricas de los chunks citados (metadato `estimated_hours` o la cifra «Estimated hours: N»)
  sumadas y pasadas a jornadas de 8 horas. La regla es **asimétrica**: solo penaliza sobreestimar (una línea puede ser una
  fracción del componente histórico). `HALLUCINATION_NUMERIC_TOLERANCE` (0,5) es **relativa**: hasta un 50 % más que el
  ancla. 20 jornadas con fuentes que respaldan 5 → `degraded`; 3 jornadas con fuentes que respaldan 10 → `grounded`.
- **Juez**: una sola llamada por estimación (no por línea) con la evidencia literal de cada línea fundamentada;
  `HALLUCINATION_JUDGE_MODEL` (sin valor, `GENERATION_MODEL` y luego el modelo primario). Si el juez falla, el pipeline
  completo degrada el gate a solo ancla; la etapa `verify` responde `502` genérico.
- `POST /v1/estimate/stages/verify` (`ESTIMATE_API_KEY`, **15/min**) recibe `{"estimate", "kept_chunks", "use_judge"}` y
  devuelve el informe por línea (`grounded`, `degraded`, `insufficient`) con totales; con `use_judge=false` aplica solo el
  ancla y no llama al LLM.

#### Aumentación del contexto

Con `AUGMENTATION_ENABLED`, tras el truncado por tokens y antes del ensamblado: la **compresión** deja de cada chunk las
líneas con cifras o identificadores y las de identidad del componente (`Project:`, `Component:`, `Description:`), de modo que
una cifra nunca queda sin su componente; descarta `Tech stack:`, `Complexity:` y líneas en blanco (conserva `id` y metadatos;
un chunk sin ninguna línea que califique se deja intacto; `scripts/compare_compression_s11.py` la compara offline con la versión original) y la **reordenación de
bordes** pone los chunks más relevantes al principio y al final del contexto (contra *lost-in-the-middle*). Cada paso se
conmuta aparte (`AUGMENTATION_COMPRESS`, `AUGMENTATION_REORDER`). Lo aplican el pipeline completo y `stages/assemble`.

#### Rango de horas ante vecinos contradictorios

Con `SYNTHESIS_ENABLED`, una tarea de `POST /v1/estimate/tasks/hours` cuya `dispersion` (coeficiente de variación de las
horas vecinas) supera `SYNTHESIS_CONTRADICTION_THRESHOLD` (0,35) añade `hours_range` (`low`, `high`, `reason`) **sin cambiar**
`estimated_hours`. El rango es determinista (mínimo y máximo de los vecinos); el LLM solo redacta el motivo
(`SYNTHESIS_MODEL`) y, si falla, se usa un motivo de plantilla. `scripts/build_contradictions_s11.py --ingest` siembra
precedentes de 40 h y 90 h para verlo; es idempotente.

#### Expansión incremental del corpus

- `POST /embeddings/index/runs` (sin clave, como el resto de `/embeddings`) recibe `{"budgets": [...]}` (hasta 50),
  `document_type` y `chunk_type`; registra un job y responde `202` con `job_id`, `documents_total` y `status`. La ingesta
  sigue en segundo plano con el mismo modelo de embeddings, **omite** los presupuestos ya ingestados (por `source_path` o
  `budget_id`) y actualiza el progreso. Un fallo marca el job `failed` con un mensaje genérico (el detalle va al log). Sin
  embedder, `500` genérico.
- `GET /embeddings/index/jobs/{job_id}`: `status`, `documents_processed`, `error_message`, `started_at`, `finished_at`;
  `404` si no existe.
- `GET /embeddings/index/stats`: por colección (`budget`, `transcript`, `technical_doc`) documentos, chunks y si hay índice
  HNSW, más `total_chunks`.
- La migración `0006` crea el HNSW halfvec (`m=16`, `ef_construction=128`) en `transcript_chunks` y `technical_doc_chunks`,
  con la misma expresión que `chunks`; los chunks nuevos se indexan sin reconstruir nada. No se re-embebe el corpus.

#### Evaluación de la generación (RAGAS)

```bash
# Demo OFFLINE de citas por línea y gate (sin claves): imprime ACCEPTANCE: PASS
docker compose -f docker-compose.verify.yml run --rm --entrypoint python api-test scripts/demo_verify_citations_s11.py

# Recolectar muestras del golden set (necesita el stack, los corpus y claves reales), puntuar y versionar la línea base
docker compose -f docker-compose.verify.yml run --rm --entrypoint python api-test scripts/eval_ragas_s11.py --collect-only
docker compose -f docker-compose.verify.yml run --rm --entrypoint python api-test scripts/eval_ragas_s11.py --write-baseline

# Gate de regresión (exit != 0 si una métrica cae > 0,05 o hay una cita colgante) y monitor sin referencia (exit 0)
docker compose -f docker-compose.verify.yml run --rm --entrypoint python api-test scripts/eval_generation_s11.py --gate
docker compose -f docker-compose.verify.yml run --rm --entrypoint python api-test scripts/eval_generation_s11.py --monitor
```

`evals/golden_generation_s11.json` tiene transcripciones con una respuesta de referencia experta (`ground_truth`) anclada
en los presupuestos de `data/budgets_sample.json`. RAGAS puntúa faithfulness, answer relevancy, context precision y context
recall; el modo monitor solo calcula las dos primeras (no necesitan referencia). La recolección (`eval_ragas_s11.py`) y la
puntuación (`score_ragas_s11.py`, el único módulo que importa `ragas`) están separadas: `ragas` y `datasets` viven en el
grupo `dev` (con `langchain-community<0.4`, que `ragas 0.3` exige) y **nunca** se usan desde `pytest`. Las pruebas cubren la
lógica del gate (umbrales, código de salida) con métricas falsas. `evals/ragas_baseline_s11.json` lo genera cada
equipo con **sus** claves: sin él, `--gate` termina con código `2` explicando cómo crearlo.

La recolección usa el pipeline canónico (`GroundedEstimator.estimate_with_evidence`, el mismo recorrido que
`estimate_from_transcript`): la muestra lleva la estimación final, los contextos realmente usados (con compresión y
reordenación) y reutiliza el informe del gate. Para evaluar la Sesión 11 hay que activar explícitamente
`HALLUCINATION_GATE_ENABLED` y `AUGMENTATION_ENABLED` en el entorno del script (sus valores predeterminados siguen
apagados); la baseline registra la configuración efectiva en `manifest`. Un fallo del pipeline o una métrica sin valor
detienen la ejecución sin versionar nada, y las salidas existentes no se sobrescriben sin `--overwrite-existing`.

Los scripts de RAGAS se ejecutan con la imagen de pruebas (`api-test`), que incluye `ragas` y `evals/`; la imagen `runtime` del
servicio no los trae, así que `docker compose exec estimador-cag …` no sirve para la evaluación. Necesitan `DATABASE_URL` y una
`OPENAI_API_KEY` real, y deben apuntar a una base propia de un proyecto `verify-*`, nunca a la pila operativa. El procedimiento
aislado está en `verification/verify-ragas-s11.sh` (ver `verification/README.md`).

Evaluación por capas: (1) pruebas offline; (2) `eval_functional_s11.py --samples <recolección>`, un gate cuantitativo
DETERMINISTA y sin juez (error relativo medio de la estimación ≤ 0,15 con al menos 4 de 6 consultas dentro de ±10 %, recall por
IDs ≥ 0,95, precisión por IDs ≥ 0,45, sin fallos ni citas colgantes); (3) RAGAS real, obligatoria. Los umbrales son PROVISIONALES
para el golden set actual. El cálculo es determinista, pero la generación no lo es: dos recolecciones del mismo código pueden dar
veredictos distintos. Un FAIL del gate de RAGAS (tolerancia 0,05 y código de salida sin cambios) no se convierte en PASS: exige
una revisión explícita en `evals/semantic_reviews_s11.json`, atada por hash a su `verdict.json`
(`eval_functional_s11.py --propose-review <verdict.json>` genera la plantilla sin decidir).

Estabilidad del gate: `eval_generation_s11.py --gate --evidence-dir DIR` persiste las muestras, las puntuaciones por consulta, los
tokens que reportó la API y el veredicto (también si es FAIL), y `analyze_stability_s11.py` estima offline los componentes de
varianza y la probabilidad conjunta de PASS con código sin cambios (evidencia exploratoria con pocas consultas). No cambia el
veredicto ni la tolerancia de 0,05.

Compatibilidad con modelos que rechazan `temperature` (`gpt-6-luna` responde 400 `unsupported_value`): el pipeline usa
`LLM_SEND_TEMPERATURE=false` y `LLM_REASONING_EFFORT=none`, y el juez de RAGAS `RAGAS_SEND_TEMPERATURE=false` y
`RAGAS_REASONING_EFFORT=none`. Por defecto (`true` y sin definir) nada cambia. El manifiesto registra lo que realmente se
envía. El juez usa una subclase mínima de `ChatOpenAI` que depende de `_get_request_payload` (privado de langchain-openai).

Con el stack raíz levantado y las claves en `estimador-cag/.env`:

```bash
# Activar el gate, la aumentación y los rangos en caliente (parcial; null restablece)
curl -s -X PUT http://localhost:8000/api/v1/config/retrieval \
  -H "Content-Type: application/json" -d '{"hallucination_gate_enabled": true, "augmentation_enabled": true, "synthesis_enabled": true}'

# Etapa generate: estimación + ids inventados + informe de citas por línea
curl -s -X POST http://localhost:8000/v1/estimate/stages/generate \
  -H "X-API-Key: $ESTIMATE_API_KEY" -H "Content-Type: application/json" \
  -d '{"context_block": "<source id=\"1\" document_id=\"101\">KYC onboarding. Estimated hours: 40</source>", "query": {"function": "B2B payments marketplace with KYC onboarding", "technologies": ["stripe"], "sector": "finance", "scale": "large", "country": "DE", "regulations": ["PSD2"], "constraints": []}, "kept_chunks": [{"id": 1, "document_id": 101, "content": "KYC onboarding. Estimated hours: 40", "chunk_type": "historical_task", "distance": 0.2, "estimated_hours": 40}]}'

# Gate de alucinaciones sobre una estimación ya generada (sin juez: solo el ancla numérica)
curl -s -X POST http://localhost:8000/v1/estimate/stages/verify \
  -H "X-API-Key: $ESTIMATE_API_KEY" -H "Content-Type: application/json" \
  -d '{"estimate": {"total_engineer_days": 20, "duration_weeks": 4, "modules": [{"name": "Compliance", "tasks": [{"name": "KYC onboarding", "engineer_days": 20, "grounded": true, "sources": [{"chunk_id": 1, "document_id": 101, "evidence": "KYC onboarding. Estimated hours: 40"}]}]}], "sources": [{"source_id": 1, "relevance": "primary", "used_for": "horas de KYC"}], "assumptions": [], "confidence": "high", "reasoning": "Derivado de las fuentes."}, "kept_chunks": [{"id": 1, "document_id": 101, "content": "KYC onboarding. Estimated hours: 40", "chunk_type": "historical_task", "distance": 0.2, "estimated_hours": 40}], "use_judge": false}'

# Horas por tarea: con precedentes de 40 h y 90 h la tarea trae hours_range además de estimated_hours
curl -s -X POST http://localhost:8000/v1/estimate/tasks/hours \
  -H "X-API-Key: $ESTIMATE_API_KEY" -H "Content-Type: application/json" \
  -d '{"modules": [{"name": "Compliance", "tasks": [{"name": "KYC onboarding", "description": "Identity verification flow"}]}]}'

# Ampliar el corpus en segundo plano, seguir el job y ver el tamaño del índice por colección
curl -s -X POST http://localhost:8000/embeddings/index/runs \
  -H "Content-Type: application/json" \
  -d '{"budgets": [{"budget_id": "BUD-2025-100", "client_metadata": {"name": "Acme", "sector": "finance", "country": "ES"}, "project_summary": "Instant payments hub", "main_technology": "go", "year": 2025, "total_estimated_hours": 120, "components": [{"component_id": "PAY-001", "name": "Instant payments gateway", "description": "SEPA instant credit transfers with retries.", "estimated_hours": 120, "complexity": "high"}]}]}'
curl -s http://localhost:8000/embeddings/index/jobs/<job_id>
curl -s http://localhost:8000/embeddings/index/stats
```

`tests/test_docs_examples_s11.py` ejecuta estos mismos `curl` contra la aplicación (con LLM, recuperador, Redis y, para la
expansión, PostgreSQL efímero) para que la documentación no se desincronice de los contratos.

### Comparación de estrategias de chunking (sesión 7)

Además del chunking estructural (un chunk por componente), el servicio compara **ocho estrategias** detrás de la
interfaz común `Chunker` (`app/generation/rag/chunking/`): `structural`, `fixed_size`, `recursive`, `sentence_window`,
`hierarchical` (gratuitas) y `semantic`, `propositional` y `contextual_retrieval` (de pago: llaman a embeddings o a un
LLM durante el chunking, así que son **opt-in** y nunca se ejecutan por defecto). Los modelos de las dos que usan LLM
son configurables (`PROPOSITIONAL_CHUNKER_MODEL`, de OpenAI; `CONTEXTUAL_CHUNKER_MODEL`, de Anthropic). La dimensión
de los embeddings sale de `EMBEDDING_DIMENSIONS` (truncado Matryoshka). La frase se separa con Punkt de NLTK, cuyos
datos se descargan al construir la imagen (no en ejecución).

**Endpoint** `POST /embeddings/compare` (sin persistencia): cuerpo `{"budgets": [...], "queries": [...],
"strategies": [...], "top_k": 3}`. Sin `strategies` ejecuta solo las gratuitas. Devuelve por estrategia las estadísticas
(chunks, distribución de tokens min/p50/p95/max, huérfanos < 20 y obesos > 800 tokens, coste, llamadas extra y
segundos) y, si hay consultas, el top-k por similitud coseno. Errores: `400` estrategia desconocida, `503` falta la
clave del proveedor de alguna estrategia o de los embeddings (el mensaje la nombra), `500` fallo de cómputo (genérico) y
`422` entrada inválida. Cada estrategia se trocea una sola vez por petición.

**CLI** `scripts/compare_chunkers.py` (corpus: `data/budgets_sample.json` y `data/budgets_stress_cases.json`;
consultas: `data/test_queries.json`):

```bash
# Estadísticas de las estrategias gratuitas (no necesita claves)
docker compose exec estimador-cag python scripts/compare_chunkers.py --show-stats
# Todas las estrategias, con top-3 por consulta, coste e informe Markdown (necesita OPENAI y ANTHROPIC_API_KEY)
docker compose exec estimador-cag python scripts/compare_chunkers.py --strategies all --queries all \
  --show-stats --show-top-k 3 --show-cost --output /tmp/informe.md
# Comparar dimensiones de embedding y resolver el padre en la jerárquica
docker compose exec estimador-cag python scripts/compare_chunkers.py --strategies hierarchical --queries all \
  --show-top-k 3 --dimensions 1536,768 --resolve-parents
```

Resultados de las gratuitas sobre el corpus: `app/generation/rag/COMPARISON_REPORT.md`.


## Estructura del proyecto

Organizado por capas (contrato y reglas en [`ARCHITECTURE.md`](./ARCHITECTURE.md)):

```
estimador-cag/
├── app/
│   ├── main.py · config.py · dependencies.py — factory FastAPI, settings y composition root (todas las fábricas)
│   ├── foundation/         — fontanería sin opinión de IA
│   │   ├── llm/            — wrapper (caché, reintentos, fallback), service, structured, cache (Redis), embeddings
│   │   ├── prompts/        — loader Jinja2 y plantillas versionadas (estimation v1–v4, auxiliary, sessions)
│   │   ├── guardrails/     — input: moderación, inyección y PII
│   │   ├── attachments/    — extracción local de PDF y Word
│   │   └── persistence/    — SQLAlchemy asíncrono, modelos, repositorios y migrate.py
│   ├── domain/             — contrato y conductores
│   │   ├── schemas/        — contratos Pydantic (compartidos con la web Go y React)
│   │   ├── pipeline.py · session_estimation.py · acb.py — conductores (estimar, sesión, Actor–Critic–Boss)
│   │   └── validation.py · audience.py · history.py · evaluation.py
│   ├── generation/
│   │   ├── cag/            — exact.py (caché exacta) y semantic.py (caché semántica)
│   │   ├── rag/            — chunking/ (8 estrategias), embedding/, analysis/ (comparación), schemas.py;
│   │   │                     store/ y retriever.py reservados para la sesión 8
│   │   ├── agentic/        — boss.py y critic.py
│   │   └── conversation/   — sessions, context, anchors, compression, summarizer
│   ├── ingestion/          — sesión 6: catalog/ · documents/ · loaders/ · parsers/ · cleaning/ · pii/ · orchestrator
│   └── api/                — routers finos: project_estimations, sessions, history, prompts, ingestion,
│                             estimations (transcripción), embeddings (ingest y compare) y config (modelos en runtime)
├── alembic/ · alembic.ini  — migraciones de la ingesta (ingestion_jobs, pseudonym_mappings)
├── data/                   — catálogo (catalog/), corpus de ejemplo (seed/), presupuestos y consultas de chunking
├── scripts/                — demos y preflight de la sesión 6, compare_chunkers.py, ingest_corpus.py y query_examples.py
├── evals/                  — dataset de referencia, métricas deterministas, runner y stress test (no va en la imagen)
├── tests/
├── ARCHITECTURE.md · Dockerfile · docker-compose.yml · pyproject.toml · README.md
```

## Requisitos

- Python 3.11+
- [uv](https://docs.astral.sh/uv/) instalado
- API key de OpenAI **o** Anthropic
- (Opcional) Docker con Docker Compose v2 para ejecutar en contenedor

## Instalación

```bash
cd estimador-cag
uv sync --group dev
```

## Configuración

```bash
cp .env.example .env
# Editar .env con tu API key
```

| Variable | Descripción | Default |
|---|---|---|
| `LLM_PROVIDER` | `openai` o `anthropic` | `openai` |
| `LLM_MODEL` | Modelo a usar | `gpt-4o-mini` |
| `OPENAI_API_KEY` | API key de OpenAI | — (requerida si provider=openai) |
| `ANTHROPIC_API_KEY` | API key de Anthropic | — (requerida si provider=anthropic) |
| `APP_ENV` | Entorno: `development`, `test`, `staging` o `production` (otro valor impide arrancar) | `development` |
| `LOG_LEVEL` | Nivel de logging: `DEBUG`, `INFO`, `WARNING`, `ERROR` o `CRITICAL` | `DEBUG` |
| `ESTIMATOR_MODEL` / `METADATA_MODEL` / `SUMMARY_MODEL` / `CRITIC_MODEL` | Modelo por tarea (estimación, extracción de metadatos, resumen y detector de anclas, crítico). Sin valor, `LLM_MODEL` | vacío |
| `ANCHOR_DETECTION_MODE` | Detección de anclas de memoria: `heuristic` o `llm` | `heuristic` |
| `CONVERSATION_PROMPT_VERSION` | Versión del prompt de las sesiones si la solicitud no envía `prompt_version` | `v4` |
| `BOSS_MAX_ITERATIONS` | Máximo de generaciones del actor en `estimate-acb` (1-5) | `3` |
| `ALLOWED_MODELS` | Lista (separada por comas) de modelos que una solicitud puede pedir con `model`. Vacío = sin restricción | vacío |
| `SESSION_MAX_TURNS` | Turnos (pares usuario+asistente) que conserva cada sesión (`MAX_TURNS`) | `6` |
| `SESSION_TTL_SECONDS` | Inactividad tras la que caduca una sesión | `21600` |
| `SESSION_MAX_COUNT` | Sesiones simultáneas en memoria (peor caso ≈ 0,5 MB por sesión con turnos de 80 000 caracteres) | `200` |

### Selección automática de modelo

Si `LLM_MODEL` no se configura explícitamente (o queda en `gpt-4o-mini`) y
`LLM_PROVIDER=anthropic`, el sistema usa automáticamente `claude-haiku-4-5`.
Para usar otro modelo de Anthropic, configura `LLM_MODEL` explícitamente.

## Ejecución local

Con Docker (recomendado; ver [Ejecución con Docker](#ejecución-con-docker)):

```bash
cp .env.example .env        # completa la API key del proveedor elegido
docker compose --profile diagnostico up --build   # API: http://127.0.0.1:8000 (solo loopback)
```

Sin el perfil `diagnostico` la API no publica ningún puerto (DA-03/DA-04: solo Go la llama); inspecciónala con
`docker compose exec estimador-cag ...`. Los comandos `curl http://localhost:8000/...` de este documento suponen ese perfil
(o se ejecutan dentro del contenedor con `http://127.0.0.1:8000`). En la pila de integración de la raíz el acceso público es
React/Nginx en `127.0.0.1:3001`, que llama a Go, y Go llama a esta API.

## Ejecución con Docker

El `.env` **nunca** entra en la imagen (está en `.dockerignore`): las claves se
inyectan al arrancar el contenedor.

**Stack completo con PostgreSQL (desde la raíz del repositorio).** `docker compose up --build` levanta la API, Go, React/Nginx,
Redis Stack y PostgreSQL; el comando de la imagen de la API ejecuta `python -m app.foundation.persistence.migrate`
(`alembic upgrade head`) antes de `uvicorn` cuando hay `DATABASE_URL`, de modo que las tablas de la ingesta existen
cuando la API acepta solicitudes. La imagen incluye `data/`, `alembic/` y `scripts/`. Sin `DATABASE_URL` (p. ej. este
Compose de desarrollo) arranca igualmente y solo la API de ingesta responde 503. Los volúmenes `postgres_data` y
`redis_data` se conservan: ningún paso de la ingesta los elimina.

### Desarrollo (Docker Compose, con recarga en caliente)

```bash
cp .env.example .env        # completa la API key del proveedor elegido
docker compose --profile diagnostico up --build   # API: http://127.0.0.1:8000 (perfil explícito de diagnóstico)
docker compose ps           # STATUS pasa a "healthy" cuando /health responde
docker compose down
```

Levanta `estimador-cag` (API, sin puerto publicado salvo con el perfil `diagnostico`) y **Redis Stack**
(RediSearch, necesario para la caché semántica) con volumen. Redis no publica su puerto. La API monta
`app/` como volumen de solo lectura, así que los cambios de código se aplican
sin reconstruir; si cambian las dependencias (`pyproject.toml`/`uv.lock`),
vuelve a ejecutar `up --build`. Solo la API recibe el `.env` con claves. Las entradas de caché caducan por TTL.

Consulta [resiliencia, caché y contrato SSE](docs/resilience-and-streaming.md)
para configurar fallback, precios, razonamiento y presupuesto económico.

### Imagen para ejecución sin Compose

```bash
docker build -t estimador-cag .
docker run --rm -p 8000:8000 --env-file .env estimador-cag
```

Características de la imagen:

- **Multietapa**: una etapa `builder` instala solo las dependencias de producción
  (`uv sync --frozen --no-dev`, respeta `uv.lock`); la etapa `runtime` copia únicamente
  el entorno virtual y `app/`. `uv`, pytest y las herramientas de compilación no
  llegan a la imagen final.
- **Usuario sin privilegios**: el proceso corre como `app` (UID 10001), no como root.
- **Health check**: `GET /health` cada 30 s (sin `curl`, con la biblioteca estándar).
- **Etapa `test`**: dependencias de desarrollo para ejecutar la suite en contenedor (ver [Tests](#tests));
  se declara antes de `runtime`, así que `docker build .` sigue produciendo la imagen de producción.
- Si falta la API key del proveedor configurado, el contenedor termina al arrancar con
  un mensaje claro en `docker logs`.

## Uso

### Health check

```bash
curl http://localhost:8000/health
```

### Estimación estructurada

```bash
curl -X POST "http://localhost:8000/api/v1/transcription/estimate" \
  -H "Content-Type: application/json" \
  -d '{
    "description": "Marketplace de servicios profesionales con perfiles de freelancers, pagos con comisión, mensajería interna y valoraciones.",
    "project_type": "web_saas",
    "detail_level": "detailed",
    "output_format": "phases_table",
    "reference_projects": [
      {"name": "Portal de reservas", "description": "Agenda, pagos y avisos", "actual_hours": 520}
    ]
  }'
```

Respuesta (`EstimationResult`; el coste total es la suma de las fases):

```json
{
  "result": {
    "summary": "Proyecto mediano con pagos y mensajería…",
    "confidence_pct": 70,
    "phases": [
      {"name": "Diseño", "description": "UX y flujos", "duration_weeks": 3, "cost_eur": 7200},
      {"name": "Desarrollo", "description": "Plataforma y pagos", "duration_weeks": 10, "cost_eur": 24000}
    ],
    "total_duration_weeks": 13,
    "total_cost_eur": 31200,
    "out_of_scope": false
  },
  "prompt_version": "v3",
  "cached": false,
  "cache_source": "none",
  "estimation_id": 42
}
```

`cache_source` indica la procedencia (`none` generada, `exact` o `semantic`) y `estimation_id` el registro del
[historial](#historial-de-estimaciones) (`null` si está desactivado o no se pudo guardar).

**Fuera de alcance**: con `confidence_pct` < 30 el resumen empieza por `Out of scope:`, `out_of_scope`
es `true` y las fases se reducen a un placeholder `No estimable` (0 EUR, 1 semana); el chat lo
muestra como «No estimable». **Guardrails**: una entrada con correo, teléfono, IBAN, intento de
prompt injection o contenido moderado devuelve `400 {"reason": "…", "message": "…"}` sin tocar
cachés ni proveedor. Detalles y variables en [docs](docs/resilience-and-streaming.md).

**Streaming**: `POST /api/v1/estimate/stream` acepta el mismo cuerpo y el mismo
`?prompt_version`. Un resultado estructurado solo es válido completo, así que emite el evento SSE
`result` (el `EstimationResult`), luego `metadata`
(`prompt_version`, `model`, `provider`, `finish_reason`, `usage`, `latency_ms`,
`cache_hit`, `estimated_cost_usd`, `request_cost_usd`) y `done`. Ante un fallo emite
`error` saneado sin `done`. Las entradas o versiones inválidas dan `422`, y los guardrails `400`, antes del stream.

```bash
curl -N "http://localhost:8000/api/v1/estimate/stream?prompt_version=v2" \
  -H "Content-Type: application/json" \
  -d '{"description": "Portal interno para reservar salas de reuniones en la oficina.", "project_type": "internal_tool", "detail_level": "summary", "output_format": "phases_table"}'
```

| Campo | Valores |
|---|---|
| `description` | 20–80 000 caracteres (admite la transcripción completa de una reunión) |
| `project_type` | `mobile_app`, `web_saas`, `internal_tool`, `data_pipeline` |
| `detail_level` | `summary`, `medium`, `detailed` (este último pide asunciones por fase) |
| `output_format` | `phases_table` (con `confidence_pct`), `line_items`, `narrative` |
| `reference_projects` | opcional, hasta 5 `{name, description, actual_hours}` |
| `?prompt_version` | query param; `v3` por defecto (`v1` y `v2` siguen disponibles con el contrato JSON añadido). Una versión inexistente → `422` |

**Versionado de prompts**: cada versión es un directorio en `app/foundation/prompts/estimation/`
con `system.j2` (rol, reglas y bloques condicionales por formato y detalle, que
incluye `examples.j2`), `user.j2` (envuelve la descripción en `<project_description>`
y recorre `reference_projects`) y `examples.j2` (ejemplos few-shot en el formato
pedido). Crear `v4/` basta para exponer `?prompt_version=v4`. `v3` pide JSON y adapta
resumen y descripciones al formato y detalle; `v1` y `v2` (markdown) reciben al final el
contrato de salida compartido `output_contract.j2`. `v2` usa un tono de consultor de preventa. Cada render emite el evento `prompt_rendered`
con la versión y el SHA-256 del prompt, sin incluir el texto.

### Estimación desde transcripción

```bash
curl -X POST "http://localhost:8000/api/v1/transcription/estimate" \
  -H "Content-Type: application/json" \
  -d '{
    "transcription": "El cliente solicita desarrollar un marketplace de servicios profesionales. Los freelancers podrán publicar perfiles y los clientes contratar servicios. Se requiere sistema de pagos con comisión, mensajería interna, valoraciones y un panel de administración. Stack preferido: React, Node.js, PostgreSQL. Plazo deseado: 5 meses."
  }'
```

Con solo `transcription` el comportamiento es el de siempre (sin preprocesamiento,
2 ejemplos en Markdown, modelo y límite de tokens del servidor); la respuesta añade
campos nuevos pero conserva los anteriores.

### Opciones por solicitud

Todas son opcionales y se validan (`422` si son inválidas).

| Campo | Valores | Default | Efecto |
|---|---|---|---|
| `preprocessing` | `none`, `inline_cleaning`, `two_phase` | `none` | Cómo se prepara la transcripción (ver abajo) |
| `example_format` | `markdown`, `json`, `narrative` | `markdown` | Cómo se representan los ejemplos CAG en el prompt |
| `num_examples` | `0`–`5` | `2` | Cuántos ejemplos del catálogo se incluyen |
| `use_examples` | `true`/`false` | `true` | `false` elimina todo el bloque de ejemplos |
| `model` | nombre de modelo (`[A-Za-z0-9._:/-]`, máx. 100) | `LLM_MODEL` | Modelo para esta solicitud (restringible con `ALLOWED_MODELS`) |
| `max_tokens` | `1`–`16000` | límite del proveedor (OpenAI) / `4096` (Anthropic) | Tokens máximos de salida de la estimación |
| `evaluate` | `true`/`false` | `true` | Incluye la evaluación estructural en la respuesta |

**Preprocesamiento**

- `inline_cleaning`: una sola llamada; el prompt añade instrucciones para ignorar
  charla irrelevante, resolver contradicciones (prevalece lo último dicho) y tratar lo
  implícito como *supuestos*, no como requisitos explícitos.
- `two_phase`: primero una llamada barata (máx. 2000 tokens) extrae los requisitos en
  Markdown; después la estimación se calcula a partir de esa lista. Los requisitos
  extraídos se devuelven en `extracted_requirements` y el consumo de cada fase en
  `usage.phases`.

**Ejemplos CAG**: el catálogo tiene 5 proyectos de tamaño y dominio distintos (de ~110 a
~630 h); `num_examples=n` toma los `n` primeros, ordenados para que cualquier prefijo
mezcle tamaños. Cada ejemplo se define una vez como datos estructurados y de ahí se
derivan los tres formatos, de modo que el total es siempre la suma del desglose. El
formato de **salida** que se pide al modelo siempre es el Markdown en español.

Ejemplo combinando opciones:

```bash
curl -X POST "http://localhost:8000/api/v1/transcription/estimate" \
  -H "Content-Type: application/json" \
  -d '{
    "transcription": "…",
    "preprocessing": "two_phase",
    "example_format": "json",
    "num_examples": 3,
    "max_tokens": 3000
  }'
```

### Ejemplo de respuesta (`two_phase`)

```json
{
  "estimation": "## Estimación: Marketplace de Servicios Profesionales\n\n...",
  "model": "gpt-4o-mini",
  "provider": "openai",
  "finish_reason": "stop",
  "usage": {
    "input_tokens": 4140,
    "output_tokens": 1620,
    "total_tokens": 5760,
    "phases": [
      {"phase": "preprocessing", "model": "gpt-4o-mini", "finish_reason": "stop",
       "input_tokens": 300, "output_tokens": 420, "total_tokens": 720, "latency_ms": 1500},
      {"phase": "estimation", "model": "gpt-4o-mini", "finish_reason": "stop",
       "input_tokens": 3840, "output_tokens": 1200, "total_tokens": 5040, "latency_ms": 5200}
    ]
  },
  "estimated_cost_usd": null,
  "latency_ms": 6700,
  "generated_at": "2026-09-11T15:30:00Z",
  "preprocessing": "two_phase",
  "extracted_requirements": "### Requisitos funcionales\n- ...",
  "evaluation": {
    "sections": {"titulo": true, "supuestos": true, "requisitos_identificados": true,
                 "desglose_de_tareas": true, "resumen": true,
                 "riesgos_e_incertidumbres": true, "preguntas_abiertas": true},
    "sections_in_order": true,
    "has_breakdown_table": true,
    "table_rows": 19,
    "declared_total_hours": 292.0,
    "sum_row_hours_min": 292.0,
    "sum_row_hours_max": 292.0,
    "hours_match": true,
    "range_min": 280.0,
    "range_max": 340.0,
    "range_consistent": true,
    "has_team": true,
    "has_duration": true,
    "finish_reason_ok": true,
    "truncated": false,
    "score": 1.0,
    "issues": []
  }
}
```

`usage.input_tokens/output_tokens/total_tokens` son la suma de todas las fases (en modo
`none` o `inline_cleaning` hay una sola fase, y los totales coinciden con los de antes).

### Evaluación estructural

`evaluation` se calcula con expresiones regulares (sin llamar al LLM) contra el formato
que exige el prompt: encabezado `## Estimación:`, secciones `### Supuestos`,
`### Requisitos identificados`, `### Desglose de tareas`, `### Resumen`,
`### Riesgos e incertidumbres` y `### Preguntas abiertas` (y su orden), la tabla
`| # | Área | Tarea | Horas |` y las líneas *Total estimado*, *Rango recomendado*,
*Equipo recomendado* y *Duración aproximada*. Además:

- **Discrepancias numéricas**: `hours_match` compara el total declarado con la suma de la
  tabla (tolerancia de 1 h; las filas con rango `8–12` suman como mínimo y máximo) y
  `range_consistent` verifica que el total caiga dentro del rango recomendado.
- **Truncamiento**: `truncated` es `true` si el proveedor terminó por límite de tokens
  (`length` en OpenAI, `max_tokens` en Anthropic); en ese caso sube `max_tokens`. Si la
  extracción de la fase 1 se trunca, se anota en `issues`.
- `score` es la fracción de comprobaciones superadas (0–1) e `issues` las describe en
  español. Es una comprobación de forma, no de calidad del contenido.

## Swagger

Documentación interactiva en `http://localhost:8000/docs`.

## Tests

Todas las validaciones se ejecutan en contenedores Docker (el código y los tests se montan en el contenedor; las
dependencias de desarrollo viven en la imagen). Desde la **raíz del repositorio**, `docker-compose.verify.yml` agrupa
los servicios de verificación (reutilizan la etapa `test` de este Dockerfile; nada se instala en el host):

```bash
docker compose -f docker-compose.verify.yml run --rm api-test                       # pytest -q (suite completa)
docker compose -f docker-compose.verify.yml run --rm api-test -k acb                # filtra pruebas
docker compose -f docker-compose.verify.yml run --rm api-lint check .               # Ruff (config en pyproject.toml)
docker compose -f docker-compose.verify.yml run --rm api-uv lock                    # regenera uv.lock
docker compose -f docker-compose.verify.yml run --rm openspec validate --all --strict
```

Equivalente desde esta carpeta, sin Compose:

```bash
docker build --target test -t estimador-cag:test .      # una vez, o al cambiar pyproject.toml / uv.lock
docker run --rm -v "$PWD:/app" estimador-cag:test       # suite completa (pytest -q)
docker run --rm -v "$PWD:/app" estimador-cag:test pytest -v tests/test_sessions_api.py   # un archivo
```

(En PowerShell usa `${PWD}` en lugar de `$PWD`.) Sin Docker, desde `estimador-cag/`:

```bash
uv run pytest -v
```

La suite no llama a los proveedores reales (los SDK se simulan). Desde la raíz del repositorio, `api-test` levanta su propio
PostgreSQL con pgvector (`api-db`, efímero) y define `TEST_DATABASE_URL`, de modo que se ejecutan también las pruebas contra un
PostgreSQL real: `tests/test_history_postgres.py`, `tests/test_ingestion_postgres.py` (migraciones Alembic, concurrencia,
ingesta), `tests/test_vector_store.py` (esquema pgvector, `/embeddings/ingest`, `/search`), `tests/test_multi_index_migrations.py`
(HNSW multi-índice con `EXPLAIN`) y `tests/test_corpus_expansion.py` (`/embeddings/index/*`). Sin `TEST_DATABASE_URL` esas pruebas
se omiten; el resto usa SQLite en memoria. Las de pgvector vacían `documents` y `chunks`, por lo que exigen una base cuyo
nombre termine en `test`.

La ingesta (`docker compose exec estimador-cag python scripts/preflight_s06.py`, demos y CLI) se describe en «Ingesta de datos (sesión 6)». Las migraciones se aplican solas al arrancar la API cuando hay `DATABASE_URL` (`python -m app.foundation.persistence.migrate`; manualmente: `docker compose exec estimador-cag alembic upgrade head`). `tests/prompts/` prueba las
plantillas en milisegundos (descripción literal, formato, detalle, referencias, versiones
y log del render). El resto cubre el contrato estructurado, las opciones del
endpoint de transcripción, ambos modos de preprocesamiento, selección y formatos de ejemplos (incluida la
coherencia de totales), la evaluación, los metadatos de respuesta y el mapeo de errores.
El workflow de CI (`.github/workflows/estimador-cag-ci.yml`) ejecuta la suite completa y
además construye la imagen Docker y comprueba que arranca sin root y queda `healthy`.

## Proveedores soportados

| Proveedor | Config | Modelo por defecto |
|---|---|---|
| OpenAI | `LLM_PROVIDER=openai` | `gpt-4o-mini` |
| Anthropic | `LLM_PROVIDER=anthropic` | `claude-haiku-4-5` |

## Seguridad

- API keys cargadas exclusivamente desde variables de entorno / `.env`
- `.env` está en `.gitignore` y `.dockerignore` — nunca se versiona ni entra en la imagen
- Las API keys no aparecen en respuestas HTTP, logs ni trazas de error
- Los errores del proveedor se normalizan antes de enviarse al cliente, sin el mensaje
  original de la excepción: `502` (fallo o autenticación), `504` (timeout), `429`
  (límite del proveedor) y `400` (el proveedor rechazó el modelo u opciones)
- Las llamadas a los proveedores usan clientes asíncronos (`AsyncOpenAI`/`AsyncAnthropic`)
  y no bloquean el event loop
- El contenedor no corre como root

## Limitaciones

- `estimated_cost_usd` siempre es `null` — campo preparado para futura tabla de precios
- Sin autenticación en la API (fuera del alcance); cualquier cliente puede elegir `model`
  y `max_tokens` salvo que se restrinja con `ALLOWED_MODELS`
- `two_phase` duplica las llamadas (y la latencia); la estimación no ve la transcripción
  original, solo los requisitos extraídos
- La evaluación valida forma y aritmética, no la calidad del contenido; con formatos de
  tabla muy distintos al exigido puede no reconocer las filas
- `num_examples` toma los primeros ejemplos del catálogo; no hay selección por similitud
- Las sesiones son volátiles: viven en memoria de un único proceso, se pierden al reiniciar y no se comparten entre
  réplicas. No hay persistencia, resumen acumulativo de la conversación ni memoria híbrida: solo la ventana de
  `MAX_TURNS` turnos y los metadatos
- Los adjuntos solo aportan su texto: un PDF escaneado (sin capa de texto) se rechaza y las imágenes se ignoran
- La extracción de metadatos es una llamada LLM adicional: puede equivocarse y suma latencia y tokens
- Cada turno debe aportar al menos 20 caracteres entre mensaje y adjuntos (mínimo de la solicitud estructurada)
- No hay tiempo de espera configurable para las llamadas al proveedor (se usa el del SDK)

### Agente de estimación hecho a mano y estimación adaptativa (sesión 12)

Un bucle manual (sin frameworks de agentes) sobre la **Responses API** que recibe una transcripción, la descompone en componentes,
busca presupuestos históricos por componente y devuelve una estimación estructurada con su traza.

- **Bucle** (`app/generation/agentic/estimation_agent.py`): razona → actúa → observa; `function_call` / `function_call_output` con el
  mismo `call_id`, `previous_response_id`, `parallel_tool_calls=false`, `reasoning.summary="auto"`, `store=True` solo con datos
  académicos o sintéticos autorizados; límites de iteraciones, llamadas, tokens, coste y tiempo; terminación autónoma.
- **Dos tools** con JSON Schema plano `strict: true`: `search_budgets` (envuelve el retrieval híbrido + reranking de S9–S10, con
  validación de sectores y recuperación acotada del filtro opcional) y `calculate_estimate` (determinista: mediana + 15 %, en horas,
  sobre las horas canónicas del ledger de referencias de la ejecución; un componente sin referencias es `unbudgeted`, nunca cero).
- **Complexity Router** (`complexity_router.py`): clasificador `gpt-5-mini` que extrae rasgos y el manifiesto de componentes; la
  estrategia (`rag` o `agent`) la decide una regla determinista. No hay selector público.
- **Conductor adaptativo** (`app/domain/adaptive_estimation.py`): delega en el agente o en el pipeline RAG desde
  `POST /v1/estimate/from-transcript`, `EstimationPipeline.run` y `SessionEstimationService.draft`; la proyección a EUR y semanas es
  determinista (`estimate_projection.py`) y una estimación incompleta usa la abstención vigente. **`ADAPTIVE_ESTIMATION_ENABLED=false`
  por defecto**: sin activarlo rige el camino CAG anterior.

**Evidencia.** *Real (aislada, datos académicos):* transcripción simple, 5 ejecuciones con `gpt-5-mini` (10.2); transcripción compleja,
1 ejecución con `gpt-5` medium (10.3), traza en [`docs/session-12/trace-complex-gpt5.md`](docs/session-12/trace-complex-gpt5.md) (JSON
original sanitizado junto a ella); router, 42 clasificaciones con PASS (10.7); Structured Outputs estricto de `gpt-5-mini` (10.1).
*Offline (dobles):* resto de la suite (más de 2 800 pruebas). Detalle y limitaciones en `openspec/changes/archive/*session-12-estimation-agent/verification.md`.

**Reproducir la demostración académica** (cuesta dinero; necesita la autorización local del propietario fuera del repositorio, el
esquema está en `app/foundation/llm/campaign.py::CampaignAuthorization`):

```bash
MODE=real PROJECT=verify-s11<nombre> RUN=<run> S12_AUTH_FILE=<autorizacion.json> S12_DATA_CONTEXT=academic \
S12_AUTH_REFERENCE=<referencia> S12_REAL_EVALUATION=I_ACKNOWLEDGE_BILLABLE_CALLS EVAL_SEND_TEMPERATURE=false EVAL_LLM_RETRIES=0 \
bash verification/verify-ragas-s11.sh s12-academic-final      # una sola ejecución; el arnés la rechaza si se repite
python3 scripts/render_trace_s12.py --result <run>/s12-10.3-academic/result-10.3.json --out-dir docs/session-12
```
Sin gasto: `scripts/run_agent_s12.py --stub` ejecuta el conductor con dobles (prueba contratos de ingeniería, no calidad semántica).

**Limitaciones conocidas.** No hay validación real extremo a extremo React→Go→Python. El agente y el router no están evaluados para
generalizar (un caso complejo; 14 casos sintéticos con correspondencia por palabras clave). El corpus (15 presupuestos) no cubre SAP ni
aplicaciones móviles: esos componentes quedan `unbudgeted`. La tarea 1.4 (relevancia del retrieval híbrido + reranking) **sigue en FAIL
semántico** y no está resuelta. El trabajo pendiente está en [`ROADMAP.md`](../ROADMAP.md).

### Orquestación LangGraph (sesión 13)

Motor **opcional y académico** para la estimación compleja, con `LANGGRAPH_ORCHESTRATION_ENABLED=false` por defecto (no es un selector
de estrategia: el Complexity Router sigue decidiendo). Con el interruptor activo, `ADAPTIVE_ESTIMATION_ENABLED` activo y el contexto
stateful académico, una estimación que el router clasifica como compleja se delega en un grafo secuencial de cinco nodos; el agente
manual de S12 se conserva sin cambios y no hay fallback silencioso entre motores. Diseño y reglas: [`ARCHITECTURE.md` §5c](ARCHITECTURE.md).

- **Grafo** (`app/domain/graph/`): `extract_requirements → classify_components → search_budgets → generate_estimate →
  validate_and_consolidate`. Extracción única (la clasificación y el manifiesto del router), estado tipado con reducers acumuladores,
  `RunContext` independiente por ejecución (ledger y recursos no serializables fuera del estado), cálculo determinista con la primitiva
  de ensamblado compartida con S12 y estado interno `validated | needs_review` (no forma parte de ningún contrato HTTP).
- **Persistencia**: `AsyncPostgresSaver` en el PostgreSQL de IA, un `thread_id` nuevo por ejecución efectiva. Sin reanudación, sin
  endpoints de checkpoints. Los checkpoints contienen la transcripción de entrada: solo datos académicos o sintéticos; borrar un campo
  del estado actual no elimina sus valores de checkpoints anteriores.
- **Observabilidad**: Logfire (`LOGFIRE_EXPORT_ENABLED=false` por defecto; el token solo en `estimador-cag/.env`). Traza:
  `POST` HTTP ▸ `graph.run` ▸ cinco `graph.node`. Privacidad por minimización y saneamiento: mapper de FastAPI que descarta argumentos y
  errores, redactor de excepciones y de cadenas de consulta; `store=False` explícito en las llamadas OpenAI del motor.
- **Límites**: techos de búsquedas, tokens y coste de la etapa de selección (peor caso antes y consumo medido después); el presupuesto
  total de una campaña lo controla el operador. Los embeddings de consulta no tienen consumo medido.
- **Resultado académico**: dos ejecuciones reales (2026-12-06) con la transcripción compleja aprobada terminaron `needs_review`, con
  confianza baja y cobertura parcial (2 y 1 de 4 componentes con referencias; SAP y app móvil sin presupuesto). El éxito de la
  orquestación no acredita calidad semántica ni preparación para producción. Nivel 3 (ramas condicionales, revisión, reanudación)
  pospuesto. Evidencia: `openspec/changes/archive/*-session-13-langgraph-orchestration/verification.md`.
- **Trazas en Logfire** (retención de 30 días; expiración estimada el **5 de enero de 2027**): ejecución 1
  `01a24bdbbea922ef3529cb3f08f7eb7f` (contiene la fuga original, ya remediada) y ejecución 2 `01a24c0c56b4071e2ab349ef59949520`.
  Localización: dashboard del proyecto `master-ai-engineering`, buscar por Trace ID o por el atributo `thread_id`. El enlace directo
  depende de la organización del propietario y queda **pendiente de proporcionar por el propietario** si el entregable lo exige.
