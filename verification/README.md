# Arneses de verificación

Verificaciones que van más allá de `docker compose -f docker-compose.verify.yml run --rm api-test|web-test|react-test`:
topología y aislamiento de red, persistencia, recorridos de extremo a extremo con proveedores simulados, cancelación REST,
SSE y del Chunking Lab hasta Python, comportamiento de Nginx y paridad funcional. Todo se ejecuta en contenedores, con
claves ficticias, y funciona desde un clon limpio: no depende de snapshots, imágenes ni archivos de ninguna ejecución previa.

La evidencia de las 38 tareas del cambio `homelab-route-clients-through-go` está en
[`verification.md`](../openspec/changes/archive/2026-11-26-homelab-route-clients-through-go/verification.md).

## Estructura

| Archivo | Contenido |
|---|---|
| `lib.sh` | Funciones comunes: raíz del repositorio, proyecto `verify-*`, guardia de EXT4, `heavy` (flock opcional) |
| `prepare.sh` | Prepara `.verification/` (ignorado por Git) y, con `--build`, construye las imágenes |
| `verify-network.sh` | Topología, pila, persistencia y matriz de red (`compose.network.yml`, `topology-check.mjs`, `probe-network.mjs`, `https-provider-fake.mjs`) |
| `verify-e2e.sh` | Flujos, Python detenido y cancelación con barreras (`compose.e2e.yml`, `e2e.mjs`, `openai-fake.mjs`) |
| `verify-integration.sh` | Cancelación REST, SSE y del Lab de Go a Python real (`compose.integration.yml`, `estimador-cag/tests/integration_fixture.py`) |
| `verify-parity.sh` | Matriz de paridad (`parity.json`, `parity-check.mjs`) |
| `verify-ragas-s11.sh` | Evaluación RAGAS de la Sesión 11 en un entorno aislado: ensayo offline (`MODE=rehearsal`, proveedor simulado) y ejecución real (`MODE=real`, con coste) |
| `verify-h3.sh` | Aislamiento H3 de la verificación offline de modelos: `selftest`, centinelas de los tres canales (`sentinels`) y topología efectiva de los servicios Python con y sin fake (`topology`) |
| `verify-nginx.sh` | Nginx sobre un upstream simulado (`compose.nginx.yml`, `nginx-check.mjs`, `nginx-fixture.mjs`) |

Los scripts resuelven las rutas respecto a la raíz del repositorio y pueden invocarse desde cualquier directorio.

## Puesta en marcha desde un clon limpio

```bash
verification/prepare.sh --build     # construye imágenes y prepara .verification/ (único paso con red: tiktoken y bases de imágenes)
```

`prepare.sh` crea `.verification/` con: credenciales ficticias de la IA, un certificado autofirmado efímero, los adjuntos
sintéticos (PDF y DOCX) y la caché `cl100k_base.tiktoken`. Esta se descarga de la fuente oficial de OpenAI
(`https://openaipublic.blob.core.windows.net/encodings/cl100k_base.tiktoken`), se verifica contra el SHA-256
`223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7` (el `expected_hash` de `tiktoken_ext/openai_public.py`) y se
reutiliza si ya existe con ese hash. Si la descarga o la verificación fallan, el script termina con error. El archivo no se versiona.

Las imágenes de herramientas son `estimator-web-react:test`, `estimador-cag:test` y `estimator-web-go:test`
(`docker-compose.verify.yml`). Para reutilizar otras ya construidas: `VERIFY_NODE_IMAGE`, `VERIFY_API_IMAGE` y `VERIFY_GO_IMAGE`.

## Ejecución

```bash
PROJECT=verify-local verification/verify-network.sh static        # sin levantar la pila
PROJECT=verify-local verification/verify-network.sh stack
PROJECT=verify-local verification/verify-network.sh persistence
PROJECT=verify-local verification/verify-network.sh network
PROJECT=verify-local verification/verify-network.sh clean
PROJECT=verify-local verification/verify-e2e.sh stack && verification/verify-e2e.sh flows
PROJECT=verify-local verification/verify-e2e.sh backend-down
PROJECT=verify-local verification/verify-e2e.sh cancellation
PROJECT=verify-local verification/verify-e2e.sh clean
PROJECT=verify-local verification/verify-integration.sh run       # y `clean`
PROJECT=verify-local verification/verify-parity.sh
PROJECT=verify-local verification/verify-nginx.sh run             # y `clean`
HEAVY_LOCK=<archivo> MODE=rehearsal PROJECT=verify-s11dry verification/verify-ragas-s11.sh prepare   # ver «Evaluación RAGAS»
node --test verification/topology-check.test.mjs                  # autopruebas del comprobador de topología (Node nativo opcional)
```

## Evaluación RAGAS (Sesión 11)

`verify-ragas-s11.sh` es la excepción a «sin proveedores reales»: en `MODE=real` llama a OpenAI y **cuesta dinero**, así que solo se
ejecuta con autorización explícita del propietario. `MODE=rehearsal` es offline (proveedor simulado en una red interna) y comprueba la
infraestructura, no la calidad semántica: con embeddings simulados el retrieval no devuelve resultados.

