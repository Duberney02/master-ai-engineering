# Spec Delta

## MODIFIED Requirements

### Requirement: Estimación determinista inicial y selección de candidatas
En la entrada histórica el sistema SHALL obtener las estimaciones iniciales reutilizando `TaskHoursEstimator.estimate_all` sin modificar su comportamiento. En ambas entradas el sistema SHALL seleccionar como candidatas exclusivamente las tareas con `has_match=false`. SHALL NOT seleccionar tareas por baja fiabilidad, por rango de contradicción ni por ningún otro criterio. Sin candidatas, SHALL devolver el resultado inicial intacto, SHALL NOT invocar al Recovery Agent y SHALL NOT realizar ninguna llamada adicional al LLM.

#### Scenario: Sin tareas candidatas
- **WHEN** todas las tareas iniciales tienen `has_match=true`
- **THEN** el resultado devuelto es idéntico al inicial y el agente y el cliente Responses no se invocan.

#### Scenario: Tarea fundamentada con baja fiabilidad o rango
- **WHEN** una tarea tiene `has_match=true` con fiabilidad baja o `hours_range`
- **THEN** no es candidata y su estimación permanece intacta.

#### Scenario: Mezcla de tareas
- **WHEN** el resultado inicial mezcla tareas fundamentadas y no fundamentadas
- **THEN** el agente recibe exclusivamente las no fundamentadas.

#### Scenario: Selección tras el fan-in de Refined
- **WHEN** el join recibe las tareas aprobadas, el resultado inicial completo y ordenado y su configuración efectiva
- **THEN** el conductor SHALL consumir ese resultado sin ejecutar otra pasada inicial, verificar correspondencia de claves y orden y efectuar como máximo una recuperación conjunta sobre las candidatas. Ante una correspondencia inválida SHALL fallar antes de invocar al agente.

### Requirement: Trazabilidad, seguridad y límites reutilizados
En la entrada histórica el Recovery Agent SHALL reutilizar `ReferenceLedger`, `AgentTrace`, el cliente Responses, `AgentLimits` y `StatefulAuthorization`. SHALL requerir una `StatefulAuthorization` explícita antes de cualquier llamada al proveedor cuando existan candidatas; sin ella SHALL fallar con un error de configuración saneado. SHALL aislar el ledger y la traza por ejecución, SHALL comprobar los límites (iteraciones, tool calls, tokens, salida por llamada, plazos y coste) antes de cada llamada y herramienta, SHALL fallar cerrado ante coste o consumo desconocidos y SHALL NOT introducir un sistema de gobierno económico nuevo ni sustituir modelos en silencio. La traza SHALL registrar tareas seleccionadas, acciones, observaciones, referencias usadas, resultado por tarea y causa de terminación, y resúmenes de razonamiento solo si el proveedor los devolvió. La evidencia SHALL ser interna: sin campos públicos nuevos ni contenido de la transcripción en logs.

En Refined el sistema SHALL reutilizar el ledger, las herramientas, las derivaciones, la consolidación y los límites del mismo agente, con autorización efectiva del contexto y presupuesto persistente. Cada llamada de recuperación SHALL enviar `store=False` y prescindir de `previous_response_id`. La petición de una continuación SHALL aportar localmente los elementos de contexto que permita el destino efectivo. Si no puede garantizarse esa modalidad SHALL bloquear antes de despachar la llamada y exponer un fallo saneado. SHALL NOT usar el modo histórico como fallback.

#### Scenario: Sin autorización de almacenamiento
- **WHEN** en la entrada histórica existen candidatas y no se aporta `StatefulAuthorization`
- **THEN** se rechaza antes de llamar al proveedor.

#### Scenario: Aislamiento entre ejecuciones
- **WHEN** dos ejecuciones usan el mismo conductor
- **THEN** una referencia recuperada en la primera no es citable en la segunda.

#### Scenario: Sin resumen de razonamiento
- **WHEN** el proveedor no devuelve resúmenes
- **THEN** la traza lo indica sin inventarlos.

#### Scenario: Segunda iteración sin retención remota
- **WHEN** una herramienta devuelve una derivación y el agente Refined necesita otra iteración
- **THEN** el payload del SDK conserva la correlación local de la herramienta, `store=False` y la ausencia de `previous_response_id`. Un adaptador incompatible recibe cero llamadas para la operación rechazada.

### Requirement: Preservación del comportamiento operativo
El sistema SHALL NOT exponer la recuperación selectiva como endpoint independiente ni publicar su arnés histórico. SHALL NOT conectar la recuperación selectiva al conductor adaptativo ni alterar el agente de componentes, `weighted_consensus`, la mediana más contingencia del 15 %, el retriever o los contratos públicos. `ADAPTIVE_ESTIMATION_ENABLED` SHALL permanecer apagado por defecto.

#### Scenario: Regresión
- **WHEN** se ejecutan las pruebas del agente de componentes, del conductor adaptativo y de arquitectura
- **THEN** pasan sin modificaciones de sus expectativas.

#### Scenario: Reutilización interna autorizada
- **WHEN** el workflow privado Refined llega al join con candidatas
- **THEN** SHALL usar la fase de recuperación interna sin conectar el arnés de S12 a FastAPI y sin cambiar la selección, las llamadas históricas ni sus resultados de aceptación.
