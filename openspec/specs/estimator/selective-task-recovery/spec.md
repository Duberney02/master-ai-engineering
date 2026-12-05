# selective-task-recovery Specification

## Purpose
Recuperar, mediante un agente acotado y verificable, las horas de las tareas que el estimador determinista no pudo fundamentar (`has_match=false`), sin alterar las tareas ya fundamentadas ni los contratos públicos existentes.

## Requirements

### Requirement: Estimación determinista inicial y selección de candidatas
El sistema SHALL obtener las estimaciones iniciales reutilizando `TaskHoursEstimator.estimate_all` sin modificar su comportamiento. SHALL seleccionar como candidatas exclusivamente las tareas con `has_match=false`. SHALL NOT seleccionar tareas por baja fiabilidad, por rango de contradicción ni por ningún otro criterio. Sin candidatas, SHALL devolver el resultado inicial intacto, SHALL NOT invocar al Recovery Agent y SHALL NOT realizar ninguna llamada adicional al LLM.

#### Scenario: Sin tareas candidatas
- **WHEN** todas las tareas iniciales tienen `has_match=true`
- **THEN** el resultado devuelto es idéntico al inicial y el agente y el cliente Responses no se invocan.

#### Scenario: Tarea fundamentada con baja fiabilidad o rango
- **WHEN** una tarea tiene `has_match=true` con fiabilidad baja o `hours_range`
- **THEN** no es candidata y su estimación permanece intacta.

#### Scenario: Mezcla de tareas
- **WHEN** el resultado inicial mezcla tareas fundamentadas y no fundamentadas
- **THEN** el agente recibe exclusivamente las no fundamentadas.

### Requirement: Alcance del agente y retrieval especializado
El Recovery Agent SHALL operar únicamente sobre las tareas seleccionadas, identificadas por un identificador opaco asignado por Python; SHALL rechazar cualquier identificador de tarea fuera de la selección. Sus búsquedas SHALL usar el `ChunkRetriever` existente restringido a `chunk_type="historical_task"`, con el modo de búsqueda, el reranking, `top_k` y el umbral de distancia efectivos de la pasada determinista por tarea; SHALL NOT mezclar `budget_component` ni modificar parámetros, filtros, rankings o umbrales globales del retrieval. El agente de componentes SHALL conservar `budget_component`.

#### Scenario: Búsqueda restringida
- **WHEN** el agente busca referencias para una tarea seleccionada
- **THEN** la consulta al retriever lleva `chunk_types=["historical_task"]` y los parámetros efectivos de la pasada determinista.

#### Scenario: Tarea ajena a la selección
- **WHEN** el agente usa un identificador de tarea no seleccionada
- **THEN** la tool devuelve un error saneado, no ejecuta búsqueda ni cálculo y la tarea real no cambia.

### Requirement: Derivación determinista y verificable de horas
La tool `derive_task_hours` SHALL aceptar únicamente el identificador de la tarea y una lista de `source_id`; SHALL NOT aceptar horas, distancias ni fiabilidad como entrada. Python SHALL resolver cada `source_id` contra el ledger de la ejecución, SHALL obtener las horas y distancias canónicas y SHALL calcular las horas, la fiabilidad y la dispersión mediante `weighted_consensus` como única primitiva. SHALL rechazar, sin calcular y con observación saneada: identificadores desconocidos, no recuperados por una búsqueda de esa tarea, de otra ejecución, duplicados en la misma llamada, alias de una referencia ya incluida, sin horas utilizables y sin distancia vectorial real (distancia centinela de ramas léxicas); la puntuación de reranking SHALL NOT usarse como distancia. SHALL NOT calcular con una lista vacía. Cada tarea SHALL admitir una única derivación válida.

#### Scenario: Derivación válida
- **WHEN** el agente cita referencias recuperadas para la tarea con distancia vectorial real
- **THEN** el resultado usa las horas y distancias del ledger y coincide con `weighted_consensus` sobre esos pares.

#### Scenario: Referencia inventada o ajena
- **WHEN** la lista contiene un `source_id` nunca recuperado, recuperado solo para otra tarea o procedente de otra ejecución
- **THEN** no se calcula nada y la observación indica el motivo sin eco de valores.

#### Scenario: Distancia no válida
- **WHEN** una referencia procede de la rama léxica con distancia centinela
- **THEN** se rechaza para el consenso aunque tenga horas.

#### Scenario: Valores numéricos del modelo
- **WHEN** los argumentos incluyen horas o distancias
- **THEN** la validación estricta los rechaza y nunca intervienen en el cálculo.

