# Tasks

## 1. Línea base y OpenSpec
- [x] 1.1 Verificar Git (origin/master = d706443…), almacenamiento y cambios activos; crear `session-13/pre-work`.
- [x] 1.2 Validar estrictamente el cambio antes de tocar código funcional.

## 2. Dependencias
- [x] 2.1 Añadir `langgraph`, `langgraph-checkpoint-postgres`, `psycopg[binary,pool]`, `logfire` y extras con uv en Docker; verificar Python 3.11, RAGAS y el resto; actualizar `pyproject.toml` y `uv.lock`.

## 3. Nivel 1 — grafo secuencial (S13-AC01…AC07)
- [x] 3.1 `state.py`: `EstimationState`, `BudgetMatch`, reducers (AC02).
- [x] 3.2 Extraer `assemble_from_selection` compartida y probar equivalencia con `assemble_estimate` (AC06).
- [x] 3.3 `nodes.py`: cinco nodos sin mutación, con dependencias inyectadas (AC03, AC04, AC05, AC06, AC07).
- [x] 3.4 `build.py`: `build_graph` secuencial (AC01).
- [x] 3.5 Pruebas con fakes, incluida `c02_academic_complex.txt` con verificación de hash.

## 4. Integración con el conductor (S13-AC08, AC13)
- [x] 4.1 `langgraph_orchestration_enabled` en `Settings` con validación; delegación en el conductor; identidad de motor en la caché.
- [x] 4.2 Probar contratos REST/SSE intactos, interruptor apagado idéntico y ausencia de fallback.

## 5. Nivel 2 — persistencia y observabilidad (S13-AC09…AC12)
- [x] 5.1 Ciclo de vida del pool y del grafo en `lifespan`/`dependencies.py`; `thread_id` por ejecución.
- [x] 5.2 Pruebas en PostgreSQL efímero de Compose: tablas, `setup()` idempotente, recuperación, aislamiento, sin duplicación, cierre y errores.
- [x] 5.3 Logfire: configuración, instrumentaciones sin contenido sensible, un span por nodo con exportador local.
- [x] 5.4 `LOGFIRE_TOKEN` en `.env.example` y Compose sin valor real.

## 6. Documentación y verificación (S13-AC15)
- [x] 6.1 Documentar contenido persistido, ciclo de vida, retención y autorizaciones separadas en `ARCHITECTURE.md`/`README.md`.
- [x] 6.2 Matriz AC01–AC15 en `verification.md`; AC12 y AC14 quedan pendientes de autorización real.
- [x] 6.3 `api-test`, `api-lint`, `web-test`, `web-lint`, `react-test` y `openspec validate --all --strict`.

## 7. Campaña real, remediación y cierre
- [x] 7.1 Corregir la correlación de la traza (span `graph.run`, instrumentación temprana de FastAPI) y acreditar TRACE-01–10 (§8 de `verification.md`).
- [x] 7.2 Remediar la fuga de privacidad del span HTTP y acreditar PRIV-01–10 (§10).
- [x] 7.3 Una ingesta y dos ejecuciones reales acotadas por presupuesto, con evidencia de PostgreSQL y de la traza (§9 y §11).
- [x] 7.4 Aceptación del propietario (AI-05/AI-06) con verificación remota de la traza (§12).

## 8. Fuera de alcance (pospuesto por decisión D09/D11, no implementado)
- Nivel 3 opcional: `add_conditional_edges`, `flag_for_review`, nuevas ramas del workflow, HITL y reanudación automática. Los niveles obligatorios 1 y 2 están aceptados.
