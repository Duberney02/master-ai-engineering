# Verificación de S13 Audit Remediation

## 0.1 Autorización y baseline

- 2026-12-07 UTC, Homelab, rama `feature/session-13-audit-remediation`, `HEAD=b027dd6319eea0696ffe3e390cf37e338f75ba02`, árbol `01341efbf418d2dccd7948aa6c7ddec80204fcb3`. Las dos referencias locales de master coincidían con HEAD. Los seis archivos del cambio eran los únicos sin rastrear.
- Historial preservado. S13 original **PASSED WITH FINDINGS**. R1, R2 y R3 **FAILED**. R4 independiente de Claude Code **PASSED WITH FINDINGS** según la aceptación expresa del propietario en esta sesión. C01–C05 quedaron resueltos documentalmente y AC01–AC23 tienen cobertura de planificación. La acreditación funcional se registra por separado.
- Autorización expresa del propietario en «Autorización expresa del propietario — Implementación S13 Audit Remediation», tras AI-05. Autoriza implementación incremental y Docker offline aislado. Acepta E-01 con prueba obligatoria de DiskRetryer y cumplimiento íntegro de la política, E-02 para caché y F10, E-03 para el plazo interno de nueve segundos, E-04 para caracterización del apagado, E-05 para vigencia de la base sin migrar, y V03 como riesgo con evidencia obligatoria.
- Se mantienen D01–D06, P1–P6, B01–B06, C01–C05 y `rollback.accredited=false`. El alcance excluye proveedores reales, activación operativa, exportaciones externas, sync, archivo y publicación.
- `openspec --version` (0) devolvió 1.13.2. `openspec instructions apply --change session-13-audit-remediation --json` (0) devolvió esquema `spec-driven`, estado `ready` y 0/24. `openspec validate session-13-audit-remediation --strict` (0) y `openspec validate --all --strict` (0) dieron cambio válido y 71/71. Recuento inicial de dos capacidades, 17 MODIFIED, 2 ADDED, 80 escenarios y 23 criterios.

Huellas SHA-256 de R4 comprobadas antes de editar (`sha256sum`, código 0):

| Archivo | SHA-256 |
|---|---|
| `.openspec.yaml` | `c9658ff01ea200222055d94243e573d3c74ea9e8b35ad3ebedd3d4b8bf61e7b5` |
| `proposal.md` | `9df83e00e2d81aab709a816655ceb031278cc72f1eea356e99a4f4e6f8542674` |
| `design.md` | `e233210c817aabbc07a63afbf12ad10d901c72ed8270604833a21b53370c3eb5` |
| `tasks.md` | `57094812a4e2ee28dcad27a11b122edab296b40dc3c7bca7a619de809e8784a1` |
| `specs/estimator/adaptive-estimation-flow/spec.md` | `18b7e7295d21515d77a6dfdf443ccb5a49fde02c92f74b851a91c195f0c95244` |
| `specs/estimator/langgraph-orchestration/spec.md` | `a8e4468ddc3e630726666e15fbc69e15e3ec76b3074051fb24aaee47b9afbdda` |

## 0.2 Aislamiento H3 y línea base

2026-12-07 UTC. Docker 29.10.0 y proyecto `verify-s13r-impl-1207a`. Imágenes locales para API `462cd0d31799`, herramientas Node `04de14add72d` y PostgreSQL con pgvector `b513c48566e4`. Proyecto libre antes del arranque. Configuración Docker vacía comprobada. Guarda externa EXT4 de `sda2` en 0 antes y después de H3.

Comandos, ejecutados por orden con código 0 para cada paso:

```sh
env -i PATH="$PATH" HOME=/home/dccadmin PROJECT=verify-s13r-impl-1207a HEAVY_LOCK=/home/dccadmin/.homelab-heavy.lock bash verification/verify-h3.sh selftest
env -i PATH="$PATH" HOME=/home/dccadmin PROJECT=verify-s13r-impl-1207a HEAVY_LOCK=/home/dccadmin/.homelab-heavy.lock bash -c 'set -e; test "$(cat /sys/fs/ext4/sda2/errors_count)" = 0; bash verification/verify-h3.sh sentinels; test "$(cat /sys/fs/ext4/sda2/errors_count)" = 0; bash verification/verify-h3.sh topology; test "$(cat /sys/fs/ext4/sda2/errors_count)" = 0'
```

Evidencias en `.verification/evidence/verify-s13r-impl-1207a/`:

| Archivo | SHA-256 | Resultado |
|---|---|---|
| `h3-selftest.log` | `b88256e356def1650400f0fe496332461c8c720ca03697faa7e42778c3224c05` | Rechaza sondas que fallan, se cortan o carecen de línea esperada. |
| `h3-sentinels.log` | `c363fb72f7da3a385c415282a0fd5d3393b2ce61d0485995d790f61c8c3ff4c6` | Los controles positivos ven los tres canales. El entorno aislado no incorpora los centinelas ni el dotenv. |
| `h3-topology.log` | `57dba35a9e6610f10eff3af593c793bbc7538832b04650adcbfb370aef7d44b9` | Red interna, conexiones externas bloqueadas, tiktoken local, PostgreSQL y fake accesibles. Sin fake se observa fallo local. |

PostgreSQL `verify-s13r-impl-1207a-api-db-1` se verificó por etiquetas de proyecto y servicio y pertenencia a la red interna, con estado healthy y sin puertos publicados. H3 y la línea base inicial no requieren una instancia Redis. Las pruebas de aplicación se ejecutan con `env -i`, `--env-file /dev/null`, dotenv de Python enmascarado y `flock` sobre el bloqueo común.

Línea base sobre el código de `b027dd6`: `docker compose --env-file /dev/null -p verify-s13r-impl-1207a -f docker-compose.verify.yml run --pull never --no-deps --rm -T api-test`, dentro del entorno limpio y del bloqueo, con guardia EXT4 y pertenencia de la base verificadas. Código 0. **3.199 aprobadas, 8 omitidas, 0 fallidas**, 115,87 s. Evidencia `00-baseline-api.log`, SHA-256 `6aab2032045801fc05790954c29e922ffd9e7ddb7e7b5a4e5e8ab9ca105d7a77`. Se conserva el antecedente de la prueba histórica de S12 con la raíz montada documentado en S13 §7.3.

## Integración activa Go → Python

2026-12-08 UTC. Arnés `bash verification/verify-s13-remediation.sh integration verify-s13r-impl-1207a 30-go-python-independent-store '^TestS13CancellationThroughPython$'`. Código 0; **8/8 subcasos aprobados** para REST y SSE con LangGraph activo: cancelación durante selección, antes y después de la escritura de caché exacta y durante persistencia SQL. El test observa PostgreSQL mediante consulta SQL independiente, Redis mediante una conexión nueva posterior a la operación, que no se inicia ninguna escritura posterior, un único evento terminal `estimate_strategy_cancelled` y el consumo de selección observado. PostgreSQL y Redis pertenecen al proyecto, están en red interna, healthy y sin puertos publicados. Redis quedó en `protected-mode no` solo dentro de la red Compose `internal: true`; no se publican puertos. La espera de las barreras es de cinco segundos y sigue dentro del timeout HTTP de seis segundos. Evidencia `.verification/evidence/verify-s13r-impl-1207a/30-go-python-independent-store.log`; resultado final `exit=0`. Las ejecuciones exploratorias fallidas anteriores se conservan en sus logs numerados y no se presentan como evidencia aprobatoria.

## Regresiones posteriores y E-01

2026-12-08 UTC. Las siguientes ejecuciones utilizaron el mismo proyecto aislado, `--env-file /dev/null`, `--pull never`, servicios de prueba propios y `HEAVY_LOCK`; la guardia EXT4 permaneció en 0.

| Evidencia | Resultado |
|---|---|
| `41-cleanup-test.log` | `tests/test_cleanup_s13_remediation.py`: 6 passed. Verifica presupuesto absoluto de 9 s, continuación tras error, cancelación inicial y adicional, supervisión de trabajo pendiente, adquisición parcial y alta durante el cierre del último dueño. SHA-256 `a019dd257099bb5939e25e8cb108e6eca7be87cee5f96d3c37c965be8d64abd9`. |
| `44-api-full.log` | `api-test`: 3.242 passed, 8 skipped, 0 failed, 121,27 s. Dos warnings: deprecación de Starlette y `LogfireNotConfiguredWarning` del camino inerte. Código 0. SHA-256 `db1838c748c6d371985d148f0fa5a249d93a9721625e1a931b5b1e813db2510b`. |
| `46-api-lint.log` | Ruff global: `All checks passed!`, código 0. SHA-256 `123389306e7f7ff71528dde63c2183eef3935c05f2d6b3aed50a82fbe25da0b8`. |
| `43-go-projection.log` | Paquete Go `./internal/estimatorai`, validadores reales sobre las dos copias byte idénticas del fixture: PASS, código 0. SHA-256 `d547448d5dba0e7274e38754e0d3b4ea83c99d91c5bbbd0e824a672fd54caa6f`. |
| `49-web-full.log` | `go test -p 1 ./...`: todos los paquetes PASS, código 0. SHA-256 `dff2f52eeb0a0fb27da1061262c1aff0f39b0638d0751564edddeae69d2847e`. |
| `50-react.log` | Vitest: 11 archivos y 175 pruebas PASS, código 0. SHA-256 `c471b6ac43e04053a1bd9bdbec6a8e58251dccb99c61b1476efc2d0839a79466`. |
| `52-integration-unique-cache.log` | REST, SSE y Lab históricos, más ocho subcasos activos S13: PASS, código 0. Cada corrida incorpora un identificador sintético único para impedir hits Redis de corridas anteriores. SHA-256 `b2d8dd4fb0a6a7a41f691e056d19547baf9f7adc580ba9e622f22cc0316c773f`. |
| `48-e01-token.log` | Prueba dirigida E-01: Logfire 4.41.0 y OpenTelemetry API 1.44.0; token sintético y validación `/v1/info`, cada señal de traza/log sometida a 503 y redirección, observación de cinco segundos más allá de la primera espera de DiskRetryer, cero requests al host alternativo, sin métricas. 1 passed, 21 deselected, código 0. SHA-256 `6429a3552d2c78d3b00e2b876459ec0c96d8d33e5162e57c775a308a6985cfd4`. Se inspeccionó el código fijado de `DiskRetryer`: su primera espera es 1–2 s; la sesión S13 anula `_add_task`, por lo que las exportaciones fallidas no crean el hilo de reintentos diferidos. La validación nativa y el transporte de señales pasan por el hook y la sesión configurados. Requests de prueba, versión 2.34.2. |
| `53-web-lint.log` | En realidad corresponde a una segunda ejecución de `go test -p 1 ./...`, no a lint; PASS, código 0. El chequeo separado `gofmt -l .` vacío y `go vet ./...` pasó en `web-test`, montado en la red interna. |

Se conservan los fallos exploratorios: `40-cleanup-test.log` falló por parchear el símbolo equivocado (`app.main` no exporta la importación local de observabilidad); `41` pasó tras aislar `app.foundation.observability`. `42-adaptive-golden.log` identificó el delta esperado del uso observado del juez fallido: coste conocido de 0,01975 USD en los metadatos REST/SSE. El golden sintético Python se regeneró mediante dobles, la copia Go se actualizó, ambas resultaron byte a byte idénticas (`d8b53adbd21b0aa5a3fc8d03716dfe201f8709ce7a13e66a320ec4e83823f68b`) y los validadores Go pasaron. `45-api-lint.log` encontró 21 errores de estilo únicamente en archivos alterados intencionalmente; se corrigieron con Ruff limitado a esos archivos y el lint global `46` pasó. `51-integration-full.log` detectó entradas exactas Redis heredadas entre ejecuciones con el mismo transcript; `52` pasó con identidades únicas, sin borrar datos.

La inspección de dependencias en el contenedor registró Python 3.11.18, Logfire 4.41.0, OpenTelemetry API 1.44.0 y Requests 2.34.2. Esta ejecución no acredita validación con token real, exportación real, calidad semántica ni comportamiento de producción.

## Reconciliación dirigida posterior

2026-12-08 UTC. Tras la regresión completa anterior se añadieron tres pruebas offline sobre la tabla AD de procedencia, sin cambiar el comportamiento productivo: origen retirado con destino actual válido (cache miss), destino actual no utilizable en replay (rechazo antes de clasificar o ejecutar el agente) y acierto RAG válido independiente de la selección LangGraph no utilizada. El primer fixture exploratorio no tenía la BoundBasis requerida y falló por ese motivo; se conservó en `54-cache-provenance.log`. Ajustado al candidato documental vigente con la tarifa existente de la configuración de prueba, `55-cache-provenance-fixed.log` pasó: 3 passed, 76 deselected, código 0. El test de replay verifica cero clasificador, sesiones y ejecuciones del agente.

Se agregó una caracterización de cancelación durante compresión tras `record_turn`: la barrera se activa después de drenar turnos retirados; al cancelar, el par lógico queda en la ventana y cuenta en `turns_total`, no se crean anclas ni resumen, `last_turn` no se actualiza antes de completar compresión y el cerrojo se libera. La primera aserción exploratoria esperaba la confianza del recorrido adaptativo aunque el fixture inicia un turno histórico; falló con la salida CAG correcta y se conservó en `56-session-cancel-state.log`. Con aserción alineada al recorrido histórico, `57-session-cancel-state-fixed.log`: 1 passed, 79 deselected, código 0. La prueba documenta la frontera en memoria; SQL permanece en el router, que solo guarda después del retorno de `service.estimate`.

La regresión completa de API posterior a los cambios de caché y sesión concluyó con código 0: **3.246 aprobadas, 8 omitidas y 0 fallidas**, 121,59 s, dos warnings (deprecación Starlette y warning de Logfire inerte). `58-api-final.log`, SHA-256 `80a21e2727060bdfd234ca2e0bb0ee8d331c5ba3a0d8b431939b2305c3b6cac3`. Se ejecutó después una prueba local de la fórmula UTF-8 de BoundBasis para ASCII, acentos, CJK y emoji: 1 passed, 15 deselected, código 0; `59-unicode-bound.log`, SHA-256 `5cb417a8ed352df2837db70ae87941a9dc3a191b5bbc91f7bd736a0651192479`.

Ruff final, código 0: `All checks passed!`, `61-api-lint-fixed.log`, SHA-256 `fb39a858875b8c40f6ee98692d5d2f7ebd637ce6d86a1d1efa3f6a7a23e4b648`. El intento anterior `60-api-lint-final.log` detectó únicamente el orden de imports de la nueva prueba y quedó corregido. `openspec validate session-13-audit-remediation --strict`, `openspec validate --all --strict`, `git diff --check` y `git diff --cached --check` terminaron en código 0; 71/71 validaciones strict. La salida del CLI incluye INFO preexistentes por requisitos extensos. La guardia EXT4 permaneció en 0.

Las pruebas dirigidas acreditan únicamente esos casos; AC08 y AC14 permanecen parcialmente evidenciados hasta completar los casos restantes de sus tareas. AC05 también conserva la verificación de payload correctivo, exceso observado y transporte por adaptador pendiente. AC23 y el 8.4 siguen pendientes de auditoría externa y autorización, respectivamente. Las huellas de los logs exploratorios se conservan en `.verification/evidence/verify-s13r-impl-1207a/`; no se presentan como aprobaciones.

Se amplió la prueba del juez invocado que falla: el fake marca envío y uso de 123 tokens de entrada y 45 de salida antes de lanzar, el gate conserva su fallback histórico por ancla y el evento capturado por structlog contiene el uso y coste observado. La primera variante no configuró modelo/tarifa del fake y encontró correctamente `known_subtotal_usd=null`; se conservó en `62-bound-and-judge.log` (también incluye el positivo de Unicode). Con el modelo `gpt-5` y la tarifa del fixture, `63-judge-usage-fixed.log`: 1 passed, código 0; SHA-256 `b3e376f6c6df5d7d2a4ce8cf70ef99f30f9c97b3094eea5d89d58316e89d40a8`. Ruff tras la precisión: `64-api-lint-final.log`, código 0, SHA-256 `3a44c14849818ec229204ffe454f5a4006ba9ac4a4010ddd15bffa758c2e26c2`.

La inspección de T14/AC19 quedó reflejada en `estimador-cag/ARCHITECTURE.md` §5c: tabla de autorización, finalidad, vigencia y consumo histórico; separación entre `store=False`, checkpoints, telemetría y límites económicos; estado semántico/producción; snapshots, procedencia, política y base de cota por destino. Se contrastó con el informe archivado S13 §§2, 12.6 y 13 sin editarlo ni modificar los IDs o resultados históricos. Se mantiene la advertencia de que la autorización económica anterior agotó las dos ejecuciones, aunque su coste estimado no agotara los USD 0,50.

Reconciliación del replay: `65-replay-provenance.log` falló porque el modo apagado trató el sobre activo como entrada histórica inválida; `66-replay-provenance-active.log` falló por un literal de configuración de prueba fuera del enum admitido. Se preservan ambos diagnósticos. Con el enum válido, `67-replay-provenance-corrected.log` pasó 2/2 (procedencia incompleta rechazada sin clasificar ni reescribir; JSON corrupto tratado como ausencia y recalculado), código 0, SHA-256 `fb3b96a0980af086f6f768905664b5c54a77beba9267bd8d7fb2bb4a7da2c2fd`. Ruff detectó el orden de imports en `68-lint-after-replay.log`; corregido, `69-lint-final.log` pasó, SHA-256 `7998627b2ffc0dab2ff45725947df24b777b0f03f94ff7238757d084bb0a6a4a`.

Prueba integrada de exacta: el primer intento `70-exact-cache-destination.log` falló porque la aserción incluyó el `set` previo que sembraba el fixture; se conservó y se cambió para comparar el contador antes/después de la solicitud. `71-exact-cache-destination-fixed.log` pasó 1/1, código 0: un destino actual no utilizable rechaza el acierto exacto sin clasificación, generación, fallback ni reescritura. SHA-256 `c6d37db4c6ed324ae2e8d1b1ef2b73d5a88008ba4b02e15776b12daf68af3481`. Ruff encontró el orden de imports en `72-lint-exact-cache.log`; `73-lint-exact-cache-fixed.log` pasó, código 0, SHA-256 `5723fd8aff95894385e6a6fe1cd5fcc57d0098103d0f7576ca1a6c3a1594adcd`.

Frontera HTTP de sesión: `74-session-route-sql-boundary.log` pasó 1/1. Mediante barrera, se desconecta después de `record_turn` y durante la compresión ya iniciada; la ruta responde con 499, el turno lógico en memoria queda confirmado con `last_turn` sin anticipar y `history.save` no se inicia. La aserción no atribuye rollback SQL ni atomicidad distribuida. Evidencia SHA-256 `ec9b0b1b7ed8be6fb4476790b6e7046b099ce753d082fb397bc66356cd2f889f`. Ruff encontró un import innecesario en `75-lint-session-route.log`; retirado, `76-lint-session-route-fixed.log` pasó, SHA-256 `d922a711ed29cdfbfc6c1113d7eb93b026dd4d5cfd52ede6ff2b3a8499aaf7cd`.

La regresión completa más reciente, después de las pruebas nuevas, terminó en código 0: **3.251 aprobadas, 8 omitidas, 0 fallidas**, 122,67 s; conserva dos warnings (deprecación de Starlette y Logfire no configurado en un test inerte). `78-api-full-current.log`, SHA-256 `1203621d9c2025c98333761a7c1c1f1cb29e9c3e430595200b602c69c8b488e1`. Los skips permanecen declarados por sus fixtures; no se cuentan como evidencia positiva.

Ruff posterior a esa suite y a todas las pruebas nuevas: `79-lint-after-full.log`, `All checks passed!`, código 0, SHA-256 `d501d9a22db4b4e1a6b22cdab337279c121b0d96eb8be0449c9efd227797395b`. `git diff --check`, `git diff --cached --check`, `openspec validate session-13-audit-remediation --strict` y `openspec validate --all --strict` también dieron código 0; 71/71 items. Los mensajes INFO de requisitos largos no son fallos.

Prueba conjunta AC17/G01 de fallo de checkpoint posterior a selección: `80-checkpoint-failure-joint.log` registró un fallo de aserción en la captura del evento terminal; las aserciones anteriores confirmaron `graph_persistence`, fallo inyectado y ausencia de escrituras en caché exacta e idempotencia. `81-checkpoint-failure-fixed.log` reprodujo el mismo resultado en la suite completa (3.251 passed, 8 skipped, 1 failed), conservado como diagnóstico. La causa fue que `pytest.raises` consumía la excepción dentro de `strategy_terminal`, haciendo que el supervisor viera retorno normal y emitiera `estimate_strategy_completed`. Se corrigió únicamente el anidamiento de context managers para que la excepción atraviese la frontera observada. `82-checkpoint-failure-fixed.log` fue un intento de selección de prueba con ruta del host no válida dentro del contenedor (exit 4; cero pruebas recogidas). Con la ruta interna correcta, `83-checkpoint-failure-fixed.log` pasó 1/1, 84 deselected, código 0; evento terminal único `estimate_strategy_failed`, consumo observado preservado y sin escrituras de caché. Ruff encontró después un orden de imports en `84-lint-checkpoint.log`; corregido, `85-lint-checkpoint-fixed.log` pasó `All checks passed!`, código 0, SHA-256 `2b0a672c2ab992daede0fd071cf157756d3ff65ed202a7ed44febad17af106ec`. SHA-256 de logs: `80` `ad785eb8d719542c12e10bad1a1af43d6cae9dd30dc58e848b84588edd6e9834`; `81` `ed734cc6aa1d0eef8ba5f2ecd775dc9c2dcf7649e53a4ff0d84757748f53eb14`; `82` `2638a747ae3cf28cbbb10580564fdfc1ff77bb5e9481257f6af4cf518f381f3f`; `83` `a350ecf5bae404be01b6edd310f228a00b1be0641baf8e5dafa35ed929992796`. La suite completa posterior, `86-api-after-checkpoint.log`, terminó en código 0 con **3.252 aprobadas, 8 omitidas, 0 fallidas**, 122,26 s; dos warnings conocidos (deprecación Starlette y Logfire sin configurar en un test inerte). SHA-256 `ad8385e62f0e7bfff7b3907efb6a487504fcda3d0ce39b04bd169a0f9832cde7`. Después del cambio, `openspec validate session-13-audit-remediation --strict`, `openspec validate --all --strict` (71/71), `git diff --check` y `git diff --cached --check` dieron código 0. La guardia EXT4 permaneció en 0. Las validaciones pasan; las tareas 1.1–6.2 y 7.1–7.2 siguen pendientes mientras falte su cobertura íntegra especificada.

AC21, diferencial de logger y UUID: se añadió una prueba directa del middleware con scope ASGI sintético. Compara la rama histórica apagada y la rama de telemetría habilitada en el mismo test parametrizado: ambas mantienen `X-Request-ID`, el `request_id` y los campos seguros del logger; apagada no emite `server_request_id`, activa emite UUID v4 distinto del ID cliente. `87-ac21-request-id.log` falló porque faltaba `scope["app"]`; `88-ac21-request-id-fixed.log` alcanzó el middleware pero usó `marker`, campo que la allowlist elimina. Ambos intentos se conservaron. Tras ajustar el fixture y usar el campo permitido `model`, `89-ac21-request-id-fixed.log` pasó 2/2, 5 deselected, código 0, SHA-256 `f02d5738519cdcbb09c72418c28d9f402cf21c2a80ce96f2750f7dec765abe59`. `90-lint-ac21.log` encontró el orden de imports; `91-lint-ac21-fixed.log` pasó Ruff, código 0, SHA-256 `4f4afcec37f3656ca6f4581fd828be21a4a38ecb2609e444890740cf470f58b7`. Se conserva AC21 parcialmente pendiente para comparar toda la salida histórica real de los handlers con los interruptores apagados, aparte de este diferencial específico.

Ejecución final enfocada `92-ac21-terminal-focused.log`: `tests/test_logging.py` y `tests/test_adaptive_integration.py`, filtro `request_id_logger_fields or checkpoint_failure_after_selection`; 3 passed, 89 deselected, código 0, SHA-256 `e7a69ddebb22ea7b3257e889078c9833ab200dea65c878fbef859d32771dd75e`. En el mismo cierre, `openspec validate session-13-audit-remediation --strict`, `openspec validate --all --strict` (71/71), `git diff --check` y `git diff --cached --check` devolvieron 0; HEAD y tree siguen en el baseline autorizado y `errors_count=0`.

## Bloque 1 · Integridad y caché (tareas 1.1–1.3; A4, AC10–AC12, AC21 parcial)

2026-12-08 UTC, proyecto `verify-s13r-impl-1207a`, H3 previo vigente (`h3-*.log` PASS), `env -i`, `--env-file /dev/null`, `--pull never`, `HEAVY_LOCK` y guardia EXT4 en 0 antes y después. Sin suites completas. HEAD y árbol siguen en `b027dd6`.

**Ajustes de pruebas (sin cambios de producción).** No se confirmó ningún defecto nuevo de código; la implementación existente de T16, T7 y `ENGINE_VERSION="s13-v2"` (T9) se reutiliza sin cambios.
- `tests/test_graph_s13.py::test_s13r_selection_violations_survive_normalization[duplicate]`: añade la segunda infracción de la misma fila (`selection_reference_unknown:1`) junto a `selection_duplicate_components:1`.
- `tests/test_adaptive_integration.py::test_s13r_reviewable_graph_result_is_not_reused`: parametrizada para los siete casos revisables (componente desconocido, alias duplicado con ID inexistente, ID inexistente, repetido y ajeno, narrativa y gate degradado con confianza ya baja); cada uno con cero escrituras en caché exacta e idempotencia.
- `test_s13r_namespace_excludes_old_exact_and_idempotent_results[agent|rag]`: además afirma que las entradas nuevas `s13-v2` llevan procedencia de su estrategia en ambos almacenes.
- Nueva `test_s13r_engine_version_does_not_change_keys_with_the_engine_off` (GG de AC21 para claves).

**RED retrospectivo.** Árbol de `b027dd6` extraído con `git archive` a `.verification/s13r-block1-baseline/` (ignorado), con una sonda equivalente escrita contra el arnés de la base (`tests/test_s13r_block1_red.py`, SHA-256 `ece7ca109b9ff8d9e1f1bff184c1aa69e09439458a3e2410070d8a7116710468`) y un override local de Compose que solo cambia el montaje `/app` de `api-test` (`compose.baseline.yml`, SHA-256 `be0ae3e1818f677ee8c8ec6c95da7949e566f5f895fa1b9bfd586c1626fa464c`; la configuración resuelta conserva el enmascarado de `.env` y la caché tiktoken). `96-block1-red-baseline.log`: base con `ENGINE_VERSION = "s13-v1"`, **17 fallidas y 1 aprobada**, código esperado. Causas observadas, todas de A4/AC10–AC12:

| Aserción | Base `b027dd6` | Actual |
|---|---|---|
| Status de los siete casos revisables con `status=complete` | `validated` (los siete) | `needs_review`, no cacheable |
| Dos infracciones en la fila duplicada | solo `selection_discarded_references:1` | duplicado + `selection_reference_unknown:1` |
| Efecto en caché de los siete casos | entrada `estimation:adaptive-v1:…` escrita | cero escrituras en exacta e idempotencia |
| Semilla `s13-v1` agente y RAG | servida (`cached=True`) | no servida; nueva entrada `s13-v2` con procedencia, servida; semillas intactas |
| GG claves con el motor apagado | igual con cualquier `ENGINE_VERSION` | igual (GREEN/GREEN) |

En los casos revisables la primera aserción fallida de la base es la de caché exacta; la idempotencia no llega a evaluarse en la base y se acredita como GREEN en la ejecución actual.