- Pasos: `prepare`, `ingest` (solo los 15 presupuestos de `budgets_sample.json`: 15 documentos, 52 chunks, 1536 dimensiones),
  `collect-1` (una consulta), `score-1` (las cuatro métricas sobre esa muestra), `collect` (las seis), `baseline`, `gate`,
  `selftest-timeout` y `clean`. Cada paso usa el mismo `RUN` para compartir evidencias (`RUN=<id>`; por defecto, la fecha).
- `collect-ids` y `score-ids` ejecutan solo las consultas de `EVAL_IDS` (p. ej. `EVAL_IDS=G1,G3`) y puntúan todas sus muestras
  con las cuatro métricas, sin versionar ninguna línea base. Es el procedimiento reproducible de las comparaciones antes/después
  (el selector `--ids` de `eval_ragas_s11.py` rechaza identificadores inexistentes o duplicados y registra la selección en el manifiesto).
- `functional` (con `EVAL_SAMPLES`, por defecto `samples.json`) aplica OFFLINE el gate cuantitativo determinista a una recolección del
  RUN (sin red ni claves). Recolectar con `collect` y evaluar con `functional`; cada recolección tiene su propio RUN.
- `gate-evidence` (con `EVAL_TAG`) ejecuta el gate real y persiste en `<RUN>/gate-<tag>/` las muestras, las puntuaciones por consulta, los
  tokens que reportó la API y el veredicto, también si es FAIL. `score-file` (con `EVAL_SAMPLES` y `EVAL_TAG`) vuelve a puntuar un archivo de
  muestras del RUN y guarda `scores-<tag>.json` y `usage-<tag>.json`, sin sobrescribir. `estimador-cag/scripts/analyze_stability_s11.py`
  analiza offline esas evidencias (componentes de varianza y probabilidad conjunta de PASS; evidencia exploratoria).
- `estimador-cag/scripts/compare_compression_s11.py` compara offline, sin red ni IA, la compresión original y la vigente sobre los
  chunks reales de G1 a G6.
- Proyecto `verify-s11*`; base `estimator_s11eval` en la red interna `<proyecto>-int`. Solo los procesos que llaman a OpenAI se
  conectan además a la red con egreso: `<proyecto>-egress` (bridge con salida) en `MODE=real` y `<proyecto>-egress-sim` (interna, solo
  alcanza al fake) en el ensayo. El arnés crea sus redes con la etiqueta `verify.harness=<proyecto>`, driver `bridge` y la topología esperada; una
  red homónima sin esa etiqueta, con otro driver o con otra topología detiene el paso sin tocarla, y `clean` solo desconecta y retira
  las redes etiquetadas. Cada paso
  que lanza un contenedor asegura también la red interna, de modo que `score-file` funciona sin `prepare`. `selftest-timeout` solo
  pasa si el vigilante detuvo el contenedor (código 137 o 143) dentro de la ventana esperada; un fallo de arranque no cuenta. `score-1` guarda además `usage-1.json`. La caché semántica está desactivada y se habilitan el gate de alucinaciones y la aumentación.
- Modelos: `EVAL_LLM_MODEL` (por defecto `gpt-4o-mini`) y `EVAL_JUDGE_MODEL` (por defecto el mismo). Compatibilidad de
  parámetros: `EVAL_SEND_TEMPERATURE` (por defecto `true`) y `EVAL_REASONING_EFFORT` (por defecto vacío = no se envía) se aplican
  al pipeline (`LLM_SEND_TEMPERATURE`, `LLM_REASONING_EFFORT`) y al juez RAGAS (`RAGAS_SEND_TEMPERATURE`, `RAGAS_REASONING_EFFORT`).
  `gpt-6-luna` rechaza `temperature=0.3` (400 `unsupported_value`): se evalúa con `EVAL_SEND_TEMPERATURE=false EVAL_REASONING_EFFORT=none`. Se fijan `RAGAS_DO_NOT_TRACK=true`,
  `LLM_TIMEOUT` y `LLM_RETRIES`; RAGAS usa `RunConfig(max_workers=2, max_retries=2, timeout=120)` y `raise_exceptions=True`.
- La credencial real sale de `estimador-cag/.env` (ignorado por Git, no versionado): el arnés lee **solo** la línea `OPENAI_API_KEY`,
  la valida (no vacía, no ficticia) y la entrega con `docker create -e OPENAI_API_KEY`, sin imprimirla, sin copiarla a otro archivo y
  sin pasarla por argumentos. Dentro de los contenedores ese `.env` se enmascara con `/dev/null`, de modo que `Settings` no importa
  nada más (ni `DATABASE_URL`, ni `REDIS_URL`, ni precios ni caché semántica). Sin la clave, `prepare` se detiene.
- `baseline` no sobrescribe una línea base existente y el ensayo escribe solo en una copia de `evals/`. `score-1` y `baseline`
  rechazan una clave ficticia. Los límites de tiempo detienen el contenedor y comprueban que dejó de ejecutarse.
