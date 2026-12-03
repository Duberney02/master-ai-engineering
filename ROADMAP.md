# Roadmap

Backlog de trabajo futuro surgido de la Sesión 12. **No son cambios OpenSpec activos** ni hay ramas ni implementación iniciadas.
Cada tarea trasladada conserva su requisito original y **no está acreditada**.

| ID | Feature | Objetivo | Trabajo trasladado | Reutiliza |
|---|---|---|---|---|
| F01 | `retrieval-relevance-optimization` | Mejorar la relevancia del retrieval híbrido y del reranking | Tarea 1.4 (FAIL semántico). Evaluar estrategias y calibrar y evaluar sobre conjuntos separados. Sin ampliar el corpus | Retriever, reranker, evidencias de 1.4 |
| F02 | `estimation-knowledge-base-expansion` | Ampliar la cobertura de presupuestos | Cobertura de SAP y aplicaciones móviles; ampliación controlada; tarea 10.6 (escenario B). Distinguir datos históricos reales de sintéticos | Ingesta, fixtures |
| F03 | `agent-quality-evaluation` | Evaluar sistemáticamente el agente | Evaluaciones repetidas y múltiples escenarios, calidad de selección de referencias, abstención, RAG frente a Agent, ampliaciones de 10.3, tarea 10.5 | Trazas y arnés |
| F04 | `llm-cost-governance` | Consolidar la infraestructura económica compartida | Guardián de campañas, resolvedor de tarifas, archivos de autorización, ledgers, reservas y reconciliación | `campaign.py`, `pricing.py` |
| F05 | `adaptive-routing-quality` | Mejorar y evaluar la calidad semántica del router | Generalización a casos nuevos, calidad de rasgos y dependencias, discrepancia de `c06`, regla de retrieval diferenciado aislada, fidelidad de manifiestos. Se conserva el PASS de 10.7 y sus limitaciones | Dataset, `router_evaluation.py` |
| F06 | `adaptive-estimation-production-readiness` | Acreditar la arquitectura adaptativa para uso operativo | Validación real extremo a extremo, continuidad conversacional, privacidad stateful, caché, rendimiento, regresión semántica, activación controlada; tarea 10.4 y ampliaciones de 10D | Conductor, pruebas de contrato |

## Resultado experimental preservado (1.4)

Vector retrieval: PASS en la evaluación realizada. Hybrid + reranking: **FAIL semántico** (precisión híbrida de Backend 0,266667 frente al umbral 0,40). El traslado de
alcance no cambia el resultado. Las campañas extensivas 10C y 10D se cancelan dentro del alcance académico de la Sesión 12.
