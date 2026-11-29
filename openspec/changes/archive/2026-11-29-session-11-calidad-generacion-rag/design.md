# Design

## Context

Parte del estado que dejan las Sesiones 09 y 10 portadas (estimación fundamentada, multi-índice, horas por tarea). En
`estimator/` la Sesión 11 vive en `generation/rag/quality/`, `validation.py`, `index_service.py`,
`api/routers/corpus_index.py` (en `estimador-cag`: `generation/rag/corpus_expansion.py` y `api/corpus_index.py`), la migración `0005_session11_hnsw_multi_index` (en `estimador-cag`, `0006_hnsw_multi_index`, que revisa `0005_multi_index_chunks`) y los scripts `*_s11.py`. Se porta su
comportamiento con las convenciones de `estimador-cag`.

## Goals / Non-Goals

**Goals:**
- Calidad verificable de la generación (citas por línea, *gate* semántico, aumentación, rangos) y corpus ampliable.
- Evaluación RAGAS reproducible con *gate* de regresión.

**Non-Goals:**
- Re-embeber el corpus o cambiar de modelo de embeddings (migración *blue-green*).
- Ejecutar RAGAS dentro de `pytest` o en CI con claves reales.

## Decisions

1. **Funciones puras + conductor.** Ancla numérica, combinación por línea (`gate_line`), compresión, reordenación y
   rango determinista son funciones puras probadas sin LLM; el juez y la redacción del motivo usan
   `generate_structured` con modelos resolubles en runtime. Igual reparto que `estimator/`.
2. **Regla asimétrica del gate.** Solo penaliza la sobreestimación respecto al ancla (una línea puede ser una fracción
   del componente histórico); el juez se ejecuta una vez por estimación, no por línea, para acotar coste.
3. **Expansión del corpus con BackgroundTasks asíncronas** sobre el `DocumentStore` existente (sesión async) y la
   tabla de jobs de la ingesta. `estimator/` mezcla una sesión síncrona para el job; aquí se usa el repositorio de
   jobs asíncrono si existe o se envuelve en `asyncio.to_thread`, sin bloquear el event loop.
4. **HNSW con `CREATE INDEX CONCURRENTLY` en `autocommit_block()`**, como la migración `0003_hnsw_indexes` existente,
   solo para las tablas nuevas (`chunks` ya tiene su índice).
5. **RAGAS aislado.** `estimator/` separa la recolección de muestras (`eval_ragas_s11.py --collect-only`) de la
   puntuación (`score_ragas_s11.py`, que solo importa `ragas`) por conflictos de dependencias. Se replica: `ragas` y
   `datasets` en el grupo `dev` y, si chocan con el lock, el puntuador se ejecuta en un servicio de verificación
   propio. Las pruebas cubren solo la lógica del *gate* (umbrales, código de salida) con métricas falsas.
6. **Contrato aditivo de la estimación.** `sources` por línea pasa a objetos de cita; como las Sesiones 09–10 aún no
   tienen consumidores externos de ese campo, se documenta en el README y en el changelog del cambio.
7. **Evaluación sobre el pipeline canónico.** La recolección RAGAS no reconstruye el recorrido por etapas: llama a
   `GroundedEstimator.estimate_with_evidence`, que es el mismo `_run` de `estimate_from_transcript` y devuelve una
   `EstimationRun` inmutable (estimación final, chunks recuperados, chunks usados, informe del gate, indicadores de
   reintento). Alternativas descartadas: (a) *monkey patching* de `assemble` desde el script, frágil y con estado
   compartido entre consultas concurrentes; (b) un *callback* o recolector global, que añade estado mutable y un
   contrato de observabilidad que nadie más necesita; (c) reutilizar los endpoints `stages/*`, que no repiten los
   reintentos y obligarían a duplicar la orquestación. Coste: `_run` y `_apply_gate` devuelven más información; los
   contratos públicos (`Estimate`, FastAPI, Go, React) no cambian. `--no-judge` se pasa al gate como `use_judge=False`.
8. **Evidencia y límites de la evaluación.** Un fallo del pipeline no produce muestra y aborta con código distinto de
   cero; una métrica sin valor impide la línea base y hace fallar el gate; ninguna salida existente se sobrescribe sin
   `--overwrite-existing`. La línea base añade un `manifest` sin secretos (modelos, toggles, hashes, límites). RAGAS
   0.3.1 se configura con `RunConfig(max_workers=2, max_retries=2, timeout=120)` y `raise_exceptions=True`
   (`max_retries` son intentos totales) y el SDK del evaluador sin reintentos propios: acotan la amplificación, no el gasto.
