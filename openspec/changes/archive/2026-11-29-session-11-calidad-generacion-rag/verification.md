# Verificación del cambio session-11-calidad-generacion-rag

Informe consolidado que acredita las 23 tareas de `tasks.md` (las 19 originales y las cuatro añadidas por la enmienda del
2026-11-29). Reúne las verificaciones de la implementación, las correcciones que la evaluación real obligó a hacer, los resultados
de la evaluación con RAGAS real, el experimento de estabilidad, la evaluación por capas, las decisiones del propietario y los riesgos
residuales. Las evidencias de ejecución viven en `.verification/` (ignorado por Git); este informe resume sus cifras y da los hashes
de las que se citan. Los artefactos versionados que las respaldan se listan en «Recuperación de las evidencias».

**La generación no es determinista** (Luna responde con la temperatura de fábrica y la reformulación varía entre ejecuciones): dos
ejecuciones del mismo código pueden dar resultados distintos. Los cálculos del gate cuantitativo sí son deterministas.

## Resumen de aceptación

| Tareas | Verificación | Sección |
|---|---|---|
| 1.1, 2.1–2.4, 3.1–3.3, 4.1–4.2, 5.1–5.2 | Implementación original (`3cdead6`), re-verificada por la regresión integral final | Bloque A |
| 4.3 | Corpus de contradicciones idempotente: dos ejecuciones sin duplicar, base aislada y proveedor simulado | Bloque A |
| 6.1–6.3 | Dependencias, recolección y gate con métricas falsas; después, evaluador sobre el pipeline canónico | Bloques B y C |
| 6.2 | `collect-only` real de las seis consultas | Bloque D |
| 6.4 | Línea base real versionada y evaluación por capas validada (criterios enmendados) | Bloques D, E y F |
| 6.5–6.7 | Gate cuantitativo determinista: implementación, evidencias históricas y dos recolecciones nuevas | Bloque F |
| 6.8 | Revisión explícita del propietario de los FAIL semánticos | Bloque G |
| 7.1–7.2 | Documentación y regresión integral (`api-test`, `api-lint`, validación estricta) | Bloque H |

## Cronología y commits

| Commit | Contenido |
|---|---|
| `3cdead6` | Implementación original de la Sesión 11 (citas por línea, gate de alucinaciones, aumentación, síntesis, expansión del corpus, RAGAS) |
| `cd99f1b` | Evaluador alineado con el pipeline canónico (`EstimationRun`, contextos reales, informe del gate reutilizado) |
| `3ad3f71` | Arnés: solo `OPENAI_API_KEY` desde `estimador-cag/.env`, sin copiarla ni imprimirla |
| `0f107cd` | Compatibilidad con `gpt-6-luna`: `LLM_SEND_TEMPERATURE`, `LLM_REASONING_EFFORT` y juez de RAGAS |
| `151891b` | Compresión del contexto: conserva la identidad de las cifras; selector `--ids` |
| `7b554c8` | Evidencia individual del gate, tokens observados y análisis de estabilidad; línea base versionada |
| `9aebc4d` | Gate cuantitativo determinista y evaluación por capas; enmienda de la especificación |
| `f3ef41c`, `627f07d` | Tareas 6.4–6.7 acreditadas; revisión explícita del propietario y tarea 6.8 |

## Bloque A · Implementación original (tareas 1 a 5)

Los criterios de cada tarea se verificaron con las pruebas dirigidas de su capacidad y, al final, con la regresión integral (Bloque H).
La tarea 4.3 se ejecutó dos veces contra una base aislada con un proveedor simulado, sin duplicar documentos ni chunks (evidencia
local en `.verification/evidence/verify-s11idem/`). Durante el saneamiento se reconstruyeron los siete deltas de especificación y se
corrigieron referencias del diseño (migración `0006_hnsw_multi_index`).

## Bloque B · Evaluador sobre el pipeline canónico

Defecto: la recolección repetía a mano las etapas y por eso medía una generación distinta de la del servicio (sin reintento de citas,
sin reparación de coherencia, sin rebaja del gate y con otros contextos). Corrección: `GroundedEstimator.estimate_with_evidence`
devuelve una `EstimationRun` interna e inmutable; `estimate_from_transcript` conserva su contrato. Alternativas descartadas:
parchear `assemble`, un recolector global y reutilizar los endpoints `stages/*` (decisión 7 de `design.md`).

