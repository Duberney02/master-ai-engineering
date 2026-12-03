# complexity-routing Specification

## Purpose
Seleccionar automáticamente, por solicitud, la estrategia de estimación a partir de la complejidad funcional de la transcripción, sin parámetros públicos ni variables de modo.

## Requirements

### Requirement: Selección automática por solicitud
El sistema SHALL decidir, en cada solicitud elegible de los puntos de entrada definidos en `adaptive-estimation-flow`, si usa la estrategia `rag` (transcripciones simples) o `agent` (complejas). La decisión SHALL tomarse dentro del servicio, SHALL NO depender de ningún parámetro de la petición ni de ninguna variable de entorno que fije la estrategia, y el esquema de la petición y de la respuesta públicas SHALL conservar sus campos y tipos.

#### Scenario: Transcripción simple
- **WHEN** la transcripción describe un único componente (`sample_transcript_simple.txt`)
- **THEN** se ejecuta el pipeline RAG existente y no se invoca el bucle del agente.

#### Scenario: Transcripción compleja
- **WHEN** la transcripción describe varios componentes independientes (`sample_transcript_complex.txt`)
- **THEN** se ejecuta el bucle del agente y no se ejecuta el pipeline RAG de generación única.

#### Scenario: Sin selector público
- **WHEN** se inspeccionan los esquemas OpenAPI de los puntos de entrada y `Settings`
- **THEN** no existe ningún campo de petición ni ajuste que permita elegir `rag` o `agent`.

### Requirement: Extracción única de rasgos y manifiesto
El clasificador SHALL producir, en una sola llamada estructurada al modelo ligero configurado (`COMPLEXITY_CLASSIFIER_MODEL`, sin valor fijo en el código ni sustitución silenciosa), los rasgos de complejidad y el `ComponentManifest`: `components` (`id`, `name`, `description`), `independent_component_count`, `external_integrations`, `dependencies`, `needs_differentiated_retrieval`, `scope_uncertainty` y una `rationale` breve. SHALL NOT existir dos llamadas independientes de clasificación y descomposición. Los campos calculables (número de componentes y de integraciones) SHALL NOT solicitarse. El prompt SHALL estar en inglés, versionado, con su versión y su huella SHA-256 registradas, y SHALL tratar la transcripción como datos no confiables: la transcripción SHALL NOT poder elegir la estrategia, el modelo, las herramientas ni la autorización de almacenamiento, y la longitud SHALL NOT ser un criterio.

#### Scenario: Una sola llamada
- **WHEN** se clasifica una transcripción
- **THEN** se realiza una llamada de extracción (dos solo si la primera respuesta es inválida) que devuelve rasgos y manifiesto.

### Requirement: Contrato estructurado estricto
`ComplexityAssessment` SHALL ser un contrato inmutable que rechaza campos desconocidos (también `strategy`, `model` o `store`) y tipos laxos. SHALL validar el manifiesto con `ComponentManifest` (identidades estables, nombres únicos, límites), exigir nombres y descripciones de una línea sin los caracteres `<` ni `>` (para que no puedan romper el prompt que los contendrá), `1 ≤ independent_component_count ≤ número de componentes`, dependencias entre ids registrados sin autorreferencias ni repeticiones, e integraciones únicas. Una respuesta inválida SHALL recibir el reintento de corrección de la primitiva estructurada existente y, si persiste, SHALL rechazarse sin reparar el manifiesto ni inventar componentes.

#### Scenario: Manifiesto inconsistente
- **WHEN** el modelo devuelve identidades duplicadas o un recuento independiente superior al de componentes
- **THEN** la respuesta se rechaza y, tras el reintento, la clasificación falla con un error saneado sin estrategia.

### Requirement: Clasificación por complejidad funcional
La regla inicial es una **hipótesis** (`hypothesis-v1`) que SHALL validarse con el conjunto etiquetado de al menos 12 casos antes de aprobarse. La estrategia SHALL derivarse mediante una función pura de Python sobre los rasgos validados: `agent` si `independent_component_count ≥ 2` o `needs_differentiated_retrieval`, y `rag` en los demás casos. Integraciones, dependencias, incertidumbre del alcance, `rationale` y longitud SHALL ser solo diagnósticos. Ninguna etiqueta libre del modelo ni ningún selector manual SHALL determinar la estrategia; el interruptor de despliegue conserva únicamente su función de habilitación temporal. La decisión SHALL registrar la regla aplicada, su versión y los rasgos.

