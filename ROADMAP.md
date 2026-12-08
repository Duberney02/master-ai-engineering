# Roadmap

Backlog de trabajo futuro surgido de la Sesión 12, de su cierre refinado (`session-12-selective-agent-recovery`) y de la Sesión 13 (`session-13-langgraph-orchestration`). **No son cambios OpenSpec activos** ni hay ramas ni implementación iniciadas.
Cada tarea trasladada conserva su requisito original y **no está acreditada**.

| ID | Feature | Objetivo | Trabajo trasladado | Reutiliza |
|---|---|---|---|---|
| F01 | `retrieval-relevance-optimization` | Mejorar la relevancia del retrieval híbrido y del reranking | Tarea 1.4 (FAIL semántico). Evaluar estrategias y calibrar y evaluar sobre conjuntos separados. Sin ampliar el corpus. Refined: comparabilidad semántica de las referencias recuperadas (la derivación de t02 mezcló modelos de datos, dashboards e informes) y procedencia vectorial/léxica en `RetrievedChunk` para sustituir la inferencia numérica del centinela | Retriever, reranker, evidencias de 1.4  |
| F02 | `estimation-knowledge-base-expansion` | Ampliar la cobertura de presupuestos | Cobertura de SAP y aplicaciones móviles; ampliación controlada; tarea 10.6 (escenario B). Distinguir datos históricos reales de sintéticos. Refined: cobertura de dominios especializados (SIGPAC, SAP IDoc/BAPI y libro fitosanitario sin referencias bajo el umbral) | Ingesta, fixtures  |
| F03 | `agent-quality-evaluation` | Evaluar sistemáticamente el agente | Evaluaciones repetidas y múltiples escenarios, calidad de selección de referencias, abstención, RAG frente a Agent, ampliaciones de 10.3, tarea 10.5. Refined: evaluación independiente de la recuperación efectiva (criterio AC13 de Selective Agent Task Recovery, con revisión semántica separada de la ejecución) | Trazas y arnés  |
| F04 | `llm-cost-governance` | Consolidar la infraestructura económica compartida | Guardián de campañas, resolvedor de tarifas, archivos de autorización, ledgers, reservas y reconciliación. Refined: planificación coordinada de tokens, iteraciones y herramientas (los límites se agotaron en secuencia: `max_iterations` y después `max_tokens`) y reserva para el mensaje de cierre | `campaign.py`, `pricing.py`  |
| F05 | `adaptive-routing-quality` | Mejorar y evaluar la calidad semántica del router | Generalización a casos nuevos, calidad de rasgos y dependencias, discrepancia de `c06`, regla de retrieval diferenciado aislada, fidelidad de manifiestos. Se conserva el PASS de 10.7 y sus limitaciones | Dataset, `router_evaluation.py` |
| F06 | `adaptive-estimation-production-readiness` | Acreditar la arquitectura adaptativa para uso operativo | Validación real extremo a extremo, continuidad conversacional, privacidad stateful, caché, rendimiento, regresión semántica, activación controlada; tarea 10.4 y ampliaciones de 10D. Refined: integración futura de Selective Agent Task Recovery (hoy experimental y aislada): lotes, priorización, contextos acotados, política de consolidación (recuperaciones parciales frente a D6) y activación controlada | Conductor, pruebas de contrato  |
| F07 | `agent-profiles-management` | Gestionar perfiles de agente (modelo, esfuerzo de razonamiento y límites) | Perfiles versionados y validados en lugar de variables de entorno sueltas; el perfil exacto de las demostraciones reales de Refined sirve de caso de uso | `AgentLimits`, perfil de `task_recovery_real.py` |
| F08 | `agent-trace-visualization` | Visualizar trazas de agente | Derivaciones calculadas frente a aceptadas y descartadas, referencias, causas de terminación y coste por iteración | `AgentTrace`, manifiestos de Refined |
| F09 | `human-in-the-loop-estimation` | Incorporar revisión humana en la estimación | Revisión semántica de referencias aceptadas y decisión humana sobre recuperaciones antes de consolidarlas | Evidencias de revisión de Refined |
| F10 | `llm-model-lifecycle-management` | Gestionar deprecaciones y migración de modelos (**entregada** el 2026-12-07 como capacidad de lifecycle, sin activaciones operativas; archivo `openspec/changes/archive/2026-12-07-llm-model-lifecycle-management/`: la migración del primario sigue bloqueada sin reversión acreditada) | Retirada anunciada de GPT-5 (11 de diciembre de 2026, según el propietario; sin reverificar), sonda de disponibilidad, perfiles y tarifas; la migración de los modelos afectados se prioriza tras Session 12 Refined, pero **no es la siguiente feature** | Sonda `models.retrieve`, `MODEL_PRICES` |

## Resultado experimental preservado (1.4)

Vector retrieval: PASS en la evaluación realizada. Hybrid + reranking: **FAIL semántico** (precisión híbrida de Backend 0,266667 frente al umbral 0,40). El traslado de
alcance no cambia el resultado. Las campañas extensivas 10C y 10D se cancelan dentro del alcance académico de la Sesión 12.

## Resultado experimental de Session 12 Refined (AC13: FAIL)