### Requirement: Consolidación segura
El conductor SHALL consolidar mediante código determinista. SHALL conservar la identidad, el número y el orden de las tareas, y SHALL NOT incorporar tareas ajenas a la selección. Las tareas inicialmente fundamentadas SHALL permanecer intactas. Una tarea recuperada SHALL llevar `has_match=true`, horas, fiabilidad, dispersión y vecinos coherentes con su derivación, y SHALL NOT llevar `hours_range` ni controles ajenos al cálculo. Las tareas sin derivación válida SHALL permanecer `has_match=false`. SHALL aplicar las derivaciones únicamente si la ejecución terminó de forma satisfactoria (`completed`); cualquier otra terminación (límite, plazo, presupuesto, coste desconocido, error de proveedor o de tool, rechazo, respuesta incompleta o llamadas repetidas) SHALL devolver el resultado inicial sin cambios, con la causa y las derivaciones diagnósticas solo en la evidencia interna. La cancelación SHALL propagarse sin resultado parcial.

#### Scenario: Recuperación satisfactoria
- **WHEN** el agente deriva horas válidas para algunas candidatas y termina `completed`
- **THEN** solo esas tareas pasan a `has_match=true` y el resto del resultado es idéntico al inicial.

#### Scenario: Ausencia persistente de referencias
- **WHEN** el agente no encuentra evidencia válida para una tarea
- **THEN** la tarea permanece sin estimar y la causa queda registrada.

#### Scenario: Ejecución fuera de límites
- **WHEN** la ejecución termina por límite, plazo, presupuesto o coste desconocido
- **THEN** se devuelve el resultado inicial y ninguna derivación se presenta como recuperación exitosa.

#### Scenario: Cancelación
- **WHEN** se cancela la ejecución durante una llamada
- **THEN** la cancelación se propaga y no se devuelve resultado parcial.

### Requirement: Trazabilidad, seguridad y límites reutilizados
El Recovery Agent SHALL reutilizar `ReferenceLedger`, `AgentTrace`, el cliente Responses, `AgentLimits` y `StatefulAuthorization`. SHALL requerir una `StatefulAuthorization` explícita antes de cualquier llamada al proveedor cuando existan candidatas; sin ella SHALL fallar con un error de configuración saneado. SHALL aislar el ledger y la traza por ejecución, SHALL comprobar los límites (iteraciones, tool calls, tokens, salida por llamada, plazos y coste) antes de cada llamada y herramienta, SHALL fallar cerrado ante coste o consumo desconocidos y SHALL NOT introducir un sistema de gobierno económico nuevo ni sustituir modelos en silencio. La traza SHALL registrar tareas seleccionadas, acciones, observaciones, referencias usadas, resultado por tarea y causa de terminación, y resúmenes de razonamiento solo si el proveedor los devolvió. La evidencia SHALL ser interna: sin campos públicos nuevos ni contenido de la transcripción en logs.

#### Scenario: Sin autorización de almacenamiento
- **WHEN** existen candidatas y no se aporta `StatefulAuthorization`
- **THEN** se rechaza antes de llamar al proveedor.

#### Scenario: Aislamiento entre ejecuciones
- **WHEN** dos ejecuciones usan el mismo conductor
- **THEN** una referencia recuperada en la primera no es citable en la segunda.

#### Scenario: Sin resumen de razonamiento
- **WHEN** el proveedor no devuelve resúmenes
- **THEN** la traza lo indica sin inventarlos.

### Requirement: Arnés académico offline y aislado
El sistema SHALL incorporar la transcripción académica `sample_transcript_meridiano.txt` sin alterar su contenido, con procedencia (repositorio, rama y SHA) y SHA-256 registrados. SHALL ofrecer un arnés reproducible que ejecute el estimador inicial, identifique candidatas, ejecute la recuperación y compare resultados anteriores y posteriores con referencias, traza, consumo y causa de terminación cuando existan. El arnés SHALL funcionar offline con fakes, SHALL NOT estar conectado a endpoints ni al conductor adaptativo y SHALL NOT realizar llamadas facturables sin autorización explícita y separada. Si el corpus existente no permite demostrar una recuperación efectiva con MERIDIANO, SHALL documentarse la limitación y proponerse un caso alternativo sin ejecutarlo ni ampliar el corpus.

#### Scenario: Ejecución offline
- **WHEN** se ejecuta el arnés con fakes de recuperación y de proveedor
- **THEN** produce la comparación antes/después y la traza sin red ni claves.

#### Scenario: Integridad de la transcripción
- **WHEN** se verifica el archivo versionado
- **THEN** su SHA-256 coincide con el registrado (`f44a58b8…edf96`).

### Requirement: Preservación del comportamiento operativo
El sistema SHALL NOT exponer este flujo en endpoints, SHALL NOT conectarlo al conductor adaptativo y SHALL NOT alterar el agente de componentes, `weighted_consensus`, la mediana más contingencia del 15 %, el retriever ni los contratos públicos. `ADAPTIVE_ESTIMATION_ENABLED` SHALL permanecer apagado por defecto.

#### Scenario: Regresión
- **WHEN** se ejecutan las pruebas del agente de componentes, del conductor adaptativo y de arquitectura
- **THEN** pasan sin modificaciones de sus expectativas.
