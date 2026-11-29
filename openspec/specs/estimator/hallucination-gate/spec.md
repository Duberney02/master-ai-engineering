# estimator/hallucination-gate Specification

## Purpose
Calificar cada línea fundamentada de una estimación con un ancla numérica determinista y un juez LLM estricto, y rebajar la confianza cuando las cifras no estén respaldadas por la evidencia.

## Requirements

### Requirement: Ancla numérica determinista
Para cada línea fundamentada, el gate SHALL calcular un ancla en jornadas: la suma de las horas históricas de los chunks que cita (metadato `estimated_hours` o, en su defecto, la cifra «Estimated hours: N» del texto) dividida entre 8. Si ningún chunk citado aporta una cifra, el ancla SHALL ser nula. La regla SHALL ser asimétrica: solo penaliza la sobreestimación; una línea que afirma una fracción del ancla no se penaliza. Una línea SHALL quedar `degraded` si afirma más de `ancla × (1 + tolerancia)` jornadas. La tolerancia relativa por defecto SHALL ser 0,5 (rango 0–10).

#### Scenario: Sobreestimación
- **WHEN** una línea cita un chunk de 40 h (ancla de 5 jornadas) y afirma 20 jornadas
- **THEN** queda `degraded` con un motivo que nombra la desviación.

#### Scenario: Fracción del componente
- **WHEN** una línea afirma menos jornadas que el ancla
- **THEN** no queda `degraded` por el ancla.

#### Scenario: Línea sin cifra histórica
- **WHEN** ningún chunk citado aporta horas
- **THEN** el ancla es nula y no hay degradación por el ancla.

### Requirement: Juez LLM en una sola llamada
El gate SHALL poder invocar a un juez LLM estricto, en una sola llamada por estimación (no por línea), con las líneas fundamentadas y su evidencia literal. Una línea que el juez no respalda SHALL quedar `degraded` con su razón. Las líneas con `grounded=false` SHALL calificarse `insufficient` sin pasar por el juez. El modelo del juez SHALL poder configurarse y, si no se configura, SHALL usarse el modelo de generación.

#### Scenario: Una sola llamada
- **WHEN** una estimación tiene varias líneas fundamentadas
- **THEN** el juez se invoca exactamente una vez.

#### Scenario: Línea no respaldada por el juez
- **WHEN** el juez dictamina `supported=false` para una línea
- **THEN** queda `degraded` y `judge_supported` es `false`.

#### Scenario: Sin líneas fundamentadas
- **WHEN** ninguna línea es fundamentada
- **THEN** no se llama al juez.

### Requirement: Rebaja de confianza en el pipeline
Con el gate habilitado (`hallucination_gate_enabled`, apagado por defecto y conmutable en runtime), el pipeline SHALL calificar toda estimación cuya confianza no sea `insufficient`. Si alguna línea queda `degraded` y la confianza es `high` o `medium`, SHALL rebajarla a `low`. Si el juez falla, SHALL degradarse a solo ancla numérica sin tumbar la estimación.

#### Scenario: Rebaja
- **WHEN** el gate está habilitado y una línea queda `degraded` con confianza `high`
- **THEN** la estimación final tiene confianza `low`.

#### Scenario: Fallo del juez
- **WHEN** el juez lanza una excepción durante el pipeline
- **THEN** se aplica solo el ancla y la estimación se devuelve.

#### Scenario: Gate deshabilitado
- **WHEN** `hallucination_gate_enabled` es falso
- **THEN** el pipeline no ejecuta el gate.

### Requirement: Etapa POST /v1/estimate/stages/verify
El servicio SHALL exponer `POST /v1/estimate/stages/verify` con `estimate`, `kept_chunks` (máximo 100) y `use_judge` (por defecto verdadero) y responder el informe con una calificación por línea (`grounded`, `degraded` o `insufficient`, con `claimed_days`, `anchor_days`, `reason` y `judge_supported`), los totales y `judge_used`. Con `use_judge=false` SHALL aplicar solo el ancla sin llamar al LLM. Ante un fallo del juez SHALL responder `502` con mensaje saneado. La etapa SHALL limitarse a 15 solicitudes por minuto.

#### Scenario: Sin juez
- **WHEN** se invoca con `use_judge=false`
- **THEN** `judge_used` es `false` y no se llama al LLM.

#### Scenario: Con juez
- **WHEN** se invoca con `use_judge=true`
- **THEN** `judge_used` es `true` y cada línea incluye `judge_supported`.

#### Scenario: Fallo del juez en la etapa
- **WHEN** el juez falla
- **THEN** la respuesta es `502` sin detalle del proveedor.

#### Scenario: Límite de tasa
- **WHEN** se superan 15 solicitudes por minuto
- **THEN** la etapa responde `429`.