Selective Agent Task Recovery se conserva como **capacidad académica experimental, aislada y sin activar operativamente** (sin endpoints; no conectada al conductor adaptativo). Dos demostraciones reales (USD 0,07449124 en total) terminaron por límites (`max_iterations`, `max_tokens`) con derivaciones calculadas pero **0 recuperaciones aceptadas**, por lo que la recuperación efectiva y la preparación para producción **no están acreditadas**. Evidencias y excepción de aceptación (AI-07): `openspec/changes/archive/*-session-12-selective-agent-recovery/verification.md`.

## Deuda técnica registrada

- Posible extracción de los controles comunes del Agent Loop (hoy `TaskRecoveryAgent` reutiliza miembros privados de `EstimationAgent` mediante `_PolicyHost`). Es deuda técnica, no una feature independiente.

## Hallazgos de Session 13 (LangGraph) y su relación con el backlog

Session 13 se cerró con los niveles 1 y 2 aceptados; el nivel 3 (ramas condicionales, `flag_for_review`, HITL, reanudación) quedó **pospuesto** voluntariamente. No se crearon features nuevas ni se amplió el alcance de F01–F10:

| Hallazgo | Feature relacionada |
|---|---|
| El retrieval devolvió 5/0/3/3 y 5/0/2/0 resultados en dos ejecuciones idénticas; estabilidad y relevancia | F01 |
| Cobertura histórica insuficiente para SAP y app móvil (sin presupuesto en ambas ejecuciones) | F02 |
| Resultado semántico distinto entre ejecuciones (2 frente a 1 de 4 componentes con referencias); falta evaluación sistemática | F03 |
| Los embeddings de consulta no tienen consumo medido; el techo del grafo solo acota la selección | F04 |
| Los nombres y el manifiesto de componentes varían entre ejecuciones (clasificación no determinista) | F05 |
| Persistencia de checkpoints con transcripción, sin retención ni reanudación; preparación operativa | F06 |
| `gpt-5-mini` se retira el 2026-12-11 | F10 |

Deuda técnica registrada: el redactor de spans escribe atributos privados de `ReadableSpan` (frágil ante actualizaciones de OpenTelemetry); `test_s12_campaign.py:1271` falla de forma preexistente (reproducido en la línea base `d706443`); no hay reanudación automática; la reproducibilidad es estructural, no semántica; incidente de privacidad (exportación del cuerpo de la petición en el span HTTP) detectado en la primera ejecución real y remediado (PRIV-01–10); las campañas académicas usan una transcripción sintética y un corpus de 52 componentes.

## Cierre de S13 Audit Remediation (PR #27)

`session-13-audit-remediation` se fusionó en `master` mediante el PR #27 (merge `65b8234`) y está archivado en `openspec/changes/archive/2026-12-08-session-13-audit-remediation/`. Corrige los hallazgos A1–A9 de la auditoría de Session 13 (integridad de caché con `ENGINE_VERSION` `s13-v2`, privacidad de trazas, exportación de telemetría denegada por defecto, snapshot y límites económicos, cancelación, lifecycle de recursos y observabilidad) **sin activar el motor LangGraph, modelos ni llamadas facturables**. Auditoría de implementación: **PASSED WITH FINDINGS**, con H1–H6 y P2 resueltos. No amplía el alcance de F01–F10.

Limitaciones conservadas (detalle en su `verification.md`, apartados 8.2–8.4):

- Independencia de la auditoría limitada: la realizó otro asistente de IA sobre el mismo repositorio y evidencias, sin revisión humana ni externa.
- La evidencia usa fakes, datos sintéticos y transporte simulado: no acredita calidad semántica ni comportamiento de proveedores reales. La base económica de OpenAI es una estimación para `gpt-4o-mini`; Anthropic carece de base para selección.
- La comparación AC21 reutiliza las salidas de la base y las pruebas de P2 aprobaron en una sola ejecución por variante, sin estimar la intermitencia.

Deuda técnica registrada:

- Escrituras de checkpoint huérfanas tras una cancelación, que pueden coincidir con el cierre del pool en el `shutdown` (no incumplen ningún requisito acreditado; relacionado con F06).
- `test_trace08` admite la ausencia del hilo cancelado y solo la ejercita con el estímulo dirigido; falta un control negativo con un acierto de caché que cree un hilo.
- Los fixtures de integración usan el reloj real con `gpt-4o-mini` y fallarán desde el 2027-01-14 si no se fija la fecha (relacionado con F10).

Oportunidades de simplificación del testing identificadas por Codex. Son deuda técnica **no bloqueante**: se abordan solo cuando un cambio futuro afecte a esos archivos, sin features independientes y aplicando la consolidación solo ante redundancia demostrada (`AGENTS.md`):

1. `test_observability_policy_s13.py`: consolidar las matrices negativas de `OTEL_PROPAGATORS`, preservando ambos modos de exportación y los controles de privacidad.
2. `test_privacy_s13.py`: consolidar las comprobaciones redundantes de canarios sobre spans y OTLP, preservando cobertura y trazabilidad.
3. `test_trace_correlation_s13.py`: eliminar la igualdad redundante entre el recuento de hilos y la colección de la que se deriva.
4. `test_project_structure.py`: reducir las comprobaciones redundantes de rutas de módulos ya cubiertos por pruebas de importación, HTTP y arquitectura.

## Siguiente actividad prevista

- Selección del siguiente trabajo entre F01–F10 por parte del propietario, partiendo de `master` actualizado.
