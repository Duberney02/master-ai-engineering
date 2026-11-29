# estimator/hours-range-synthesis Specification

## Purpose
Expresar un rango de horas explicado, con respaldo determinista, cuando los precedentes históricos de una tarea se contradicen, en lugar de promediarlos sin advertirlo.

## Requirements

### Requirement: Rango de horas ante precedentes contradictorios
Con la síntesis habilitada (`synthesis_enabled`, apagada por defecto), una tarea de `POST /v1/estimate/tasks/hours` con más de un vecino y dispersión (coeficiente de variación) superior al umbral `synthesis_contradiction_threshold` (por defecto 0,35, rango 0–5) SHALL incluir `hours_range` con `low`, `high` y `reason`. Los límites SHALL ser el mínimo y el máximo de las horas de los vecinos, de forma determinista. La cifra puntual SHALL NOT cambiar. Una tarea sin coincidencia, con un solo vecino o con dispersión coherente SHALL NOT llevar rango ni disparar una llamada al LLM.

#### Scenario: Precedentes de 40 h y 90 h
- **WHEN** una tarea tiene vecinos de 40 h y 90 h y supera el umbral
- **THEN** `hours_range` va de 40 a 90 y las horas puntuales no cambian.

#### Scenario: Vecinos coherentes
- **WHEN** la dispersión no supera el umbral
- **THEN** no hay `hours_range` y no se llama al LLM.

#### Scenario: Umbral configurable
- **WHEN** se cambia el umbral por la configuración de runtime
- **THEN** la decisión de generar rango usa el nuevo valor.

#### Scenario: Síntesis deshabilitada
- **WHEN** `synthesis_enabled` es falso
- **THEN** ninguna tarea lleva rango.

### Requirement: Motivo del rango con respaldo determinista
El motivo SHALL redactarlo el LLM en una frase que nombre el conflicto. Si no hay generador o falla, SHALL usarse un motivo de plantilla con los límites y la dispersión, y el rango SHALL conservarse. La síntesis SHALL NOT romper la estimación de horas.

#### Scenario: LLM disponible
- **WHEN** el LLM responde un motivo
- **THEN** `reason` es ese motivo y el rango sigue saliendo de los vecinos.

#### Scenario: Fallo del LLM
- **WHEN** el LLM falla o no hay generador
- **THEN** el rango se devuelve con el motivo de plantilla.
