# adaptive-estimation-flow Delta Specification

## ADDED Requirements

### Requirement: Delegación opcional en el motor LangGraph
Con `langgraph_orchestration_enabled` activo, la autorización stateful presente y una estimación que el Complexity Router clasifica como `agent`, el conductor SHALL delegar en el motor LangGraph entregándole la clasificación ya obtenida. Con el interruptor apagado SHALL ejecutarse el Agent Loop manual sin cambios. SHALL NOT haber fallback silencioso entre motores, selector manual de estrategia ni cambios en la ruta RAG, la ruta CAG, Actor–Critic–Boss, la elegibilidad, la continuidad entre turnos, los guardrails, la autorización, la idempotencia, los plazos, la cancelación, la persistencia de negocio ni la proyección determinista. Los contratos REST y SSE SHALL conservarse.

#### Scenario: Estimación compleja con el motor activo
- **WHEN** el router elige `agent` y el interruptor y la autorización están activos
- **THEN** el conductor ejecuta el grafo y devuelve el `Estimate` y la proyección existentes.

#### Scenario: Interruptor apagado
- **WHEN** `LANGGRAPH_ORCHESTRATION_ENABLED` es `false`
- **THEN** se usa el bucle manual de S12 y el comportamiento observable es idéntico.

### Requirement: Identidad del motor en la caché adaptativa
El espacio de nombres de la caché adaptativa SHALL incorporar el motor (`manual` o `langgraph`) y su versión solo cuando el motor LangGraph está habilitado; con él apagado, las claves SHALL ser idénticas a las anteriores. Un resultado del agente manual SHALL NOT servirse como de LangGraph ni al revés, y un acierto válido SHALL NOT crear un thread.

#### Scenario: Sin mezcla de motores
- **WHEN** la misma solicitud se cachea con cada motor
- **THEN** las claves difieren y no se sirven entre sí.