**GREEN.** `95-block1-integrity-cache.log` y `98-block1-integrity-cache-verbose.log` (misma selección, detallada): **24 aprobadas, 99 deseleccionadas, 0 fallidas**, código 0. Incluyen `test_ac06_*` (tres), `test_ac13_cache_namespace_has_engine_identity_only_when_enabled`, `test_ac07_status_validated_and_needs_review` (GG validated y cacheable), `test_failed_cancelled_abstained_and_partial_results_are_never_stored_as_successes` y `test_a_failed_adaptive_run_is_never_retried_on_the_cag_path` (GG fallo fatal tipado, sin escrituras ni CAG). `97-block1-lint.log`: Ruff sobre los dos archivos de prueba, `All checks passed!`.

| Evidencia | SHA-256 |
|---|---|
| `95-block1-integrity-cache.log` | `2fbe6ca493b436101fff72b369e1ee5aea87f17280e7b17417611771fbd9190b` |
| `96-block1-red-baseline.log` | `979cb6f924a709a456411a0ade4ba2d075b9f9645376013bee2ea8e13c1ef134` |
| `97-block1-lint.log` | `067a814768dd260f45e14f7279578d155324c4c2a29fb87ca9a9d04aff66d14c` |
| `98-block1-integrity-cache-verbose.log` | `3c96187aa2f743fab89a9b78aedd4a4907959ff1f93fe2c7f346be70d0706f2f` |

Criterios: AC10, AC11 y AC12 acreditados por RED/GREEN; AC21 solo en su parte de claves con el motor apagado (GG). Limitaciones: fakes sin valor semántico; «error saneado» del fallo fatal se acredita como error tipado sin escrituras, la traducción HTTP pertenece a pruebas existentes de otros bloques. El árbol base extraído permanece en `.verification/` hasta el cierre del cambio.

## Bloque 2 · Privacidad (tareas 2.1–2.2; A1, AC01, AC02, AC22 parcial)

2026-12-08 UTC, proyecto `verify-s13r-impl-1207a`, H3 previo vigente (`h3-*.log` PASS), `env -i`, `--env-file /dev/null`, `--pull never`, `--no-deps`, `flock` sobre `HEAVY_LOCK` y guardia EXT4 en 0 antes y después de cada ejecución. PostgreSQL efímero `api-db` del proyecto, healthy y sin puertos publicados. Sin suites completas. HEAD y árbol siguen en `b027dd6`. Exportación a Logfire desactivada; el OTLP serializado se entrega a un sumidero local del propio proceso.

**Ajustes de pruebas (sin cambios de producción).** No se confirmó ningún defecto: la implementación existente de T1 y T17 (`request_id.py` y `observability.py`) se reutiliza sin cambios.
- `tests/_priv_probe.py`: la ruta de sonda `/probe/{segment}` recibe el canario de ruta y las cabeceras canario (`Host`, `User-Agent`, `traceparent`, `tracestate`, `baggage`) y un `X-Request-ID` con formato admitido en petición válida, 422 y fallo 500, además de las tres peticiones existentes al endpoint real. El handler registra Trace ID y baggage de su contexto, cabeceras del contrato y cabeceras de propagación visibles, y realiza una llamada saliente instrumentada a un sumidero local que captura `traceparent`, `tracestate` y `baggage`. Una segunda aplicación FastAPI del mismo proceso, sin la capacidad, extrae con el propagador global. Se buscan también los IDs entrantes de traza y de span padre (hexadecimal en el volcado y binario en OTLP).
- `tests/test_privacy_s13.py`: separa `S13R-01` (`X-Request-ID`) de `S13R-02` (ruta, cabeceras de cliente y contexto entrante) y añade una prueba por aserción: plantilla en 200/422/500, contexto entrante no adoptado, cabeceras del contrato intactas, vista sin cabeceras de propagación, inyección saliente presente desde el contexto del handler, inyección sin contexto entrante, y extracción y ausencia de filtro en la otra aplicación.
- `tests/test_trace_correlation_s13.py`: el UUID común exige además un único `graph.run` y los cinco nodos, UUID distintos por petición y que ningún span lleve como `request_id` el identificador del cliente.

**Inspección.** `grep -rniE "traceparent|tracestate|baggage" estimador-cag/app/` solo encuentra el filtro (`observability.py:196`) y `add_baggage_to_attributes=False`; ningún handler lee esas cabeceras. En `app/api` solo `request_id.py` (`X-Request-ID`) y `rate_limiting.py` (API key) leen cabeceras. No existe puente de logs hacia Logfire u OpenTelemetry (`LogfireLoggingHandler`, `StructlogProcessor` o equivalente ausentes; `logging_config.py` y `main.py` no importan Logfire).

**RED retrospectivo.** Las mismas pruebas y sondas se copiaron al árbol de `b027dd6` de `.verification/s13r-block1-baseline/` (`test_s13r_block2_priv_red.py` `d8bb11f314a0a079df4671bb31607b516421780b0d9cc840686ba14c55ac2cbe`, `test_s13r_block2_trace_red.py` `2dbe6bff341c6219dda221a9be7202a6ccb1d3ef91022c29291d457565e82703`, `_s13r_block2_priv_probe.py` `57f313a2a0c6abe81a8deaabcc8d6bfbc22503e102f588bfdbbaa4fa4da90157`, `_s13r_block2_trace_probe.py` `97aab8dc98acb8004ae2296368a1992d8f2945a3c6603c3c3ab3f189e5354d10`) y se ejecutaron con el override `compose.baseline.yml` del bloque 1. Única adaptación al arnés de la base: el saver se obtiene de `dependencies._checkpoint_resources` porque la base no tiene `app.state.graph_runtime`. `101-block2-red-baseline.log` falló entero en la fixture por esa diferencia; se conserva como diagnóstico y no cuenta como RED. `103-block2-red-baseline-split.log`, tras separar las aserciones mixtas: **10 fallidas y 24 aprobadas**, código esperado 1.

| Aserción | Clase | Base `b027dd6` | Actual |
|---|---|---|---|
| Canario de `X-Request-ID` con formato admitido (`S13R-01`) | RED/GREEN | en `graph.run` y nodos como `request_id` (11 en spans y 11 en OTLP) | 0 |
| Canarios de ruta, `Host`, `User-Agent`, `traceparent`, span padre entrante, `tracestate` y `baggage` (`S13R-02`, `priv09`, `priv10`) | RED/GREEN | en `http.url`, `http.target`, `http.server_name`, `http.user_agent`, `logfire.msg` y atributo de baggage `fixture` de todos los spans | 0 en spans y OTLP |
| Sin ruta concreta (`http.target`, `url.path`) en el span HTTP | RED/GREEN | `http.target` presente | ausente; método, plantilla y estado presentes |
| Identidad del propagador global antes de configurar y tras instrumentar | RED/GREEN | sustituido por el SDK | mismo objeto |
| Contexto entrante no adoptado: spans HTTP raíz con Trace ID propio; Trace ID del handler distinto y baggage vacío | RED/GREEN | Trace ID `12abcdef…` heredado | seis spans HTTP raíz con Trace ID distintos |
| Vista de la aplicación activa sin cabeceras de propagación | RED/GREEN | `baggage`, `traceparent`, `tracestate` visibles | ninguna |
| Inyección saliente sin el contexto ni el baggage entrantes | RED/GREEN | `traceparent` saliente con el Trace ID entrante | Trace ID del servicio, sin `tracestate` ni `baggage` |
| Mismo UUID v4 de servidor en `graph.run` y cinco nodos, distinto del ID del cliente y por petición | RED/GREEN | `request_id` = ID del cliente | UUID v4 común a los seis spans |
| Plantilla `/probe/{segment}` en `http.route` y nombre de span para 200, 422 y 500 | GREEN/GREEN | ya presente | presente |
| Cabeceras del contrato (`X-Request-ID`, `X-API-Key`, `Authorization`, `Content-Type`) intactas en el handler | GREEN/GREEN | intactas | intactas |
| Inyección saliente presente y derivada del contexto del handler | GREEN/GREEN | presente | presente |
| Otra aplicación del proceso extrae Trace ID y baggage entrantes y no tiene filtro | GREEN/GREEN | sí | sí |
| Jerarquía HTTP → `graph.run` → cinco nodos con IDs reales de span, Trace ID común, `X-Request-ID` de respuesta, aislamiento y errores (`trace01`–`trace10`) | GREEN/GREEN | sí | sí |
| `PRIV-01`–`PRIV-08` y escenarios 200/422/502 del endpoint real | GREEN/GREEN | sí | sí |

La justificación de los GREEN/GREEN es que la base ya satisfacía la misma aserción con el mismo estímulo, ya que los canarios correspondientes sí se detectan como fuga en las aserciones RED de la misma ejecución (control positivo de la búsqueda).

**GREEN.** `104-block2-green.log`: `tests/test_privacy_s13.py` y `tests/test_trace_correlation_s13.py`, **34 aprobadas, 0 fallidas**, código 0. `105-block2-request-id-contract.log`: `tests/test_request_id.py`, `tests/test_logging.py`, `tests/test_api_errors.py` y `tests/test_estimate_api.py`, **40 aprobadas**, código 0. `106-block2-lint.log`: Ruff sobre los cuatro archivos de prueba modificados, `All checks passed!`, código 0. `99-block2-current-pre.log` (26 aprobadas) registra el estado previo a la ampliación y `100-block2-green.log` (32 aprobadas), la ampliación anterior a separar las aserciones. `openspec validate session-13-audit-remediation --strict` y `git diff --check` sobre las pruebas, código 0.

| Evidencia | SHA-256 |
|---|---|
| `99-block2-current-pre.log` | `9cf83196339f4972d1387887b749e83dc1f43c489e369d5e025fd2fc8b1839b3` |
| `100-block2-green.log` | `5469c9a8216d1f87ca65b62871dfa674b9800d084578c50a6e8e75e483efe1a9` |
| `101-block2-red-baseline.log` | `adb1fd15ca98c0e6330c1b2a39599ab731d4f98a1c7520aded66404d4fac9423` |
| `103-block2-red-baseline-split.log` | `707b50bebd6dbf705bcd2b261e686744b6764a6805ade44d1c3246a43a8b413c` |
| `104-block2-green.log` | `4576d4d14f995617efed40f05f27f57546294aa617ea8b68d4b1cf963dcd951e` |
| `105-block2-request-id-contract.log` | `e151e0a1335cc6fa9fa6a6ed2217f1fa02e5d54d88920c1f01c0fe886337e2fb` |
| `106-block2-lint.log` | `b8499f970cb7b067a2cf91247368c8d06f9f5bd2bab872c412b9f07bf5498d1b` |

Criterios: AC01 acreditado en su parte de exposición (RED/GREEN); la parte de preimportación y fuentes de exportación pertenece a 3.1. AC02 acreditado con la jerarquía como GREEN/GREEN y el UUID como RED/GREEN, por separado; las peticiones simultáneas y la coexistencia de aplicaciones activas y apagadas se verifican en 3.2 y 6.1. AC22 solo en su parte de `request_id` y contrato HTTP de Python. Limitaciones: fakes sin valor semántico; el sumidero OTLP es local y no acredita exportación real; la segunda aplicación demuestra el propagador global y la ausencia de filtro, no la instrumentación de dos aplicaciones activas (3.2).

## Bloque 3 · Exportación denegada por defecto (tareas 3.1–3.2; A2, AC01 preimportación, AC03, AC04, AC21 parcial)

2026-12-08 UTC, proyecto `verify-s13r-impl-1207a`, H3 previo vigente (`h3-*.log` PASS), `env -i`, `--env-file /dev/null`, `--pull never`, `--no-deps`, `flock` sobre `HEAVY_LOCK`, guardia EXT4 en 0 antes y después de cada ejecución y PostgreSQL efímero `api-db` propio, healthy y sin puertos publicados. Sin suites completas. HEAD y árbol siguen en `b027dd6`. Versiones fijadas en la imagen: Python 3.11.18, Logfire 4.41.0, OpenTelemetry API 1.44.0 y Requests 2.34.2. Sin exportación real: todo destino es sintético (sumidero en loopback del contenedor o adaptador de Requests sustituido) y la sonda rechaza sin abrir conexión cualquier destino distinto de 127.0.0.1.

**Estímulos y controles (3.1).** Nueva sonda `tests/_export_probe.py`, proceso fresco por escenario. El sumidero OTLP HTTP vive en el proceso de pytest, cuenta por método y ruta y se consulta con espera acotada (3 s, o hasta ver las rutas esperadas); la evidencia es el contador, nunca el retorno de `force_flush()`. Cada señal se vacía por separado (trazas, logs y métricas).
- Controles positivos independientes con el mismo transporte efectivo: OTLP HTTP explícito por señal hacia el mismo sumidero (`positive:{traces,logs,metrics}`); en el transporte nativo, métricas por la sesión OTLP de Logfire y el adaptador de Requests, y trazas, logs y validación del token (`/v1/info` con el token sintético) contados por separado.
- Motor activo con `LOGFIRE_EXPORT_ENABLED` `false` y `true`: `OTEL_EXPORTER_OTLP_ENDPOINT` al sumidero; `OTEL_PROPAGATORS=baggage`, selectores distintos de `none`, `OTEL_EXPERIMENTAL_RESOURCE_DETECTORS`, `OTEL_SERVICE_NAME`, `https_proxy` (minúsculas), `REQUESTS_CA_BUNDLE` y `ALL_PROXY` con canarios; se conservan las pruebas existentes de `LOGFIRE_*`, `HTTPS_PROXY`, `CURL_CA_BUNDLE`, `NETRC` y `.netrc`. Se registra si `logfire` u `opentelemetry.propagate` se importaron durante el intento.
- Archivos en los directorios efectivos: `logfire_credentials.json` y `[tool.logfire]` con `logfire_api_url`/`base_url` apuntando al sumidero, token sintético y exportación activa; se cuenta `logfire.configure`.
- Sin token o con el interruptor apagado (`native_off`), observación de 3 s.
- Proveedor global ajeno operativo (exporta a `/foreign/v1/traces`) e inerte (`NoOpTracerProvider`) instalado antes de importar.
- E-01: destino nativo con 503 seguido de redirección fuera del origen (prueba existente, ahora con recuento de `DiskRetryer`) y nuevo caso de destino siempre 503, observando 5 s tras el vaciado (más allá de la primera espera de 1–2 s de `DiskRetryer`).

**Defecto confirmado y corrección (3.2).** Con exportación apagada los spans del árbol actual llevaban en el recurso `process.pid` y `logfire.version`, que Logfire 4.41.0 añade siempre y que no figuran en la lista documentada de T2 (también presentes en la base: ver `valid_off` de `108`). Se corrigió solo `RedactSpanProcessor` en `app/foundation/observability.py`: limita el recurso del span a las claves documentadas antes de cualquier exportador. Se admite `deployment.environment.name`, nombre semconv vigente con el que Logfire 4.41.0 escribe `deployment.environment`; el propietario aceptó esta interpretación el 2026-12-08 (ver «Decisión del propietario» al final del bloque 3). Límite: la señal de logs de OpenTelemetry no pasa por el redactor; el servicio no tiene puente de logs (T17) y solo los controles sintéticos emiten registros OTel. El resto de T2/T19 (política previa al import en `main.py`, `check_files`, sesión nativa con guardia de origen, sin redirecciones ni `DiskRetryer`, propiedad y reutilización) se reutiliza sin cambios. Comentario de `docker-compose.yml` ajustado; `docker compose config --no-interpolate` da el mismo SHA-256 antes y después (`13049dd1…5cd6`). El arranque versionado (`CMD … uvicorn app.main:app`) no usa `opentelemetry-instrument`, `sitecustomize` ni variables `OTEL_`; la imagen trae el binario `opentelemetry-instrument` como dependencia, pero no lo invoca.

**RED retrospectivo.** Copias equivalentes contra el árbol de `b027dd6` en `.verification/s13r-block1-baseline/` con el override `compose.baseline.yml`: `test_s13r_block3_export_red.py` (SHA-256 final `601fc26d14323bc74fc2fc2ce0a8176b499ac656d2a0e9cabdf5e09cc911307d`, registra el informe y el sumidero de cada escenario antes de las aserciones), `_s13r_block3_export_probe.py` (`d9847ae3278b8f5780bf18fc22393fec8c51db6620fabe8f7adc06e5ca54be43`, idéntica a la sonda actual) y `test_s13r_block3_e01_red.py` (`7b1cc8183bc4af462cf6348abbdf4aa91778f51b54d8cc361ca0ef54ab615617`). `108-block3-red-baseline.log`: 24 fallidas y 7 aprobadas; corta en la primera aserción y no observa el sumidero de los rechazos, así que no se usa para clasificar envíos. `109-block3-red-baseline-observed.log` (misma selección, observación completa): 24 fallidas y 7 aprobadas, código esperado 1. `110-block3-e01-red-baseline.log`: 2 fallidas, código esperado 1.

| Aserción | Clase | Base `b027dd6` | Actual |
|---|---|---|---|
| OTLP ambiental (`false`/`true`): rechazo saneado que nombra la fuente, sin importar `logfire` ni `opentelemetry.propagate` | RED/GREEN | sin error; ambos importados | `ObservabilityPolicyError … OTEL_EXPORTER_OTLP_ENDPOINT`; ninguno importado |
| OTLP ambiental: cero payloads en el sumidero tras la espera acotada | RED/GREEN (envío indebido) | 1 traza, 1 log y 2 métricas en cada valor del interruptor | 0 |
| Intento rechazado sin proveedores nuevos | RED/GREEN | proveedores SDK de trazas, métricas y logs instalados | los tres `None` |
| Selectores, propagadores, detectores, recursos y fuentes de Requests (8 fuentes × 2 valores del interruptor): rechazo antes del import, sin canario | RED/GREEN | sin error, `propagate` importado | rechazo con la fuente en mayúsculas; sin canario en stdout/stderr |
| Selectores `=none` admitidos, cero envíos | GREEN/GREEN | arranca, 0 | arranca, 0 |
| Credenciales de archivo y `[tool.logfire]` en los directorios efectivos: rechazo antes de `configure` | RED/GREEN | `configure` llamado 1 vez | 0 llamadas, rechazo con la fuente |
| Archivos: cero validación y cero envíos al destino del archivo | RED/GREEN (envío indebido) | `GET /v1/info`, trazas, logs y métricas en el sumidero en ambos casos | 0 |
| Sin token o sin interruptor: cero validaciones y cero envíos nativos | GREEN/GREEN | 0 (positivo de métricas: 2) | 0 (positivo de métricas observado) |
| Proveedor ajeno operativo/inerte: rechazo | RED/GREEN | sin error; métricas y logs de Logfire instalados | `proveedor global`; métricas y logs `None` |
| Proveedor ajeno intacto y operativo hacia su propio destino | GREEN/GREEN | intacto; `/foreign/v1/traces` 1 | intacto; `/foreign/v1/traces` observado; nada en las rutas del servicio |
| E-01 redirección: cero peticiones al host alterno | RED/GREEN | 3 al host alterno (redirección seguida) | 0; un único host |
| E-01 destino no disponible: sin `DiskRetryer` ni reintentos posteriores al vaciado | RED/GREEN | 1 `DiskRetryer`; `/v1/logs` pasa de 2 a 3 tras el vaciado | 0; recuentos estables |
| Positivos nativos por señal y validación del token | GREEN/GREEN | trazas y logs 2, `/v1/info` 1 | trazas y logs observados, validación ≥ 1 |
| Arranque válido apagado: sin medición operativa (proxy inerte) | RED/GREEN | `ProxyMeterProvider/MeterProvider` (SDK) | `ProxyMeterProvider/NoOpMeterProvider` |
| Arranque válido apagado: cero conexiones y span HTTP en memoria | GREEN/GREEN | 0 externas, 1 span | 0 externas, 1 span |
| Claves de recurso documentadas (app y spans del grafo en `_priv_probe`) | RED/GREEN | `logfire.version`, `process.pid` | solo claves documentadas |
| Segunda aplicación activa con la misma autorización: proveedores intactos, sin otra validación, con span HTTP propio | RED/GREEN (span) y GREEN/GREEN (proveedores, validación) | span HTTP 0 (no instrumentada) | span 1, una sola validación en el proceso |
| Otra credencial sintética para la misma URL regional: rechazo sin instalaciones ni validaciones; la primera sigue operativa | RED/GREEN | aceptada sin error | `configuración propia conflictiva`; proveedores intactos, 0 validaciones, primera app con su span |
| Aplicación apagada sin instrumentación ni span HTTP propio | GREEN/GREEN | sí | sí |
| Identidad del propagador global tras configurar e instrumentar | RED/GREEN | sustituido | mismo objeto |
| Controles positivos OTLP por señal hacia el sumidero | GREEN/GREEN (control) | trazas 1, logs 1, métricas 2 | observados |

Los GREEN/GREEN se justifican porque la base cumplía la misma aserción con el mismo estímulo, y porque los controles positivos de la misma ejecución demuestran que el sumidero y el transporte nativo sintético sí observan cada señal. Cero envíos en la base no se usa para acreditar rechazo ni ausencia de proveedores.

**GREEN.** `111-block3-green.log`: `tests/test_observability_policy_s13.py`, `tests/test_observability_s13.py`, `tests/test_privacy_s13.py`, `tests/test_trace_correlation_s13.py` y `tests/test_request_id.py`, **108 aprobadas, 0 fallidas**, código 0. El único warning es la deprecación conocida de Starlette. `107-block3-green-first.log` (80 aprobadas) es una ejecución anterior a las dos pruebas E-01 reforzadas. `112-block3-lint.log`: Ruff sobre los cinco archivos modificados, `All checks passed!`, código 0. `openspec validate session-13-audit-remediation --strict` y `git diff --check`, código 0.

| Evidencia | SHA-256 |
|---|---|
| `107-block3-green-first.log` | `d8c11793521cf4e8bc9eb7cdda5af378af74d627c85ec63006a0c10fb66e25b1` |
| `108-block3-red-baseline.log` | `fe5040fce4512c425bffc9d798df1f27b317bda42c22bc8a85f8bc490d3b0807` |
| `109-block3-red-baseline-observed.log` | `636ee7fc35f96619b1f87c21e721941f91fbe06412d0e36155f2ec26ceb7da8c` |
| `110-block3-e01-red-baseline.log` | `e2e0a0d7d51bf6e3ffbdfeb3cb4a801a79be4b8ec2d7598db335172fb9a5e4c3` |
| `111-block3-green.log` | `34b3b073c65af3943bf52ac49fc5ba04e8a008fdf8915370d672d1bb68bf285f` |
| `112-block3-lint.log` | `505c095341fbf24b948e8af84eef0aa0274fa0de8470ce73346cd5584b367c49` |

Criterios: AC03 y AC04 acreditados según la tabla; AC01 completa su parte de preimportación y fuentes; AC02 completa la coexistencia de aplicaciones activas y apagadas en el plano de telemetría (la concurrencia de recursos sigue en 6.1); AC21 solo en el camino apagado sin política. Limitaciones: transporte nativo sintético, que no acredita un token real, la conectividad TLS ni la aceptación del backend de Logfire; la redacción de recurso cubre spans, no registros OTel. La interpretación de `deployment.environment.name` quedó confirmada por el propietario.

**Decisión del propietario (2026-12-08).** Se acepta `deployment.environment.name` como sustituto oficial de `deployment.environment` en la lista de claves de recurso documentadas de T2. Solo se actualizó la referencia documental de `design.md` (T2, *Recursos y salida*); el código y las pruebas, que ya admitían ambas claves, no cambian.

## Bloque 4 · Snapshot, procedencia y economía (tareas 4.1–4.4; A3, A5, O01, AC05–AC09, AC12, AC18)

2026-12-08 UTC, proyecto `verify-s13r-impl-1207a`, H3 previo vigente (`h3-*.log` PASS), `env -i`, `--env-file /dev/null`, `--pull never`, `--no-deps`, `flock` sobre `HEAVY_LOCK`, guardia EXT4 en 0 antes y después de cada ejecución y PostgreSQL efímero `api-db` propio, healthy y sin puertos publicados. Sin suites completas ni llamadas facturables: el SDK de OpenAI real usa `httpx.MockTransport`, Anthropic usa un fake aislado del adaptador y Redis se sustituye por fakes. Reloj fijado con `lifecycle.utc_today` (2026-12-08 vigente; 2026-12-11 y 2027-01-14 para las retiradas). HEAD y árbol siguen en `b027dd6`.

**Implementación previa a la auditoría R1.** En esta ejecución se reutilizaron T3 (resolución única y `SelectionTarget`), T21 (procedencia y acierto utilizable), T5 (`BoundBasis` y guardia de saldo), T6 (`AttemptObserver`, búsquedas y cancelación), T4/T18 (`allow_fallback`, `sdk_retries`, `correction_limit`) y T20. Se añadieron pruebas en `tests/test_graph_preflight_s13.py` y `tests/test_adaptive_integration.py` (Ruff `--fix` limitado al orden de imports de esos dos archivos). El apartado R1 documenta el defecto de persistencia que quedó sin detectar.

**Pruebas nuevas.**
- 4.1 (`test_adaptive_integration.py`, `test_graph_preflight_s13.py`): override del primario sin `GENERATION_MODEL`; override cambiado entre los dos intentos; precedencia de `GENERATION_MODEL` sin efecto de `AGENT_MODEL` en el destino; contador de lecturas de overrides en pipeline (fallo y acierto), sesiones y `from-transcript` (fallo y replay); cambio de override entre dos solicitudes; Redis bloqueado en overrides, namespace (`retrieval_toggles`), exacta e idempotencia, con y sin entrada (12 casos, `timeout` controlado antes de 1,5 s con plazo de 0,5 s); replay tras la retirada con la misma clave y namespace; exacta con origen retirado, incompatible o incompleto que vuelve al flujo y reescribe con procedencia comprobada; destino LangGraph retirado por reloj; acierto RAG con primario retirado y fallback vigente, con opción incompatible (`temperature` en GPT-5) y utilizable; fallbacks con opciones incompatibles, snapshot reportado retirado y fallback ajeno sin alterar el namespace; aciertos válidos y RAG independiente de un destino de selección no utilizable; solicitud RAG no rechazada; destino retirado o sin tarifa tras enrutar al motor; coherencia de identidad en namespace, preflight, payload, procedencia y evento terminal.
- 4.2 (`test_graph_preflight_s13.py`, frontera del SDK): fórmula de T5 sobre los mensajes realmente enviados (ASCII, acentos, CJK y emoji), vacío y máximos de 6.000 caracteres de 4 bytes (`correction_tokens = 48019`), rechazo más allá y de roles o campos no admitidos; base solo para `openai/gpt-4o-mini`; tarifa por millón; techo exactamente en `B1+B2max+2L` (envía) y un token menos (rechaza sin petición); correctivo completo truncado a 6.000 caracteres con la instrucción final intacta y `max_completion_tokens=4000`; caso de saldo RG; uso final por encima del techo; sin base, cero llamadas de selección y de conteo externo y RAG atendido; respuesta vacía con y sin `usage`; salida inválida medida; error de transporte; acierto local; cancelación tras recibir `usage` en la salida real de `configure_logging("production", …)`.
- 4.3: error transitorio con una sola petición sin reintento ni fallback; los demás recorridos conservan reintentos y fallback; `sdk_retries` llega por llamada a ambos adaptadores; observación del adaptador de Anthropic con fake aislado (la selección de producción con Anthropic sigue sin base); GG de `correction_limit=None` y de que router y crítico no lo activan.

**Caso de saldo RG (T5).** Se calibra `B1` con los mensajes reales y se fija `K = 2·B1 + 48019 + 2·4000 + 1000`, que admite el primer envío con margen frente a la variación de `B1`. El SDK devuelve `prompt_tokens = K − 4100` y `completion_tokens = 80` (salida dentro del límite), así que `U1 = K − 4020` y `K − (B2 + L) < U1 ≤ K`, con entrada observada superior a `B1`. Se captura el correctivo construido (`[2, 4]` mensajes, con el asistente `not json`) antes de decidir y se observan cero peticiones del segundo intento; el uso observado queda en `usage_by_stage`.