9. **Modelo.** `gpt-4o-mini` se retira el 14 de enero de 2027. No se cambian los modelos predeterminados. La verificación
   real confirmó que `gpt-6-luna` rechaza `temperature=0.3` (HTTP 400, `unsupported_value`, parámetro `temperature`: «Only
   the default (1) value is supported»). Solución retrocompatible y explícita, sin detección por nombre de modelo:
   `LLM_SEND_TEMPERATURE` (por defecto `true`; `false` omite `temperature` en solicitudes normales y de streaming) y
   `LLM_REASONING_EFFORT` (por defecto sin definir; valores de Chat Completions `none|minimal|low|medium|high|xhigh|max`,
   y `none` evita que los tokens de razonamiento consuman `max_completion_tokens`). La clave de caché incorpora ambos
   solo cuando difieren del defecto. El juez de RAGAS usa `RAGAS_SEND_TEMPERATURE` y `RAGAS_REASONING_EFFORT`: RAGAS
   reasigna `llm.temperature` en cada llamada (1e-8 con `n=1`, 0,3 con `n>1`), no hay interfaz pública que lo evite
   (`disabled_params` solo filtra la salida estructurada) y por eso una subclase mínima de `ChatOpenAI` quita la
   temperatura del payload final. Depende de `ChatOpenAI._get_request_payload` (privado, langchain-openai 1.8.5), vigilado
   por pruebas sobre el cuerpo real. Los roles `system` y los límites de tokens no se cambian.

10. **Compresión que conserva la identidad de las cifras.** La evaluación real de G1 (resultado `insufficient`) y G3 mostró
   que `compress_chunk` eliminaba `Component:` y `Description:` cuando no tenían cifras: el modelo recibía «Estimated
   hours: 140» sin saber a qué componente pertenecía (55 líneas esenciales perdidas en los 23 componentes únicos de G1 a
   G6; nombres conservados 2/23 y descripciones 4/23). Las pruebas no lo detectaban porque usaban chunks sintéticos de una
   línea y no el formato real de varias líneas de `render_component_text`. Corrección mínima y determinista: además de
   cifras e identificadores se conservan las líneas de identidad y evidencia (`Project:`, `Component:`, `Description:`);
   se siguen eliminando `Tech stack:`, `Complexity:` y las líneas en blanco. Trade-off: la reducción baja del 57 % al 19 %
   de tokens (1909 → 1553 en los componentes de G1 a G6) porque casi todo lo que se eliminaba era esencial; se prioriza el
   significado sobre el tamaño. El truncado por tokens sigue ocurriendo antes de comprimir, así que los límites de
   contexto no cambian. Alternativas descartadas: desactivar la compresión (pierde su finalidad), comprimir con un LLM
   (coste y no determinismo) o reescribir la estrategia de aumentación. La relación causal entre la pérdida y los
   resultados `insufficient` o las métricas bajas se valida experimentalmente repitiendo G1 y G3
   (`scripts/compare_compression_s11.py` compara offline la función original con la corregida).

11. **Evaluación por capas (enmienda 2026-11-29).** Un experimento de estabilidad con el mismo código mostró que el gate
   semántico de RAGAS de una sola ejecución con tolerancia 0,05 falla cuatro de cuatro veces sobre código sin cambios: la
   probabilidad conjunta de PASS estimada es ≈ 0,31 (≈ 0,01 frente a la línea base real, que fue una muestra favorable) y
   el juez aporta la mayor parte del ruido (SD por consulta de 0,14 en faithfulness y 0,20 en context_precision). Promediar
   12 recolecciones con 3 puntuaciones por evaluación costaría ≈ 0,73 USD por lado y modificaría el procedimiento, así que
   se descartó. Se adopta una evaluación por capas: (1) pruebas offline reproducibles; (2) un gate cuantitativo
   determinista sin juez (`scripts/eval_functional_s11.py`): D1 sin fallos ni citas colgantes, D2 error relativo medio
   ≤ 0,15 y ≥ 4/6 dentro de ±10 %, D3 recall por IDs ≥ 0,95 y precisión por IDs ≥ 0,45; (3) RAGAS real, obligatoria, con la
   tolerancia 0,05 y el código de salida intactos. Los umbrales son PROVISIONALES para el golden set actual (seis
   consultas ancladas en el corpus, con efecto techo), no estándares de producción, y se eligieron viendo evidencia
   existente. El cálculo de la capa 2 es determinista; la generación no lo es. Un FAIL semántico exige una revisión
   explícita atada por hash a su `verdict.json`. Alternativas descartadas: un juez determinista con otro modelo (cambia la
   decisión 9 y no garantiza estabilidad) y cerrar 6.4 sin detector de regresiones. Criterio de aceptación enmendado de
   6.4: línea base real generada y versionada con su manifiesto, capa 2 validada con evidencia histórica y dos
   recolecciones nuevas, y evaluación semántica ejecutada con su resultado registrado; el FAIL semántico se revisa en 6.8.

## Risks / Trade-offs

- [Coste y latencia del juez] → conmutable en runtime (`hallucination_gate_enabled`) y `use_judge=false` en la etapa.
- [Compresión que elimina contexto útil sin cifras] → corregido (decisión 10) y conmutable por separado
  (`augmentation_compress`).
- [Conflictos de `ragas` con el lock] → puntuador aislado (decisión 5).
- [El gate semántico de RAGAS no distingue regresiones del ruido con seis consultas] → capa 2 determinista bloqueante y
  revisión explícita de cada FAIL semántico (decisión 11).
- [Subclase sobre un método privado de langchain-openai] → pruebas de regresión sobre el cuerpo final; se retira al
  actualizar la dependencia si pasa a existir una interfaz pública.

## Migration Plan

`alembic upgrade head` crea los índices HNSW nuevos; `downgrade` los elimina con `DROP INDEX CONCURRENTLY IF EXISTS`.
