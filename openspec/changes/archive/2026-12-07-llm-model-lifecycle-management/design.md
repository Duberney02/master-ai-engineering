# Design

## Context

Python ya resuelve los defaults en `Settings`, los overrides con `effective_settings()`, el proveedor con `provider_for_model()` y la selección explícita con la resolución de generación. El catálogo filtra por credenciales configuradas. Los adaptadores construyen el payload de su endpoint. F10.1 encontró diferencias entre selección, ejecución, caché y manifiestos, y detectó que el montaje de código de verificación deja visible el dotenv de Python.

## Goals / Non-Goals

- Usar un registro local y pequeño allí donde la retirada o la compatibilidad cambien una decisión.
- Mantener la resolución, las precedencias y los mecanismos de ejecución existentes. El alcance de las correcciones de identidad y evaluación se limita a los caminos afectados por F10.
- Quedan fuera la sincronización con catálogos remotos, un nuevo proxy o plano de gestión de modelos y los trabajos excluidos en la [propuesta](proposal.md).

## Decisions

### Registro y selección

Mantener los datos en `app/foundation/llm/` junto a la resolución existente. Una entrada identifica proveedor, ID, alias o snapshot, fuente y verificación, retirada y las capacidades y restricciones comprobadas cuando sean necesarias. Un único anuncio puede agrupar IDs explícitos con el mismo calendario. Calcular el estado con la fecha UTC, incluida la fecha efectiva, y usar una fecha fija en las pruebas. El registro complementa `available_models`, la allowlist de petición y `MODEL_PRICES`. Cada fuente conserva su función.

La decisión operativa propuesta permite elegir un modelo deprecado hasta la retirada y deja un aviso saneado para el operador. Una retirada conocida oculta el ID del catálogo seleccionable, rechaza nuevas elecciones explícitas y conserva los valores existentes legibles y recuperables. Si un usuario restablece un knob cuyo default ya está retirado, el reset sigue siendo válido y el camino afectado lo comunica al intentar usarlo. Go conserva la autorización previa a cualquier lectura o escritura administrativa.

### Validación en el camino que ya usa el modelo

- Reutilizar la configuración efectiva de la solicitud y las reglas vigentes para derivar el destino de cada tarea. Aplicar la comprobación local tras resolver el destino y antes de leer caché de generación o ejecutar ese destino, respetando los guardrails. Validar el fallback cuando corresponda por un fallo transitorio admisible. Los servicios auxiliares conservan su política de error por tarea.
- Usar la identidad y las opciones realmente seleccionadas tanto en el payload como en la caché y el manifiesto de los caminos afectados. Comprobar entre peticiones la actualización de overrides y durante una petición la estabilidad del modelo, incluso en SSE Markdown. Versionar por completo el namespace de la caché de completions: su clave nueva incorpora, por cada destino que puede ejecutarse, las opciones que recibe su SDK, con independencia del proveedor configurado, y las entradas anteriores quedan inalcanzables sin borrarlas de Redis (caducan por su TTL). Las claves de la caché de resultados CAG se conservan, y sus entradas exigen la identidad de generación vigente. Aprovechar la identidad registrada en una respuesta cacheada para descartar aciertos de un fallback o snapshot retirado. Mantener las identidades de estrategia y motor, y los límites de la caché semántica.
- Reutilizar `LLMWrapper`, `openai_request_options()`, los adaptadores SDK y `ResponsesClient` donde correspondan. Los knobs explícitos de temperatura y esfuerzo conservan su significado. La compatibilidad compara el payload construido por el adaptador con las restricciones conocidas. Para los chunkers, validar las estrategias solicitadas por la vía de disponibilidad existente antes de que se inicie su cómputo. Para un rechazo conocido en REST o SSE, usar los errores y eventos vigentes de cada ruta.

### Matriz de migración y pruebas de compatibilidad

El inventario inicial parte de F10.1. Durante la implementación se documentará la verificación de cada entrada del registro contra el anuncio oficial. Las referencias exclusivas de pruebas o evidencia histórica se preservan. La configuración real del despliegue y el acceso de sus cuentas están pendientes de comprobación autorizada.

| Referencia de F10.1 | Uso que debe revisar la migración | Evidencia de compatibilidad |
|---|---|---|
| `claude-sonnet-4-5` y snapshot afectado | Default de chunking contextual y selección del catálogo | Anthropic Messages, contexto generado, `cache_control` efímero, límites establecidos y señal de indisponibilidad si el modelo está retirado. En otros usos seleccionados, cubrir Messages y SSE o JSON local según tarea. |
| `gpt-4o-mini` y snapshot afectado | Primario OpenAI y tareas que lo heredan, chunking proposicional y juez RAGAS | Chat Completions normal y SSE, validación JSON local, opciones explícitas, Structured Outputs nativo del chunker y opciones efectivamente enviadas por el juez. Evaluar el chunker y el juez de forma independiente del primario. |
| `gpt-4o` y snapshots afectados | Opciones expuestas en el catálogo y configuraciones existentes que puedan fijarlas | Confirmar el uso efectivo por tarea antes de elegir sustituto. Aplicar la matriz del endpoint correspondiente. |
| `gpt-5`, `gpt-5-mini` y snapshots afectados | Configuraciones explícitas y perfiles académicos fijados de S12, Refined y S13 | Chat y clasificación estructurada donde corresponda. En el agente, Responses con herramientas estrictas, esfuerzo, topes de salida y almacenamiento autorizado. Si aplica al motor LangGraph, comprobar `store=False`, identidad de motor y límites previos y posteriores con fakes. Los perfiles y resultados históricos permanecen como antecedente. |