**RED retrospectivo.** Sonda equivalente contra el árbol de `b027dd6` en `.verification/s13r-block1-baseline/` con el override `compose.baseline.yml`: `tests/test_s13r_block4_red.py`, SHA-256 `9e46ad1495754ada22d7b9e5022e5061c4c42100c49e37d33d3805d41e5f53d8`. Usa los mismos estímulos sin símbolos nuevos y compone el motor como `dependencies.get_graph_engine` de la base (modelo y tarifa de selección fijados desde la configuración estática). Únicas adaptaciones: la idempotencia bloqueada es `get` (la base no tiene `get_adaptive`), la entrada exacta de la base no tiene procedencia (los casos de origen solo representables por `executed_model`) y el error de transporte anula la espera de reintentos del SDK. `118-block4-red-baseline.log`: **35 fallidas y 14 aprobadas**, código esperado 1.

| Aserción | Clase | Base `b027dd6` | Actual |
|---|---|---|---|
| Override del primario sin `GENERATION_MODEL` es el destino | RED/GREEN | se usa el estático `gpt-4.1`: `graph_budget_unknown_price` | `gpt-4o-mini` en el payload, resultado y procedencia |
| Override cambiado entre intentos | RED/GREEN | igual causa (override ignorado) | dos intentos con `gpt-4o-mini`, una lectura |
| Coherencia de identidad namespace/preflight/payload/procedencia/registro | RED/GREEN | modelo estático, fallo de tarifa | mismo destino en todos |
| `GENERATION_MODEL` precede; `AGENT_MODEL` sin efecto | GREEN/GREEN | `gpt-4o-mini` | `gpt-4o-mini` |
| Destino retirado tras enrutar: error saneado propio antes del grafo | RED/GREEN (tipo de error) y GREEN/GREEN (cero peticiones) | `provider_503` del wrapper, cero peticiones | `graph_selection_target_unusable`, cero peticiones |
| Sin tarifa tras enrutar | GREEN/GREEN | `graph_budget_unknown_price`, cero peticiones | igual |
| Techo un token por debajo de `B1+B2max+2L` | RED/GREEN | 1 petición (heurística de caracteres) | 0 peticiones |
| Techo exacto | GREEN/GREEN | 1 petición | 1 petición |
| Correctivo de 6.000 caracteres con instrucción final | RED/GREEN | usuario de 40.093 caracteres | 6.000 |
| Saldo: correctivo no enviado | RED/GREEN | se envía el segundo intento (`graph_selection_invalid_output`) | `graph_budget_limit_exceeded`, 1 petición |
| Uso final por encima del techo: error saneado, uso conservado e idempotencia vacía en una solicitud | GREEN/GREEN | sí | sí. La persistencia y la reutilización de completions se acreditan en R1. |
| Sin base (`gpt-4o` con tarifa): cero selección | RED/GREEN | envía y completa | `graph_budget_unknown_bound`, 0 peticiones, sin conteo externo |
| RAG atendido sin base de selección | GREEN/GREEN | sí | sí |
| Respuesta vacía con `usage` conserva el consumo; sin `usage`, desconocido | RED/GREEN | etapa de selección ausente | medido / `unknown_calls=1`, coste `None` |
| Salida inválida dos veces medida | GREEN/GREEN | 2 llamadas, 400/60 | igual |
| Error de transporte: una petición, desconocido | RED/GREEN | 3 peticiones (reintentos del SDK) | 1, coste `None` |
| Acierto local no enviado ni costeado | RED/GREEN | contado como llamada | `calls=0`, `local_hits=1`, `historical_tokens=180` |
| Cancelación tras `usage` en el logger de producción: un terminal con consumo y búsquedas | RED/GREEN | `estimate_strategy_cancelled` sin `usage_by_stage` | un terminal con selección 100/80, subtotal y `retrieval` |
| Error transitorio sin reintento ni fallback | RED/GREEN | `gpt-4o-mini` ×3 y fallback `gpt-4o` | una petición |
| Otros recorridos con reintento y fallback | GREEN/GREEN | sí | sí |
| `sdk_retries` por llamada | RED/GREEN | `TypeError` (parámetro ausente) | 0 por llamada, 2 por defecto, en ambos adaptadores |
| Una resolución en pipeline (fallo y acierto) y sesiones | GREEN/GREEN | 1 por solicitud | 1 por solicitud |
| Una resolución en `from-transcript` | RED/GREEN | 0 (overrides ignorados) | 1, también en replay |
| Cambio de override entre solicitudes | RED/GREEN | modelo estático | aplica a la siguiente solicitud |
| Redis bloqueado en pipeline (overrides, namespace, exacta; con y sin entrada) | RED/GREEN | sin plazo: corta la espera externa de 3 s | `timeout` < 1,5 s |
| Redis bloqueado en `from-transcript` (namespace e idempotencia) | RED/GREEN | sin plazo | `timeout` |
| Redis bloqueado en overrides de `from-transcript` | RED/GREEN | no lee overrides y completa | `timeout` |
| Replay tras la retirada con la misma clave y namespace | RED/GREEN | servido | error saneado, sin clasificar, generar ni reescribir |
| Exacta con origen incompleto vuelve al flujo | RED/GREEN | servida | ausencia; nueva entrada con procedencia |
| Exacta con `executed_model` retirado vuelve al flujo | GREEN/GREEN | ausencia | ausencia |
| Destino LangGraph retirado por reloj | RED/GREEN | ausencia y nueva clasificación | rechazo sin clasificar ni escribir |
| Acierto RAG con primario retirado / opción incompatible | RED/GREEN | servido | `rag_generation_target_unusable` sin efectos |
| Acierto RAG utilizable | GREEN/GREEN | servido | servido |
| Fallback ajeno sembrado | RED/GREEN | servido | ausencia, namespace intacto |
| Snapshot reportado retirado | GREEN/GREEN | ausencia | ausencia, namespace intacto |
| Aciertos válidos; RAG independiente del destino de selección | GREEN/GREEN | servidos | servidos |
| Solicitud RAG no rechazada con selección no utilizable | GREEN/GREEN | sí | sí |

Los GREEN/GREEN se justifican porque la base cumplía la misma aserción con el mismo estímulo y porque, en la misma ejecución, los controles positivos (peticiones observadas por el transporte simulado y aciertos servidos) muestran que el estímulo alcanza la frontera. Sin equivalente en la base, solo GREEN: fallback con opciones incompatibles y origen con opciones incompatibles (la entrada de la base no registra opciones), observación del adaptador de Anthropic (no existe observador) y pruebas unitarias de `BoundBasis`/`SelectionTarget`. Su defecto observable en la base queda cubierto por las filas de techo, correctivo y saldo.

**GREEN.** `125-block4-green-final.log`: `tests/test_graph_preflight_s13.py` y `tests/test_adaptive_integration.py`, **166 aprobadas, 0 fallidas**, código 0, tras el Ruff. `120-block4-regression.log` (GG 4.3/4.4): `test_resilient_generation.py`, `test_router_provider_payload.py`, `test_model_lifecycle.py`, `test_complexity_router.py`, `test_critic_contract.py`, `test_critic_service.py`, `test_structured.py`, `test_graph_s13.py`, `test_observability_s13.py`, `test_logging.py`, `test_llm_compat_s11.py`, `test_judge_compat_s11.py` y `test_runtime_config.py`: **308 aprobadas**, código 0. `121-block4-store-identity.log`: `test_store_omitted_and_explicit_and_output_limits_are_part_of_the_completion_identity` PASSED. Los fallos de depuración de las pruebas nuevas se conservan como diagnóstico, no como RED: `113` (namespace que legítimamente incluye `AGENT_MODEL`; la aserción pasó a comparar el destino), `114` (aserciones de identidad, calibración del saldo, tarifa ausente del fixture y argumento duplicado), `116` (procedencia almacenada como dict y ausencia que sí completa el flujo). `122-block4-lint.log` encontró tres I001; `123` los corrigió y `124-block4-lint-final.log` pasó Ruff, código 0. Las pruebas comprueban coste desconocido como `None` y la ausencia de contenido del transcript en la salida del logger.

| Evidencia | SHA-256 |
|---|---|
| `113-block4-preflight-first.log` | `3fdf8b3af27b2a2d351399fd66d8105de2881523c6c53b646ed522bf259da209` |
| `114-block4-preflight-second.log` | `a90eddee6a8d17d4bb8770d7d44ce2ebc988193dc21fab1d49dfb8d200b268d6` |
| `115-block4-preflight-third.log` | `d914ffe506b8f9cae41b03d8999db329a07604617f06ee116b6446d3150b5648` |
| `116-block4-adaptive-first.log` | `2e58c3b839d09822b8768c3e6fd7be0941b7365d27ce7952bb243e4786290b25` |
| `117-block4-adaptive-second.log` | `bf50f0509dae324ff6df5fd21b88dd5ea99b4b17c3a3281180c05017990f1ff7` |
| `118-block4-red-baseline.log` | `dc76b95b67cd884490332d5cf6342d1288015c03be0d5098a24048c7da272aa7` |
| `119-block4-green.log` | `b8823f9a586918f871aca964de1147af4e38ad7f42e41c6b1e0243cedc6c12c6` |
| `120-block4-regression.log` | `bb2813383e40b3946d5b0f2964b922347d60021d689b7729b714d6c6e8b0133a` |
| `121-block4-store-identity.log` | `1cc8d46991e3dc95c5a99aee0dfc629993e9327b3a71a1a96536d8e24e6ec50b` |
| `122-block4-lint.log` | `2fd567b0973db394244e532d3f491d7691d38f6532fb7fe90865a3e7d0399d9c` |
| `123-block4-lint-fix.log` | `7846d5c3c3e3f75503ab8cfdfe24757c47777972bb01c4d670e279342fbb32b6` |
| `124-block4-lint-final.log` | `d7e229cb1a14fa4f94fdb0912c6b14b9cf422f7d31203cbce1fb9b704a81f68d` |
| `125-block4-green-final.log` | `ae22a37b840fe8ccc35a094ac7a0cc87e36b38f586ad9b88e556fba4f814e22f` |

Criterios: AC05–AC08 acreditados según la tabla; AC09 en su parte de consumo observado conservado ante fallo y cancelación (la frontera de escrituras exteriores sigue en 5.1); AC12 completa la procedencia por destino y origen; AC18 en la prueba de identidad de completions (`121`). Los campos seguros del logger corresponden a AC09 y AC21. Limitaciones: fakes y transporte simulado sin valor semántico; la base de OpenAI es una estimación conservadora documentada que no garantiza el framing del servidor; Anthropic no tiene base y su selección sigue cerrada. Observación: con fecha real a partir del 2026-12-11 (retirada de `gpt-5`), las pruebas existentes de otros bloques que usan `gpt-5` sin fijar el reloj pueden cambiar de resultado; las nuevas fijan el reloj. Queda para la verificación integrada de 8.1.

### R1 · Completions rechazadas por presupuesto (AC05, tareas 4.2 y 4.4)

La comprobación anterior de una sola solicitud observaba el rechazo, el consumo y la idempotencia vacía. El wrapper ya había escrito la completion válida para el esquema cuando la guardia detectaba el exceso.

- **RED sobre la candidata auditada.** Con el mismo almacén de completions y el mismo payload, en los tres casos la primera solicitud devuelve `graph_budget_limit_exceeded` y conserva el consumo observado. La segunda sirve la completion desde caché, con cero llamadas de selección y 5.000.080 tokens históricos. Los casos aíslan el exceso de coste, el exceso de tokens y la reutilización de una entrada sembrada con la clave anterior.
- **GREEN con la corrección.** La selección comprueba el coste y los tokens acumulados a partir del uso observado antes de autorizar la escritura. La clave de esta selección incorpora un ámbito versionado. Las entradas anteriores carecen de una decisión económica acreditada, quedan fuera de esa búsqueda y caducan por TTL. En cada caso las dos solicitudes envían el mismo payload al SDK simulado, ambas devuelven el rechazo saneado con el uso observado y el almacén conserva únicamente la semilla cuando se siembra.
- **GREEN/GREEN de siete controles.** Se preservan el acierto legítimo de selección con cero envíos y tokens históricos por separado, el bloqueo del correctivo por saldo, el consumo observado tras cancelación y los reintentos, fallback, clave histórica y aceptación de completions de los demás recorridos cubiertos.

2026-12-08 UTC. Proyecto aislado `verify-s13r-r1-1208`, imagen local, `env -i`, configuración de Docker vacía, `--env-file /dev/null`, dotenv de Python enmascarado, red interna `offline`, `--pull never` y `--no-deps`. Se verificaron las huellas y los tres PASS previos de H3 con el Compose y el arnés H3 intactos. Se usó el `HEAVY_LOCK` compartido y EXT4 se mantuvo en 0 antes y después. El SDK usó `httpx.MockTransport` y la caché un almacén en memoria. La ejecución se limitó a pruebas dirigidas y Ruff de los tres archivos de Python.

| Evidencia en `.verification/evidence/verify-s13r-r1-1208/` | Resultado | SHA-256 |
|---|---|---|
| `red.log` | 3 fallos esperados en la segunda solicitud y 7 controles aprobados, código 1. | `f9c0a50634f9c40da3295f7a3d74da573d885a3d5fb30a3720c8ab56dd4a55cb` |
| `green.log` | 10 aprobadas, código 0. | `37942d0e43a1b4128ff7bc26a1570e1c27680f4085b9a019736f405dbd707b60` |
| `lint.log` | Ruff dirigido aprobado tras ajustar una línea, código 0. | `e49dfe64b7d6237bfeec7f0b152a3c2a55f01f6db6c88cd60ec4b2013534d98a` |
| `clean.log` | Inventario final de 0 contenedores, 0 redes y 0 volúmenes del proyecto, código 0. | `f4ce59f8294c3416a4bff9a4ac722bb51243c0f5ca7b589003c27706d2cfacd6` |

### R2 · Snapshot y procedencia (H2 y H3 de la auditoría, AC08 y AC12)

- **H2.** Se fija la configuración efectiva de recuperación y calidad dentro del plazo absoluto. El namespace, las búsquedas y el gate de LangGraph y el recorrido RAG leen la misma copia. Las dos pruebas concurrentes suspenden la primera petición en la lectura de la exacta, con la clave ya calculada, y cambian los overrides antes de ejecutar la segunda. En RED ambas búsquedas usan los valores nuevos. En GREEN cada petición usa su modo, reranking y parámetros de calidad, las claves difieren y se registra una sola lectura de overrides de recuperación por petición. Las pruebas dirigidas de plazo cubren las lecturas bloqueadas en pipeline y `from-transcript`.
- **H3.** Ambos almacenes guardan el uso de la respuesta final junto a su procedencia. Se distingue entre uso medido, uso desconocido con valores nulos y acierto local con tokens históricos y coste de solicitud cero. Se comprueba también la generación RAG con fallback y snapshot reportado. Una entrada interpretable sin uso se sirve indebidamente en RED. En GREEN, con destino vigente y la misma clave, la exacta descarta el acierto y regenera, e idempotencia devuelve `adaptive_replay_unusable` con el mensaje saneado y sin clasificación, selección ni reescritura. Las pruebas de regresión cubren el rechazo prioritario de un destino inutilizable, la ausencia ante una entrada corrupta y la separación de `s13-v1` y `s13-v2`.

2026-12-08 UTC. Proyecto propio `verify-s13r-r2-1208`, imagen local, entorno limpio, `--env-file /dev/null`, dotenv enmascarado, `--pull never`, `--no-deps` y red `offline` interna. Se verificaron las huellas y los tres PASS de H3 de 0.2 con el Compose y el arnés H3 intactos. Se usó el `HEAVY_LOCK` compartido y EXT4 registró 0 al inicio y al final de cada ejecución. Los proveedores, retrieval y overrides se simularon y los almacenes de prueba usaron memoria. RED se repitió con dos montajes de solo lectura que revertían el fijado de recuperación y la escritura y exigencia de uso. GREEN incluyó la regresión dirigida de R1, del camino apagado y de los límites de capas. La ejecución se limitó a pruebas dirigidas, sin llamadas facturables.

| Evidencia en `.verification/evidence/verify-s13r-r2-1208/` | Resultado | SHA-256 |
|---|---|---|
| `red-final.log` | 8 fallos por los defectos de H2 y H3, código 1. | `9784a65f30db357c98719f96e7f6b693b95cf03b95c70209a33b9b2645b992be` |
| `green-final.log` | 59 aprobadas, incluidas las 8 de R2, código 0. | `138750309b97e057aa187b001269d2912ca59b86e85f6e021674eefd663d9168` |
| `lint-final.log` | Ruff aprobado en los siete archivos Python editados, código 0. | `de9a0ffa414fd94e5b23cff2d660b3614ae42be9fdc8896a9e4e34bcedc8a679` |
| `clean.log` | 0 contenedores, 0 redes y 0 volúmenes del proyecto, código 0. | `6b6d39ccffb396c6b34a17a4bd5a42b079c636e684f7e30032c2e9294f2a653d` |

### R3 · Consumo del juez con fallback (H4 de la auditoría, AC09 y AC20, tareas 7.1 y 7.2)

El juez del grafo usaba un único `AttemptObserver` por invocación. Cuando el primario fallaba de forma transitoria y el adaptador pasaba al fallback, el segundo `sending` reiniciaba el intento. Así se perdían el envío del primario y su estado de consumo.

- **RED sobre la candidata.** Se usó el SDK real de OpenAI con `httpx.MockTransport` y el juez configurado con `gpt-4o-mini`, fallback a `gpt-4o`, tarifas sintéticas distintas y `llm_retries=0`. El primario devuelve HTTP 500 y el fallback responde. El transporte registra los dos envíos, pero el span y la etapa `validation` declaran uno solo. Si el fallback mide el consumo, el estado es `known`, `measured=true` y el coste del fallback figura como total, aunque el primario se envió sin consumo conocido. Si el fallback no mide, el estado `unknown` también declara un solo envío.
- **GREEN con la corrección.** `AttemptObserver` guarda en `previous` cada intento anterior antes de reiniciar el intento en curso, y `records()` devuelve todos los envíos del adaptador. Sin envío, por ejemplo con un acierto local, devuelve una lista vacía. `JudgeUsage.observing` agrega cada registro y valora cada uno con su modelo. La invocación sigue contando una vez (`calls=1`) y `attempts_sent=2`. El caso parcial informa `partial`, 1 desconocido, los tokens y el subtotal del fallback como `judge_cost_observed_usd`/`known_subtotal_usd`, con `cost_usd=None` y `measured=false`. El caso desconocido informa `unknown`, 2 desconocidos, cero tokens y ningún coste. Los campos del intento en curso no cambian, de modo que la selección (un envío, sin fallback por T4) y su política de caché de R1 se mantienen intactas.
- **GREEN/GREEN.** Control con un solo envío medido del primario (`known`, coste del juez). Regresión dirigida de los atributos de T15, del juez fallido antes y después de medir, de selección, preflight y R1, de R2, del camino apagado y de los límites de capas. El juez del Agent Loop manual conserva la política histórica de D2, con el registrador por etapa, sin `JudgeUsage` y sin observador activo. Se comprobó con sus pruebas dirigidas y con la compatibilidad S11 del juez.

2026-12-08 UTC. Proyecto propio `verify-s13r-r3-1208`, imagen local `462cd0d31799`, `env -i`, configuración de Docker vacía, `--env-file /dev/null`, dotenv enmascarado, `--pull never`, `--no-deps`, `TEST_DATABASE_URL` vacío y red `offline` interna. Se verificaron las huellas y los tres PASS de H3 de 0.2 con el Compose y el arnés H3 intactos. Se usó `flock` sobre el `HEAVY_LOCK` compartido y EXT4 registró 0 al inicio y al final de cada ejecución. Solo pruebas dirigidas y Ruff de los tres archivos editados. Sin suites completas, llamadas facturables ni commits. Un primer Ruff (`lint-initial.log`) detectó solo el orden de imports de la prueba y quedó corregido.

| Evidencia en `.verification/evidence/verify-s13r-r3-1208/` | Resultado | SHA-256 |
|---|---|---|
| `red.log` | 2 fallos esperados (`fallback-partial`, `fallback-unknown`: `attempts_sent` 1 frente a 2) y 1 control aprobado, código 1. | `4e04859b47179cdc42954972e39cbf9b4d6fd1a5a4179d06d78654e3307e405e` |
| `green.log` | 94 aprobadas (R3, T15, selección, preflight, R1, R2, apagado y capas), código 0. | `5dfc116e496a5eba1710174f660a0d35eb8ab25393fccf4d9a742fa47257e394` |
| `manual-judge.log` | 11 aprobadas del juez manual y de la compatibilidad S11 del juez, código 0. | `beb3b26514c38a283918bdb7323a76f9a5c7cd54141c0e090b1b44933c0cb9a0` |
| `lint-initial.log` | Orden de imports de la prueba nueva, código 1 (diagnóstico). | `d222179bd6f9edcb0d0458250914e959bb10a156129e971c751d0be515c4e418` |
| `lint.log` | Ruff aprobado en los tres archivos editados, código 0. | `52301f75061cdb3e44848d310234cf05ab42699d2dfcd6737f6adf1129a2b3df` |
| `clean.log` | 0 contenedores, 0 redes y 0 volúmenes del proyecto, código 0. | `356841a18c78c71fd9761a4fa05ad8bc8798a583f0a30912c3f4cf80fba0ff21` |

Límites: con el adaptador real, un primario que falla de forma transitoria no devuelve consumo. Un fallo medido seguido de fallback no se puede reproducir por transporte. El estado `known` con dos envíos depende de la misma agregación, pero no se acreditó por separado. Los reintentos internos del SDK siguen sin observarse uno a uno, como antes; el juez del grafo los conserva con la configuración histórica. La verificación integrada de la candidata con R3 queda en 8.1.

### R4 · Orden de cierre y prueba conjunta de checkpoint (H5 y H6 de la auditoría, AC15 y AC17, tareas 6.1 y 6.2)

- **H5 · RED sobre la candidata.** El `lifespan` cerraba siempre el checkpoint primero y después historial y motor de retrieval/ingesta. En producción el checkpoint se adquiere al arrancar y el historial y el motor crean su pool de forma perezosa en la primera solicitud, de modo que el orden contradecía el requisito de cierre inverso a la adquisición. La prueba nueva `test_s13r_h5_close_order_follows_the_effective_acquisition` crea ambos pools por sus rutas de producción (`get_history()._sessions()` y `create_engine_from_settings()`) dentro del `lifespan`, en los dos órdenes posibles. Se observan los cierres con el reloj aislado del bloque 6. En RED ambos casos registran `checkpoint` en primer lugar.
- **H5 · GREEN con la corrección.** `cleanup.acquisition_mark()` emite una marca monotónica de proceso. La toman el motor global al crearse, `EstimationHistory` al crear su pool y el `lifespan` cuando `open_graph_resources` devuelve el checkpoint. `detach_engine_with_mark()` retira el motor y su marca bajo el mismo cerrojo de propietarios, y `release_process_resources` devuelve cada cierre con su marca. `reverse_acquisition` ordena de mayor a menor marca; un recurso sin pool adquirido se cierra al final y los empates conservan el orden. Se mantienen sin cambios el supervisor `Cleanup` con el plazo absoluto de 9 s y sus cuotas, la prioridad de la cancelación (V03), la propiedad de los cierres pendientes, el cerrojo de la última salida y la separación de generaciones. En GREEN el orden es el inverso de la adquisición, todos los cierres quedan confirmados y el checkpoint, último, recibe la mitad del saldo (4,5 s).
- **H5 · GREEN/GREEN.** Las pruebas existentes de limpieza (salida excepcional, cierre fallido, bloqueado o sin saldo, cancelación prioritaria, adquisición parcial y AC21), coexistencia, alta durante el cierre, `test_graph_postgres_s13.py` y `test_history_postgres.py` se ejecutaron en PostgreSQL efímero propio. También se ejecutaron `test_layer_dependencies.py` sin excepciones nuevas e historial SQLite. En el arnés esos recursos existen antes del `lifespan`, por lo que su orden histórico no cambia.
- **H6 · Prueba conjunta completada.** Se reutiliza y amplía `test_checkpoint_failure_after_selection_keeps_usage_and_writes_no_business_caches`. Ya no llama a `pipe.run` con un `strategy_terminal` manual. Recorre `POST /api/v1/estimate` en ASGI con el pipeline del grafo y un `EstimationHistory` real sobre SQLite en memoria con la tabla creada. El terminal lo abre la ruta. El mismo fallo de checkpoint posterior a la selección incluye un canario en el mensaje. En una sola ejecución se comprueban el 502 `Adaptive estimation failed` y la ausencia de escrituras en las cachés exacta y semántica y en idempotencia. `history.save` no se espera y `select count(*) from estimations` devuelve 0. El logger de producción (`configure_logging("production")`, JSON por stderr) emite un único `estimate_strategy_failed` con el consumo de selección observado. Ni el canario ni el transcript aparecen en la respuesta ni en la salida.
- **H6 · Clasificación.** GREEN/GREEN. La prueba completada pasa sobre la candidata sin cambios de producción: H6 era una carencia de cobertura y no un defecto funcional. No hay RED aplicable.

2026-12-08 UTC. Proyecto propio `verify-s13r-r4-1208`, imagen local `462cd0d31799`, `env -i`, configuración de Docker vacía, `--env-file /dev/null`, `--pull never`, `--no-deps` y red `offline` interna. Las pruebas sin PostgreSQL usaron `TEST_DATABASE_URL` vacío. Las de PostgreSQL usaron un `api-db` propio del proyecto, healthy y sin puertos publicados (`db-up.log`). Se verificaron los tres PASS de H3 de 0.2 con el Compose y el arnés H3 intactos. Se usó `flock` sobre el `HEAVY_LOCK` compartido y EXT4 registró 0 al inicio y al final de cada ejecución. Solo pruebas dirigidas y Ruff de los archivos editados. Sin suites completas, llamadas facturables ni commits. El RED de H5 se registró con una versión previa de la prueba que solo difería en la aserción final de cuotas. Falló en la aserción de orden, que no cambió. Un primer GREEN, sobrescrito por `h5-green.log`, mostró el orden ya corregido y una aserción de cuota mal planteada: el `close()` del historial no recibe cuota. Se sustituyó por la cuota del checkpoint.

Archivos: `app/foundation/persistence/cleanup.py`, `app/foundation/persistence/database.py`, `app/domain/history.py`, `app/dependencies.py`, `app/main.py`, `tests/test_cleanup_s13_remediation.py` y `tests/test_adaptive_integration.py`.

| Evidencia en `.verification/evidence/verify-s13r-r4-1208/` | Resultado | SHA-256 |
|---|---|---|
| `h5-red.log` | 2 fallos esperados (`checkpoint` cerrado en primer lugar en ambos órdenes de adquisición), código 1. | `0bdcbe11d517b7f19e59ae2cb9d14a16707682e33adf61e5a7d85b2940001eec` |
| `h5-green.log` | 55 aprobadas y 3 omitidas por requerir PostgreSQL (limpieza, capas, historial e ingesta), código 0. | `b177f1a3be4b0d274c830ec6f4728bf1c1f220962a274e38655b262d396b10bc` |
| `db-up.log` | `api-db` propio healthy, sin puertos publicados, EXT4 en 0. | `73a0c474a65ffa3c422bb5f6a639e5d7ddc5edbfc242ca169f6def18eca11d61` |
| `h5-green-postgres.log` | 30 aprobadas con PostgreSQL efímero (limpieza completa, `test_graph_postgres_s13.py` y `test_history_postgres.py`), código 0. | `04c5f718ec53edc47569eee585c44eee3bc5896708a9ea59cb618859d5312172` |
| `h6-first.log` | Prueba conjunta completada: 1 aprobada sobre la candidata, código 0 (GREEN/GREEN). | `3be1527db963b8a5cba9431eb61c1e4b89777f554cc17dfcd3e233e3a6a90c7e` |
| `r4-lint-initial.log` | E501 en el docstring nuevo, código 1 (diagnóstico). | `27c17f2d203cb386dd4c1dc340117f706f16b3be75dc58da681a51387fff457e` |
| `r4-lint.log` | Ruff aprobado en los siete archivos editados, código 0. | `c3e7b1994762f802388d7472c379c74992035c9b9455d68db84388618dbd3709` |
| `r4-green.log` | 201 aprobadas con PostgreSQL efímero (limpieza, `graph_postgres`, capas, `test_adaptive_integration.py`, historial y cancelación), código 0. | `28fc098e18f545edf6e988423808cdd7c614db5743279a43567ee322dd758f38` |
| `clean.log` | 0 contenedores, 0 redes y 0 volúmenes del proyecto, EXT4 en 0, código 0. | `ad8868873dde79dddd7a69618756ac59cd821bebbd86c4a393bb08a684777489` |