- Evidencias en `.verification/evidence/<proyecto>/<RUN>/`. `clean` elimina solo los recursos con el prefijo del proyecto.
- Todos los límites (`RunConfig`, `--limit`, tiempos) acotan la amplificación, no el gasto: no hay tope de gasto por ejecución.

## Aislamiento H3 de la verificación offline de modelos

Las suites y evaluaciones del cambio `llm-model-lifecycle-management` (`api-test`, `api-eval`, `api-stress`, `api-lint` y sus
arneses offline) no deben recibir configuración operativa ni salir a proveedores. Tres canales de configuración y una topología:

| Canal / topología | Neutralización |
|---|---|
| Interpolación de Compose (`.env` del proyecto) | `--env-file /dev/null` |
| Entorno heredado (variables exportadas) | `env -i` (entorno controlado) |
| Dotenv de Python (`estimador-cag/.env`, leído desde `/app/.env`) | `/dev/null:/app/.env:ro` en `docker-compose.verify.yml` |
| Red | Los servicios `api-*` y `api-db` solo están en la red `offline` (`internal: true`, sin NAT de salida); `api-uv` y los servicios Go quedan en la red por defecto porque descargan módulos |
| Descargas en tiempo de ejecución | tiktoken usa la copia verificada (SHA-256 comprobado) de `.verification/cache/cl100k_base.tiktoken`, montada en `/opt/tiktoken-cache`. Desde un checkout limpio (y en CI, antes de `api-lint` y `api-test`) se aprovisiona con `verification/prepare.sh --tiktoken`; debe existir ANTES de levantar el Compose |
| Evaluación con proveedor real | `api-eval` es offline. El recorrido real autorizado usa el servicio `api-eval-authorized` (perfil `authorized`, con salida a internet; se invoca por su nombre; ver el README de `estimador-cag`) o `verify-ragas-s11.sh` en `MODE=real` |

```bash
env -i PATH="$PATH" HOME="$HOME" HEAVY_LOCK=<archivo> \
  docker compose --env-file /dev/null -p verify-<nombre> -f docker-compose.verify.yml run --rm api-test
```

```bash
PROJECT=verify-h3 HEAVY_LOCK=<archivo> verification/verify-h3.sh selftest    # una sonda rota o cortada NO puede pasar por «limpia»
PROJECT=verify-h3 HEAVY_LOCK=<archivo> verification/verify-h3.sh sentinels   # centinelas + control positivo por canal, sin imprimir valores
PROJECT=verify-h3 HEAVY_LOCK=<archivo> verification/verify-h3.sh topology    # red y destinos de los servicios Python REALES, con y sin fake
PROJECT=verify-h3 verification/verify-h3.sh clean
```

`sentinels` trabaja en un árbol temporal bajo `.verification/` (nunca toca `estimador-cag/.env`; compara su hash antes y después) y cada
canal lleva un control positivo. Toda sonda exige código de salida cero y su línea `PROBE_END`; una línea esperada ausente es un fallo.
`topology` renderiza el Compose real, comprueba que los servicios Python y la base solo están en una red interna (también con
`docker inspect`) y, ejecutando `api-test`, `api-eval`, `api-stress` y `api-lint`, que `api.openai.com`, `api.anthropic.com` y una IP
directa no son alcanzables, que tiktoken funciona sin red, que `api-test` alcanza la base efímera y el fake, y que sin el fake la llamada
falla localmente. Registros en `.verification/evidence/<proyecto>/h3-*.log`.

## Reglas de seguridad

- `PROJECT` debe ser `verify-<nombre>`: así los redes, volúmenes y contenedores son propios y nunca coinciden con la pila real
  ni con servicios del host. Cada ejecución paralela debe usar un `PROJECT` distinto.
- `clean` solo hace `down -v` del proyecto indicado. No se ejecutan limpiezas globales de Docker.
- Los arneses no usan proveedores de IA reales (salvo `verify-ragas-s11.sh` en `MODE=real`, con autorización) ni publican puertos salvo el `127.0.0.1:3001` de la propia pila.
- `HEAVY_LOCK=<archivo>` serializa las construcciones y regresiones pesadas con `flock`; úsalo cuando varias sesiones comparten el host.
- Las guardias consultan el contador de errores de EXT4 del disco del repositorio (si existe) y detienen la ejecución si aumenta.

## Limitaciones conocidas

- El aislamiento de Docker (redes internas, `client-net` sin NAT) no sustituye a un firewall del host: los servicios del host
  que escuchan en todas las interfaces (p. ej. `sshd`) son alcanzables desde los contenedores por el gateway. La matriz de
  `verify-network.sh network` lo registra como informativo.
- Estos arneses no forman parte de CI; CI ejecuta las suites de `docker-compose.verify.yml` y los controles de `.github/workflows/`.
- Go no tiene shell en su imagen: su posición de red se comprueba con una sonda en las mismas redes (`probe-go`).
- La autorización de pruebas de Go solo existe en el código de pruebas: en la pila real solo se comprueba el 403.