- Registro reproducible: manifiesto sin secretos (commit, versiones, hashes del golden set y del corpus, modelos, toggles, límites).
- RAGAS 0.3.1 con `RunConfig(max_workers=2, max_retries=2, timeout=120)` y `raise_exceptions=True`; SDK sin reintentos propios.
- Protección contra sobrescritura de muestras y de la línea base; resultados incompletos o con NaN no se aceptan.
- Verificación: 236 pruebas dirigidas, lint limpio y ensayo Docker offline que encontró dos fallos reales (bucle de eventos y vigilante de
  tiempo), corregidos antes de cualquier llamada real.

## Bloque C · Compatibilidad con gpt-6-luna

Una única solicitud diagnóstica real confirmó la causa: HTTP 400, `invalid_request_error`, código `unsupported_value`, parámetro
`temperature` («Only the default (1) value is supported»; request `req_df20ec7efd31462e8603932eed1c3abe`). El wrapper enviaba 0,3.

- Solución retrocompatible y explícita: `LLM_SEND_TEMPERATURE` (por defecto `true`) y `LLM_REASONING_EFFORT` (por defecto sin definir).
  Los valores por defecto conservan el cuerpo de la solicitud y la clave de caché históricos; las configuraciones distintas no
  comparten clave. Anthropic no cambia.
- El juez de RAGAS reasigna `temperature` en cada llamada (1e-8 con `n=1`, 0,3 con `n>1`) y no hay interfaz pública que lo evite:
  una subclase mínima de `ChatOpenAI` quita la temperatura del payload final (depende de `_get_request_payload`, método privado de
  langchain-openai 1.8.5, vigilado por pruebas sobre el cuerpo real).
- Verificado con llamadas reales: reformulación, generación, citas, gate de alucinaciones y las cuatro métricas de RAGAS funcionan con
  `gpt-6-luna`, temperatura omitida y `reasoning_effort=none`. 367 pruebas dirigidas.

## Bloque D · Compresión del contexto y resultados reales

**Defecto.** `compress_chunk` conservaba solo las líneas con una cifra o un identificador en mayúsculas con guion: eliminaba
`Component:` y `Description:` sin cifras y dejaba «Estimated hours: 140» sin su componente. Sobre los 23 componentes únicos de los
presupuestos relevantes de G1 a G6 perdía 55 líneas esenciales (nombres conservados 2/23, descripciones 4/23). Las pruebas no lo
detectaban porque usaban chunks sintéticos de una línea. **Corrección:** se conservan además las líneas `Project:`, `Component:` y
`Description:`; `Tech stack:`, `Complexity:` y las líneas en blanco se siguen eliminando (reducción de tokens del 57 % al 19 %; el
truncado por tokens sigue ocurriendo antes). Diez pruebas nuevas fallan con el código original y pasan con el corregido.

| Consulta | Antes (`0f107cd`) | Después (`151891b`) |
|---|---|---|
| G1 | `insufficient`; faithfulness 0,667, relevancia 0,000, precisión 0,767, recall 0,286 | 60 jornadas (referencia 60), confianza `medium`; 0,364 / 0,441 / 0,341 / 0,500 |
| G3 | 111,25 jornadas (referencia 70), confianza `low`; 0,074 / 0,340 / 0,361 / 0,000 | 70 jornadas, confianza `low`; 0,765 / 0,232 / 0,778 / 0,500 |

La relación causal exclusiva entre la compresión y los cambios de métricas no está probada: la reformulación varió entre ejecuciones y
hay una sola ejecución por caso. La tarea 6.2 se acreditó con `collect-only` de las seis consultas: 6 muestras, 0 fallos, 0 citas
colgantes, todas fundamentadas.

## Bloque E · Línea base, gate de RAGAS y experimento de estabilidad

**Línea base** (`evals/ragas_baseline_s11.json`, commit `151891b`, juez `gpt-6-luna`, seis consultas): faithfulness 0,504,
answer_relevancy 0,375, context_precision 0,613, context_recall 0,536; 0 citas colgantes y 4 líneas degradadas.

**Gate de RAGAS** (tolerancia 0,05, código de salida sin cambios): cuatro ejecuciones independientes sobre código sin cambios, las cuatro
`FAIL`.

| Ejecución | faithfulness | answer_relevancy | context_precision | context_recall |
|---|---|---|---|---|
| FAIL original (solo `gate.log`) | 0,368 | 0,308 | 0,545 | 0,508 |
| Gate 1 | 0,284 | 0,455 | 0,542 | 0,571 |
| Gate 2 | 0,380 | 0,333 | 0,401 | 0,508 |
| Gate 3 | 0,341 | 0,430 | 0,328 | 0,536 |