Límites: la marca de adquisición registra la creación del pool de SQLAlchemy, no la primera conexión física, que sigue siendo perezosa. El orden se acredita con reloj aislado y cierres observados, no con la duración de un cierre real. El historial SQL de H6 es SQLite en memoria sobre el `EstimationHistory` real. La ruta SSE comparte el mismo `ensure_connected`/`history.save` y no se repitió. La verificación integrada completa de la candidata con R4 queda fuera de este alcance.

**Comprobación final de D1.** D1 exige `resource_cleanup_confirmed` solo con LangGraph activo y conserva en ambos modos `resource_cleanup_unconfirmed` y las garantías de limpieza. R4 no toca `Cleanup` ni la construcción `Cleanup(log_confirmed=settings.langgraph_orchestration_enabled)` del `lifespan`. Solo reordena la lista de cierres que recibe. Con el motor apagado no hay checkpoint ni marca suya, y la lista conserva historial y retrieval. Se repitieron las pruebas dirigidas existentes en el mismo proyecto y con los mismos controles: H3 en PASS, `HEAVY_LOCK`, EXT4 en 0, red `offline` y `TEST_DATABASE_URL` vacío. Las 13 aprobaron:

- `test_s13r_ac21_confirmed_close_is_logged_only_with_the_engine_active`: apagado, sin eventos; activo, `closed` en los tres recursos;
- `test_s13r_ac21_engine_off_still_logs_an_unconfirmed_close`: apagado, `failed` saneado y el resto de cierres intentados;
- las garantías de 6.1: salida excepcional, cierre fallido, bloqueado o sin saldo, prioridad de la cancelación y adquisición parcial;
- las dos de H5.

Resultado: D1 se mantiene y no hay regresión. No se modificó código.

| Evidencia en `.verification/evidence/verify-s13r-r4-1208/` | Resultado | SHA-256 |
|---|---|---|
| `d1-check.log` | 13 aprobadas, 6 deseleccionadas (las de PostgreSQL), código 0. | `f26d9fda9052759ebc9bef6b9051d21a3003fe8921c4e3f177b9e1854ac41356` |
| `d1-clean.log` | 0 contenedores, 0 redes y 0 volúmenes del proyecto, EXT4 en 0. | `404d18e1795fe2b82688e1536e61fecfefa0b5aef2f6c131de2cd7466846e1f4` |

## Bloque 5 · Cancelación y confirmación (tareas 5.1–5.2; A6, R07, O06, V05, G01, AC09, AC13, AC14, AC22)

2026-12-08 UTC, proyecto `verify-s13r-impl-1207a`, H3 previo vigente (`h3-*.log` PASS), `env -i`, `--env-file /dev/null`, `--pull never`, `--no-deps`, `flock` sobre `HEAVY_LOCK`, guardia EXT4 en 0 antes y después de cada ejecución y PostgreSQL efímero `api-db` propio, healthy y sin puertos publicados. Sin suites completas ni llamadas facturables: proveedor de selección, retrieval, Redis (fakeredis con servidor propio por caso) y SQL son fakes con barreras explícitas. HEAD y árbol siguen en `b027dd6`.

**Implementación (5.2).** No se confirmó ningún defecto de producción. T10 ya estaba implementado y se reutiliza sin cambios: `from-transcript` activo envuelve la corrutina interior (traducción a 502 dentro, `complete_while_connected` fuera del `except Exception`), el 499 del helper se conserva, el apagado mantiene la ruta histórica, `ensure_connected()` acota cada escritura exterior (`idempotency.set_adaptive`, `exact_cache.set`, `history.save`) y `strategy_terminal` emite un único terminal desde el propietario exterior con el registro de T6. Solo se añadió `estimador-cag/tests/test_cancellation_s13.py` (SHA-256 `fb27f4833c7d9d26358f4d846c24ff2754a6374a005bf1da9ddc38c4155d86fc`).

**Reutilizado.** Los ocho subcasos Go→Python de `TestS13CancellationThroughPython` (REST y SSE; selección, antes y después de `exact_cache.set` y durante `history.save`; lectura PostgreSQL y Redis independiente, barrera de envío, terminal único con consumo) en `30-go-python-independent-store.log` y `52-integration-unique-cache.log`, con el control de motor apagado de `Test(REST|SSE)CancellationThroughPython` sobre el fixture histórico en la misma corrida `52`. También las pruebas previas `test_cancellation_during_compression_exposes_the_logical_turn_commit_consistently` (`57`), `test_session_route_does_not_start_sql_history_after_disconnect_during_post_commit_compression` (`74`), `test_checkpoint_failure_after_selection_keeps_usage_and_writes_no_business_caches` (`83`) y los casos históricos `test_session_cancellation_commits_nothing`, `test_a_disconnect_during_classification_cancels_the_run_and_saves_nothing` y `test_stream_disconnect.py`.

**Pruebas nuevas (5.1).**
- `from-transcript` en ASGI real con motor activo (6 casos): `http.disconnect` con el proveedor de selección pendiente, con el retrieval pendiente y en las fronteras de `idempotency.set`: antes de iniciar la escritura, enviada sin confirmar, aplicada por el servidor tras la desconexión y confirmada antes de que la ruta responda. Se afirma 499 saneado, cancelación de la llamada pendiente, acto de envío de la selección, ausencia de envíos y operaciones Redis posteriores, estado efectivo de Redis por lectura independiente, un solo terminal `estimate_strategy_cancelled`, cero éxitos y, tras el retorno del conductor, el consumo de selección observado (1 llamada, 300 tokens de entrada) en el terminal.
- Prueba conjunta por recorrido de sesiones con motor activo (3 casos): tras el retorno del conductor con uso observado, desconexión durante `history.save` sin confirmar, confirmada por el servidor tras la desconexión y confirmada antes. Mismas aserciones de estado SQL por lectura directa, una sola llamada, terminal único con consumo y cero éxitos. REST y SSE quedan cubiertos por los subcasos Go→Python.
- Caracterización conversacional por frontera histórica (5 casos) con la consulta siguiente `GET /sessions/{id}?include_memory=true` y la cola interna de retirados: antes de `record_turn`; después, sin compresión, con SQL sin confirmar y confirmado; dentro del detector, y dentro del resumen con un ancla ya añadida. Se comprueban par y contador, metadatos, retirados, anclas, resumen y `last_turn` (publicado por `_observe_turn` antes del SQL y no publicado durante la compresión).
- Controles conectados: `history.save=None` frente a SQL confirmado (2 casos); agotamiento interno del plazo de compresión en un turno adaptativo con `compression_deadline_exceeded` y guardado con la conexión abierta; `from-transcript` apagado, que no observa la desconexión y conserva 200 e idempotencia.

**Ejecuciones.** `126-block5-green-first.log` (15/18) y `127-block5-green-second.log` (17/18) fallaron por el fixture: contador del caso de resumen, ajuste `AGENT_MAX_SECONDS` del arnés y guion del generador RAG; después, el ancla se comparaba con la descripción y no con el prompt renderizado. Se conservan como diagnóstico. `128-block5-green.log`: 18 passed, código 0. `131-block5-green-final.log` (archivo final, más `test_stream_disconnect.py` y las pruebas de desconexión, cancelación y checkpoint de `test_adaptive_integration.py`): **29 passed**, 113 deselected, código 0. `132-block5-lint.log`: Ruff sobre el archivo nuevo, `All checks passed!`, código 0.

**RED retrospectivo.** Copia byte idéntica del archivo final en el árbol de `b027dd6` (`.verification/s13r-block1-baseline/estimador-cag/tests/test_s13r_block5_red.py`, mismo SHA-256, sin adaptaciones) con el override `compose.baseline.yml`. `129-block5-red-baseline.log` (9 fallidas, 9 aprobadas) se descarta para clasificar: en el caso de retrieval la barrera retenía las cuatro búsquedas y excedía el plazo del arnés, un artefacto del estímulo. Corregido el estímulo para retener solo la primera búsqueda y registrar todas las observaciones antes de afirmar, `130-block5-red-baseline-observed.log` dio **9 fallidas y 9 aprobadas**, código esperado 1, todas por la causa de A6.

| Aserción | Clase | Base `b027dd6` | Actual |
|---|---|---|---|
| `from-transcript` activo: 499 saneado ante `http.disconnect` (6 casos) | RED/GREEN | 200 con la estimación | 499 `La solicitud se canceló.` |
| Llamada pendiente cancelada (proveedor, retrieval, escritura Redis) | RED/GREEN | no se cancela; la barrera vence | cancelada |
| Sin envío de selección tras desconectar en retrieval | RED/GREEN | 1 envío posterior | 0 |
| Redis: escritura no iniciada o sin confirmar ausente | RED/GREEN | clave escrita | ausente; `set` no enviado antes de la frontera |
| Redis: escritura confirmada antes o aplicada tras la desconexión se conserva | GREEN/GREEN | presente | presente |
| Sin operaciones Redis posteriores | GREEN/GREEN | ninguna (la base no cancela) | ninguna |
| Un terminal `estimate_strategy_cancelled` y cero éxitos (`from-transcript` y sesiones) | RED/GREEN | `estimate_strategy_completed` prematuro | un cancelado |
| Consumo de selección en el terminal tras el retorno del conductor | RED/GREEN (en el cancelado) | 300 tokens solo en el éxito prematuro | 1 llamada, 300 tokens en el cancelado |
| Sesiones con motor activo: 499, una llamada a `history.save`, filas SQL según la frontera, turno en memoria | GREEN/GREEN | igual | igual |
| Estado conversacional en las cinco fronteras históricas, consulta siguiente | GREEN/GREEN | igual | igual |
| `history.save=None` frente a SQL confirmado; plazo interno de compresión con guardado | GREEN/GREEN | igual | igual |
| `from-transcript` apagado sin 499 | GREEN/GREEN | 200 e idempotencia | igual |

Huellas SHA-256: `126` `f70b4528ed66b7ff2f1480c233d3ec2719757648308e67e98bfab0bc18916480`; `127` `f67cb26f1e6f4e6afeecbb5f019ac1f1f2bec1e5824b20eabad08d6c249ac324`; `128` `ab04704e47c82aa6a3fc5e809578514122f070bf6b7f1bbf938ec9bf74cbf700`; `129` `591a18ae25983749ab94d1ba7aa0da4819a926c9576d10910441940c06b24da6`; `130` `88a422b58fb210588d8c05aae3f40099ebfc8bc3701529d10182eb5bea40a570`; `131` `bfdafbf70da54957de032611d2eaeafcd323971ff223893937256e879e8f8431`; `132` `b1b4aad72b1e8460b6ce30ca889caffa8bc03a787c29bcaf40857f459b8859a8`.

Criterios: AC13 acreditado (disconnect, 499, liberación y ausencia de escritura no enviada); AC14 completa las fronteras de Redis, SQL, consulta siguiente y plazo interno; AC09 completa la escritura exterior, el estado y el terminal único con consumo observado en la misma prueba; AC22 en su parte de cancelación Go→Python y ASGI (regresión de la candidata 195 en 8.1). Limitaciones: las barreras simulan la aplicación en servidor tras la desconexión, pero no prueban atomicidad distribuida ni rollback SQL real. El evento terminal no acredita la entrega al socket. Los subcasos Go→Python reutilizan la evidencia anterior y no se volvieron a ejecutar en este bloque.

## Bloque 6 · Lifecycle y recursos (tareas 6.1–6.2; A7, R08, O05, N03, V03, V04, AC15–AC17, AC21 parcial)

2026-12-08 UTC. Proyecto `verify-s13r-impl-1207a`, arnés `verification/verify-s13-remediation.sh` (H3 `selftest`, `sentinels` y `topology` en PASS, `--env-file /dev/null`, `--pull never`, `HEAVY_LOCK`, `api-db` propio, healthy y sin puertos). La guardia EXT4 permaneció en 0 antes y después de cada ejecución. Sin suites completas.

**Inventario (6.1).**

| Símbolo | Consumidores actuales | Estado |
|---|---|---|
| `_graph_engine` | Ya no es global de `dependencies`. Solo atributo privado por instancia de `AdaptiveEstimationConductor` (`adaptive_estimation.py:480,893,915`), inyectado por `get_adaptive_conductor` desde `request.app.state.graph_runtime` (`dependencies.py:343`). Las pruebas lo fijan en su propio conductor (`test_graph_s13.py:299,458,464`, `test_graph_preflight_s13.py:182`, `integration_fixture.py:180,185`). | Propiedad por aplicación (T12). |
| `_checkpoint_resources` | Ninguno en `app/` ni en `tests/`. | Eliminado como fuente (T12). |
| `GraphRuntime` / `graph_runtime` | `main.py:88,95` (lifespan, alias `estimation_graph`), `dependencies.py:378-409`, `tests/_trace_probe.py:53`, `tests/_priv_probe.py:179`, `tests/integration_fixture.py:46,172,281-289` (runtime propio cerrado por su dueño). | Adaptado. |
| `_configured_export` | `observability.py:151,252,302`. | Propiedad de telemetría de proceso (T19, bloque 3); no gestiona pools. |
| `close_history` / `close_engine` | Definidos en `dependencies.py:129` y `database.py:46`; sin llamadas en `app/` ni en pruebas. El lifespan usa `acquire_process_resources`/`release_process_resources` y `detach_engine`. | Sin consumidores; no se retiran (fuera del alcance). |

**Implementación (6.2).** No se confirmó ningún defecto de producción. Se reutilizan sin cambios `GraphRuntime`, `Cleanup` (`app/foundation/persistence/cleanup.py`: plazo absoluto de 9 s desde la entrada, cuota `saldo/(pendientes+1)`, tarea supervisada, primera cancelación retenida, `_pending` como propietario de cierres no confirmados), el recuento de lifespans con desacoplamiento de historial y motor antes de esperar (T22) y el pool de 1–2 conexiones. Solo cambian pruebas: `tests/test_cleanup_s13_remediation.py` (SHA-256 `d2ff3d190442ad96c14b7e1b1ddf41e321f0ef8a02c9345398437b8c1210ed54`) y `tests/test_graph_postgres_s13.py` (`04a2e6e1318f55aa60d326c001b135374f5355a6d34fe49dd45cb684b3c2ba1c`).

**Pruebas nuevas o ampliadas.** Las de lifespan usan un reloj aislado instalado solo en `cleanup` (60× y saltos explícitos, con las esperas acotadas escaladas igual) y cierres sintéticos que registran inicio, cuota y desenlace; los bloqueados no cooperan con la cancelación.
- Salida excepcional con un cierre fallido: se intentan checkpoint, historial y retrieval/ingesta; propaga la excepción original y registra `failed` sin canario.
- Fallo de cierre en salida normal: continúan los restantes y solo se eleva `CleanupError` saneado, sin causa encadenada ni canario.
- Expiración de un cierre bloqueado: cuota del primer cierre 9/4, el historial agota 9/3 y retrieval empieza en ≈3 s; total ≤ 9 s; estados `closed/pending/closed`; la tarea `s13-close-history` queda en `_pending`. Una aplicación nueva obtiene otro historial; al liberar, el cierre pendiente cierra solo el antiguo y la nueva cierra el suyo al salir.
- Sin saldo: un primer cierre que consume más que el plazo deja historial y retrieval `not_started`.
- Cancelación original y adicional (dos cancelaciones durante el cierre bloqueado): prevalece la original; sin cancelación previa, la primera recibida prevalece sobre la excepción original; se intentan los cierres restantes y el pendiente queda retenido.
- Adquisición parcial en el lifespan (fallo de `setup()` y cancelación durante `pool.open`, con cancelación adicional): cuota 9/2 del cierre de la fábrica; la limpieza exterior hereda el saldo (historial a ≈4,5 s); prioridad y error original preservados.
- Coexistencia con `asyncio.Barrier(3)`: dos activas y activa/apagada; tras salir una, la superviviente conserva el mismo historial sin cerrarlo, el mismo motor y su pool. Alta durante el cierre bloqueado del último dueño: además de referencias separadas, el cierre anterior dispone solo su historial y su motor (pool reemplazado), y el historial y el motor nuevos quedan intactos.
- GG: dos ejecuciones con `asyncio.Barrier(2)` en el selector sobre PostgreSQL efímero: threads, estado, una selección por registro de consumo, `request_id` y trazas sin mezclarse; dos threads en `checkpoints`.

**Ejecuciones.** `133-block6-green-first.log`: 24 passed, código 0. `135-block6-green.log`: `test_cleanup_s13_remediation.py`, `test_graph_postgres_s13.py`, `test_layer_dependencies.py` (sin excepciones nuevas), `test_adaptive_integration.py` (incluye la prueba conjunta AC17 `test_checkpoint_failure_after_selection_keeps_usage_and_writes_no_business_caches`), `test_trace_correlation_s13.py`, `test_privacy_s13.py`, `test_graph_s13.py` y `test_graph_preflight_s13.py`: **258 passed**, código 0. `136-block6-lint.log` detectó orden de imports y un import sin uso en el archivo de limpieza (diagnóstico); `137` aplicó `ruff --fix` solo a ese archivo; `138-block6-lint-final.log`: `All checks passed!`. `139-block6-green-final.log` tras el lint: 26 passed, código 0.

**RED retrospectivo.** Copia del archivo de limpieza en el árbol de `b027dd6` (`tests/test_s13r_block6_red.py`, SHA-256 `8d6418a5d4f8eb38d0bb9d675569fc88ccef337009c9938935e6b14d62e0d1ac`, anterior al Ruff, que solo cambió imports) con el override `compose.baseline.yml`. Únicas adaptaciones: sustituto de `create_app` (FastAPI con el lifespan de la base), `get_settings` de `app.main` por aplicación, `_graph_pool` desde `_checkpoint_resources`, el fake de apertura fija ese global y un espacio de nombres en lugar del módulo `cleanup` inexistente. Se deseleccionan las tres pruebas unitarias de `Cleanup`, que no tienen equivalente en la base. La GG se copió como `tests/test_s13r_block6_barrier_gg.py` (`4e089dce914bbe9d77ea5260b99513b68a95795b0ed0dfb741e42f7ca10bd34c`). `134-block6-red-baseline.log`: **11 fallidas y 1 aprobada**, código esperado 1.

| Aserción | Clase | Base `b027dd6` | Actual |
|---|---|---|---|
| Salida excepcional: se intentan todos los cierres y se conserva el error original | RED/GREEN | ningún cierre (sin `finally`) | tres cierres, error original |
| Fallo de un cierre con otros pendientes; error saneado | RED/GREEN | propaga `OSError` con canario y no cierra el resto | continúa; `CleanupError` saneado |
| Expiración de cierre bloqueado dentro de 9 s, cuotas y propietario del pendiente | RED/GREEN | la salida no termina en 3 s reales | ≈3 s aislados, pendiente retenido y aislado de la generación nueva |
| Sin saldo: cierres restantes `not_started` | RED/GREEN | todos se inician; no hay error | no iniciados, `CleanupError` |
| Cancelación original y adicional; prioridad sobre el error original | RED/GREEN | no se inicia ningún cierre (falla al esperar la entrada del cierre) | prevalece la cancelación correcta y se intentan los restantes |
| Adquisición parcial (`setup()` y cancelación) con plazo común | RED/GREEN | `pool.close()` bloqueado sin plazo | cuota 9/2 y saldo heredado |
| Superviviente conserva historial y motor sin cerrar (dos activas y activa/apagada) | RED/GREEN | la primera salida cierra y sustituye el historial compartido | mismo historial, sin cierres |
| Pools de checkpoint por aplicación en la coexistencia | GREEN/GREEN en esta ejecución | correcto en el orden observado (el global de la base depende del orden de alta) | correcto |
| Alta durante el último cierre: referencias separadas y disposición solo del dueño saliente | RED/GREEN | la nueva comparte el `sessionmaker` y el motor del dueño saliente | separados; el cierre anterior solo afecta a los suyos |
| Dos ejecuciones con barrera en PostgreSQL | GREEN/GREEN | aprobada | aprobada |
| Fallo de checkpoint conjunto (AC17) | Reutilizada | ver bloque «Reconciliación dirigida» (`83`) | aprobada en `135` |
| Cierre normal tras fallo parcial (`test_ac11_initialization_failure_closes_the_pool_and_propagates`) | GREEN/GREEN histórico | — | aprobada en `135` |

Huellas SHA-256: `133` `bf924d15bf810dded5b6bf96026de7f9b747d76ca613e59aea7fc8c60215084b`; `134` `cbce064676a450d9c58716c5898fc7490174024b6baf7f31468031ded0e3ea0f`; `135` `938e31b0cc6ff2a94b17d02fb27644e0897596f15b6472b8f9e55297418d4357`; `136` `e857b9267794bb586cfea8abd3a44083fdf81471666ab15492279471ff8ca07f`; `137` `09c22293bbe44ef8ba2d0e9e8967867503f58e9e974c5cdd82239835a114013c`; `138` `4d5ca94115c879039f111ff666fdc7955ceb9efa6df9ad00f8dca79ccd4320e7`; `139` `6aca285532314fca0de9a8121449b787b23e60d22ebbbbadf7f10f4c5c8248b0`.

**V03.** Verificado como riesgo con evidencia: cancelaciones adicionales durante un cierre no cooperativo no sustituyen la cancelación original ni la primera recibida, no prolongan la espera más allá del plazo común, los cierres restantes se intentan y el trabajo pendiente queda retenido en `_pending` con las referencias de su generación, sin afectar a la siguiente. El resultado de la tarea pendiente se consume al terminar (`_pending` vacío).

Criterios: AC15 acreditado (plazo común, cuotas, prioridad, pendientes, adquisición parcial y GG de cierre normal tras fallo parcial). AC16 acreditado (propiedad, historial y retrieval en la superviviente, alta durante el cierre y GG de dos ejecuciones con barrera). AC17 se apoya en la prueba conjunta reutilizada y vuelta a ejecutar en `135`. AC21 solo en su parte de límites de capas sin excepciones nuevas. Limitaciones: el reloj aislado acredita la aritmética y el orden del supervisor, no la duración de un cierre real de Psycopg o SQLAlchemy; una parada forzosa del contenedor puede impedir la limpieza (T11); los recursos de la coexistencia son reales solo para historial, motor y pool de checkpoint en PostgreSQL efímero.

## Bloque 7 · Observabilidad (tareas 7.1–7.2; A8, A9, R09, AC20, AC01 parcial)

2026-12-08 UTC, proyecto `verify-s13r-impl-1207a`, arnés `verification/verify-s13-remediation.sh` (H3 `selftest`, `sentinels` y `topology` en PASS, `env -i`, `--env-file /dev/null`, `--pull never`, `--no-deps`, `flock` sobre `HEAVY_LOCK`, red `offline` interna y `api-db` propio, healthy y sin puertos). La guardia EXT4 permaneció en 0 antes y después de cada ejecución. Sin suites completas, sin exportaciones (spans en `capfire` y en un `InMemorySpanExporter` local) ni llamadas facturables: selector y juez son fakes en la frontera del adaptador que marcan envío y usage en los observadores de T6 y del juez. HEAD y árbol siguen en `b027dd6`. La tarea 7.3 se cerró antes (ver «Reconciliación dirigida posterior»).

**Implementación (7.2).** No se confirmó ningún defecto de producción. T15 ya estaba implementado y se reutiliza sin cambios: `_usage_attributes` en `traced_node` (`app/domain/graph/nodes.py`) fija los atributos tras el cuerpo del nodo, también en la rama de error o cancelación, a partir de dos registros acotados por ejecución: `SelectionUsage` de T6 (selección) y `JudgeUsage.observing` (`app/domain/graph/context.py`), observador independiente del juez sin los límites ni la política de reintentos de la selección. `RedactSpanProcessor` admite esas claves en `_GRAPH_KEYS`. Solo cambia `estimador-cag/tests/test_observability_s13.py` (SHA-256 `f3a000e1b50a34f58d924c439bd2e5530926b5246a7d16bc7b86750e784c0c77`).

**Pruebas nuevas (7.1).** Nueve casos sobre `GraphHarness` con motor activo:
- Éxito: `generate_estimate` lleva destino (`openai`, `gpt-4o-mini`, modelo informado), 1 intento enviado, 0 aciertos locales, 300/80 tokens, `known` y `selection_cost_usd`, sin coste parcial.
- Consumo observado conservado tras un fallo posterior: salida inválida en los dos intentos (validación), fallo de la caché de completions después del usage y cancelación real de la tarea con el proveedor retenido por barrera tras observar el usage. Se afirman `failure_kind`, destino, intentos, tokens, `known` y coste, y el canario del error ausente de los spans.
- Parcial: un intento medido y otro enviado sin usage dan `partial`, `selection_cost_observed_usd` > 0 y sin `selection_cost_usd`.
- Juez omitido (gate apagado): solo `judge_status=skipped`. Ejecutado: modelo, una invocación, 123/45 tokens, `known` y coste observado, coherentes con `usage_by_stage.validation`. Fallo anterior y posterior a observar usage: `failed`, modelo e invocación conservados, `unknown` sin coste o `known` con subtotal; una sola llamada al juez, el gate vuelve a las anclas (estado `validated`) y el logger conserva su aviso histórico `agent_gate_judge_failed` con solo `error_type`, sin canario.
- En cada caso, los atributos T15 capturados atraviesan `RedactSpanProcessor` intactos y un atributo canario ajeno se descarta.

**Ejecuciones.** `140-block7-green-first.log` (5/9) falló por el estímulo, no por el producto: LangGraph convierte un `CancelledError` lanzado por el nodo en `NodeCancelledError` y `usage_by_stage` del resultado es una tupla de `StageUsage`. Se conserva como diagnóstico. Se cambió a cancelación real con barrera y a la lectura con `as_log()`. `141-block7-green-second.log`: **9 passed**, código 0. `145-block7-green-redaction.log`: `test_observability_s13.py` completo, `test_privacy_s13.py` (canarios en spans y OTLP), `test_trace_correlation_s13.py`, `test_logging.py`, `test_graph_s13.py` y `test_layer_dependencies.py`: **90 passed**, código 0. `146-block7-lint.log`: Ruff sobre el archivo, `All checks passed!`, código 0.

**RED retrospectivo.** Copia en el árbol de `b027dd6` (`tests/test_s13r_block7_red.py`, SHA-256 `8278b97028be2adca7f582ea6d27eb48519dfd94e8f64b52d79e71b0a7c8a9fc`) con el override `compose.baseline.yml`. Única adaptación: `current_attempt` pasa a ser una `ContextVar` local, porque `app.foundation.llm.attempt` no existe en la base (los fakes toleran el observador ausente). `142` y `143` incluyeron por el filtro `-k` las pruebas del bloque 2 del mismo archivo, ya clasificadas en su bloque, y se conservan como diagnóstico. `144-block7-red-baseline-only.log` (`-k "selection or judge"`): **9 fallidas**, código esperado 1, las nueve por `KeyError` en el primer atributo `selection_*` o `judge_status`, después de pasar las aserciones previas de cada caso.

| Aserción | Clase | Base `b027dd6` | Actual |
|---|---|---|---|
| Destino y consumo de la selección en el span de `generate_estimate` | RED/GREEN | sin atributos `selection_*` | presentes, `known` y coste |
| Consumo observado tras fallo de validación, de caché o cancelación posterior | RED/GREEN | sin atributos (solo `failure_kind`) | intentos, tokens y coste conservados |
| Consumo parcial sin coste cero | RED/GREEN | sin atributos | `partial` y coste observado > 0, sin coste total |
| Juez omitido, ejecutado y fallido antes o después de observar usage | RED/GREEN | sin `judge_status` | estado, modelo, invocación y subtotal observado o desconocido |
| Una sola llamada al juez y vuelta del gate a las anclas | GREEN/GREEN | igual | igual |
| Aviso histórico del logger `agent_gate_judge_failed` (solo `error_type`, sin canario) | GREEN/GREEN | igual | igual |
| Redacción: atributos T15 conservados y canario descartado | GREEN (solo actual) | sin atributos que conservar | conservados |
| Canarios ausentes de spans y OTLP (`test_privacy_s13.py`) | Reutilizada | ver bloque 2 | aprobada en `145` |