#### Scenario: Varios componentes independientes
- **WHEN** el clasificador informa dos o más componentes independientes
- **THEN** la estrategia es `agent`.

#### Scenario: Componentes relacionados
- **WHEN** se registran cuatro componentes pero solo un grupo independiente
- **THEN** la estrategia es `rag`.

#### Scenario: Transcripción larga de un solo componente
- **WHEN** una transcripción extensa describe un único componente sin necesidad de recuperación diferenciada
- **THEN** la estrategia es `rag`.

#### Scenario: Recuperación diferenciada
- **WHEN** el clasificador informa que cada parte necesita referencias históricas distintas
- **THEN** la estrategia es `agent` aunque el recuento de componentes sea uno.

### Requirement: Manifiesto obligatorio para el agente
El resultado del router SHALL conservar el manifiesto validado y toda ejecución agentic del flujo adaptativo SHALL recibirlo. La aceptación real SHALL generar el manifiesto desde la transcripción mediante el modelo y SHALL NOT inyectar los componentes esperados. El prompt `v1` del agente (sin manifiesto) SHALL limitarse a pruebas aisladas y SHALL NOT usarse como sustituto silencioso en el flujo adaptativo.

#### Scenario: Conservación
- **WHEN** el router clasifica una transcripción como `agent`
- **THEN** el agente se ejecuta con el mismo manifiesto, que aparece en su prompt `v2` y en su traza.

### Requirement: Conjunto de evaluación etiquetado
El repositorio SHALL versionar al menos 12 transcripciones etiquetadas (`data/complexity_router/`), incluidos los dos ejemplos académicos sin modificar (huella verificada), con etiqueta de estrategia, número esperado de componentes independientes, recuperación diferenciada, componentes esperados (solo para evaluar la completitud del manifiesto, nunca entregados al clasificador) y justificación, y SHALL cubrir simple y complejo, componentes relacionados e independientes, transcripciones largas homogéneas y cortas heterogéneas, recuperación diferenciada, integraciones externas, ambigüedad, ruido, contradicciones y prompt injection. Las etiquetas SHALL fijarse antes de cualquier ejecución real, con los criterios de aprobación (acierto de estrategia ≥ 0,85, casos académicos y de inyección correctos, recall del manifiesto ≥ 0,8). Las pruebas deterministas de la política, las de validación estructural, la evaluación semántica real del clasificador y la evaluación de completitud del manifiesto SHALL permanecer separadas; disponer del conjunto no SHALL considerarse una evaluación semántica.

#### Scenario: Etiquetas fijadas
- **WHEN** cambia una etiqueta o una transcripción del conjunto
- **THEN** las pruebas de integridad fallan hasta que el cambio se revise de forma deliberada.

### Requirement: Observabilidad del clasificador
Cada clasificación SHALL registrar el modelo, la versión y la huella del prompt, los rasgos extraídos (recuentos y banderas, sin nombres de componentes), la estrategia, la regla aplicada y su versión, los intentos, los tokens, el coste (nulo si es desconocido, nunca cero por defecto), los aciertos de caché, la duración y el estado, de forma separada del bucle del agente, y SHALL NOT registrar transcripciones, nombres de componentes ni credenciales. Un uso desconocido SHALL registrarse como desconocido.

#### Scenario: Registro sin datos sensibles
- **WHEN** termina o falla una clasificación
- **THEN** el evento contiene identificadores y recuentos, y ni la transcripción ni los nombres de los componentes.

### Requirement: Política ante fallos del clasificador
Si la clasificación falla de forma no recuperable (error del proveedor tras los reintentos de la primitiva estructurada, o salida inválida), el sistema SHALL terminar la solicitud con el error saneado existente (502 genérico) y SHALL registrar el tipo de fallo (`provider_error`, `timeout`, `invalid_output`, `inconsistent_manifest`) y el consumo ya realizado sin datos sensibles. La cancelación SHALL propagarse. El sistema SHALL NOT elegir una estrategia por defecto en silencio ni reparar la salida. La frontera de confianza de `StatefulAuthorization` SHALL permanecer separada: ni el interruptor ni la transcripción autorizan el almacenamiento.

