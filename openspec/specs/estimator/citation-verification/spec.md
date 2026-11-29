# estimator/citation-verification Specification

## Purpose
Exigir que cada línea fundamentada de una estimación cite chunks recuperados con evidencia literal, informar las citas colgantes por línea y reintentar o rebajar la confianza cuando persistan.

## Requirements

### Requirement: Citas por línea con evidencia literal
Cada tarea de una estimación fundamentada SHALL declarar `grounded` y una lista `sources`. Cada fuente SHALL llevar `chunk_id`, `document_id` (cuando el chunk lo tiene) y `evidence`, un fragmento literal no vacío del chunk que respalda la cifra de la línea. Una línea con `grounded=true` SHALL citar al menos una fuente y llevar `engineer_days`. Una línea con `grounded=false` SHALL NOT citar fuentes ni llevar `engineer_days` (nulo) y SHALL NOT contar en el total de jornadas. Una violación de esta integridad SHALL provocar el turno de corrección de la salida estructurada. El contrato de la estimación es aditivo: `sources` por línea pasa de ids a objetos de cita.

#### Scenario: Línea fundamentada válida
- **WHEN** una tarea declara `grounded=true`, una fuente con `evidence` y `engineer_days`
- **THEN** la tarea valida sin error.

#### Scenario: Línea sin datos
- **WHEN** una tarea declara `grounded=false` sin fuentes ni `engineer_days`
- **THEN** la tarea valida y no suma jornadas al total.

#### Scenario: Violación de integridad
- **WHEN** una tarea `grounded=true` no cita fuentes o no tiene horas, o una `grounded=false` cita fuentes o lleva horas
- **THEN** la validación la rechaza y la generación pide la corrección.

### Requirement: Atribución por línea en el contexto y en la plantilla
Cada elemento `<source>` del contexto entregado al modelo SHALL exponer `id` y `document_id`. La plantilla de generación SHALL exigir la atribución por línea.

#### Scenario: Fuente con identificadores
- **WHEN** se renderiza el contexto de un chunk
- **THEN** su `<source>` incluye `id` y `document_id`.

#### Scenario: Plantilla con atribución
- **WHEN** se renderiza el prompt de generación
- **THEN** exige citar la fuente y la evidencia literal de cada línea.

### Requirement: Informe de citas por línea
La estimación SHALL poder acompañarse de un informe que clasifique cada línea como `grounded` (todas sus citas existen en el contexto), `dangling` (cita algún chunk que el modelo no vio, con la lista `dangling_ids`) o `insufficient` (`grounded=false`). El informe SHALL incluir totales por estado, los ids citados verificados y los colgantes, considerando también las citas globales. Una cita por línea ausente del contexto SHALL contar como cita inventada.

#### Scenario: Estados de línea
- **WHEN** una estimación mezcla una línea fundamentada, una con un id ausente del contexto y una sin datos
- **THEN** el informe las marca `grounded`, `dangling` e `insufficient` respectivamente y los totales suman 1/1/1.

#### Scenario: Cita global colgante
- **WHEN** una cita global cita un id que no está en el contexto
- **THEN** aparece en `dangling_citations`.

### Requirement: Reintento y rebaja ante citas colgantes
El pipeline completo SHALL reintentar una sola vez la generación con la lista de ids inventados cuando haya citas colgantes. Si persisten y la confianza es `high` o `medium`, SHALL rebajarla a `low`. La etapa `generate` SHALL devolver el informe por línea sin reintentar.

#### Scenario: Reparación en el reintento
- **WHEN** la primera generación cita un id colgante y la segunda no
- **THEN** la estimación final no tiene citas colgantes y conserva su confianza.

#### Scenario: Persistencia de la cita colgante
- **WHEN** el reintento sigue citando un id colgante
- **THEN** la confianza `high` o `medium` pasa a `low`.

#### Scenario: Etapa generate
- **WHEN** se invoca la etapa `generate`
- **THEN** la respuesta incluye `citation_report` y no se reintenta.