Huellas SHA-256: `140` `9f4965fbb0fa2cd4fe09713854143b0ef4b39ef48c1a54a1ea1a6429c675651a`; `141` `67014d6467832309208bcdfc2d384461c03d57f80040266acb931ee0d8815985`; `142` `aae5b4f860911886ec7d5737db4735f213c9ab2ad1ea610cf2518dcf1f9385fe`; `143` `7e2cd5dd8826fa07d8038fd4603114f5e1e33a9df58da8f4f60e2bf25b21b81b`; `144` `4622bbc7be267b47b43c79c6a1c2eb2784694afa74cee187e513809e6c9da4b0`; `145` `70dd722c3164e14a5efc38b0eccb96a477b87f7fefee635aaad3ff532ec9ac3c`; `146` `3c5be3c1a954bb8d690e59a1e9a9f107de3aaff711aef6f485c47c235d244444`.

Criterios: AC20 acreditado (atributos seguros, juez fallido con y sin medición antes de volver a las anclas y subtotal parcial). AC01 en su parte de redacción y canarios de los atributos nuevos. Limitaciones: los fakes simulan el punto de observación del adaptador; el transporte por adaptador quedó acreditado en el bloque 4. Un juez ejecutado cuya estimación rechaza después la integridad (`quality_rejected`) no forma parte de 7.1 y no se verificó. La regresión completa de la candidata 195 consta en 8.1.

## 8.1 · Verificación integrada (AC21, AC22)

### Candidata 150 · Resultado histórico

2026-12-08 UTC, proyecto `verify-s13r-impl-1207a`. Arnés `verification/verify-s13-remediation.sh` o runner equivalente `.verification/s13r-8.1/run-api.sh` (mismas comprobaciones: H3 `selftest`, `sentinels` y `topology` en PASS, configuración Docker vacía, `env -i`, `--env-file /dev/null`, `--pull never`, `--no-deps`, `flock` sobre `HEAVY_LOCK`, red `offline` interna y `api-db` propio, healthy y sin puertos). La guardia EXT4 permaneció en 0 antes y después de cada ejecución. Sin llamadas facturables, exportaciones, migraciones ni limpieza destructiva. HEAD y árbol siguen en `b027dd6`.

**Versión candidata.** `150-candidate-manifest.txt` (SHA-256 `b13885f00be7c8e5e981a61655a04836b1e802c101298b7b55729cc127e6b919`): HEAD, árbol y SHA-256 de los 56 archivos modificados o sin rastrear del árbol de trabajo, excluidos `verification.md` y `tasks.md`. Se recalculó al terminar y coincide byte a byte: todas las ejecuciones de 8.1 corresponden al mismo candidato.

**Reutilización.** H3 (`h3-*.log`, 2026-12-07) sigue aplicable: `docker-compose.verify.yml` y `verification/verify-h3.sh` no cambian desde la base ni desde su ejecución. Las suites completas anteriores (`44`, `58`, `78`, `86`) no se reutilizan, porque son anteriores a las pruebas y archivos de los bloques 1–7 (última modificación del código a las 16:57). Tampoco se reutiliza la integración `52`, porque `integration-fixture` llevaba 18 h en ejecución con el código anterior cargado en memoria. Se reinició antes de ejecutar (`156`). El arnés solo reinicia el fixture S13.

Resultados históricos con los interruptores apagados. Python aprobó 3.400 pruebas y omitió 8 en 238,22 s (`151`). Ruff global (`152`), Go (`153`), React (`155`) e integración (`157`) terminaron con código 0. El recuento de integración coincide con el de la candidata 195. El lint Go (`154`) registró `gofmt -l .` vacío y `go vet ./...` satisfactorio dentro de la red interna `integration`.

**Riesgo temporal de `gpt-5` (bloque 4).** `lifecycle.utc_today` lee el reloj real. La retirada de `gpt-5` y `gpt-5-mini` es el 2026-12-11 y la de `gpt-4o`/`gpt-4o-mini`, el 2027-01-14. La fixture autouse `_fixed_lifecycle_date` de `tests/conftest.py` (F10, sin cambios en este cambio) fija la fecha en 2026-01-01 para toda la suite. Las pruebas que restauran la función de producción (`freeze_utc`) siempre congelan su propio reloj.
- `159-s81-api-clock-20261215.log`: suite completa con el reloj real de `lifecycle` forzado al 2026-12-15 (sonda `s13r_clock.py`): **3.400/8/0**, idéntica a `151`. `158` falló al importar la sonda (`No module named 'app'`) antes de recoger pruebas; fue un fallo del estímulo, que se corrigió con `PYTHONPATH`.
- Control positivo `160`: fuera de `tests/` (sin el pin), la sonda lleva `utc_today()` al 2026-12-15, `gpt-5` pasa a `retired` y `gpt-4o-mini`, a `deprecated`. 1 passed.
- Control negativo `161`: los 19 módulos que nombran `gpt-5`, con el pin anulado durante el cuerpo de cada prueba (`s13r_unpin.py`). **148 fallos** en las 817 primeras de 898. La n.º 818, `test_task_recovery_agent.py::test_cancellation_propagates_and_the_trace_keeps_the_evidence` (identificada con `162`), quedó bloqueada en `fake.started.wait()`: con el modelo retirado el agente rechaza antes de llegar al fake y la prueba no tiene plazo. Se capturó la pila con `faulthandler` (SIGABRT) y se detuvo el contenedor propio (`exit=137`).
- Conclusión: el riesgo es real sin el pin y está neutralizado en la suite versionada. Ninguna prueba depende de la fecha real. Residual 1: depende de que nadie restaure `utc_today` sin congelar el reloj. Residual 2: `integration-fixture`/`integration-s13-fixture` (uvicorn, sin conftest) usan el reloj real con `gpt-4o-mini` y fallarán desde el 2027-01-14 si no se fija la fecha. Residual 3: la prueba de cancelación del agente de recuperación se bloquea en lugar de fallar si el modelo deja de ser utilizable.

**Diferencial del logger apagado, base frente a candidato (AC21; GG y RG de T20).** Sonda `s13r_logdiff.py`: envuelve el `_operational_fields` real y configura `configure_logging("production", "INFO")` antes de cada prueba. Se ejecutan las mismas pruebas sobre `b027dd6` (`compose.baseline.yml`), sobre `b027dd6` con `SAFE_FIELDS` ampliado con los 15 campos de T20 (para medir qué campos ya se emitían antes del filtro) y sobre el candidato. Comparador `compare_logdiff.py`. Normaliza la marca de tiempo, `latency_ms`, `duration_ms`, UUID, direcciones de memoria y marcas de tiempo dentro de SQL de depuración, y compara como multiconjunto por prueba. **Control base frente a base: 0 diferencias** en 371 y 243 nodos, así que la normalización solo elimina ruido de ejecución: orden de iteración de claves y parámetros aleatorios. Se compararon dos conjuntos.
- Conjunto A (`163`–`165`): 16 módulos HTTP y de dominio byte a byte idénticos en ambos árboles (`test_estimate_api`, `test_sessions_api`, `test_api_errors`, `test_memory_api`, `test_acb_api`, `test_task_hours_api`, `test_retrieval_api`, `test_config_api`, `test_session_state_api`, `test_long_transcriptions`, `test_advanced_search_api`, `test_retrieval_config_api`, `test_pipeline`, `test_sessions`, `test_history`, `test_estimation_agent`). 372 aprobadas en las tres variantes.
- Conjunto B (`174`–`176`): 8 módulos adaptativos sin cambios, más copias fuera del repositorio de las versiones de la base de `test_adaptive_integration.py` y `test_adaptive_estimation.py` (SHA-256 `6d22f467…722b3` y `ef81e173…85a4`), con la conftest real reexportada. 291 aprobadas en las tres variantes: las pruebas adaptativas de la base pasan sobre el candidato. `171`–`173` fallaron en la recogida por registrar dos veces la conftest (estímulo) y se conservan como diagnóstico.

| Aserción | Clase | Resultado |
|---|---|---|
| `server_request_id` ausente con los interruptores apagados (A+B) | GG | **Cumple**: 0 eventos. |
| `request_id` local: presencia y valor normalizado por evento (A+B) | GG | **Cumple** (`170`, `177`). |
| Campos reaparecidos ⊆ ampliación de T20 y ya presentes antes del filtro en la base | RG | **Cumple**. Reaparecen `cache_layer`, `classifier_model`, `eligibility_reason`, `kind`, `status`, `usage_by_stage`, `iterations`, `tool_calls`, `stopped_reason`, `store`, `cached_tokens` y `reasoning_tokens` en `estimate_strategy_*`, `complexity_classification_*`, `agent_run_*` y `responses_call_completed`. Ningún campo ajeno. |
| Conjunto A: eventos y valores históricos con la allowlist de la base | GG | **No cumple** en 3 pruebas (`169`): evento nuevo `resource_cleanup_confirmed` (`resource`, `cleanup_status`) en el cierre del lifespan del historial. Separado ese evento, GG y RG coinciden en las 371 pruebas (`170`, PASS). |
| Conjunto B: eventos y valores históricos con la allowlist de la base | GG | **No cumple** en 4 pruebas con juez del Agent Loop manual (`177`). `estimate_strategy_completed.cost_usd` pasa de `null` a `0.01975`, y `usage_by_stage.validation` pasa de `measured: true` a `measured: false, attempts_sent: 0` (con modelo y `unknown_calls`), o aparece la etapa `validation` donde la base no la tenía. |

Análisis de las dos desviaciones (no se repitieron ejecuciones ni se cambió código):
- **D1 · `resource_cleanup_confirmed` con el motor apagado.** Lo emite `app/foundation/persistence/cleanup.py` al confirmar cada cierre. Responde a T11 («se registra qué recurso se cerró, falló, quedó pendiente o sin confirmar»), pero T20, el escenario «Salida del logger con el motor apagado» y AC21 solo admiten con los interruptores apagados la reaparición de campos seguros, y el escenario «Apagado» de LG exige comportamiento idéntico a S12. Es un evento nuevo, no previsto entre las variaciones declaradas: hay una inconsistencia entre T11 y T20/AC21.
- **D2 · Contabilidad del juez en el Agent Loop manual (motor apagado).** La base contaba la validación con el registrador por etapa (`self._recorder(ctx, "validation")`), a partir de la `Completion`. El candidato usa `JudgeUsage.observing` también en `_run_manual`, y solo cuenta un intento si el adaptador marca `current_attempt` (`service.py`, `sending`/`observed`). Un generador que no pasa por el adaptador, como los fakes de la base (y, por diseño de T6, un acierto local), queda como no enviado, y el coste total pasa a ser conocido sin la etapa de validación. Coincide con el delta ya observado en `42-adaptive-golden.log`: el golden sintético y su copia Go se regeneraron con `0,01975` en los metadatos REST/SSE. T15 sitúa el observador del juez «en el grafo» (motor activo), y ni T20 ni el diseño declaran este cambio para el motor apagado. Con el adaptador real el uso sí se observa, así que el impacto productivo depende del camino del generador. No se acredita aquí, porque los fakes del candidato marcan el observador.

**Resultado histórico.** Las suites e integración de la candidata 150 pasaron y `151` incluyó la comprobación del UUID activo. D1 y D2 impidieron acreditar el diferencial GG del logger en esa candidata. La corrección y la nueva ejecución se documentan debajo.

Huellas SHA-256 de las sondas (`.verification/s13r-8.1/`, ignorado por Git): `s13r_logdiff.py` `fe75a6af61b0a02488431e829e1d1f22b84938b476af95e5ddd577c920e2f425`; `s13r_clock.py` `7539100e767a6a609ae43de891eecda5f7cda83fcfd262b64ec4c6d3d92cd203`; `s13r_unpin.py` `1eced44a05c102c656f7f1a594f5db075a5b14a54a3874e37762e9a06dcdba80`; `test_s13r_clock_control.py` `e668c6ecd5b9a57b82c4b97997979b320e111ecc5305cea0ae06774ae7ef944f`; `basetests/conftest.py` `72b0b329bb4b7e1b919b91c6f762911626df5402ea95c47a950516d6eb67d5c3`; `compare_logdiff.py` `6c37f7f9726be173310a67365039002316dd842b8e5df161be39ecaa5c56eea5`; `run-api.sh` `e75d501cc3f48417b6460a697ac1df393c86fb5fb4fc28d2f669a2ef66ea5b9d`; `compose.logdiff.yml` `1685933d468d8e3739275bc9bb80688a0823297fc894d43c0820d2f26ae7c434`.

Huellas SHA-256 de las evidencias: `150` `b13885f00be7c8e5e981a61655a04836b1e802c101298b7b55729cc127e6b919`; `151` `9c7749544250c8c7b81fde2675b903cdbf5a88ae6b5434f268251b915b3127f6`; `152` `6fecb87e4820e922ef6d94ef4725123691898ac418ca447398b1f59e727c1bd6`; `153` `976b4ca33094320a3403363fcaa5da7bba4b8bca84df615b6be1a47bc487c736`; `154` `a2633af51e1a6844cd4abb3bf6619fe825b97764f5dd44922bff93c7a4129395`; `155` `5faaf306f87de77b9bffd2593fa396cb1a2030b1d17331967aac23d81f249c40`; `156` `1eb361e81b90ade83a0df8417818f90787075a799e57c8daeb5fc891fdf7515a`; `157` `7007b24358b91e359b04fc0a1e54610d7a3ea619ca57e72e5da82ff2564ed7fb`; `158` `2b23d05edc2475eca3f09bb1c77161b145bcedfbc763280c27cf34211f6f60a8`; `159` `f17007a88ee7ff6a5c6ceb08180bf86879f7cc75580a6c4cce05c1c6eb9aa19e`; `160` `e7ce93d1f3fe8cf0cb807b4779a4e8e0946260893f9dcd618b5220cc7352cb9f`; `161` `274ab31ec6870e140100652d17645493aca391af264ea55927c3ba64a4f2c452`; `162` `d7399e89f4ba7453d89a550b4b73d92ba42941c6ac15d9c34d4d49b6079bd2d5`; `163` `5a118d507dc5dd48d4858c926e954bcf80f18a7df0231e75d8478892338998e8`; `164` `1b386c405ba7f90bcd279a9f97cb814b903125e8604b6cb8dc23b185f2f925bf`; `165` `dd75b085192d81a78e005ef1290ece6291c709f79aae9fa6285c38ef53d05a64`; `166` `53edc809e7e24de3c099466351948e9f9a355dc5feb4966511508bcc3e06afa5`; `167` `1ad40e00614fdb6a3226c3080bea55215567b114f0aa5555b30201daa0b97940`; `168` `ec68968294dec8a5169fd49d1b9a2bbb7745e047e58f9b29bf0f6c47829eb697`; `169` `758e255c7bf543d62b3673161a6a561cdba1065ace03fae88f559be79d52f3d6`; `170` `861c190634c30e62a55a698028ab0a86fd87c6751aa6647f86d29733fc9f1eba`; `171` `803dafcbd7908b06797864fb4903d1ecdd73fff2eec2b043d641fad2a84c3715`; `172` `3917259f6cdf61b66566a35b873dea7e298a84caeaf4025df28722275c90cbb4`; `173` `9c4e821f3ade68e314e1e6216d32bf4400f2784d1c76b8f714caaa8e7e9aca79`; `174` `b2223d3c131964e4317581567094674fa9e338dfa12719f42f657cea5348f08c`; `175` `fa656d67d97dedc5ed4edcf2c378fe63c9c39c25501e5c908332af06cfabae7c`; `176` `17dcf1bf35a6f36d1c322477f4780d7663c1c880f19d815d27d4e958984f2192`; `177` y `178` `20a52db57132d12f00f8a04d755dcf414c92724f23faf998eb6b9e23b21ee628` (idénticos: el conjunto B no contiene el evento separado).

### Correcciones D1 y D2

2026-12-08 UTC, mismo proyecto y controles (H3 en PASS, `env -i`, `--env-file /dev/null`, `--pull never`, `HEAVY_LOCK`, red `offline`, `api-db` propio y guardia EXT4 en 0 antes y después de cada ejecución). Solo pruebas dirigidas y el diferencial existente. Sin suites completas, llamadas facturables ni commits. Las secciones anteriores (incluidas `42` y `63`) se conservan sin editar como historial; esta corrección las supersede en lo que se indica.

**D1 · `resource_cleanup_confirmed` con el motor apagado.** No hay contradicción irresoluble. La spec (LG «Limpieza acotada») exige registrar fallos y cierres no confirmados, no los confirmados. T11 pide además registrar «qué recurso se cerró». El diseño (§Objetivos y §Despliegue) y el escenario LG «Apagado» dan prioridad al comportamiento histórico con los interruptores apagados.
- Corrección: `Cleanup(log_confirmed=...)` en `app/foundation/persistence/cleanup.py`. El `lifespan` de `app/main.py` pasa `settings.langgraph_orchestration_enabled`, y las limpiezas de checkpoint (`dependencies.py` y `checkpoints.py`, solo con el motor activo) conservan el valor por defecto `True`.
- Se mantienen siempre la supervisión, el plazo de 9 s, la retención de pendientes, la prioridad de errores y los avisos `resource_cleanup_unconfirmed` (`not_started`, `pending`, `failed` y supervisor).
- Pruebas nuevas en `tests/test_cleanup_s13_remediation.py`:
  - `test_s13r_ac21_confirmed_close_is_logged_only_with_the_engine_active` (apagado/activo);
  - `test_s13r_ac21_engine_off_still_logs_an_unconfirmed_close`.
- RED/GREEN: `180-s81fix-d1-red.log` falló en las dos aserciones de motor apagado (el cierre normal emitía `history` y `retrieval_ingestion` como `closed`) y pasó la de motor activo. `181-s81fix-d1-green.log`: el archivo completo de cleanup y `test_graph_postgres_s13.py`, **27 passed**. Las pruebas existentes del bloque 6 (motor activo) conservan sus estados `closed`.

**D2 · Juez del Agent Loop manual (motor apagado), verificado con el adaptador real.** Sonda `.verification/s13r-8.1/plugin/basetests/test_s13r_d2_judge_adapter.py` (SHA-256 `74f642f2f50f248c38328d6b71af4246711038cc3ec4c7d40f9f0c373af29d3a`), idéntica para ambos árboles: `generate_from_messages` real con `AsyncOpenAI` sobre `httpx.MockTransport` (sin red), juez `gpt-4o-mini` con tarifa sintética, `llm_retries=0` y casos juez correcto, degradación y HTTP 500.
- Base `182` y candidato `183`: 3 passed cada uno, con exactamente un envío al SDK por caso.
- **Regresión confirmada** con el adaptador real:
  - juez correcto y degradación: tokens (123/45), coste de validación (4,545e-05) y coste total (0,01979545) coinciden, pero `usage_by_stage.validation` incorpora claves nuevas (`attempts_sent`, `known_subtotal_usd`, `model`, `unknown_calls`);
  - HTTP 500: la base no emite etapa `validation` y el candidato añade una (`calls=1`, `measured=false`, `unknown_calls=1`).
- Con los fakes del generador de la base (diferencial `177`) además desaparecía el uso del juez y cambiaba `cost_usd`.
- Corrección: `_run_manual` (`app/domain/adaptive_estimation.py`) vuelve al registrador histórico `self._recorder(ctx, "validation")` y al `judge_model` histórico. El bloque es idéntico al de `b027dd6` salvo un comentario. `JudgeUsage` (T15) queda solo en `_run_graph` (motor activo).
- Restauración histórica, sin adaptar criterios: `tests/test_adaptive_estimation.py` y los dos `adaptive_projections.json` (Python y Go) vuelven byte a byte a `b027dd6` (golden SHA-256 `310f790d7200ff9d1a1e48cf15ece772f1cf536bddcded88a5e76ca031d5ae88`, ambas copias idénticas). La función de prueba modificada en `63` afirmaba la contabilidad nueva con el motor apagado, y el golden regenerado en `42` registraba su efecto (`estimated_cost_usd`/`request_cost_usd` `0.01975` en lugar de `null` en REST/SSE). La cobertura del juez fallido con y sin uso con el motor activo sigue en `test_observability_s13.py` (AC20).
- `184-s81fix-d2-targeted.log`: tras la corrección del código y antes de restaurar, **2 fallidas y 235 aprobadas**. Fallan la prueba modificada en `63` (`KeyError: 'validation'`) y `test_the_fixture_is_current…` (golden desfasado respecto a la salida histórica). Se conserva como evidencia negativa.
- `185-s81fix-d2-targeted-green.log`: `test_adaptive_estimation`, `test_adaptive_integration`, `test_adaptive_go_fixtures`, `test_observability_s13`, `test_graph_s13`, `test_logging`, `test_cleanup_s13_remediation` y `test_layer_dependencies`: **256 passed**.
- `186`/`188`: la sonda D2 sobre el candidato corregido es **idéntica campo a campo a la base** en los tres casos (PASS). `187` comparó con una normalización errónea de la marca de tiempo y se conserva como diagnóstico.
- `189`: validadores Go de `./internal/estimatorai` con el golden restaurado, `ok`.

**Diferencial existente sobre el candidato corregido**, con las mismas salidas de la base (`163`/`164`, `174`/`175`), el mismo comparador y **sin separar ningún evento**:
- `190`/`192` (conjunto A): 372 aprobadas, 371 nodos y 2.856 eventos.
- `191`/`193` (conjunto B): 291 aprobadas, 291 nodos y 1.710 eventos.
- En ambos: **GG OK, RG OK, `request_id` OK, 0 `server_request_id`, 0 eventos nuevos, 0 campos ajenos; RESULTADO PASS**.
- `194`: Ruff sobre los cinco archivos tocados, `All checks passed!`.

**Nueva versión candidata.** `195-candidate-manifest-fixed.txt` (55 archivos; `test_adaptive_estimation.py` y los dos goldens vuelven a coincidir con la base). Cambian `cleanup.py`, `main.py`, `adaptive_estimation.py` y `test_cleanup_s13_remediation.py`. Las suites completas e integración de `151`–`157` corresponden a la versión anterior (`150`) y **no acreditan esta candidata**. 8.1 queda abierta hasta validar la versión corregida con su regresión integrada.

Huellas SHA-256: `180` `2540c78681ffc96f4b6140c2867dd445e904db4b5739f3e68737d5e267347c45`; `181` `32e84ba405655cf563136647ace50937363acb92e5f5ae1bf77734c23c705b25`; `182` `2d569d50c3edff7275a9c2e7a17ae8b2bf3e3b87b21105e0d017e98853ca81e3`; `183` `d41e37955e8b936e142dcff0eb8fc53ccde42222f29101fb88344b0c861092da`; `184` `fc1c3e703c02beb9566008ebe9167f90c495ce6b97e0ac4b8c0f4b5d844fd26f`; `185` `c8618a2103c9f0594f1b26ad4e826e47c08560ff45d22f725f71729f4408ee45`; `186` `492fd40eed47d0633deaad82b0663e1d55b625a9714a78296ac4df9e38e18f8f`; `187` `fa78307d4ad3d1fc847c10676c24bfeaab167faae5450f4d214740c8d099ac94`; `188` `c062aa2bc21e263a5b2dbbb83fec5ed7eab98e10e4c69dd2ec32c7ff88548a90`; `189` `780a3c44cb9e0f4abf2822e71dbd996f7c477d09b9cc916966b0c27a0fb0e94a`; `190` `0d6f54298e4448535913403f4592d5dc5f2653b30b4afb4d6de48905a201b9da`; `191` `09a0f863bdab68a5a747d9d78c8429f5ea095316909dc6754fa1614f73c53372`; `192` `6aa665900706ecd92ed112b0c97028c8ae04b0771440c328582fce8876912438`; `193` `0c50e2b25de38d182e0c3f005213f1838d297fe0c60aa39c32d4bc4d7aec3830`; `194` `9f93dd7f6489849836c91800c12f8f30b142918d04cc1efa70b723ed2bb3b7da`; `195` `51cfffdc9632771a4197dacdbf94ab838c453481fad271d6f79a9e1669737d87`.

### Candidata 195 · Resultado acreditado

2026-12-08 UTC, rama `feature/session-13-audit-remediation`. Coinciden el HEAD, el árbol base, el conjunto de archivos y las 55 huellas de `195-candidate-manifest-fixed.txt` antes y después de las pruebas. Su SHA-256 es `51cfffdc9632771a4197dacdbf94ab838c453481fad271d6f79a9e1669737d87`.

Se reutilizaron los tres controles H3 de 0.2, con sus huellas verificadas y sin cambios en el Compose base ni en el arnés H3. La ejecución usó el proyecto aislado `verify-s13r-impl-1207a`, el bloqueo común `HEAVY_LOCK`, entorno limpio, configuración Docker vacía, interpolación desde `/dev/null`, dotenv de Python enmascarado e imágenes locales. La guardia EXT4 se mantuvo en 0. Se comprobó la pertenencia de PostgreSQL y Redis al proyecto, su estado healthy y la ausencia de puertos publicados. Se reiniciaron ambos fixtures Python para cargar la candidata antes de la integración. Las pruebas usaron proveedores simulados, sin llamadas facturables ni exportaciones externas.

Todos los comandos terminaron con código 0. Los registros están en `.verification/evidence/verify-s13r-impl-1207a/`.

| Registro | Resultado | SHA-256 |
|---|---|---|
| `196-s81fixed-api-full.log` | 3.403 aprobadas, 8 omitidas y 0 fallidas en 239,42 s. Son 204 aprobadas más que en la base de 0.2, con las mismas 8 omisiones. Se repiten los dos avisos ya registrados en `151`. | `279f29d00c3cd1d3b8f683ea480e3a1f0e71ff9c34de39ad14b3d88d364028eb` |
| `197-s81fixed-api-lint.log` | Ruff global, `All checks passed!`. | `07fe39f84639f779dc71d37887d3d4dfb5026cd183e8dfccf2b203291780827b` |
| `198-s81fixed-web-test.log` | Go, ocho paquetes aprobados con `-count=1`, igual que el recuento anterior. | `730f910d9423ad36236c1a248741e72b4eb2f5a35d798cf41f833e3c5cf12db6` |
| `199-s81fixed-react-test.log` | React, 175 pruebas aprobadas en 11 archivos, igual que en `50`. | `c5dfa5b6d4a43b3a10cbd8e09d464392aa5f6745e383b2d9124f7a75b3aa643e` |
| `200-s81fixed-restart-fixture.log` | Reinicio del fixture Python con el grafo apagado. | `452dd88b58eb876d5a45cb9c4cfc45bd435a9964cd620ae48f69016e08932467` |
| `201-s81fixed-integration.log` | Go→Python, cuatro pruebas y doce subcasos aprobados. Cubre la cancelación histórica REST, SSE y Lab, y ocho subcasos REST/SSE con el grafo activo. Incluye el reinicio del fixture activo. | `a744042a735e5a3035671a5dfe80fba6580c1a15990e59e12ee11ff1a75bdc16` |

Para AC21 se reutilizaron las evidencias vigentes de D1/D2 y se cotejaron las huellas de `188`, `192` y `193`. Con los interruptores apagados, el diferencial GG conserva eventos, valores y `request_id` local. El diferencial RG de T20 confirma que solo reaparecen campos seguros ya emitidos y registra cero apariciones de `server_request_id`. La suite Python de esta candidata vuelve a ejecutar la cobertura de privacidad y correlación del bloque 2, que comprueba el UUID de servidor compartido entre `graph.run` y los cinco nodos, y la ausencia de identificadores de cliente en los spans.

