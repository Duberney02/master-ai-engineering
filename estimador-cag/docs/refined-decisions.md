# Session 13 – Refined: decisiones de los human gates

Referencia de B02 para las dos decisiones humanas del workflow Refined. Cada bloque JSON de este documento se valida en
`tests/test_refined_b02.py` contra `parse_decision` (schemas de `app/domain/refined/state.py`): un ejemplo que deje de
cumplir el contrato hace fallar la suite.

El valor que publica cada pausa solo contiene el gate y la revisión pendiente, sin nombres de tareas ni transcripción:

```json
{"gate": "structure_review", "revision": 0}
```

La reanudación indica el gate y la revisión que se responden y la decisión. Si no coinciden con la pausa confirmada, la
petición se rechaza (`GateConflict`, 409 en la API de B05) sin consumir el gate. Una decisión mal formada o una edición
inválida se rechaza (`InvalidDecision`, 422) sin avanzar la revisión ni consumir el gate.

## Gate 1 · `structure_review`

Aprobar la estructura propuesta: se omite `modules`.

```json
{"gate": "structure_review", "action": "approve"}
```

Aprobar una estructura editada: `modules` sustituye EXACTAMENTE la propuesta (nombres y descripciones de tareas). Las
claves (módulo, tarea) deben ser únicas y el total no puede superar 150 tareas.

```json
{
  "gate": "structure_review",
  "action": "approve",
  "modules": [
    {"name": "Authentication & Access", "tasks": [{"name": "Login with SSO", "description": "OIDC with the corporate IdP"}]},
    {"name": "Payments & Billing", "tasks": [{"name": "Checkout"}]}
  ]
}
```

Aprobar una lista vacía explícita: ruta de cero tareas, sin búsquedas, hasta Gate 2 con un ratio respaldado de 0.

```json
{"gate": "structure_review", "action": "approve", "modules": []}
```

Rechazar: el workflow termina `completed / needs_review` sin estimación por tarea. Un rechazo no admite `modules`.

```json
{"gate": "structure_review", "action": "reject"}
```

## Gate 2 · `final_review`

Validar con horas manuales por clave aprobada. Solo se aceptan `module`, `task` y `manual_hours` (finitas y no
negativas). Las horas derivadas, las referencias y `has_match` se conservan, el valor efectivo pasa a ser el manual con
procedencia `manual` y los totales y los indicadores se recalculan. El ratio respaldado no aumenta por una edición.

```json
{
  "gate": "final_review",
  "validated": true,
  "hours": [{"module": "Payments & Billing", "task": "Checkout", "manual_hours": 24.0}],
  "want_proposal": false
}
```

Validar y solicitar propuesta. Si las propuestas están habilitadas, el nodo `proposal` genera una sola propuesta para
la revisión final con el mismo servicio que la petición explícita posterior. Si están deshabilitadas, el workflow
termina validado con `proposal.status = "disabled"` y sin despacho.

```json
{"gate": "final_review", "validated": true, "want_proposal": true}
```

Rechazar: termina `completed / needs_review` sin propuesta, aunque se solicite.

```json
{"gate": "final_review", "validated": false, "want_proposal": true}
```

## Ediciones rechazadas

Estos cuerpos no superan la validación y conservan el gate pendiente:

- Campos protegidos en Gate 2 (`references`, `has_match`, `estimated_hours`, `derived_hours`, totales, estado…).
- Horas negativas, `NaN` o infinitas, claves repetidas o una tarea fuera de la estructura aprobada.
- `modules: null`, claves (módulo, tarea) repetidas o más de 150 tareas en Gate 1.
- Una decisión de un gate distinto al pendiente o una revisión obsoleta (conflicto, no 422).

## Reconciliación, informe y propuesta (B04)

- Tras Gate 2 se recalculan indicadores, totales y el `ReliabilityReport` de la revisión final. Un total no finito
  (p. ej. dos ediciones de `1e308`) invalida la decisión sin consumir el gate.
- El informe distingue por tarea si tiene análogo (`has_analog`) y de dónde procede su cifra final (`hours_source`).
  Una tarea con análogo editada a mano conserva sus referencias y su procedencia es `manual`.
- El Analysis Agent y el Proposal Agent no escriben texto libre (A01-R1). Devuelven solo referencias tipadas:
  `(position, signal)` con una acción y una prioridad de conjuntos cerrados en el análisis, y `(position, emphasis)`
  con supuestos de un conjunto cerrado en la propuesta. Cada referencia debe existir y ser cierta en el informe o en la
  base. Si no, la narrativa se descarta (`rejected`) sin tocar las cifras calculadas. Un JSON con texto libre o campos
  adicionales no supera el esquema. Cifras, indicadores, nombres, alcance y referencias se renderizan en código
  (`rendered` en el análisis, `document` en la propuesta). Por eso no es posible intercambiar cifras, escribirlas con
  palabras, citar referencias falsas ni añadir alcance.
- Si tras Gate 2 cambia cualquier dato que recibió el Analysis Agent (huella del informe sin la revisión), la
  narrativa aceptada pasa a `stale / input_changed` sin llamadas adicionales. Si no cambia, se conserva con la revisión
  final.
- La propuesta exige revisión validada e informe coherente. Una revisión pendiente o rechazada se rehúsa
  (`not_allowed`) sin generar. Para cada revisión se hace como máximo un despacho: un intento en curso, incierto o
  rechazado no se repite.

## Runner académico offline

Recorre START → Gate 1 → RESUME → Gate 2 → RESUME → END en un hilo con `MemorySaver` y autoaprueba ambos gates. Gate 2
valida y solicita propuesta. LLM, retrieval y Recovery Agent están simulados. No se usan credenciales, proveedores ni
PostgreSQL. Sin `--memory --stub` el runner se niega con código 2.

```sh
docker compose -f docker-compose.verify.yml -p verify-<nombre> run --rm --entrypoint python api-test \
    scripts/run_refined_s13.py --memory --stub [--scenario aligned|meridiano] [--out /tmp/refined-s13.json]
```

Imprime `ACCEPTANCE: PASS` (código 0) o `ACCEPTANCE: FAIL` (código 1). Acredita contratos de ingeniería, no la calidad
semántica de ningún modelo ni del retrieval real.