La prueba de payload cubre los nombres y límites de los parámetros de cada endpoint y los casos de aceptación, rechazo y cancelación aplicables. Incluir Markdown, extracción, actor y tareas auxiliares o RAG según herencia del modelo. Comprobar tanto temperatura omitida y esfuerzo explícito de OpenAI como presupuesto de thinking y límites de Anthropic cuando se usen. Los tests offline pueden acreditar el contrato de la aplicación mediante un fake. La compatibilidad con el servicio externo requiere una referencia oficial aplicable al ID exacto o una inferencia acotada y autorizada cuando la documentación deje una duda material.

### Aislamiento, acceso y coste

Para H3, reutilizar `--env-file /dev/null` al invocar Compose y enmascarar `/app/.env` en los montajes de Python, como ya hace el arnés RAGAS. En los arneses offline afectados, partir de un entorno controlado con los valores explícitos de prueba y usar red interna o sin red según el servicio. Mantener PostgreSQL efímero y el fake en el proyecto propio cuando se necesiten. La prueba inicial con centinelas verifica por separado la interpolación de Compose, dotenv de la aplicación y variables exportadas, usando un entorno temporal sin tocar los archivos operativos.

Ante autorización posterior, partir del patrón de `models_retrieve()` en `estimador-cag/scripts/task_recovery_real.py` para comprobar acceso al ID exacto mediante metadatos con el SDK correspondiente donde exista esa operación. Registrar fecha, contexto autorizado y resultado saneado. Un error de credenciales, un ID inaccesible o un límite de servicio dejan la comprobación pendiente o fallida según la evidencia disponible. La sonda queda fuera de las rutas y del arranque.

En rutas presupuestadas reutilizar `resolve_price()` y la contabilidad existente. Documentar el precio del ID solicitado y de los snapshots esperados con entradas exactas o equivalencias cerradas autorizadas bajo las reglas vigentes. Comprobar con fakes que el destino real queda cubierto antes de llamar y que la conciliación con el modelo reportado mantiene `cost_unknown` cuando corresponda. Si el candidato cambia la cota de una ruta, verificar la reserva, los límites y los intentos reales del camino afectado antes de aprobarlo. Conservar el cómputo histórico y evitar inferir un precio a partir del nombre de un snapshot.

## Risks / Trade-offs

- Un override antiguo puede dejar una tarea temporalmente indisponible. El operador conserva el valor para diagnosticarlo y puede cambiarlo por una opción calificada usando los mecanismos actuales.
- Un alias puede empezar a devolver otro snapshot. En evaluaciones y rutas presupuestadas, registrar el ID reportado cuando exista y tratar una tarifa imprevista conforme a los controles vigentes.
- La calidad de una migración queda pendiente si el acceso o las evaluaciones autorizadas están pendientes. Las pruebas offline acreditan contratos y aislamiento, y cada resultado conserva la procedencia de su evidencia.

## Migration Plan

1. Completar H3 y su comprobación acotada. Registrar los defaults, overrides y opciones afectados por tarea en un expediente sin secretos. Revisar primero los usos ya retirados y las fechas de retirada verificadas, distinguiendo el alcance operativo del histórico.
2. Calificar cada candidato con pruebas de contrato y, bajo autorización separada, metadatos e inferencia solo cuando corresponda. Evaluar con los arneses existentes. Fijar corpus, golden set, prompts, recuperación, toggles y caché y cambiar una variable por comparación. Guardar el modelo solicitado, el efectivo, el reportado cuando exista, los parámetros efectivos y el origen de la evidencia. Una comparación con una línea base archivada conserva explícita esa procedencia.
3. Para RAG, aplicar los gates determinista y semántico de `generation-evaluation` con los umbrales vigentes. Mantener D1 con muestras y sin fallos del pipeline ni citas colgantes, D2 con error medio ≤ 0,15 y al menos 4/6 dentro de ±10 %, y D3 con recall ≥ 0,95 y precisión ≥ 0,45. Mantener las cuatro métricas RAGAS, la tolerancia 0,05 y la revisión explícita del FAIL. Si cambia el juez, fijar las mismas muestras para evaluar comparabilidad y exigir un criterio de aceptación aprobado antes de tratar sus puntuaciones como comparables. El protocolo exigido por el gate para una recolección nueva sigue aplicando.
4. Para CAG, conversación y chunking, fijar antes de evaluar los casos y criterios por tarea con la evidencia existente. Verificar los contratos estructurados, la continuidad y SSE para CAG y conversación. Para chunking, usar las mismas entradas y consultas, verificar que se generaron proposiciones o contexto y contrastar las estadísticas, recuperación y uso reportado. Registrar coste desconocido o parcial como tal en la evidencia de migración. Para los caminos académicos, comprobar con fakes los gates vigentes de citas, abstención, privacidad, plazos, herramientas, reservas y terminación, sin activar el conductor ni LangGraph.
5. Preparar para revisión del propietario un cambio por tarea o grupo de tareas que heredan el mismo primario. Enumerar el default, catálogo y overrides afectados, el resultado de los gates, el cambio aprobado y la configuración de reversión. Aplicar los cambios mediante Settings o la actualización atómica de overrides según proceda, en una etapa expresamente autorizada. Tras aplicar, verificar la siguiente solicitud y comprobar los contratos afectados. Si falla un gate, se detecta un error de configuración o una regresión durante la comprobación, revertir a un modelo acreditado y accesible o retirar temporalmente el uso opcional. Si un camino imprescindible carece de reversión viable, dejar su activación pendiente.

## Open Questions

La elección de sustitutos, el acceso efectivo, las tarifas aplicables y los puntos de reversión quedan pendientes de evidencia y aprobación para cada uso. Tampoco se presupone que las referencias históricas de S12, Refined o S13 deban volver a ejecutarse.