Los registros `52`, `157` y `201` tienen el mismo conjunto de nombres aprobados. El anterior «16/16» sumaba los cuatro resultados de nivel superior y los doce subcasos de la tabla, con los resultados padre de SSE y S13 incluidos. La regresión integrada y el diferencial acreditaron 8.1 para la candidata 195. La regresión integrada de la candidata con R1 queda pendiente.

### Candidata 205 · Regresión integrada posterior a R1–R4 (resultado acreditado)

2026-12-08 UTC, rama `feature/session-13-audit-remediation`, HEAD y árbol en `b027dd6`/`01341efb`. Esta sección supersede a la candidata 195 como versión acreditada de 8.1; las secciones anteriores se conservan como historial.

**Identificación de la candidata.** `205-s81r-candidate-manifest.txt` (SHA-256 `9b10d0ac254cc3fe9b372acb0c0ce3b15cd004fa23a06c9a405bd4c2e2511a9b`), mismo formato que `150` y `195`: HEAD, árbol y SHA-256 de los 57 archivos modificados o sin rastrear, excluidos `verification.md` y `tasks.md` (generador `.verification/s13r-8.1/manifest.sh`, SHA-256 `95f54c6b…c867d`). Frente a `195` cambian 15 archivos y se incorporan 4 al conjunto, todos de R1–R4: `dependencies.py`, `adaptive_estimation.py`, `graph/context.py`, `graph/selection_budget.py`, `pipeline.py`, `schemas/adaptive_cache.py`, `llm/attempt.py`, `persistence/cleanup.py`, `persistence/database.py`, `rag/estimator.py`, `main.py` y las pruebas `test_adaptive_integration.py`, `test_cleanup_s13_remediation.py`, `test_graph_preflight_s13.py` y `test_observability_s13.py`; nuevos en el conjunto: `domain/budget_search.py`, `domain/history.py`, `llm/runtime_config.py` y `llm/wrapper.py`. `docker-compose.verify.yml`, `verification/verify-h3.sh`, `verification/compose.integration.yml`, `verification/verify-s13-remediation.sh`, los archivos Go y React, y las cinco especificaciones del cambio no cambian. El manifiesto recalculado al terminar, `218-s81r-candidate-manifest-after.txt`, es idéntico byte a byte: todas las ejecuciones corresponden a la misma candidata.

**Controles.** Proyecto `verify-s13r-impl-1207a`, vacío al empezar tras la retirada de 8.2. H3 se reutiliza: las huellas de `h3-selftest.log`, `h3-sentinels.log` y `h3-topology.log` coinciden con 0.2 y el Compose base y el arnés H3 no cambian. Imagen API local `462cd0d31799` (la de 0.2), entorno `env -i`, configuración Docker vacía, `--env-file /dev/null`, dotenv enmascarado, `--pull never`, `--no-deps`, `flock` sobre `HEAVY_LOCK` y guardia EXT4 en 0 antes y después de cada ejecución. `206` levanta el `api-db` propio: healthy, sin puertos publicados y en la red interna `offline` del proyecto. El arnés de integración recrea `api-db` en las redes `offline` e `integration` y comprueba de nuevo pertenencia, salud y ausencia de puertos de PostgreSQL y Redis. Ambos fixtures Python se crearon desde cero con la candidata (`integration-fixture` Created/Started; `integration-s13-fixture` creado y reiniciado), por lo que no hay código anterior en memoria. Proveedores simulados; sin llamadas facturables, exportaciones, migraciones ni limpieza.

**Reutilización de H1–H6.** Las evidencias dirigidas de R1 (`verify-s13r-r1-1208`), R2 (H2, H3), R3 (H4) y R4 (H5, H6 y la comprobación final de D1) siguen aplicables: sus pruebas forman parte del árbol de la candidata y la suite completa `207` las vuelve a ejecutar con las demás. No se repitieron sus RED. 207 aprueba 15 pruebas más que `196`, que corresponden a las pruebas que añadieron R1–R4.

Todos los comandos terminaron con código 0. Registros en `.verification/evidence/verify-s13r-impl-1207a/`:

| Registro | Resultado | SHA-256 |
|---|---|---|
| `206-s81r-db-up.log` | `api-db` propio healthy, sin puertos, red `offline` interna del proyecto, EXT4 en 0. | `4c739a3adda9a6c3f857a90db26142206cbfe8d0869fe3e4d0b844b30eb6e4b3` |
| `207-s81r-api-full.log` | `api-test`: **3.418 aprobadas, 8 omitidas y 0 fallidas** en 240,30 s. 219 más que la base de 0.2 (3.199) y 15 más que `196`, con las mismas 8 omisiones. Los dos avisos conocidos: deprecación de Starlette y `LogfireNotConfiguredWarning` del camino inerte. | `5ed12e9c5bb623936c5052b363b4a47f97b546d8bfac73ded173254c0a21699f` |
| `208-s81r-api-lint.log` | Ruff global, `All checks passed!`. | `7bcd56380da226280c0d67478c632b7dd757b6700108f0d904863732dfd801d0` |
| `209-s81r-react-test.log` | Vitest: 11 archivos y 175 pruebas aprobadas, igual que `199`. | `25921c77ebe83324c8b45e4aabdbecf906770180ec9c7106c5b318f4293a00ad` |
| `210-s81r-web-test.log` | `go test -count=1 ./...`: los mismos ocho paquetes que `198`, todos `ok`. | `f979e38e6557abdc2677ad4a6cc1ed80b88192833f2fb53ffd3ea7232b4f35ed` |
| `211-s81r-integration.log` | Go→Python: 4 pruebas y 12 subcasos aprobados, con el mismo conjunto de nombres que `52`, `157` y `201` (cancelación histórica REST, SSE y Lab, y ocho subcasos REST/SSE con el grafo activo). | `000b9fa2e56babfbf599ca66ad16c5ee438a2846b80b18f8662fda9094fd9636` |
| `212-s81r-logdiff-actual.log` | Conjunto A del diferencial sobre la candidata: 372 aprobadas. | `b948e2014329b3635ea3cd02f760262940e760e18338af2e111f68a4de900ce5` |
| `213-s81r-logdiff2-actual.log` | Conjunto B (con las copias de las pruebas adaptativas de la base): 291 aprobadas. | `3043709843797b39c448794821a104177b1abb111a0e746b03e60aefdade0441` |
| `214-s81r-d2-adapter-actual.log` | Sonda D2 (juez manual con `AsyncOpenAI` real sobre `httpx.MockTransport`): 3 aprobadas. | `cabb800ecee73c8b0ae053f4c9b2edc814b50e58a1d7835b0b59e652c0db70a5` |
| `215-s81r-logdiff-strict.log` | A frente a la base (`163`/`164`), sin separar eventos: 371 nodos y 2.856 eventos en ambos. **GG OK, RG OK, `request_id` OK, 0 `server_request_id`, 0 eventos nuevos y 0 campos ajenos: PASS**. | `4106a2fb1d2839a78a3d33d40c86d0b388139859395b6a959a346f64c6890bb8` |
| `216-s81r-logdiff2-strict.log` | B frente a la base (`174`/`175`): 291 nodos y 1.710 eventos en ambos. **Mismo resultado: PASS**. | `6b4e63ac8fe52579490f2abf738319becc4b8bb01b98edb64bdf1ec30225cdd2` |
| `217-s81r-d2-compare.log` | D2 frente a `d2-base.json`, en los tres casos: evento del logger, envíos, modelos y confianza idénticos campo a campo. **PASS**. | `f693d8b17c9bfb2e212c6f5f115a1bbde84567de8302dcbb5b1c8ac01531b7b6` |
| `218-s81r-candidate-manifest-after.txt` | Manifiesto final, idéntico a `205`. | `9b10d0ac254cc3fe9b372acb0c0ce3b15cd004fa23a06c9a405bd4c2e2511a9b` |

**Diferencial AC21 (GG y RG de T20).** Se usaron las mismas sondas y el mismo comparador de 8.1, con huellas comprobadas sin cambios: `s13r_logdiff.py`, `compare_logdiff.py`, `compose.logdiff.yml`, `run-api.sh`, `basetests/*` y `test_s13r_d2_judge_adapter.py`. También se reutilizaron las salidas de la base (`base.json`, `base-ext.json`, `base2.json`, `base2-ext.json` y `d2-base.json`), porque la base `b027dd6` no cambió. Sus SHA-256 son, respectivamente, `69871cc8840a0526e6ffbdb1d17cfb26818c01abc9307cdb9bc7a75fbdeb406d`, `1b843d4e2278215ed70d735b1a4cdc1962458e7d2cfbbcc441673ee510ef2f96`, `cf5f18c01b43232c686f9a01074a90d947fed99a904159a4d21abe879ff70468`, `bc2f4a583e5a5c40e83041ef3b7b1eabec74684c799aebb8e28e63ae34555a4c` y `cc122b6dee784d67ba20bbf8c7e7bb919edd1f00a0824a4eff845c9160148c95`. Salidas nuevas de la candidata: `actual-r.json` `30955ad2…c362`, `actual2-r.json` `64d3cd1a…fc74`, `d2-actual-r.json` `100c180d…214c`. Con los interruptores apagados, la candidata conserva los eventos y valores históricos y el `request_id` local, y no emite `server_request_id`. La salida coincide con la base con la allowlist ampliada de T20, sin campos ajenos. La suite `207` incluye la cobertura de privacidad y correlación del bloque 2: el UUID de servidor compartido por `graph.run` y los cinco nodos con el grafo activo, y la ausencia de identificadores de cliente en los spans.

El comparador D2 de esta ejecución, `.verification/s13r-8.1/compare_d2.py` (SHA-256 `e3dfab3a5c1950896cc9b2c2518b9a78d4bc753f28a8c5f7254aa714f9be7841`), es explícito porque el script de `188` no se conservó. Compara campo a campo todo excepto `validation_stage[*].selection_detail`, que informa aparte. Es un atributo interno del objeto de etapa y no se emite: ausente en la base y `{}` en la candidata, y ya estaba así en la candidata 195 (`d2-actual-fixed.json`). Antes de usarlo se contrastó con las salidas de 195 y reprodujo el PASS de `188`.

**Go lint.** No se repitió. `api_stream_integration_test.go`, el único archivo Go modificado, tiene la misma huella en `150` y `205` (`bd50bd0d…0b29`), y no hay archivos Go nuevos. Sigue vigente `154`: `gofmt -l .` vacío y `go vet ./...` satisfactorio.

**Resultado.** Sin regresiones atribuibles con los interruptores apagados en Python, Ruff, Go, React ni en la integración Go→Python. El diferencial del logger y la sonda D2 conservan la salida histórica. La candidata 205, posterior a R1–R4, acredita 8.1 (AC21, AC22).

**Recursos.** Como esta ejecución no incluía operaciones destructivas, quedan activos los recursos propios del proyecto `verify-s13r-impl-1207a`: cinco contenedores (`api-db`, `web-db`, `integration-redis`, `integration-fixture` e `integration-s13-fixture`), las redes `integration` y `offline` y el volumen `web_go_cache`, además del volumen anónimo de PostgreSQL. El inventario vacío de 8.2 ya no refleja este estado. Para retirarlos hace falta la autorización del propietario. Se retiraron después con esa autorización (8.2, «Recursos temporales», `219`–`221`).

Límites: los de 8.1 y de R1–R4. Fakes y transporte simulado sin valor semántico, diferencial del logger limitado a los módulos de los conjuntos A y B, y reloj de lifecycle fijado por la conftest. La comparación con la base reutiliza salidas de la base ya registradas y no vuelve a ejecutarla. Esta acreditación no cubre 8.3 (validación estricta de cierre y auditoría independiente) ni 8.4.

### Corrección final H3 y H5 sobre la candidata 205

Dos hallazgos de la candidata 205. Las secciones anteriores se conservan como historial; esta corrección supersede la descripción de R2 sobre la completion local y la marca del checkpoint de R4 («el `lifespan` cuando `open_graph_resources` devuelve el checkpoint»).

- **H3 · RED.** `LLMWrapper._finish` guardaba `result.model_dump()`, y `sent_payload` está excluido del volcado. Una generación RAG solicitada a `gpt-4o` cuya respuesta reporta `gpt-4o-2024-08-06` se recuperaba de la caché local con `sent_payload` vacío. `_run_rag` tomaba entonces el modelo reportado como destino efectivo, no encontraba destino y dejaba la procedencia en `None`, de modo que ni la exacta ni la idempotencia almacenaban el resultado. La prueba nueva `test_s13r_h3_local_completion_hit_keeps_requested_destination_and_reported_snapshot[exact|idempotency]` usa el `LLMWrapper` real con un almacén en memoria con ida y vuelta JSON y un adaptador simulado. La segunda ejecución no llega al proveedor. En RED ambos casos fallan con la procedencia perdida.
- **H3 · GREEN.** La entrada de la caché de completions guarda `sent_payload` (modelo y opciones enviados, sin contenido) junto al modelo reportado, y la validación estricta existente lo restaura en el acierto. `sent_payload` sigue excluido del volcado general. Con el acierto local, ambos almacenes conservan `requested` y `effective` en `gpt-4o`, `reported_model` en `gpt-4o-2024-08-06` y el uso `local_cache` con 51/19 tokens y coste de solicitud 0. No cambian la clave, el namespace `estimation:completion:v2:`, el filtro de ciclo de vida del modelo reportado ni la validación de la procedencia. Una entrada anterior sin `sent_payload` se comporta como antes: se sirve la completion y el resultado adaptativo no se almacena por falta de procedencia.
- **H5 · RED.** `open_checkpointer` abre el pool antes de `saver.setup()`, pero el `lifespan` tomaba la marca al retornar la fábrica. La prueba nueva `test_s13r_h5_overlapping_lifespans_acquire_during_checkpoint_setup[lazy0|lazy1]` solapa dos lifespans. La aplicación con motor apagado ya está activa. Durante el `setup()` bloqueado de la aplicación con motor, adquiere historial y retrieval por sus rutas de producción en ambos órdenes. Usa la fábrica real del checkpoint con pool y saver sintéticos. La primera salida no cierra nada y la última cierra todo. En RED ambos casos registran `checkpoint` en primer lugar.
- **H5 · GREEN.** `open_checkpointer` toma `acquisition_mark()` inmediatamente antes de `pool.open()` y la devuelve en `CheckpointResources.acquired_at`. El `lifespan` la usa en lugar de tomar una marca propia. El orden efectivo de cierre es el inverso de la adquisición: retrieval e historial, en orden inverso a su creación, y el checkpoint al final con la mitad del saldo (4,5 s). No cambian `Cleanup`, el plazo de 9 s ni sus cuotas, la prioridad de la cancelación (V03), la propiedad de los cierres pendientes, el cerrojo de la última salida ni D1 (`Cleanup(log_confirmed=...)` intacto). Con el motor apagado no hay checkpoint ni marca.

**Controles.** 2026-12-08 UTC. Proyecto propio `verify-s13r-h3h5-1208` sobre la imagen local `estimador-cag:test` y la red interna `offline`, con `env -i`, configuración de Docker vacía, `--env-file /dev/null`, dotenv enmascarado por el Compose, `--pull never`, `--no-deps` y `TEST_DATABASE_URL` vacío. Se usó `flock` sobre el `HEAVY_LOCK` compartido y EXT4 registró 0 al inicio y al final de cada ejecución. H3 operativo se reutiliza tras verificar las huellas de `h3-selftest.log`, `h3-sentinels.log` y `h3-topology.log` de 0.2 y sus tres PASS, sin cambios desde `b027dd6` en `docker-compose.verify.yml` ni en `verification/verify-h3.sh`. Solo hubo pruebas dirigidas y Ruff de los cinco archivos editados, sin suites completas, llamadas facturables ni commits. HEAD sigue en `b027dd6`.

**Preservación.** La regresión dirigida cubre los archivos de prueba de H1 (`test_graph_preflight_s13.py` y `test_cache_fakeredis.py`), H2 y H3 (`test_adaptive_integration.py`), H4 y D2 (`test_observability_s13.py` y `test_judge_compat_s11.py`), y H5, H6 sin PostgreSQL, D1 y V03 (`test_cleanup_s13_remediation.py` y `test_cancellation_s13.py`). También cubre los límites de capas, el historial, el grafo y la compatibilidad del wrapper y del ciclo de vida de modelos. Resultado: 541 aprobadas y 3 omitidas. Las omitidas son las tres pruebas de coexistencia de `test_cleanup_s13_remediation.py` que requieren PostgreSQL efímero (`skips.log`).

| Registro | Resultado | SHA-256 |
|---|---|---|
| `red.log` | 4 fallos: H5 con `checkpoint` primero en ambos órdenes y H3 con procedencia `None` en exacta e idempotencia. Código 1. | `95f7e26e13546f7d7e606febc1bbb4b6cc26e4b814c14474d97ba47177df267f` |
| `green.log` | Las 4 pruebas nuevas aprueban. Código 0. | `e72db7fd98d6f9f6b27bf7500cd1281e73cc04b807319b61243152467a8847c0` |
| `regression.log` | 17 archivos dirigidos: 541 aprobadas, 3 omitidas y 0 fallidas. Código 0. | `e98e2294b8737117b06bf2de93ca960521735c742a89b05eb70e4e689c33b205` |
| `skips.log` | Motivo de las omisiones: «requiere PostgreSQL efímero». | `7a0c9dda52a4b8bc8774fe3dd1ea0b5f576230e9b222c796512f16b7868b5881` |
| `lint.log` | Ruff de los cinco archivos editados: `All checks passed!`. Código 0. | `0d4f1dcabdfc365f17fc7a6e371271b2bb2b6604e15c2b94dec5b65e83566233` |
| `clean.log` | Red `offline` propia retirada. Quedan 0 contenedores, 0 redes y 0 volúmenes del proyecto. EXT4 en 0. | `26a3f380c398a84dc5cdb4c39b8148226e7da649510fdf90b2ff064ba7efb890` |

Los registros están en `.verification/evidence/verify-s13r-h3h5-1208/`.

**Límites.** La candidata 205 y su regresión integrada (`205`–`218`) no incluyen esta corrección. Cambian `wrapper.py`, `checkpoints.py`, `main.py` y dos archivos de prueba. Por alcance no se ejecutaron:
- la suite completa;
- las pruebas de PostgreSQL efímero, que incluyen la coexistencia con el pool real, `test_graph_postgres_s13.py` y la prueba conjunta H6;
- la sonda D2 con el adaptador real;
- la integración Go→Python.

La acreditación integrada de la candidata posterior queda pendiente.

### Candidata 222 · Regresión integrada posterior a H3/H5 (interrumpida por fallo material, no acredita)

2026-12-08 UTC, rama `feature/session-13-audit-remediation`, HEAD y árbol en `b027dd6`/`01341efb`. Se desmarcó temporalmente 8.1 en `tasks.md` antes de ejecutar. Sigue desmarcada porque la candidata no queda acreditada.

**Identificación.** El manifiesto `222-s81h-candidate-manifest.txt` (SHA-256 `681e9f0c02aa605c2aa78af752556f77ad1c1415d847aec62b89c83f8a20b9ac`) usa el mismo generador `manifest.sh` (`95f54c6b…c867d`, sin cambios) y lista 57 archivos. Frente a `205` cambian exactamente los cinco archivos de la corrección H3/H5: `llm/wrapper.py`, `persistence/checkpoints.py`, `main.py`, `test_adaptive_integration.py` y `test_cleanup_s13_remediation.py`. No cambia ningún archivo Go o React, ni el Compose, los arneses o las especificaciones. Al terminar, `226-s81h-candidate-manifest-after.txt` es idéntico byte a byte.

**Controles.** Proyecto `verify-s13r-impl-1207a`, vacío al empezar (0 contenedores, 0 redes y 0 volúmenes tras la retirada de 8.2). H3 operativo se reutiliza: las huellas de `h3-selftest.log`, `h3-sentinels.log` y `h3-topology.log` coinciden con 0.2, y `docker-compose.verify.yml` y `verification/verify-h3.sh` no cambian desde `b027dd6`. También se comprobaron sin cambios las huellas de las sondas y comparadores de 8.1 (`run-api.sh`, `compose.logdiff.yml`, `compare_logdiff.py`, `compare_d2.py`, `s13r_logdiff.py` y `basetests/*`). La ejecución usó la imagen API local `462cd0d31799`, `env -i`, configuración Docker vacía, `--env-file /dev/null`, dotenv enmascarado, `--pull never`, `--no-deps` y `flock` sobre `HEAVY_LOCK`. EXT4 se mantuvo en 0 antes y después de cada ejecución. Proveedores simulados, sin llamadas facturables, exportaciones, migraciones ni limpieza.

| Registro | Resultado | SHA-256 |
|---|---|---|
| `222-s81h-candidate-manifest.txt` | Manifiesto inicial: 57 archivos y cinco diferencias con `205`, todas de H3/H5. | `681e9f0c02aa605c2aa78af752556f77ad1c1415d847aec62b89c83f8a20b9ac` |
| `223-s81h-db-up.log` | `api-db` propio healthy, sin puertos publicados, en la red interna `offline` del proyecto. EXT4 en 0. Código 0. | `7483bd5d5f663b8806fed873e22b43319784ef7035b4c53580c2fed6d67afa80` |
| `224-s81h-api-full.log` | `api-test -q -rs`: **1 fallida, 3.421 aprobadas y 8 omitidas** en 241,06 s. Código 1. Falla `tests/test_trace_correlation_s13.py::test_trace08_a_cache_hit_creates_no_execution`: `threads_in_checkpoints` vale 4 y se esperaban 5. Las 8 omisiones son las de siempre (Compose raíz, Compose secundario y `estimator-web-go` no montados, y el arnés S12 no montado). Ninguna corresponde a PostgreSQL: las pruebas de coexistencia, `test_graph_postgres_s13.py` y la prueba conjunta H6 se ejecutaron dentro de esta suite y no se omitieron. | `e85ba07e2f0085b771c886456a77010d6f771a4a6197479a6162db93a15f6d77` |
| `225-s81h-trace-diag-1.log` | Diagnóstico: `tests/test_trace_correlation_s13.py` aislado, 12 aprobadas. Código 0. | `3131d07a330a3c30f770ab7e8efcff2f55909c0e5cbc603353d3a40da1d56627` |
| `225-s81h-trace-diag-2.log` | Mismo diagnóstico, 12 aprobadas. Código 0. | `57a2cc469eff338ac800601da2c0528dc122b60b4205ec07b116fb591909fe37` |
| `225-s81h-trace-diag-3.log` | Mismo diagnóstico, 12 aprobadas. Código 0. | `c0d22c0e14fbc29bc51d3a8f02e18269c76ab494765258b491778eb6e2b1de87` |
| `226-s81h-candidate-manifest-after.txt` | Manifiesto final, idéntico a `222`. | `681e9f0c02aa605c2aa78af752556f77ad1c1415d847aec62b89c83f8a20b9ac` |

**Análisis del fallo, sin cambios de código.** La sonda `_trace_probe.py` abre en un proceso nuevo el `lifespan` real, con pool y checkpointer sobre el PostgreSQL de pruebas. Ejecuta cinco grafos (`req-a`, `req-b`, `req-d1`, `req-err` y `req-cancel`) y un acierto de idempotencia (`req-d2`), y después cuenta los `thread_id` distintos en `checkpoints`. En este caso faltó un hilo. La aserción previa, que comprueba que el acierto no crea spans `graph.`, pasó. `test_trace_correlation_s13.py` y `_trace_probe.py` no cambian entre `205` y `222`, y la misma prueba aprobó en `207`. Aislada, aprueba en tres de tres ejecuciones. El fallo es, por tanto, intermitente y solo se ha observado dentro de la suite completa. No se determinó la causa. Una hipótesis, sin acreditar, es una carrera entre la cancelación de `req-cancel`, o el error de `req-err`, y la escritura del primer checkpoint, que la corrección H5 de `checkpoints.py`/`main.py` podría haber hecho visible o no. Tampoco puede descartarse que la intermitencia sea anterior a H3/H5.

**Pasos no ejecutados**, por la regla de detención ante un fallo material: Ruff global, Go, React, integración Go→Python, diferencial AC21 (conjuntos A y B) y sonda D2. Tampoco se repitió la suite completa para buscar un resultado verde. Las evidencias dirigidas de H3/H5 (`verify-s13r-h3h5-1208`) siguen vigentes como tales, pero no sustituyen la regresión integrada.

**Resultado.** La candidata 222 **no acredita** 8.1. La acreditación integrada vigente sigue siendo la de la candidata 205, que no incluye H3/H5. Antes de una nueva ejecución hace falta diagnosticar la intermitencia de `test_trace08`, con autorización para el alcance que el propietario decida.

**Recursos.** Por no haber operaciones destructivas, siguen activos los recursos propios del proyecto `verify-s13r-impl-1207a`: el contenedor `verify-s13r-impl-1207a-api-db-1` (`0c3d35d0ab27`, healthy, sin puertos publicados), la red interna `verify-s13r-impl-1207a_offline` (`66c4432a1b6e`) y el volumen anónimo de PostgreSQL `364b33b8…6b12`. Para retirarlos hace falta la autorización del propietario.

### Diagnóstico de `test_trace08` (fallo intermitente del registro `224`)

2026-12-08 UTC. El diagnóstico se limitó a `test_trace08_a_cache_hit_creates_no_execution`, en tres ciclos. Usó el `api-db` aislado existente del proyecto `verify-s13r-impl-1207a` y solo selecciones dirigidas, sin repetir la suite completa. Se mantuvieron los mismos controles que en 222: H3 reutilizado tras comprobar sus huellas, `env -i`, configuración Docker vacía, `--env-file /dev/null`, `--pull never`, `--no-deps`, `flock` sobre `HEAVY_LOCK` y EXT4 en 0 antes y después de cada ejecución. Proveedores simulados, sin llamadas facturables, exportaciones, cambios de código del repositorio ni commits. El manifiesto de la candidata sigue idéntico a `222`.

**Instrumentos de diagnóstico** (`.verification/s13r-trace08/`, ignorado por Git, fuera del repositorio):
- `diag_probe.py` es una copia de `tests/_trace_probe.py` con instrumentación de observación. Relaciona cada solicitud con su `thread_id` y registra las llamadas `aput`/`aput_writes` del saver por hilo (iniciadas, completadas y canceladas), las tareas pendientes al terminar `req-cancel`, los hilos presentes en `checkpoints` antes y después del cierre del `lifespan`, y cada salida de `AsyncPregelLoop` (excepción y si la salida queda desacoplada).
- Tiene dos estímulos explícitos y solo de diagnóstico: `DIAG_DELAY` añade una latencia a cada escritura de checkpoint para simular una base lenta, y `DIAG_DURABILITY` fuerza el modo de durabilidad de `ainvoke`.
- `test_diag_trace08.py` ejecuta la sonda N veces con el mismo entorno que el fixture original. `compose.trace08.yml` monta el directorio y `run-trace08.sh` es una derivación de `run-api.sh` con los mismos controles.
- SHA-256 finales: `diag_probe.py` `bc91efda3a18eaa3707ed9e4e7db6751f31f596bdbf841672ac043df2061dd58`, `test_diag_trace08.py` `904d6e00a6096f3c870d2cfd7297ec48b033addf163e960a661bd1eb12803fd7`, `compose.trace08.yml` `41c1a98a715ac468a0e6830f0c9c0350e5e5f28709652f7ddb362ff9d8587388`, `run-trace08.sh` `036d6f32fc3a22b30a367c52b7625e95f0ca698124f95e9d29cb300f64440c76`. La sonda creció por ciclos: la versión final contiene la instrumentación de los tres, y las versiones intermedias no se conservaron por separado.