Antes de ejecutarlo se verificó la compatibilidad de manifiestos con la línea base: 63 claves comparadas y una única diferencia
(`code.dirty`, y en el experimento posterior `code.commit`, con `app/` byte a byte idéntico).

**Experimento de estabilidad** (3 recolecciones y 7 puntuaciones, evidencia exploratoria con seis consultas):
- Desviación típica por consulta del juez (condicionada a las muestras de la línea base) / entre recolecciones: faithfulness 0,140 /
  0,140; answer_relevancy 0,058 / 0,100; context_precision 0,198 / 0,270; context_recall 0,164 / 0,110. El juez domina el ruido.
- Probabilidad conjunta de PASS con código sin cambios: 0,31 (IC95 por bootstrap de consultas 0,24–0,42; optimista), 0,33 por
  remuestreo y ≈ 0,01 frente a la línea base real, que fue una muestra favorable (+0,160 en faithfulness y +0,153 en
  context_precision respecto de la media de las demás ejecuciones). Ninguna métrica cumple 1,645·SD ≤ 0,05.
- Promediar 12 recolecciones con 3 puntuaciones por lado alcanzaría P(PASS) ≈ 0,92 pero costaría ≈ 0,73 USD por lado: se descartó y no
  se modificó la tolerancia.

## Bloque F · Evaluación por capas y gate cuantitativo (enmienda 2026-11-29)

Capas: (1) pruebas offline reproducibles; (2) gate cuantitativo determinista sin juez (`scripts/eval_functional_s11.py`); (3) RAGAS real,
obligatoria, con tolerancia 0,05 y código de salida intactos. Criterios **provisionales para el golden set actual** (no estándares de
producción; se eligieron viendo evidencia existente): D1 sin fallos del pipeline ni citas colgantes; D2 error relativo medio de la
estimación ≤ 0,15 y al menos 4 de 6 consultas dentro de ±10 %, con la abstención como error 1,0; D3 recall por IDs ≥ 0,95 y precisión por
IDs ≥ 0,45. Los límites son inclusivos (un error de coma flotante en la frontera del 10 % se corrigió).

| Recolección | Error medio | Dentro de ±10 % | Recall | Precisión | Veredicto |
|---|---|---|---|---|---|
| Línea base | 0,000 | 6/6 | 0,979 | 0,535 | PASS |
| 6.2 | 0,106 | 4/6 | 0,979 | 0,517 | PASS |
| Gates 1, 2 y 3 | 0,056 / 0,067 / 0,067 | 5/6 | 0,979 | 0,491 / 0,515 / 0,517 | PASS |
| G1 previa a la corrección de la compresión | 1,000 | 0/1 | 0,875 | — | FAIL |
| G3 previa a la corrección | 0,589 | 0/1 | — | 0,444 | FAIL |
| Nueva 1 (`9aebc4d`) | 0,000 | 6/6 | 0,979 | 0,470 | PASS |
| Nueva 2 (`9aebc4d`) | 0,067 | 5/6 | 0,979 | 0,507 | PASS |

Las siete evidencias históricas están en `tests/data/functional_gate_runs_s11.json` y se validan en `tests/test_functional_gate_s11.py`
(cinco PASS, dos FAIL). Las dos recolecciones nuevas se hicieron con el pipeline real (19 y 21 llamadas; ≈ 0,007 y ≈ 0,009 USD).

## Bloque G · Decisiones del propietario

- **Revisión explícita de los FAIL semánticos** (`evals/semantic_reviews_s11.json`, 2026-11-29): aceptados los tres `verdict.json` con
  evidencia individual, vinculados por `sha256`; el FAIL original, que solo tiene `gate.log`, se documenta aparte. Justificación del
  propietario: variabilidad considerable del pipeline y del juez sobre código funcionalmente idéntico, sin evidencia concluyente de una
  regresión introducida por el código, y el gate cuantitativo superó las cinco recolecciones históricas y las dos nuevas y detectó los
  casos anteriores a la corrección. **Alcance:** solo esta evidencia; reconoce el riesgo residual, no convierte los FAIL en PASS, no
  certifica calidad semántica global y no autoriza aceptar futuros FAIL (la revisión solo se aplica al archivo cuyo hash declara).
- Veredicto por capas sobre las dos recolecciones nuevas y los tres FAIL revisados: PASS. Con un `verdict.json` modificado, FAIL.
- Umbrales cuantitativos aprobados como criterios **provisionales**; tolerancia de 0,05 y línea base originales conservadas.