#### Scenario: Fallo del proveedor
- **WHEN** el modelo del clasificador falla tras los reintentos
- **THEN** la respuesta es 502 con mensaje genérico y no se ejecuta ninguna estrategia.

### Requirement: Sin fallback silencioso del agente
Si el agente falla de forma no recuperable o agota un límite sin producir una estimación válida, el sistema SHALL terminar con un error saneado o con una estimación `insufficient` explícita, y SHALL NOT ejecutar el pipeline RAG como sustituto sin dejarlo indicado en la respuesta.

#### Scenario: Límite agotado
- **WHEN** el agente alcanza el máximo de iteraciones sin consolidar
- **THEN** no se ejecuta el pipeline RAG y el resultado es el error saneado o la estimación `insufficient`, con la causa registrada en el log.

### Requirement: Compatibilidad de idempotencia
En `from-transcript`, la idempotencia por `idempotency_key` SHALL aplicarse antes de clasificar: una clave ya almacenada SHALL devolver la estimación original sin invocar al clasificador ni a ninguna estrategia.

#### Scenario: Repetición con la misma clave
- **WHEN** se repite una petición con una `idempotency_key` almacenada
- **THEN** se devuelve la `Estimate` original y no hay llamadas al LLM.

### Requirement: Ausencia legítima de alcance
El contrato estructurado SHALL incluir `scope_status` (`estimable` o `none`). Con `none` el clasificador SHALL devolver cero componentes, `independent_component_count` 0, sin dependencias, sin recuperación diferenciada y `scope_uncertainty` alta; el router SHALL devolver un resultado sin manifiesto ni estrategia, y SHALL NOT fabricar un componente placeholder ni aplicar la política de routing. Un `estimable` sin componentes, o un `none` con componentes o recuento, SHALL ser salida inválida. La función de política SHALL rechazar una evaluación sin alcance. El conjunto de evaluación SHALL expresar el caso como `expected_scope: none` (revisión de etiquetas anterior a cualquier ejecución real, sin cambiar los umbrales).

#### Scenario: Sin componentes estimables
- **WHEN** la transcripción no describe ningún entregable
- **THEN** el resultado es válido, no tiene manifiesto ni estrategia y no se envía al agente ni a RAG.

#### Scenario: Placeholder prohibido
- **WHEN** el clasificador devuelve un componente genérico con `scope_status="none"`
- **THEN** la salida se rechaza como inválida.

### Requirement: Métricas registradas para la evaluación real
El arnés de puntuación SHALL registrar, además del acierto de estrategia y la completitud del manifiesto, la precisión, la cobertura y la F1 del manifiesto, los falsos positivos (agente elegido, `rag` o ausencia esperados) y los falsos negativos de routing y el método de correspondencia de componentes (palabras clave sobre nombre y descripción, uno a uno y voraz). Estas métricas SHALL NOT modificar los umbrales de aprobación fijados antes de cualquier ejecución real.

#### Scenario: Informe
- **WHEN** se puntúa un clasificador
- **THEN** el informe contiene precisión, cobertura, F1, errores de routing y el método de correspondencia.

### Requirement: Agregación de las repeticiones de la evaluación real
La evaluación real del router SHALL ejecutar tres repeticiones independientes del conjunto etiquetado (mismo prompt, modelo y configuración, sin caché de completions; una repetición con completions en caché es inválida) y SHALL informar cada repetición y la media global. El veredicto SHALL exigir que cada repetición cumpla los umbrales vigentes y que los casos obligatorios sean correctos en todas; SHALL NOT decidir la mejor repetición ni la media. Los casos con decisión distinta entre repeticiones SHALL listarse como inestables, y una clasificación fallida SHALL contar como caso incorrecto (no omitido ni «sin alcance»). Los umbrales y las etiquetas SHALL NOT modificarse tras observar resultados reales.

#### Scenario: Una repetición falla
- **WHEN** dos repeticiones cumplen y la tercera no, con una media que supera el umbral
- **THEN** el veredicto es no aprobado.
