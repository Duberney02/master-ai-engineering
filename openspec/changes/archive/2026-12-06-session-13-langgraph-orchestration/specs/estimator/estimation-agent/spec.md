# estimation-agent Delta Specification

## ADDED Requirements

### Requirement: Alcance del agente manual frente a LangGraph
El bucle `EstimationAgent` de Session 12 SHALL permanecer sin frameworks de agentes y SHALL conservarse como motor por defecto. El workflow LangGraph de Session 13 es un motor distinto y coexistente, activado de forma explícita, que no modifica los requisitos del bucle manual. El ensamblado verificable MAY factorizarse en una primitiva compartida, sin cambiar las garantías existentes.

#### Scenario: Coexistencia
- **WHEN** el interruptor de LangGraph está apagado o la estimación no es compleja
- **THEN** el agente manual se comporta como antes y sin dependencias de LangGraph en su ruta.