## Bloque H · Validaciones finales

| Comprobación | Resultado |
|---|---|
| `api-test` (suite completa, última ejecución previa al cierre) | 1877 passed, 7 skipped (Compose raíz y servicio Go no disponibles dentro del contenedor) |
| `api-lint` | limpio |
| `openspec validate session-11-calidad-generacion-rag --strict` | válido |
| `openspec validate --all --strict` antes del cierre | 58 passed, 0 failed |
| Sincronización de los deltas y archivado | ver «Cierre administrativo» |

## Consumo (tokens que reportó la API; costo calculado con 0,10 y 0,50 USD por millón de tokens)

Acumulado calculado ≈ 0,25 USD (cota ≈ 0,32 USD), frente a 1 USD autorizado, que no es un límite duro del proveedor. Experimento de
estabilidad: pipeline 62.659 tokens de entrada y 30.116 de salida (58 llamadas) ≈ 0,021 USD; siete puntuaciones 647.410 y 118.508
≈ 0,124 USD. La facturación observada en el panel de OpenAI y los tokens de razonamiento no se verificaron.

## Riesgos residuales y limitaciones aceptadas

- **El gate semántico de RAGAS seguirá siendo ruidoso** con seis consultas y este juez: cada `FAIL` futuro exigirá su propia revisión
  explícita. Recuperar un gate semántico bloqueante exigiría estabilizar el juez (alternativa descartada por ahora: juez determinista con
  otro modelo; `gpt-4o-mini` se retira el 2027-01-14) o promediar muchas ejecuciones.
- Los umbrales del gate cuantitativo son provisionales; la precisión por IDs tiene poco margen (0,470 frente a 0,45).
- El golden set son seis consultas ancladas en el corpus, con efecto techo; G4 y G6 son inestables entre ejecuciones.
- La capa cuantitativa mide exactitud de la cifra y recuperación, no la calidad semántica del texto; el gate de alucinaciones con
  Luna es variable (degradó 0, 1, 4 y 5 líneas en distintas ejecuciones).
- El juez de RAGAS depende de un método privado de langchain-openai; una actualización podría romper el adaptador (lo detectan las pruebas).
- Dos evaluaciones nuevas no establecen significancia estadística y la atribución causal de los cambios a la compresión no está probada.

## Recuperación de las evidencias

Versionadas: línea base (`estimador-cag/evals/ragas_baseline_s11.json` y `.md`), revisiones
(`estimador-cag/evals/semantic_reviews_s11.json`), fixture histórico (`estimador-cag/tests/data/functional_gate_runs_s11.json`), scripts
(`estimador-cag/scripts/eval_*_s11.py`, `score_ragas_s11.py`, `analyze_stability_s11.py`, `compare_compression_s11.py`), pruebas y el
procedimiento `verification/verify-ragas-s11.sh`. No versionadas, en `.verification/evidence/` (local, sin claves):

| Ruta | Contenido |
|---|---|
| `verify-s11eval/20261128T214946/` | Fallo original por `temperature` (evidencia negativa) |
| `verify-s11diag/diag-1.json` | Solicitud diagnóstica sanitizada |
| `verify-s11eval/20261128T221912/`, `…T222740/` | G1 y G3 antes de corregir la compresión (`0f107cd`) |
| `verify-s11eval/20261128T224145/` | G1 y G3 después, con la comparación antes/después |
| `verify-s11cmp/` | Comparación offline de la compresión (G1 a G6) |
| `verify-s11eval/20261129T193612/` | 6.2, línea base, FAIL original (`gate.log`, sha256 `18d984409e14564f6df148686419c5295562a4e7dd4451e4dbf5aad99d5509cb`) y compatibilidad de manifiestos |
| `verify-s11eval/20261129T202352/` | Experimento de estabilidad: `gate-1..3/` con `verdict.json`, reescorings, informe |
| `verify-s11eval/20261129T210912/`, `…T211100/` | Dos recolecciones nuevas del gate cuantitativo |

`sha256` de los `verdict.json` revisados: gate-1 `35c67e5a603f72a61aa5110f54f6f277f4870210f635fe5a721f002d16fb4f3b`, gate-2
`0b30e25988d72eb132ed0d7e5285d0505513500ffdaa8ac918edbbead99d8c87`, gate-3
`1bd408d3abadf3047635d213e506c5f4a2714bff8fef357fbfdbf55cad0dd3db`.