| Ciclo | Registro | Estímulo | Resultado | SHA-256 |
|---|---|---|---|---|
| 1 | `227-t08-c1-control.log` | Ninguno, 10 ejecuciones. | 10/10 con 5 hilos. Al terminar `req-cancel` como cancelada siguen pendientes cinco corrutinas `AsyncPregelLoop._checkpointer_put_after_previous`. | `9e82edd7bc4faafd3e6fdf2b01c4bc799795747f6dfd9397e8b9cc3138f80b1c` |
| 1 | `228-t08-c1-delay.log` | `DIAG_DELAY=0.3`, 3 ejecuciones. | 3/3 con **4 hilos**. Falta siempre `req-cancel`, ya antes del cierre del `lifespan`. Sus escrituras se inician pero ninguna termina. `req-err` completa todas las suyas. | `04f81da70c00bf01be6e749524174adad5036737ae8e51b703dc1db555e01546` |
| 2 | `229-t08-c2-mechanism.log` | `DIAG_DELAY=0.3`, 3 ejecuciones. | 3/3 con 4 hilos. Solo la salida del bucle de `req-cancel` queda desacoplada (`CancelledError` con su `exit_task` ya terminada al lanzarse). Las de `req-a`, `req-b`, `req-d1` y `req-err` (`RuntimeError`) no se desacoplan. La excepción que recibe la sonda no transporta la tarea de salida. | `b254873603231b38aed347b71d027c60102553d06116f6753a62eff47f028c46` |
| 3 | `230-t08-c3-async-red.log` | `DIAG_DELAY=0.3` y `DIAG_DURABILITY=async`, el valor por defecto que usa el producto. | **RED** 3/3: 4 hilos, falta `req-cancel` y se completan 0 de sus escrituras. | `b4c87a214946c58ee90cc944187aa1349e31f9af0f0cf50fbdbce2e0bc96cf24` |
| 3 | `231-t08-c3-sync-green.log` | `DIAG_DELAY=0.3` y `DIAG_DURABILITY=sync`. | **GREEN** 3/3: 5 hilos y se completan las 9 escrituras de `req-cancel`, aunque la salida sigue desacoplada. | `a3adf5ba61ddb6165ecba27c0e60fb7c96cc4c71e27fe114e81832b9436fda3c` |

Salidas JSON (`.verification/s13r-trace08/out/`): `c1-control.json` `0385e206…b3c7`, `c1-delay.json` `0a1e6cc7…cef9cac`, `c2-mechanism.json` `b3438be9…a86aa25`, `c3-async.json` `1a40f2a1…d383`, `c3-sync.json` `1ea8581c…e4e7`.

**Causa.** LangGraph 1.x ejecuta `ainvoke` con durabilidad `async` por defecto, que es la que usa `engine.py`: la escritura de cada checkpoint se encola en segundo plano mientras avanza el paso siguiente. Al cancelar `req-cancel` durante la selección, la cancelación vuelve a llegar mientras `AsyncPregelLoop.__aexit__` espera esas escrituras. La espera se cancela y las escrituras pendientes quedan huérfanas: siguen en curso después de que la solicitud ha terminado como cancelada, sin ningún propietario que las espere. `_trace_probe.py` cuenta los hilos en `checkpoints` sin un punto de sincronización con esas escrituras, y `test_trace08` exige exactamente 5. Si la base responde despacio, como puede ocurrir con la carga de la suite completa, el recuento llega antes que la escritura y aparecen 4 hilos. La firma coincide con `224` (4 frente a 5). Con durabilidad `sync`, las escrituras anteriores a la selección ya están confirmadas cuando llega la cancelación y el hilo aparece siempre.

**Clasificación.**
- **Prueba (sonda y aserción):** es el origen directo del fallo. La aserción `== 5` presupone que el checkpoint de la ejecución cancelada termina antes del recuento, algo que ni el producto garantiza ni la especificación exige. LG «Cancelación» establece que, ante una cancelación, «los checkpoints técnicos pueden conservarse como diagnóstico», lo que es una posibilidad, no una obligación.
- **Producto:** el comportamiento observado (escrituras de checkpoint huérfanas tras una cancelación) no incumple ningún requisito acreditado, pero queda registrado como observación. Esas escrituras pueden coincidir con el cierre del pool en el `shutdown`.
- **Interferencia entre pruebas:** no hay interferencia de datos. Filas ajenas solo podrían aumentar el recuento, y la sonda borra sus tablas al terminar. La única influencia plausible es la de carga y tiempos dentro de la suite completa.
- **H5:** no interviene. El hilo falta antes de iniciarse el cierre (`missing_before_shutdown`), la sonda no adquiere historial ni retrieval, y `_trace_probe.py` y `test_trace_correlation_s13.py` no cambian entre `205` y `222`. La intermitencia es latente y anterior a la corrección H3/H5. Que `207` aprobara depende de los tiempos de aquella ejecución.

**Corrección.** No se aplicó, porque todas las vías posibles quedan fuera de lo autorizado:
- forzar `durability="sync"` en `engine.py` cambia el comportamiento productivo del motor y su latencia sin que la especificación lo exija, así que requiere una decisión del propietario y su reflejo en OpenSpec;
- aceptar 4 o 5 hilos en `test_trace08` relajaría la aserción;
- esperar en la sonda las escrituras huérfanas obligaría a acoplarse a internos de LangGraph o a sondear la base, porque la excepción no transporta la tarea de salida;
- esperar en la sonda a que el checkpoint previo a la selección sea visible antes de cancelar exigiría un sondeo equivalente.

La decisión corresponde al propietario. 8.1 sigue abierta.

**Limitaciones.**
- La latencia de 0,3 s es un estímulo simulado. Se infiere, sin observarse directamente, que la carga de la suite completa produce el mismo efecto: `224` no registra qué hilo faltó.
- No se identificó qué capa vuelve a entregar la cancelación durante `__aexit__` (Starlette, anyio o el supervisor de la estrategia). El mecanismo se observó en su efecto (`exit_task` cancelada) y no en su origen.
- Los fakes no reproducen la latencia real de un proveedor.
- El diagnóstico no acredita ningún otro resultado de 8.1.

**Recursos.** No se crearon recursos persistentes nuevos: los contenedores `run` se retiraron por `--rm`. Siguen activos solo el contenedor `verify-s13r-impl-1207a-api-db-1` (`0c3d35d0ab27`, healthy y sin puertos publicados), la red interna `verify-s13r-impl-1207a_offline` y el volumen anónimo `364b33b8…6b12`. La sonda borra sus tablas de checkpoint al terminar cada ejecución. EXT4 en 0.

### Corrección de `test_trace08` (autorizada por el propietario)

2026-12-08 UTC. El propietario autorizó corregir exclusivamente `test_trace08_a_cache_hit_creates_no_execution` para alinearla con LG «Cancelación»: ante una cancelación, «los checkpoints técnicos pueden conservarse como diagnóstico». No cambian el código de producción, la durabilidad ni OpenSpec. No se añadieron sleeps ni reintentos al repositorio y no se ejecutaron suites completas. Se mantuvieron los controles: H3 reutilizado, `env -i`, configuración Docker vacía, `--env-file /dev/null`, `--pull never`, `flock` sobre `HEAVY_LOCK`, EXT4 en 0 y el `api-db` aislado existente.

**Cambio.**
- `tests/test_trace_correlation_s13.py::test_trace08` dejaba de comprobar «exactamente 5 hilos». Ahora obtiene el `thread_id` de cada ejecución a partir de su único `graph.run`, mantiene la comprobación de que el acierto `req-d2` no crea ningún span `graph.` y exige que `checkpoints − {hilo de req-cancel}` sea **exactamente igual** al conjunto de hilos de `req-a`, `req-b`, `req-d1` y `req-err`. Así comprueba la identidad de los hilos, no un recuento ni un rango, y sigue detectando un hilo faltante de una ejecución no cancelada y cualquier hilo ajeno, como el que crearía un acierto de caché. También comprueba que `threads_in_checkpoints` coincide con ese conjunto.
- Solo es opcional la presencia del hilo cancelado, conforme al contrato. `req-err`, que termina por error sin cancelación, se mantiene obligatoria: su salida de LangGraph espera las escrituras (`228`–`230`).
- Para comparar identidades, `tests/_trace_probe.py` añade un único campo, `checkpoint_threads`, con los `thread_id` distintos de `checkpoints`. Es aditivo y no altera el resto del informe.
- La observación del diagnóstico sobre las escrituras de checkpoint huérfanas tras una cancelación se conserva sin cambios. La corrección no la resuelve en el producto.

**Estímulo de verificación** (`.verification/s13r-trace08/`, ignorado por Git). `launch_stim.py` (SHA-256 `993501c06690a86bc0da6ec481bc5aafee5fcafd4fe64cf78ea1db8dbfbbe5e8`) añade una latencia de 0,3 s a `AsyncPostgresSaver.aput`/`aput_writes` y ejecuta el `tests/_trace_probe.py` real con la durabilidad `async` por defecto del producto. `test_t08_stim.py` (`2e84088dd4e82e9c3bfeaf1f86087a647ac9642006962f2c2fd2a5d18040e478`) importa sin copiarlos las pruebas y el fixture reales de `test_trace_correlation_s13.py` y solo redirige `PROBE` al lanzador. Es el mismo estímulo que reprodujo el fallo en `228`–`230`.

| Registro | Resultado | SHA-256 |
|---|---|---|
| `232-t08-fix-red-async-delay.log` | **RED**, con la prueba original, durabilidad `async` y estímulo: `test_trace08` falla con `assert 4 == 5` y las otras 11 aprueban. Código 1. | `1241496f43a12c7bd014babc13228143cdeb9ec394f5e603716b1175e9251fc9` |
| `233-t08-fix-green-async-delay.log` | **GREEN**, con la prueba corregida y el mismo estímulo: 12 aprobadas, `test_trace08` incluida. Código 0. | `c970e750c645fb5dd41cbaed1e0f360c62d1011dc64e358210f8f87a4ebe31c3` |
| `234-t08-fix-green-nostim.log` | Ejecución interrumpida desde fuera (código 137 del shell) tras crear el contenedor, sin resultado de pruebas. No quedó ningún contenedor residual. Se conserva y no se presenta como evidencia. | `e880b291c449264f94dd6e869efe937fe7dee142a9052d002a54e9906d22acf3` |
| `236-t08-fix-green-nostim.log` | GREEN sin estímulo, con el archivo real mediante el arnés: 12 aprobadas. Código 0. | `12e76b36dc922a899c4db01b5c089758bb01c896eddf3aa50080512ecb40958f` |
| `237-t08-fix-lint.log` | `ruff check` de los dos archivos editados: `All checks passed!`. Código 0. | `44969ab61819bf4dca32197973e2b065852501dbaab9d826db5bd5391a4961bb` |
| `238-t08-fix-format.log` | `ruff format --check` de los dos archivos: «2 files already formatted». Código 0. | `0f4009c52cdd55245f6fb2eac43501f8efca4822ac05f6a9cb4ce1186f86a5f6` |

**Candidata.** Frente al manifiesto `222` solo cambian `tests/test_trace_correlation_s13.py` (`3c352496…73db` → `458d71384937f3a1cf26740cfaec57f658acca49cedc2b3d251a6353f760c304`) y `tests/_trace_probe.py` (`946e4adb…0e27` → `692f70de240f50af3d6562ff680c01732b23931d7153652f5db8378c53e2b709`). Es una candidata nueva y la regresión integrada de 8.1 deberá ejecutarse sobre ella.

**Limitaciones.**
- `233` no imprime el conjunto de hilos. Que la rama opcional, sin el hilo cancelado, se ejercite con el estímulo se infiere de `232`, con el mismo estímulo y 4 hilos, y de `228`–`230`, con 3/3 sin `req-cancel`. La rama con el hilo presente corresponde al comportamiento sin estímulo (`227`, 10/10).
- No se ejecutó un control negativo con un acierto de caché que cree un hilo, porque exigiría cambiar el código de producción. La detección se apoya en la igualdad exacta de conjuntos.
- Las pruebas dirigidas no sustituyen la regresión integrada pendiente. **8.1 sigue abierta.**

**Recursos.** Sin cambios: siguen activos `verify-s13r-impl-1207a-api-db-1` (healthy, sin puertos publicados), la red interna `verify-s13r-impl-1207a_offline` y el volumen anónimo `364b33b8…6b12`. No quedan contenedores `run`. EXT4 en 0.

### Candidata 239 · Regresión integrada final, posterior a H3/H5 y a la corrección de `test_trace08` (resultado acreditado)

2026-12-08 UTC, rama `feature/session-13-audit-remediation`, HEAD y árbol en `b027dd6`/`01341efb`. Esta sección supersede a la candidata 205 como versión acreditada de 8.1. Las secciones anteriores, incluida la candidata 222, se conservan como historial.

**Identificación.** `239-s81t-candidate-manifest.txt` (SHA-256 `e89af4d7ba8e8ec5f6fb54ba6def19d4c243446e3584f82cf61f7cc05ff6656f`) se generó con el mismo `manifest.sh` (`95f54c6b…c867d`, sin cambios) y lista HEAD, árbol y 57 archivos. Frente a `222` cambian exactamente `tests/test_trace_correlation_s13.py` (`458d7138…0c304`) y `tests/_trace_probe.py` (`692f70de…b2709`), con las huellas registradas en «Corrección de `test_trace08`». Frente a `205`, la candidata incorpora además los cinco archivos de H3/H5. No cambia ningún archivo Go o React, ni el Compose, los arneses o las especificaciones. Al terminar, `251-s81t-candidate-manifest-after.txt` es idéntico byte a byte.

**Controles.** Proyecto `verify-s13r-impl-1207a`. Al empezar existían solo los recursos registrados tras la corrección de `test_trace08`: `api-db` `0c3d35d0ab27`, healthy y sin puertos, la red interna `offline` y el volumen anónimo `364b33b8…6b12`. H3 operativo se reutiliza: las huellas de `h3-selftest.log` (`b88256e3…`), `h3-sentinels.log` (`c363fb72…`) y `h3-topology.log` (`57dba35a…`) coinciden con 0.2, conservan sus tres PASS, y `docker-compose.verify.yml` y `verification/verify-h3.sh` no cambian desde `b027dd6`. Las sondas y comparadores de 8.1 (`run-api.sh`, `compose.logdiff.yml`, `compare_logdiff.py`, `compare_d2.py`, `s13r_logdiff.py`, `basetests/*` y `test_s13r_d2_judge_adapter.py`) y las cinco salidas de la base conservan las huellas registradas en la candidata 205. Los comandos se ejecutaron con `verification/verify-s13-remediation.sh` y `.verification/s13r-8.1/run-api.sh`: imagen API local `462cd0d31799`, `env -i`, configuración Docker vacía, `--env-file /dev/null`, dotenv enmascarado, `--pull never`, `--no-deps`, `flock` sobre `HEAVY_LOCK` y EXT4 en 0 antes y después de cada ejecución. El arnés de integración recreó `api-db` en las redes `offline` e `integration` y creó ambos fixtures Python desde cero con la candidata. Volvió a comprobar la pertenencia, la salud y la ausencia de puertos de PostgreSQL y Redis. Proveedores simulados, sin llamadas facturables, exportaciones, migraciones, limpieza ni commits.

**Reutilización.** Siguen vigentes como evidencias dirigidas las de R1–R4 (`verify-s13r-r{1..4}-1208`), las de H3/H5 (`verify-s13r-h3h5-1208`, con las pruebas de PostgreSQL efímero que allí quedaron fuera de alcance), el diagnóstico de `test_trace08` (`227`–`231`) y su corrección (`232`–`238`). No se repitieron sus RED. La suite completa `240` vuelve a ejecutar todas sus pruebas junto con las demás. El lint Go no se repitió: `api_stream_integration_test.go` conserva la huella de `150`, `205` y `222` (`bd50bd0d…0b29`), no hay archivos Go nuevos y sigue vigente `154`.

Todos los comandos terminaron con código 0. Registros en `.verification/evidence/verify-s13r-impl-1207a/`:

| Registro | Resultado | SHA-256 |
|---|---|---|
| `239-s81t-candidate-manifest.txt` | Manifiesto inicial: 57 archivos y dos diferencias con `222`, ambas de la corrección de `test_trace08`. | `e89af4d7ba8e8ec5f6fb54ba6def19d4c243446e3584f82cf61f7cc05ff6656f` |
| `240-s81t-api-full.log` | `api-test -q -rs`: **3.422 aprobadas, 8 omitidas y 0 fallidas** en 242,40 s. Frente a `224`, la prueba que fallaba (`test_trace08`) aprueba con las demás. Son 4 más que `207`, por las pruebas nuevas de H3/H5. Las 8 omisiones son las de siempre: Compose raíz, Compose secundario y `estimator-web-go` no montados, y el arnés S12 no montado. Ninguna corresponde a PostgreSQL. Los dos avisos conocidos son la deprecación de Starlette y `LogfireNotConfiguredWarning` del camino inerte. | `0822d9f9b783df534a320757132e7b93d099bc5c473a5fa93c488236fe944adf` |
| `241-s81t-api-lint.log` | Ruff global, `All checks passed!`. | `356da6796aa417ccfc23b4eec27da068d42890c2f9721412cba3cd919bace028` |
| `242-s81t-react-test.log` | Vitest: 11 archivos y 175 pruebas aprobadas, igual que `209`. | `6a971113a33abe312bc1811059375ce2445b90097fd59ab1f3befbdbf6191007` |
| `243-s81t-web-test.log` | `go test -count=1 ./...`: los mismos ocho paquetes que `210`, todos `ok`. | `a942b3b39b4be3eee232a2a202c6cf9402f6a3d79a922649531fd22d4ea442c7` |
| `244-s81t-integration.log` | Go→Python: 4 pruebas y 12 subcasos aprobados, 0 fallos. Su conjunto de nombres es idéntico al de `211` (comparación de las 16 líneas `--- PASS`). | `5dd9bada9412a692580470e167fc9297273f9afefe70e4c5540815b61ffd1479` |
| `245-s81t-logdiff-actual.log` | Conjunto A del diferencial sobre la candidata: 372 aprobadas. | `c10e63cec3f6e037f906fe189256ee269d88843b24451622e41c6902ff76a661` |
| `246-s81t-logdiff2-actual.log` | Conjunto B, con las copias de las pruebas adaptativas de la base: 291 aprobadas. | `8ef3311675da6842a3af09c10a1e02546ba32a7b3a45c9d11aff7f928ba64fe2` |
| `247-s81t-d2-adapter-actual.log` | Sonda D2 (juez manual con `AsyncOpenAI` real sobre `httpx.MockTransport`): 3 aprobadas. | `20b859a90e16b68b4f9dd6c7c2d2ab5d891e121e49809cbf121e886638e8be99` |
| `248-s81t-logdiff-strict.log` | A frente a la base (`163`/`164`), sin separar eventos: 371 nodos y 2.856 eventos en ambos. **GG OK, RG OK, `request_id` OK, 0 `server_request_id`, 0 eventos nuevos y 0 campos ajenos: PASS**. | `24a4b00882d7c79d3f9c9fefd08a2e194b9dbb888e5ccbafed5058f20529f16b` |
| `249-s81t-logdiff2-strict.log` | B frente a la base (`174`/`175`): 291 nodos y 1.710 eventos en ambos. **Mismo resultado: PASS**. | `36acb3be139ddeb983936f774ffd1c7448e89f598f06168f896b8a27b0a8bc10` |
| `250-s81t-d2-compare.log` | D2 frente a `d2-base.json`, en los tres casos: evento del logger, envíos, modelos y confianza idénticos campo a campo, con `selection_detail` interno informado aparte como en `217`. **PASS**. | `8543dd44ab5c293cf961b27a404f33ddbfa3fdd6bf8c68934bef9f8aa9438a5a` |
| `251-s81t-candidate-manifest-after.txt` | Manifiesto final, idéntico a `239`. | `e89af4d7ba8e8ec5f6fb54ba6def19d4c243446e3584f82cf61f7cc05ff6656f` |
| `252-s81t-docker-inventory.log` | Inventario Docker final del proyecto y EXT4 en 0. | `ecb08154cfcc2239778f56ba738f4a4d85e7b99a927db4b7eb57b580520a8a14` |

**Diferencial AC21 (GG y RG de T20).** Se usaron las mismas sondas, el mismo comparador y las salidas de la base de la candidata 205, con huellas comprobadas. Salidas nuevas de la candidata: `actual-t.json` `516033fc…d336a`, `actual2-t.json` `ae583769…915cb` y `d2-actual-t.json` `100c180d…214c`. Esta última es byte a byte igual a `d2-actual-r.json` de 205. Las dos primeras difieren en bytes de `actual-r.json`/`actual2-r.json` solo en valores que el comparador normaliza: con la misma comparación, ambas dan PASS. Con los interruptores apagados, la candidata conserva los eventos y valores históricos y el `request_id` local, y no emite `server_request_id`. La salida coincide con la base con la allowlist ampliada de T20, sin campos ajenos. La suite `240` incluye la cobertura de privacidad y correlación del bloque 2: el UUID de servidor compartido por `graph.run` y los cinco nodos con el grafo activo, y la ausencia de identificadores de cliente en los spans.

**Resultado.** Sin regresiones atribuibles con los interruptores apagados en Python, Ruff, Go, React ni en la integración Go→Python. El diferencial del logger y la sonda D2 conservan la salida histórica. La candidata 239, que incluye R1–R4, H3/H5 y la corrección de `test_trace08`, **acredita 8.1** (AC21, AC22).

**Limitaciones.**
- Las de 8.1, R1–R4 y H3/H5: fakes y transporte simulado sin valor semántico, diferencial del logger limitado a los módulos de los conjuntos A y B, y reloj de lifecycle fijado por la conftest.
- La comparación con la base reutiliza las salidas ya registradas y no vuelve a ejecutar la base.
- `test_trace08` aprobó en una única ejecución de la suite completa, sin el estímulo de latencia. La rama sin el hilo cancelado se ejercitó solo con el estímulo dirigido (`233`).
- La observación de producto sobre las escrituras de checkpoint huérfanas tras una cancelación sigue abierta: la corrección de la prueba no la resuelve.
- Esta acreditación no cubre 8.3 (validación estricta de cierre y auditoría independiente) ni 8.4.

**Recursos.** Sin operaciones destructivas, siguen activos los recursos propios del proyecto `verify-s13r-impl-1207a` (`252`). Son cinco contenedores, todos healthy y con 0 puertos publicados: `api-db` `e8e65c6798d7`, `web-db` `6254bbb5d271`, `integration-redis` `74dd93fe6d9d`, `integration-fixture` `c3a46526aaf2` e `integration-s13-fixture` `40bdf183a09d`. También quedan las redes internas `integration` (`2c27b328fd17`) y `offline` (`66c4432a1b6e`), el volumen `web_go_cache` y el volumen anónimo de PostgreSQL `364b33b8…6b12`. No quedan contenedores `run`. Para retirarlos hace falta la autorización del propietario. Se retiraron después con esa autorización (8.2, «Recursos temporales», «Cierre definitivo tras la candidata 239», `253`–`255`).

## 8.2 · Trazabilidad y cierre de la verificación

### Hallazgos y correcciones

| Hallazgos de auditoría | Corrección documental y hallazgo de implementación | Criterios |
|---|---|---|
| R01, O04, N01, V06 | C03 · A2 (fuentes y transporte de exportación), A7 (propiedad de la configuración de proceso) | AC01–AC04, AC21 |
| R02, O03 | C03 · A1 (privacidad y propagación), A7 (instrumentación por aplicación) | AC01, AC02, AC16 |
| R03, O01, V02 | C01 · A5 (snapshot, destino, origen y replay) | AC08, AC12 |
| R04, O02, V01 | C02 · A3 (cota, correctivo y frontera SDK), A5 (vigencia y tarifa) | AC05–AC09 |
| R05, R06 | Garantías conservadas de A4 (integridad, versión y aislamiento de claves) | AC10–AC12, AC21 |
| R07, O06, V05, G01 | C05 · A6 (cancelación, confirmación y terminal), A3 (consumo observado) | AC09, AC13, AC14, AC17, AC22 |
| R08, O05, N03, V03, V04 | C04/C03 · A7 (plazo, propiedad, aislamiento de recursos y aplicaciones) | AC02, AC15–AC17, AC21 |
| R09 | C05 · A9 (documentación y atributos del juez) | AC19, AC20 |
| R10 | C03 · A1, A2 (clasificación por aserción, en especial jerarquía, UUID y exportación). Puerta transversal de evidencia | AC01–AC04, AC23 |
| N02 | Garantía conservada en A5 (resolución y plazo; C01 para la procedencia) | AC08 |
| N04 | Garantía conservada en A3 (envío y medición por separado) | AC05–AC09 |
| Compatibilidad histórica de F10 | A8 (clasificación, `store` e identidad de completions) | AC18, AC19 |
| Auditoría de implementación H1–H6 | R1 (H1: completions rechazadas por presupuesto), R2 (H2: snapshot de recuperación y calidad; H3: uso y procedencia en los almacenes), R3 (H4: consumo del juez con fallback), R4 (H5: orden de cierre inverso a la adquisición efectiva; H6: prueba conjunta de checkpoint por REST). Regresión integrada en la candidata 205 y, tras la corrección final H3/H5 y la de `test_trace08`, en la candidata 239 | AC05, AC08, AC09, AC12, AC15, AC17, AC20, AC21, AC22 |

### Criterios y evidencia

Los identificadores numéricos remiten a los registros y sus huellas en las secciones anteriores. RG significa RED/GREEN y GG, GREEN/GREEN. Los resultados GREEN cubren las aserciones ejecutadas sobre el candidato que carecen de una comparación equivalente en la base.

| Criterio | Tarea y evidencia | Clase y observación |
|---|---|---|
| AC01 | 2.1–2.2, 3.1–3.2 y 7.2 · `103–105`, `109–111`, `145` | RG de canarios, filtro y preimportación. GG de cabeceras históricas. GREEN de redacción de los atributos nuevos. |
| AC02 | 2.1–2.2 y 3.2 · `103–104`, `111`, `196` | GG de la jerarquía con IDs reales. RG del UUID de servidor y de la instrumentación de la segunda aplicación activa. |
| AC03 | 3.1–3.2 · `109–111` | RG de rechazo sin efectos y transporte. GG de los controles, del proveedor ajeno intacto y de la ausencia de envíos en condiciones históricas. |
| AC04 | 3.1–3.2 · `109`, `111` | GG de cero conexiones y spans en memoria. RG de medición desactivada y claves de recurso. |
| AC05 | 4.2 y 4.4 · `118`, `125` y R1 (`red.log`, `green.log`) | RG de límites, falta de base y persistencia o reutilización de completions rechazadas. GG del techo exacto, del rechazo con uso conservado y del acierto legítimo. |
| AC06 | 4.2 y 4.4 · `118`, `125` | RG del tamaño efectivo del correctivo y del saldo que impide el segundo envío. |
| AC07 | 4.3 · `118`, `120`, `125` | RG de la petición única de selección. GG de reintentos y fallback de los demás recorridos. |
| AC08 | 4.1 y 4.4 · `118`, `125` y R2 (`red-final.log`, `green-final.log`) | RG de plazo, destino y replay, y del snapshot de recuperación y calidad fijado por petición (H2). GG de resoluciones y aciertos históricos indicados en el bloque 4. GREEN de las variantes de procedencia sin representación equivalente en la base. |
| AC09 | 4.2, 4.4, 5.1–5.2 y 7.2 · `118`, `125`, `130–131`, `201` y R3 | RG del consumo y terminal después de escrituras exteriores en ASGI, y del consumo del juez con el primario fallido y el fallback. GREEN de la prueba conjunta por REST/SSE en Go→Python. |
| AC10 | 1.1 y 1.3 · `96`, `98` | RG de las infracciones de selección, incluidas ambas infracciones de la fila duplicada descartada. |
| AC11 | 1.1 y 1.3 · `96`, `98` | RG de degradación explícita y discrepancia narrativa. GG de los controles de validación y fallo fatal. |
| AC12 | 1.1–1.3 y 4.1 · `96`, `98`, `118`, `125` y R2 | RG de entradas antiguas y procedencia, y del uso exigido junto a la procedencia en ambos almacenes (H3). La idempotencia que queda tras la primera aserción fallida en la base cuenta como GREEN para esa aserción. |
| AC13 | 5.1–5.2 · `130–131` | RG de 499, liberación y escritura no iniciada ante desconexión en `from-transcript`. |
| AC14 | 5.1–5.2 · `130–131`, `201` | RG en fronteras de escritura y GG del estado conversacional y de confirmaciones históricas. |
| AC15 | 6.1–6.2 · `134–135`, `139` y R4 | RG de cuotas, prioridad, titularidad y adquisición parcial. RG del orden inverso a la adquisición efectiva (H5). GG histórico del cierre normal tras fallo de inicialización. |
| AC16 | 3.2 y 6.1–6.2 · `111`, `134–135`, `139` | RG de supervivencia y alta durante el último cierre. GG de concurrencia PostgreSQL con barrera. |
| AC17 | 6.1–6.2 · `83`, `135` y R4 | GREEN de la aserción conjunta de saneamiento, ausencia de escrituras y uso observado. Los intentos `80–82` son diagnósticos del arnés, sin comparación RED contra la base. R4 (H6) la completa por la ruta REST con historial SQL y logger de producción, GREEN/GREEN. |
| AC18 | 4.4 · `121` y F10 | GG histórico de la prueba conservada de identidad por `store` y límites de salida. |
| AC19 | 7.3 · inspección de arquitectura §5c | Inspección cruzada con el informe archivado de S13, descrita en «Reconciliación dirigida posterior». |
| AC20 | 7.1–7.2 · `144–145` y R3 (`red.log`, `green.log`) | RG de los atributos del selector y juez, y de los envíos y del consumo parcial o desconocido del juez con fallback. GG de la invocación única, retorno a las anclas, aviso saneado y envío único medido. |
| AC21 | 1.2, 2.1, 3.2 y 8.1 · `98`, `104`, `111`, `188`, `192–193`, `196`; candidata posterior a R1–R4: `205`, `207`, `215–218`; candidata final: `239`, `240`, `248–251` | GG de claves, logger histórico y apagado. RG de los campos seguros de T20 y del UUID en el grafo activo. |
| AC22 | 4.3, 5.1–5.2 y 8.1 · `120`, `130–131`, `196–201`; candidata posterior a R1–R4: `205–211`, `218`; candidata final: `239–244`, `251` | GG de la regresión histórica y RG de la cancelación en ASGI. GREEN de la frontera activa Go→Python con barreras REST/SSE, lecturas independientes y terminal único. |
| AC23 | 8.2–8.3 · consolidación y validaciones históricas de 0.1 y «Reconciliación dirigida posterior»; cierre en 8.3: `261` (validación estricta) y veredicto de auditoría de la candidata 239 | Trazado. Validación estricta favorable y veredicto PASSED WITH FINDINGS registrado, con P2 resuelto (8.3). |

