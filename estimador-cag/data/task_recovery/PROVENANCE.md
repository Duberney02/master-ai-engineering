# Procedencia de los fixtures de recuperación selectiva (Sesión 12 refinada)

| Archivo | Origen | Notas |
|---|---|---|
| `sample_transcript_meridiano.txt` | `LIDR-academy-temp/ai-engineering`, rama `session_12_live`, SHA `4489a73877e17cf2d77dceac413f0d54363c6c6c`, ruta `estimator/exercises/session-12/sample_transcript_meridiano.txt` | Copia byte a byte. SHA-256 `f44a58b8d83e67af5024e333707fe6f5ff9871c6e78ad6546cbb084c436edf96` (verificado por `tests/test_task_recovery_harness.py`). |
| `meridiano_structure.json` | Elaboración propia a partir del resumen de bloques de la transcripción (00:11:18 y posteriores) | **Datos de entrada explícitos**, no generados por un modelo. Las `reformulation` solo alimentan la política SIMULADA del arnés offline. |
| `scenario_corpus_aligned.json` | Elaboración propia con el vocabulario del corpus sintético `historical_task` (`scripts/build_task_corpus.py`, semilla 90) | Tres estratos: A (fundamentadas), B (recuperables por reformulación), C (sin cobertura). Los conteos léxicos son solape de vocabulario, **no** relevancia semántica. Los comportamientos esperados son hipótesis para una demostración autorizada. |

La transcripción es un ejemplo académico: no contiene datos comerciales reales.