### Justificación de las clasificaciones

Las tablas de los bloques 2, 3 y 4 documentan por aserción la coincidencia con la base y el control positivo que alcanza la frontera correspondiente. En el bloque 5, las barreras reproducen la confirmación y la consulta siguiente observa el estado en ambos árboles. La ausencia de operaciones Redis posteriores en la base caracteriza el recorrido histórico sin detección de desconexión. La cancelación y su terminal se acreditan por separado como RG. En el bloque 6, la coexistencia de pools en GG se circunscribe al orden observado y la barrera concurrente acredita las dos ejecuciones en PostgreSQL. El cierre normal tras fallo parcial se apoya en el caso histórico. En el bloque 7, el juez se invoca y falla en ambos árboles antes de comprobar el retorno a las anclas y el aviso. Los atributos nuevos se clasifican aparte. En 8.1, el control base frente a base y la base con la allowlist ampliada distinguen la paridad histórica de la recuperación de campos de T20.

### Límites de la evidencia

- Los fakes y los datos sintéticos acreditan comportamiento observable dentro del arnés. La calidad semántica y el comportamiento operativo de proveedores reales quedan fuera de esa evidencia.
- La base para OpenAI es una estimación conservadora documentada para el destino exacto `gpt-4o-mini`, condicionada a vigencia y tarifa. El framing real del servidor queda fuera de la prueba. Anthropic carece de base para selección. Su adaptador se ejercitó con un fake aislado en el bloque 4.
- D2 usa el adaptador real de OpenAI con transporte sintético. El diferencial del logger se limita a las rutas de sus módulos. Con el motor apagado, D1 conserva el registro de fallos y cierres sin confirmar.
- Se mantienen los límites específicos de cada bloque sobre transporte de telemetría, barreras de escritura, reloj de lifecycle y cierres de recursos.

### Recursos temporales

Inventario comprobado en el proyecto `verify-s13r-impl-1207a` bajo `HEAVY_LOCK` y con EXT4 en 0. Las etiquetas Compose y el directorio de trabajo identifican los dos PostgreSQL, Redis y los dos fixtures Python. Las tres redes etiquetadas (`default`, `offline` e `integration`) carecen de contenedores ajenos. El volumen etiquetado `web_go_cache` carece de consumidores activos y el volumen anónimo de datos PostgreSQL se identifica por su montaje exclusivo en el contenedor propio `api-db`. La evidencia `202-s82-docker-inventory.log` tiene SHA-256 `11d4ebd1d99484bfaa22b82f300eaf7c64771daddc4a69d9db4e27b33f3198db`. Los registros y sus huellas se conservan en `.verification/`.

El propietario autorizó la retirada de los cinco contenedores, tres redes y dos volúmenes del inventario. Se reconfirmaron su propiedad, la exclusividad del volumen anónimo y los miembros de las redes antes de retirar los diez recursos por sus identificadores, bajo `HEAVY_LOCK`. El inventario posterior devolvió **0 contenedores, 0 redes y 0 volúmenes**, incluido el volumen anónimo. EXT4 se mantuvo en 0.

| Evidencia de cierre | Resultado | SHA-256 |
|---|---|---|
| `203-s82-evidence-before.sha256` | 1.180 archivos de evidencia y apoyo con huellas idénticas antes y después de la retirada. | `abef4535ee5a4d5242dd446ce5ad5991bda54bf8ac0bec12aad04980104b44ce` |
| `204-s82-docker-cleanup.log` | Verificación de propiedad, retirada autorizada, inventario posterior vacío, EXT4 en 0 y preservación de evidencias. Código 0. | `320ddb4d3ed7ba32b7078b9c7e5786636260632d87db6e67b52065c0070bbea5` |

**Cierre definitivo tras la candidata 205.** La regresión integrada de 8.1 volvió a levantar recursos del proyecto `verify-s13r-impl-1207a`. El propietario autorizó expresamente retirar únicamente cinco contenedores, dos redes y dos volúmenes. Bajo `HEAVY_LOCK`, en entorno limpio y con configuración Docker vacía, se volvió a confirmar la propiedad por la etiqueta `com.docker.compose.project` antes de retirar nada:
- los contenedores `integration-s13-fixture`, `integration-fixture`, `api-db`, `integration-redis` y `web-db`;
- las redes internas `integration` y `offline`, sin miembros ajenos;
- el volumen `web_go_cache`, sin consumidores;
- el volumen anónimo de datos `afa484f5…f481`, montado solo en el `api-db` propio.

Los nueve recursos se retiraron por su identificador, sin prune global. El inventario posterior devolvió **0 contenedores, 0 redes y 0 volúmenes** del proyecto, y el volumen anónimo ya no existe. Ningún otro proyecto `verify-s13r-*` conserva contenedores, redes ni volúmenes. EXT4 marcó 0 antes y después.

Las huellas de los 2.108 archivos de `.verification/`, tomadas antes y después de la retirada, son idénticas. Incluyen las evidencias de R1–R4 (`verify-s13r-r{1..4}-1208`), las de la candidata 205 (`205`–`218`), las sondas de 8.1 y las salidas base. No se ejecutaron pruebas ni se modificó código.

| Evidencia de cierre definitivo | Resultado | SHA-256 |
|---|---|---|
| `219-s82r-docker-cleanup.log` | Propiedad y exclusividad confirmadas, retirada de los 9 recursos, inventario posterior vacío, EXT4 en 0. Código 0. | `bfdda01bfc67708ed2924cdfe478155c6f2b2c16c1c790e4fbc5238c0ab28280` |
| `220-s82r-evidence-before.sha256` | 2.108 huellas antes de la retirada. | `9d455227ba2da5572815e437cf1c6f7a14a88009f8c0a04cb4f19c60dfcd5de3` |
| `221-s82r-evidence-after.sha256` | 2.108 huellas después de la retirada, idénticas byte a byte a `220`. | `9d455227ba2da5572815e437cf1c6f7a14a88009f8c0a04cb4f19c60dfcd5de3` |

Este cierre corresponde a la candidata 205. Después, la candidata 222, el diagnóstico y la corrección de `test_trace08` y la candidata 239 volvieron a levantar recursos del mismo proyecto. El cierre siguiente supersede a este como estado final.

**Cierre definitivo tras la candidata 239.** 2026-12-08 UTC. El propietario autorizó expresamente retirar únicamente los cinco contenedores, las dos redes y los dos volúmenes del registro `252`. El procedimiento se ejecutó bajo `HEAVY_LOCK`, con `env -i` y configuración Docker vacía. El script es `255-s82t-cleanup-script.sh` (SHA-256 `f842751ec80444556696cc2839bc588784b9230930c6ca9f720a32abec89bcee`). Antes de retirar nada, comprobó que el inventario del proyecto coincidía exactamente con `252` y reconfirmó la propiedad:
- los contenedores `integration-s13-fixture` `40bdf183a09d`, `integration-fixture` `c3a46526aaf2`, `api-db` `e8e65c6798d7`, `integration-redis` `74dd93fe6d9d` y `web-db` `6254bbb5d271`, con etiqueta de proyecto `verify-s13r-impl-1207a`, su servicio y el directorio de trabajo del repositorio;
- las redes internas `integration` `2c27b328fd17` y `offline` `66c4432a1b6e`, etiquetadas con el proyecto y sin miembros ajenos a esos cinco contenedores;
- el volumen `web_go_cache`, etiquetado con el proyecto y sin consumidores;
- el volumen anónimo de datos `364b33b8…6b12`, montado solo en el `api-db` propio.

Los nueve recursos se retiraron por su identificador, sin prune global. El inventario posterior devolvió **0 contenedores, 0 redes y 0 volúmenes** del proyecto, y el volumen anónimo ya no existe. Ningún proyecto `verify-s13r-*` conserva contenedores, redes ni volúmenes. EXT4 marcó 0 antes y después.

Se tomaron las huellas de los 2.163 archivos de `.verification/` antes y después de la retirada, excluidos los tres registros de este cierre, y son idénticas. Incluyen las evidencias de las candidatas 205, 222 y 239 (`205`–`252`), el diagnóstico y la corrección de `test_trace08`, las sondas de 8.1 y las salidas base. No se ejecutaron pruebas ni se modificó código. El script se copió a la carpeta de evidencias después de tomar la segunda huella.

| Evidencia de cierre tras la candidata 239 | Resultado | SHA-256 |
|---|---|---|
| `253-s82t-evidence-before.sha256` | 2.163 huellas antes de la retirada. | `59e10c9c9bd3fa87dbe964cfca3551985f7c5a1e75845d3a50f7e280fdeb61f1` |
| `254-s82t-evidence-after.sha256` | 2.163 huellas después de la retirada, idénticas byte a byte a `253`. | `59e10c9c9bd3fa87dbe964cfca3551985f7c5a1e75845d3a50f7e280fdeb61f1` |
| `255-s82t-docker-cleanup.log` | Inventario igual a `252`, propiedad y exclusividad confirmadas, retirada de los 9 recursos, inventario posterior vacío, huellas idénticas y EXT4 en 0. Código 0. | `0d401ee98d6ea8554674d0351d0864088e94987cad12a6a3a329f0687d7cb1e5` |

**Reconciliación con la auditoría.** Varios apartados de R1–R4 dejaron pendiente la verificación integrada: «queda en 8.1» en R3, «queda fuera de este alcance» en R4 y la candidata con R1 en 8.1. La candidata 205 la cerró. La candidata 239 la extiende a la corrección final H3/H5 y a la de `test_trace08`. Las tareas afectadas por los hallazgos H1–H6 (4.2, 4.4, 6.1, 6.2, 7.1 y 7.2) siguen completadas, y 8.1 está acreditada. 8.3 queda acreditada en su propia sección. Solo queda pendiente 8.4 (sincronización, archivo, publicación y PR con autorización del propietario).

La consolidación, el inventario posterior y el cierre definitivo tras la candidata 239 acreditan 8.2. Para ejecutar las pruebas dirigidas de P2, 8.3 volvió a levantar un `api-db` propio (registro `263`). Se retiró en el cierre final que sigue.

**Cierre final sobre la candidata 262.** Este cierre supersede al anterior como estado final de 8.2. Es la versión de la candidata con la que terminan 8.1 y 8.3: el manifiesto `262` (`18019213…b665`), recalculado antes de esta retirada, sigue idéntico byte a byte. La regresión integrada de la candidata 239 sigue vigente para ella, por los motivos que justifica 8.3.

2026-12-08 UTC. El propietario autorizó retirar únicamente los tres recursos del registro `263`. El procedimiento se ejecutó bajo `HEAVY_LOCK`, con `env -i` y configuración Docker vacía. El script es `267-s82f-cleanup-script.sh` (SHA-256 `038ea99e449de12f1c5156bd0045bc0e5115dd496d4503a513eca1ff1b0b9122`). Antes de retirar nada, comprobó que el inventario del proyecto coincidía exactamente con `263` y reconfirmó la propiedad:
- el contenedor `api-db` `ecc38ddbcdab`, con etiqueta de proyecto `verify-s13r-impl-1207a`, servicio `api-db` y el directorio de trabajo del repositorio, healthy y sin puertos;
- la red interna `verify-s13r-impl-1207a_offline` `3f135871a61a`, etiquetada con el proyecto y cuyo único miembro es ese contenedor;
- el volumen anónimo `e4a2cb4e…0137`, montado solo en el `api-db` propio.

Los tres recursos se retiraron por su identificador, sin prune global. El inventario posterior devolvió **0 contenedores, 0 redes y 0 volúmenes** del proyecto, y el volumen anónimo ya no existe. Ningún proyecto `verify-s13r-*` conserva recursos. EXT4 marcó 0 antes y después.

Se tomaron las huellas de los 2.176 archivos de `.verification/` antes y después de la retirada, excluidos los registros de este cierre, y son idénticas. Incluyen todas las evidencias hasta `264`. El script se copió a la carpeta de evidencias después de tomar la segunda huella. No se ejecutaron pruebas ni se modificó código. El veredicto PASSED WITH FINDINGS y las limitaciones pendientes de 8.3 se conservan sin cambios.

| Evidencia de cierre final | Resultado | SHA-256 |
|---|---|---|
| `265-s82f-evidence-before.sha256` | 2.176 huellas antes de la retirada. | `ecd3dd64670ef11e3309d1ef40d9490b975ae52179bcf658a6ce31af11edc16a` |
| `266-s82f-evidence-after.sha256` | 2.176 huellas después de la retirada, idénticas byte a byte a `265`. | `ecd3dd64670ef11e3309d1ef40d9490b975ae52179bcf658a6ce31af11edc16a` |
| `267-s82f-docker-cleanup.log` | Inventario igual a `263`, propiedad y exclusividad confirmadas, retirada de los 3 recursos, inventario posterior vacío, huellas idénticas y EXT4 en 0. Código 0. | `1451be20ee6f8705c781b5e3a0dc0de9d0370b63ebc11066429e8aaf66616d67` |

La consolidación y este cierre final, sin residuos Docker propios, acreditan 8.2 sobre la candidata 262.

## 8.3 · Validación estricta de cierre y auditoría independiente (AC23)

### Veredicto de la auditoría de la candidata 239

2026-12-08 UTC. La auditoría de implementación de la candidata 239 (manifiesto `239`/`251`), prevista en 8.3, obtuvo el veredicto **PASSED WITH FINDINGS**. El propietario lo comunicó con dos conclusiones: los hallazgos H1–H6 están resueltos y P2 debe corregirse. Esta sección no transcribe el informe ni otros hallazgos u observaciones que contenga, porque el informe no forma parte del cambio.

**Independencia limitada.** La auditoría la realizó otro asistente de IA, sin revisión humana ni externa. Trabajó sobre el mismo repositorio, la misma guía `AGENTS.md`, los artefactos del cambio y las evidencias de `.verification/` generadas durante la implementación. Su veredicto se apoya en parte en esas evidencias, que no produjo él. Es una verificación cruzada entre asistentes, no una auditoría independiente en sentido estricto.

### P2 · Recuento y conjunto de hilos en una sola lectura

**Hallazgo.** `tests/_trace_probe.py` obtenía `threads_in_checkpoints` (`count(distinct thread_id)`) y `checkpoint_threads` (`distinct thread_id`) con dos consultas separadas. LangGraph puede dejar escrituras huérfanas del checkpoint de `req-cancel` (diagnóstico `227`–`231`). Si una de ellas termina entre ambas lecturas, el recuento y el conjunto divergen y falla la aserción `threads_in_checkpoints == len(persisted)` de `test_trace08`, que es la misma intermitencia que se quería eliminar.

**Corrección.** Se hace una única consulta, `select distinct thread_id from checkpoints`. `checkpoint_threads` se construye con su resultado y `threads_in_checkpoints = len(checkpoint_threads)` se deriva de esa misma colección. Ambos campos y sus tipos se conservan en el informe. No cambia ninguna aserción: `test_trace_correlation_s13.py` mantiene su huella `458d7138…0c304`. No cambia el código de producción. `_trace_probe.py` pasa de `692f70de…b2709` a `017f2fa64e817c351fcc3c4ee1889d0914928fd95eeea374c363dfe708f753df`.

**Controles.** Proyecto `verify-s13r-impl-1207a`. H3 operativo se reutiliza tras comprobar las huellas de `h3-selftest.log` (`b88256e3…`), `h3-sentinels.log` (`c363fb72…`) y `h3-topology.log` (`57dba35a…`) y sus tres PASS. `docker-compose.verify.yml` y `verification/verify-h3.sh` no cambian desde `b027dd6`. La ejecución usó `env -i`, configuración Docker vacía, `--env-file /dev/null`, `--pull never`, `--no-deps` y `flock` sobre `HEAVY_LOCK`, con EXT4 en 0 antes y después de cada ejecución. Como los recursos se habían retirado en 8.2, `256` levantó solo un `api-db` propio con la misma imagen `b513c485…`: healthy, sin puertos y en la red interna `offline`. Los instrumentos del estímulo (`launch_stim.py`, `test_t08_stim.py`, `compose.trace08.yml` y `run-trace08.sh`) conservan las huellas registradas en la corrección de `test_trace08`. Solo hubo pruebas dirigidas y Ruff de los dos archivos de la sonda, sin suites completas, llamadas facturables, exportaciones ni commits.

| Registro | Resultado | SHA-256 |
|---|---|---|
| `256-p2-db-up.log` | Proyecto vacío al empezar. `api-db` `ecc38ddbcdab` healthy, sin puertos, en la red `offline` interna. EXT4 en 0. Código 0. | `0a3adcdba16be71583be8c0fcd09276b5c762779fae3b0c0425d6ed8f0a062e3` |
| `257-p2-trace-green.log` | `tests/test_trace_correlation_s13.py`, la única consumidora de la sonda, con el arnés: 12 aprobadas, `test_trace08` incluida. Código 0. | `cb4e2f84fc60140917c55f12c988fa109877dd48e55733bc16c17980d6aa725c` |
| `258-p2-trace-green-async-delay.log` | Las mismas pruebas reales con el estímulo de latencia de 0,3 s y la durabilidad `async` del producto, que en `232` reproducía la ausencia del hilo cancelado: 12 aprobadas. Código 0. | `e113d723b2a193ea9712b019b8677dcab80e6e5bd0eb9aedb89b0340c694ac9a` |
| `259-p2-lint.log` | `ruff check` de `_trace_probe.py` y `test_trace_correlation_s13.py`: `All checks passed!`. Código 0. | `421bb980905f79de88a89531dd6d2ac486d6a18dd7ea5fd9d69633bd0b6aa77c` |
| `260-p2-format.log` | `ruff format --check` de los dos archivos: «2 files already formatted». Código 0. | `9d37fba16717eaae8ce7a21c0bb0736f788fc7f2960fc14cf9110f52dd1a5232` |
| `261-p2-openspec-validate.log` | OpenSpec 1.13.2 nativo, `openspec validate --all --strict`: **71 passed, 0 failed**, `session-13-audit-remediation` incluido. Solo hay avisos informativos de longitud de requisitos. Código 0. | `88e79111dfcd67f739311fa780adf42c2c96076fbe16056f4240ccc63eadf5ca` |
| `264-p2-openspec-validate-after-docs.log` | Validación estricta repetida tras actualizar `verification.md` y `tasks.md`: **71 passed, 0 failed**. Código 0. | `6c14e588ece7829a2a548816a64078d8317e1077cc8016f3eba2d4ec2d6002bc` |
| `262-p2-candidate-manifest.txt` | Manifiesto de la candidata con P2: 57 archivos. La única diferencia con `239` es `_trace_probe.py`. | `180192134a228e348fb8f524310a856e3dcf174dbc6f9f30cc4811809430b665` |
| `263-p2-docker-inventory.log` | Inventario final del proyecto y EXT4 en 0. | `46723ff639a2510bd9ba6a4d9a919d62d2c615f292b77f6abb6dec1c597ee8ab` |

**Vigencia de la regresión integrada de la candidata 239.** La regresión `240`–`251` sigue siendo válida para la candidata `262`:
- Entre `239` y `262` cambia un solo archivo, la sonda de pruebas `_trace_probe.py`. No cambia ningún archivo de `estimador-cag/app`, Go o React, ni el Compose, los arneses o las especificaciones.
- La sonda solo se usa desde `test_trace_correlation_s13.py`, que la lanza en un proceso aparte. Ninguna otra prueba la importa, así que no puede alterar el resultado del resto de `240`.
- Tampoco interviene en Ruff global (`241`, cubierto ahora por `259` y `260` para el archivo cambiado), en Go (`243`), React (`242`), la integración Go→Python (`244`), los conjuntos A y B del diferencial (`245`–`249`) ni la sonda D2 (`247`, `250`).
- La única parte de `240` afectada, `test_trace_correlation_s13.py`, se volvió a ejecutar completa, con y sin estímulo (`257` y `258`).

Por eso no se repitió la suite completa.

**Resultado.** P2 queda resuelto con evidencia dirigida. La validación estricta es favorable y el veredicto de la auditoría está registrado. **8.3 queda acreditada** (AC23).

**Limitaciones pendientes.**
- La independencia de la auditoría es limitada, como se explica arriba.
- Producto: las escrituras de checkpoint huérfanas tras una cancelación siguen sin resolverse, aunque no incumplen ningún requisito acreditado. Pueden coincidir con el cierre del pool en el `shutdown`.
- `test_trace08` admite la ausencia del hilo cancelado y la ejercita solo con el estímulo dirigido (`233`, `258`). No hay control negativo con un acierto de caché que cree un hilo.
- La comparación AC21 reutiliza las salidas de la base. La suite usa fakes y transporte simulado sin valor semántico, y el reloj de lifecycle está fijado por la conftest. Los fixtures de integración usan el reloj real con `gpt-4o-mini`: fallarán desde el 2027-01-14 si no se fija la fecha.
- Las pruebas de P2 aprobaron en una ejecución por variante y no se repitieron para estimar la intermitencia.
- No cubre 8.4: sincronización de deltas, archivo, publicación, PR y CI.

**Recursos.** Sin operaciones destructivas, siguen activos el contenedor `verify-s13r-impl-1207a-api-db-1` (`ecc38ddbcdab`, healthy y sin puertos publicados), la red interna `verify-s13r-impl-1207a_offline` (`3f135871a61a`) y el volumen anónimo de PostgreSQL `e4a2cb4e…0137`. No quedan contenedores `run` ni volúmenes etiquetados. EXT4 en 0. Para retirarlos hace falta la autorización del propietario. Se retiraron después con esa autorización (8.2, «Cierre final sobre la candidata 262», `265`–`267`).

## 8.4 · Sincronización, archivo y publicación

2026-12-08 UTC. El propietario autorizó 8.4 en AI-07. No se repitieron suites, no se modificó código funcional ni se activaron modelos, y no hubo llamadas facturables ni se eliminaron evidencias. Las secciones anteriores, los resultados negativos (FAILED de R3 y candidata 222, entre otros), el veredicto **PASSED WITH FINDINGS** y las limitaciones pendientes de 8.3 se conservan sin cambios.

**Candidata 262.** `HEAD` y el árbol base siguen siendo `b027dd6` y `01341efb`, igual que en el manifiesto `262`. Su huella sigue siendo `18019213…b665`. Las 57 huellas de archivo del manifiesto coinciden con el árbol de trabajo (`sha256sum -c`). Fuera del manifiesto solo cambian `tasks.md` y este `verification.md`, que son documentación del cambio. Las huellas registradas de `261`, `264`, `265`, `266` y de los dos archivos `267` coinciden con sus archivos.

**Secretos y evidencias.** Se revisaron los archivos que entran en el commit en busca de claves, tokens y llaves privadas. Solo aparecen fixtures sintéticos de prueba (`pylf_v1_fake` y `pylf_v1_us_write_fixture`). Ningún `.env`, log, huella ni `settings.local.json` entra en el commit. `.verification/` sigue ignorado por Git.

**Sincronización y archivo.** Las 17 cabeceras MODIFIED de los deltas existían una sola vez en las especificaciones principales. Las 2 ADDED (`Exportación de telemetría denegada por defecto` y `Snapshot efectivo y destino de la selección`) no existían. Se archivó con OpenSpec 1.13.2 nativo (`openspec archive session-13-audit-remediation --yes`), igual que en los archivados anteriores. Se aplicaron + 2, ~ 17, - 0 y → 0: 6 modificados en `estimator/adaptive-estimation-flow` y 11 modificados y 2 añadidos en `estimator/langgraph-orchestration`.

**Equivalencia.** Un script comparó, requisito a requisito, las especificaciones principales anteriores (copia previa al archivado), los deltas archivados y el resultado. El resultado es `EQUIVALENT`:
- `adaptive-estimation-flow`: 24 requisitos antes y después, los 24 coinciden y los 6 modificados son idénticos a su delta.
- `langgraph-orchestration`: 18 requisitos antes y 20 después, los 20 coinciden y los 2 añadidos van al final.

En las dos capacidades, los requisitos no afectados conservan su contenido y su orden. Ningún componente activo (Compose, arneses, pruebas o CI) referencia la ruta del cambio activo.

| Evidencia (`.verification/evidence/verify-s13r-impl-1207a/`, ignorado por Git) | Resultado | SHA-256 |
|---|---|---|
| `268-s84-openspec-validate-before.log` | `openspec validate --all --strict` antes del archivado: **71 passed, 0 failed**. Código 0. | `3d867dd0d87a8a141a986ef6beb0f2d7e07daad95393d8aaaad7f9898c478527` |
| `269-s84-openspec-archive.log` | Archivado como `2026-12-08-session-13-audit-remediation`. Tareas completas y + 2 / ~ 17 / - 0. Solo hay avisos no bloqueantes de la propuesta. Código 0. | `272bde98a0e388a0576a44d3b4f6a98901d62fed13704fec49caab4ecc1f67e4` |
| `270-s84-delta-equivalence.log` | Comparación requisito a requisito: `EQUIVALENT`. | `24a51debd7282bc7fa8bbcbce8f005d5765202c96bb87b4fba30296cb40f53e5` |
| `270-s84-delta-equivalence.py` | Script de la comparación. | `aad06761be48e517dd55e52af57663aad588037b814259bb720dcd23d0f17611` |

Tras el archivado se repitió la validación estricta. Se registra en el resumen del commit y del PR, porque cualquier edición posterior de este archivo invalidaría su huella.

**Publicación.** La rama `feature/session-13-audit-remediation` se publica y se abre un PR hacia `master`. El estado de la CI se comprueba en el PR. El merge queda sujeto a la autorización del propietario y no se efectúa en esta tarea.

**Limitaciones.** Se mantienen las de 8.2 y 8.3. Esta tarea no aporta evidencia de ejecución nueva. La CI del PR es la única verificación automática posterior al archivado.
