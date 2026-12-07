#!/usr/bin/env bash
# Evaluación RAGAS aislada de la Sesión 11 (cambio `session-11-calidad-generacion-rag`).
#
#   MODE=rehearsal PROJECT=verify-s11dry HEAVY_LOCK=<archivo> verification/verify-ragas-s11.sh <paso>   # ensayo OFFLINE: proveedor simulado
#   MODE=real      PROJECT=verify-s11eval HEAVY_LOCK=<archivo> verification/verify-ragas-s11.sh <paso>   # evaluación REAL: cuesta dinero
#
# Para gpt-6-luna: EVAL_LLM_MODEL=gpt-6-luna EVAL_SEND_TEMPERATURE=false EVAL_REASONING_EFFORT=none (ver README).
# Campaña real de la Sesión 12 (grupo 10, SOLO MODE=real y con autorización del propietario): s12-probe | s12-retrieval |
# s12-agent-debug | s12-router  (ver estimador-cag/scripts/run_s12_campaign.py y design.md; exigen S12_AUTH_FILE, S12_DATA_CONTEXT,
# S12_AUTH_REFERENCE y los modelos aprobados; cualquier condición ausente rechaza el paso antes de llamar a nadie).
# Pasos: prepare | ingest | collect-1 | score-1 | collect-ids | score-ids | gate-evidence | score-file | functional | collect | baseline | gate | selftest-timeout | clean
# Comparación reproducible de consultas concretas: EVAL_IDS=G1,G3 … collect-ids && … score-ids (misma RUN).
# Reglas: proyecto Docker `verify-s11*` propio; base de datos propia en una red INTERNA; solo los contenedores que llaman a
# OpenAI se conectan además a la red con egreso; HEAVY_LOCK en las operaciones pesadas; guardia de EXT4; evidencias por
# ejecución (RUN) sin sobrescribir; limpieza solo de recursos con el prefijo del proyecto. La clave real vive en
# `estimador-cag/.env` (ignorado por Git): solo se lee la línea `OPENAI_API_KEY`, que no se imprime, no se copia a ningún
# archivo ni va por argumentos (`docker create -e OPENAI_API_KEY` la toma del entorno del propio comando). El resto del `.env`
# NO se importa: dentro de los contenedores se enmascara con `/dev/null` y toda la configuración de la evaluación es explícita.
set -euo pipefail

source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"   # ROOT, PROJECT, EVIDENCE, heavy, guard, log

MODE="${MODE:?MODE debe ser rehearsal o real}"
[[ "$MODE" == rehearsal || "$MODE" == real ]] || { echo "MODE inválido: $MODE" >&2; exit 2; }
STEP="${1:?indica el paso}"
RUN="${RUN:-$(date +%Y%m%dT%H%M%S)}"
RUNDIR="$EVIDENCE/$RUN"
IMAGE="${VERIFY_API_IMAGE:-estimador-cag:test}"
NODE_IMAGE="${VERIFY_NODE_IMAGE:-estimator-web-react:test}"
COMPOSE=(docker compose -p "$PROJECT" -f docker-compose.verify.yml)
DB_CONTAINER="${PROJECT}-api-db-1"
DB_NAME="estimator_s11eval"
DB_URL="postgresql+asyncpg://estimator:estimator-dev@api-db:5432/${DB_NAME}"
NET_INT="${PROJECT}-int"                      # interna: base de datos y API
# Egreso: en MODE=real, bridge con salida; en el ensayo, interna (solo alcanza al fake). Nombre propio del arnés, fuera del
# espacio de Compose (`<proyecto>_default`), para que ninguna red ajena pueda adoptarse por coincidencia de nombre.
if [[ "$MODE" == real ]]; then NET_EGRESS="${PROJECT}-egress"; else NET_EGRESS="${PROJECT}-egress-sim"; fi
NET_LABEL="verify.harness"                    # propiedad: valor = $PROJECT
API="${PROJECT}-api"
FAKE="${PROJECT}-fake"
CACHE_FILE="$ROOT/.verification/cache/cl100k_base.tiktoken"
KEY_FILE="${S12_KEY_FILE:-$ROOT/estimador-cag/.env}"   # fuente de la credencial (solo OPENAI_API_KEY); load_key exige que esté ignorada por Git
OPENAI_KEY=""                                  # variable de shell NO exportada: solo se pasa al `docker create` que la necesita
TIMEOUT_SECONDS="${TIMEOUT_SECONDS:-1800}"

# Configuración efectiva de la evaluación (nombres reales de `Settings`). Los modelos se pueden sustituir al ejecutar.
EVAL_LLM_MODEL="${EVAL_LLM_MODEL:-gpt-4o-mini}"
EVAL_JUDGE_MODEL="${EVAL_JUDGE_MODEL:-$EVAL_LLM_MODEL}"
EVAL_SEND_TEMPERATURE="${EVAL_SEND_TEMPERATURE:-true}"      # false: omite `temperature` (gpt-6-luna solo admite el valor de fábrica)
EVAL_REASONING_EFFORT="${EVAL_REASONING_EFFORT:-}"          # vacío: no se envía; p. ej. none para gpt-6-luna
CFG=(
  -e LLM_PROVIDER=openai -e "LLM_MODEL=$EVAL_LLM_MODEL" -e "HALLUCINATION_JUDGE_MODEL=$EVAL_JUDGE_MODEL"
  -e EMBEDDING_MODEL=text-embedding-3-small -e MODERATION_ENABLED=false
  -e HALLUCINATION_GATE_ENABLED=true -e AUGMENTATION_ENABLED=true -e AUGMENTATION_COMPRESS=true -e AUGMENTATION_REORDER=true
  -e "RAGAS_JUDGE_MODEL=$EVAL_JUDGE_MODEL" -e RAGAS_EMBEDDING_MODEL=text-embedding-3-small -e RAGAS_DO_NOT_TRACK=true
  # Compatibilidad de parámetros, SIEMPRE explícita (el proveedor puede rechazar `temperature`: gpt-6-luna). Pipeline:
  # LLM_*; juez RAGAS: RAGAS_*. Con los valores por defecto (true / vacío) el comportamiento es el histórico.
  -e "LLM_SEND_TEMPERATURE=$EVAL_SEND_TEMPERATURE" -e "LLM_REASONING_EFFORT=$EVAL_REASONING_EFFORT"
  -e "RAGAS_SEND_TEMPERATURE=$EVAL_SEND_TEMPERATURE" -e "RAGAS_REASONING_EFFORT=$EVAL_REASONING_EFFORT"
  -e LLM_TIMEOUT="${EVAL_LLM_TIMEOUT:-120}" -e LLM_RETRIES="${EVAL_LLM_RETRIES:-1}"
  -e PYTHONDONTWRITEBYTECODE=1 -e TIKTOKEN_CACHE_DIR=/opt/tiktoken-cache
)
COMMON=(
  -v "$ROOT/estimador-cag:/app:ro" -w /app
  -v "$CACHE_FILE:/opt/tiktoken-cache/9b5ad71b2ce5302211f9c61530b329a4922fc6a4:ro"
  -v /dev/null:/app/.env:ro                    # Settings lee .env del directorio de trabajo: se enmascara (la clave va aparte)
  -e "DATABASE_URL=$DB_URL"
  -e "EVAL_CODE_COMMIT=$(git -C "$ROOT" rev-parse --short HEAD)"
  -e "EVAL_CODE_DIRTY=$([[ -n "$(git -C "$ROOT" status --porcelain)" ]] && echo si || echo no)"
)
if [[ "$MODE" == real ]]; then
  AUTH=(-e OPENAI_API_KEY)                                        # sin valor: Docker la toma del entorno del comando
else
  AUTH=(-e OPENAI_API_KEY=sk-test-dummy -e "OPENAI_BASE_URL=http://${FAKE}:8080/v1")
fi

mkdir -p "$RUNDIR"
LOG="$RUNDIR/${STEP}.log"
exec > >(tee -a "$LOG") 2>&1

require_project() { [[ "$PROJECT" =~ ^verify-s11[a-z0-9-]*$ ]] || { echo "PROJECT debe ser verify-s11*: $PROJECT" >&2; exit 2; }; }
require_project
log "paso=$STEP modo=$MODE proyecto=$PROJECT run=$RUN"
guard

# Redes propias del proyecto, idempotentes y con propiedad verificable. Cada red se crea con la etiqueta
# `verify.harness=<proyecto>` y la topología esperada (interna o con salida). Una red preexistente con el mismo nombre solo
# se reutiliza si lleva esa etiqueta, el driver `bridge` y la misma topología; si no, el paso se detiene SIN tocarla.
net_owned() { [[ "$(docker network inspect -f "{{index .Labels \"$NET_LABEL\"}}" "$1" 2>/dev/null)" == "$PROJECT" ]]; }
ensure_net() {  # ensure_net <nombre> <true|false: interna>
  local name="$1" internal="$2"
  if ! docker network inspect "$name" >/dev/null 2>&1; then
    local flags=(--label "$NET_LABEL=$PROJECT"); [[ "$internal" == true ]] && flags+=(--internal)
    docker network create "${flags[@]}" "$name" >/dev/null
    return 0
  fi
  net_owned "$name" || { echo "ERROR: la red $name existe y no pertenece a este arnés ($NET_LABEL≠$PROJECT); no se usa ni se modifica" >&2; exit 2; }
  [[ "$(docker network inspect -f '{{.Driver}}' "$name")" == bridge ]] \
    || { echo "ERROR: la red $name no usa el driver bridge; no se usa ni se modifica" >&2; exit 2; }
  [[ "$(docker network inspect -f '{{.Internal}}' "$name")" == "$internal" ]] \
    || { echo "ERROR: la red $name no tiene la topología esperada (internal=$internal)" >&2; exit 2; }
}
ensure_networks() {
  ensure_net "$NET_INT" true
  if [[ "$MODE" == real ]]; then ensure_net "$NET_EGRESS" false; else ensure_net "$NET_EGRESS" true; fi
}

# `docker create` + `network connect` + `docker start -a` con límite de tiempo REAL: `timeout` solo mataría el cliente, así
# que un vigilante detiene el contenedor y se comprueba que dejó de ejecutarse. Devuelve el código de salida del contenedor.
run_limited() {  # run_limited <segundos> <nombre> <redes-extra|-> <args de docker create…>
  local seconds="$1" name="$2" extra="$3"; shift 3
  ensure_networks
  docker rm -f "$name" >/dev/null 2>&1 || true
  OPENAI_API_KEY="$OPENAI_KEY" docker create --name "$name" "$@" >/dev/null
  [[ "$extra" == "-" ]] || for net in $extra; do docker network connect "$net" "$name"; done
  docker start -a "$name" &
  local pid=$!
  # El vigilante no hereda stdout/stderr (si no, un `sleep` huérfano mantendría abierta la tubería de quien nos lea).
  ( sleep "$seconds"; docker stop -t 10 "$name" ) >/dev/null 2>&1 &
  local watchdog=$!
  local rc=0; wait "$pid" || rc=$?
  pkill -P "$watchdog" 2>/dev/null || true; kill "$watchdog" 2>/dev/null || true; wait "$watchdog" 2>/dev/null || true
  local running; running="$(docker inspect -f '{{.State.Running}}' "$name")"
  [[ "$running" == false ]] || { echo "ERROR: el contenedor $name sigue en ejecución" >&2; return 99; }
  rc="$(docker inspect -f '{{.State.ExitCode}}' "$name")"
  docker rm "$name" >/dev/null
  echo "[contenedor $name terminado, código de salida $rc]"
  return "$rc"
}

# Lee SOLO `OPENAI_API_KEY` de estimador-cag/.env (sin imprimirla) y exige que el archivo esté ignorado por Git y no versionado.
load_key() {
  [[ -r "$KEY_FILE" ]] || { echo "falta $KEY_FILE (debe contener OPENAI_API_KEY)" >&2; exit 2; }
  git -C "$ROOT" check-ignore -q "$KEY_FILE" || { echo "$KEY_FILE no está ignorado por Git" >&2; exit 2; }
  [[ -z "$(git -C "$ROOT" ls-files -- "$KEY_FILE")" ]] || { echo "$KEY_FILE está versionado" >&2; exit 2; }
  OPENAI_KEY="$(sed -n 's/^OPENAI_API_KEY=//p' "$KEY_FILE" | tail -1 | sed -e 's/^["'\'']//' -e 's/["'\'']$//')"
  [[ -n "$OPENAI_KEY" && "$OPENAI_KEY" != sk-test* ]] || { echo "OPENAI_API_KEY ausente, vacía o ficticia en $KEY_FILE" >&2; exit 2; }
  echo "credencial OPENAI_API_KEY disponible (no se imprime)"
}
case "$STEP" in clean|selftest-timeout) ;; *) [[ "$MODE" != real ]] || load_key >/dev/null ;; esac   # falla pronto (mensajes a stderr)

psql_db() { docker exec -i "$DB_CONTAINER" psql -U estimator -d "$DB_NAME" -At "$@"; }

step_prepare() {
  [[ -s "$CACHE_FILE" ]] || { echo "falta $CACHE_FILE (ejecuta verification/prepare.sh --build)"; exit 2; }
  [[ "$MODE" == rehearsal ]] || load_key
  heavy "${COMPOSE[@]}" up -d --wait api-db; guard
  local exists
  exists="$(docker exec "$DB_CONTAINER" psql -U estimator -d estimator_test -Atc "select count(*) from pg_database where datname='$DB_NAME'")"
  [[ "$exists" == 1 ]] || docker exec "$DB_CONTAINER" psql -U estimator -d estimator_test -qc "CREATE DATABASE $DB_NAME"
  ensure_networks
  docker network connect --alias api-db "$NET_INT" "$DB_CONTAINER" 2>/dev/null || true
  if [[ "$MODE" == rehearsal ]]; then
    docker rm -f "$FAKE" >/dev/null 2>&1 || true
    docker run -d --name "$FAKE" --network "$NET_EGRESS" -v "$ROOT/verification:/tools:ro" -w /tools "$NODE_IMAGE" node openai-fake.mjs >/dev/null
  fi
  log "migraciones de la base $DB_NAME"
  heavy docker run --rm --network "$NET_INT" "${COMMON[@]}" -e LLM_PROVIDER=openai -e OPENAI_API_KEY=sk-test-dummy \
    --entrypoint python "$IMAGE" -c "from app.foundation.persistence.migrate import upgrade_to_head; print('upgrade_to_head ->', upgrade_to_head())" 2>&1 | tail -1
  guard
  log "API aislada (BD en la red interna; egreso solo para los embeddings de la ingesta)"
  docker rm -f "$API" >/dev/null 2>&1 || true
  OPENAI_API_KEY="$OPENAI_KEY" docker create --name "$API" --network "$NET_INT" "${COMMON[@]}" "${CFG[@]}" "${AUTH[@]}" \
    --entrypoint uvicorn "$IMAGE" app.main:app --host 0.0.0.0 --port 8000 >/dev/null
  docker network connect "$NET_EGRESS" "$API"
  docker start "$API" >/dev/null
  local ready=0
  for _ in $(seq 1 30); do
    if docker exec "$API" python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/health',timeout=3)" 2>/dev/null; then ready=1; break; fi
    sleep 2
  done
  [[ "$ready" == 1 ]] || { echo "ERROR: la API no respondió en 60 s"; exit 1; }
  echo "API lista"
  step_verify_config
}

step_verify_config() {
  log "verificación de la configuración efectiva"
  docker exec "$API" python -c "
import os
from app.config import get_settings
s = get_settings()
host = str(s.database_url).split('@')[1]
print('DATABASE_URL efectiva (host/base):', host)
assert host == 'api-db:5432/$DB_NAME', host
print('redis_url:', s.redis_url, '| llm:', s.llm_provider, s.llm_model, '| embedding:', s.embedding_model, s.embedding_dimensions)
print('temperature se envía:', s.llm_send_temperature, '| reasoning_effort:', s.llm_reasoning_effort, '| RAGAS juez:', os.environ.get('RAGAS_SEND_TEMPERATURE'), os.environ.get('RAGAS_REASONING_EFFORT'))
print('gate:', s.hallucination_gate_enabled, '| aumentación:', s.augmentation_enabled, '| juez:', s.hallucination_judge_model)
print('OPENAI_BASE_URL definida:', bool(os.environ.get('OPENAI_BASE_URL')))
assert s.redis_url is None, 'la caché semántica debe estar desactivada'
assert s.hallucination_gate_enabled and s.augmentation_enabled
"
  if [[ "$MODE" == real ]]; then
    docker exec "$API" sh -c 'test -z "$OPENAI_BASE_URL"' && echo "sin OPENAI_BASE_URL: el proveedor no está simulado"
    [[ -z "$(docker ps -q --filter name=fake)" ]] && echo "no hay ningún proveedor simulado en ejecución"
  else
    docker exec "$API" sh -c 'test -n "$OPENAI_BASE_URL"' && echo "ENSAYO: el proveedor es el simulado (sin egreso)"
    docker exec "$API" python -c "
import socket
try: socket.create_connection(('api.openai.com', 443), timeout=3); raise SystemExit('EGRESO POSIBLE')
except OSError as e: print('sin egreso a api.openai.com:', type(e).__name__)"
  fi
  echo "bases presentes:"; docker exec "$DB_CONTAINER" psql -U estimator -d estimator_test -At -c "select datname from pg_database where datname like 'estimator%' order by 1"
}

run_script() {  # run_script <segundos> <nombre> <mount-evals|sandbox|no> <redes-extra> <script y argumentos…>
  local seconds="$1" name="$2" evals="$3" nets="$4"; shift 4
  local mounts=(-v "$RUNDIR:/evidence")
  case "$evals" in
    rw) mounts+=(-v "$ROOT/estimador-cag/evals:/app/evals") ;;
    sandbox) rm -rf "$RUNDIR/evals-sandbox"; cp -r "$ROOT/estimador-cag/evals" "$RUNDIR/evals-sandbox"
             mounts+=(-v "$RUNDIR/evals-sandbox:/app/evals") ;;
  esac
  run_limited "$seconds" "$name" "$nets" --network "$NET_INT" "${COMMON[@]}" "${CFG[@]}" "${AUTH[@]}" "${mounts[@]}" \
    --entrypoint python "$IMAGE" "$@"
}

# Campaña real de la Sesión 12: cada paso ejecuta UNA actividad de `scripts/run_s12_campaign.py` con el guardián cerrado por
# defecto, el libro de consumo por actividad y la evidencia en $RUNDIR/s12-<actividad>. Nunca existe en el ensayo.
step_s12() {  # step_s12 <etapa> <actividad> <modelo-clasificador> <modelo-agente> [más variables -e…]
  local stage="$1" activity="$2" classifier="$3" agent="$4"; shift 4
  [[ "$MODE" == real ]] || { echo "los pasos s12-* solo existen en MODE=real (el modo simulado es scripts/run_agent_s12.py --stub)" >&2; exit 2; }
  : "${S12_AUTH_FILE:?define S12_AUTH_FILE (autorización del propietario, fuera del repositorio)}"
  : "${S12_DATA_CONTEXT:?define S12_DATA_CONTEXT (academic o synthetic)}"
  : "${S12_AUTH_REFERENCE:?define S12_AUTH_REFERENCE (la referencia de la autorización)}"
  [[ -r "$S12_AUTH_FILE" ]] || { echo "no se puede leer S12_AUTH_FILE" >&2; exit 2; }
  case "$S12_AUTH_FILE" in "$ROOT"/*) echo "S12_AUTH_FILE no debe estar dentro del repositorio" >&2; exit 2 ;; esac
  local prices; prices="$(sed -n 's/^MODEL_PRICES=//p' "$ROOT/estimador-cag/.env.example")"
  run_limited "${S12_TIMEOUT:-900}" "${PROJECT}-s12-${activity//[^a-z0-9]/}" "$NET_EGRESS" --network "$NET_INT" "${COMMON[@]}" "${CFG[@]}" "${AUTH[@]}" \
    -v "$RUNDIR:/evidence" -v "$S12_AUTH_FILE:/auth/authorization.json:ro" \
    -e "S12_REAL_EVALUATION=${S12_REAL_EVALUATION:-}" -e "ADAPTIVE_STATEFUL_DATA_CONTEXT=$S12_DATA_CONTEXT" \
    -e "ADAPTIVE_STATEFUL_AUTHORIZATION_REFERENCE=$S12_AUTH_REFERENCE" -e "MODEL_PRICES=$prices" \
    -e "COMPLEXITY_CLASSIFIER_MODEL=$classifier" -e "AGENT_MODEL=$agent" "$@" \
    --entrypoint python "$IMAGE" scripts/run_s12_campaign.py run --mode real --stage "$stage" --activity "$activity" \
    --authorization /auth/authorization.json --out "/evidence/${S12_OUT_NAME:-s12-$activity}" ${S12_EXTRA_ARGS:-}
}

# 10.2: depuración acotada del agente con retrieval HÍBRIDO + reranking. Las precondiciones se comprueban aquí, ANTES de
# crear el contenedor facturable (el preflight del script comprueba además el reranker, el entorno y el corpus desde dentro).
step_s12_agent_debug() {
  local carry="${S12_CARRY_LEDGER:-stage-10A-ledger.reconciled.json}" reranker="cross-encoder/mmarco-mMiniLMv2-L12-H384-v1"
  [[ "$EVAL_SEND_TEMPERATURE" == false ]] || { echo "s12-agent-debug exige EVAL_SEND_TEMPERATURE=false (los modelos rechazan temperature)" >&2; exit 2; }
  [[ "$carry" != */* && -s "$RUNDIR/$carry" ]] || { echo "falta el ledger acumulado $RUNDIR/$carry (se reanuda siempre; nunca se parte de cero)" >&2; exit 2; }
  docker volume inspect "${PROJECT}-hfcache" >/dev/null 2>&1 || { echo "falta el volumen ${PROJECT}-hfcache con los pesos del reranker (no se descargan aquí)" >&2; exit 2; }
  [[ "$(docker inspect -f '{{.State.Running}}' "$DB_CONTAINER" 2>/dev/null || true)" == true ]] || { echo "la base aislada $DB_CONTAINER no está en ejecución" >&2; exit 2; }
  [[ "$(psql_db -c "select count(*) as chunks, count(distinct document_id) as documentos, min(vector_dims(embedding)) as dim_min, max(vector_dims(embedding)) as dim_max from chunks")" == "52|15|1536|1536" ]] \
    || { echo "el corpus aislado no es el original (se esperaba 52|15|1536|1536)" >&2; exit 2; }
  [[ "$(psql_db -c "select count(*) from documents where document_type<>'historical_budget'")" == 0 ]] || { echo "documentos ajenos al corpus" >&2; exit 2; }
  python3 - "$RUNDIR/$carry" <<'PY' || { echo "el saldo de 10.2 o el de la etapa no alcanza para una llamada" >&2; exit 2; }
import json, sys
d = json.load(open(sys.argv[1], encoding="utf-8"))
left_activity = d["activities"]["10.2"]["budget_usd"] - d["activities"]["10.2"]["conservative_charge_usd"]
left_total = d["cap_usd"] - sum(a["conservative_charge_usd"] for a in d["activities"].values())
sys.exit(0 if left_activity > 0 and left_total > 0 else 1)
PY
  S12_TIMEOUT="${S12_TIMEOUT:-3000}" S12_EXTRA_ARGS="--carry-ledger /evidence/$carry" \
    step_s12 10A 10.2 gpt-5-mini gpt-5-mini -e AGENT_MAX_COST_USD=0.25 -e AGENT_REASONING_EFFORT=medium \
    -e RETRIEVAL_SEARCH_MODE=hybrid -e RERANKER_ENABLED=true -e "RERANKER_MODEL=$reranker" \
    -e AGENT_SEARCH_TOP_K=5 -e AGENT_SEARCH_DISTANCE_THRESHOLD=0.6 \
    -e HF_HOME=/hf -e HF_HUB_OFFLINE=1 -e TRANSFORMERS_OFFLINE=1 -v "${PROJECT}-hfcache:/hf:ro"
}

# 10.1: one real Structured Outputs probe (gpt-5-mini, strict text.format, store=False, no retries) charged to the existing
# 10.1 balance of the reconciled 10A ledger. Preconditions are checked BEFORE the billable container exists.
step_s12_structured_probe() {
  local carry="stage-10A-ledger.repriced-approved.json"   # fixed: no override, an obsolete consolidated ledger is never resumed
  [[ "$EVAL_SEND_TEMPERATURE" == false ]] || { echo "s12-structured-probe exige EVAL_SEND_TEMPERATURE=false" >&2; exit 2; }
  [[ "${EVAL_LLM_RETRIES:-}" == 0 ]] || { echo "s12-structured-probe exige EVAL_LLM_RETRIES=0 (una sola llamada, sin reintentos)" >&2; exit 2; }
  [[ "$carry" != */* && -s "$RUNDIR/$carry" ]] || { echo "falta el ledger acumulado aprobado $RUNDIR/$carry" >&2; exit 2; }
  S12_OUT_NAME=s12-10.1-structured S12_EXTRA_ARGS="--probe structured --carry-ledger /evidence/$carry" \
    step_s12 10A 10.1 gpt-5-mini gpt-5-mini
}

# 10.7: the 42 classifications of the Complexity Router (stage 10B), with its OWN ledger (no carry from 10A) and no SDK retries.
step_s12_router() {
  [[ "$EVAL_SEND_TEMPERATURE" == false ]] || { echo "s12-router exige EVAL_SEND_TEMPERATURE=false" >&2; exit 2; }
  [[ "${EVAL_LLM_RETRIES:-}" == 0 ]] || { echo "s12-router exige EVAL_LLM_RETRIES=0 (los reintentos del SDK añadirían llamadas sin contar)" >&2; exit 2; }
  [[ "${S12_CLASSIFIER_MODEL:-gpt-5-mini}" == gpt-5-mini ]] || { echo "s12-router solo admite gpt-5-mini" >&2; exit 2; }
  [[ -z "${S12_EXTRA_ARGS:-}" ]] || { echo "s12-router no admite S12_EXTRA_ARGS (el ledger de 10B es independiente)" >&2; exit 2; }
  step_s12 10B 10.7 gpt-5-mini gpt-5-mini
}

# 10.3 (final academic acceptance): ONE gpt-5 (medium) agent run over the complex academic transcript, hybrid retrieval with
# reranking over the original isolated corpus, own ledger (stage ACADEMIC, 0.50 USD), no SDK retries, no carried balance.
step_s12_academic_final() {
  local reranker="cross-encoder/mmarco-mMiniLMv2-L12-H384-v1"
  [[ "$EVAL_SEND_TEMPERATURE" == false ]] || { echo "s12-academic-final exige EVAL_SEND_TEMPERATURE=false" >&2; exit 2; }
  [[ "${EVAL_LLM_RETRIES:-}" == 0 ]] || { echo "s12-academic-final exige EVAL_LLM_RETRIES=0" >&2; exit 2; }
  [[ -z "${S12_EXTRA_ARGS:-}" ]] || { echo "s12-academic-final no admite S12_EXTRA_ARGS (ledger propio, sin saldo heredado)" >&2; exit 2; }
  [[ ! -e "$RUNDIR/s12-10.3-academic" ]] || { echo "ya existe $RUNDIR/s12-10.3-academic: la ejecución académica es única y no se repite" >&2; exit 2; }
  docker volume inspect "${PROJECT}-hfcache" >/dev/null 2>&1 || { echo "falta el volumen ${PROJECT}-hfcache con los pesos del reranker" >&2; exit 2; }
  [[ "$(docker inspect -f '{{.State.Running}}' "$DB_CONTAINER" 2>/dev/null || true)" == true ]] || { echo "la base aislada $DB_CONTAINER no está en ejecución" >&2; exit 2; }
  [[ "$(psql_db -c "select count(*) as chunks, count(distinct document_id) as documentos, min(vector_dims(embedding)) as dim_min, max(vector_dims(embedding)) as dim_max from chunks")" == "52|15|1536|1536" ]] \
    || { echo "el corpus aislado no es el original (se esperaba 52|15|1536|1536)" >&2; exit 2; }
  [[ "$(psql_db -c "select count(*) from documents where document_type<>'historical_budget'")" == 0 ]] || { echo "documentos ajenos al corpus" >&2; exit 2; }
  S12_OUT_NAME=s12-10.3-academic S12_TIMEOUT="${S12_TIMEOUT:-1500}" \
    step_s12 ACADEMIC 10.3 gpt-5-mini gpt-5 -e AGENT_MAX_COST_USD=0.40 -e AGENT_REASONING_EFFORT=medium \
    -e RETRIEVAL_SEARCH_MODE=hybrid -e RERANKER_ENABLED=true -e "RERANKER_MODEL=$reranker" \
    -e AGENT_SEARCH_TOP_K=5 -e AGENT_SEARCH_DISTANCE_THRESHOLD=0.6 \
    -e HF_HOME=/hf -e HF_HUB_OFFLINE=1 -e TRANSFORMERS_OFFLINE=1 -v "${PROJECT}-hfcache:/hf:ro"
}

step_ingest() {
  log "ingesta de los 15 presupuestos (solo budgets_sample.json; sin corpus de tareas ni de contradicciones)"
  run_limited 600 "${PROJECT}-ingest" - --network "$NET_INT" "${COMMON[@]}" -e LLM_PROVIDER=openai -e OPENAI_API_KEY=sk-test-dummy \
    --entrypoint python "$IMAGE" scripts/ingest_corpus.py --api "http://${API}:8000"
  log "integridad del corpus"
  psql_db -c "select count(*) as chunks, count(distinct document_id) as documentos, min(vector_dims(embedding)) as dim_min, max(vector_dims(embedding)) as dim_max from chunks" | tee "$RUNDIR/corpus.txt"
  [[ "$(cat "$RUNDIR/corpus.txt")" == "52|15|1536|1536" ]] || { echo "ERROR: se esperaba 52|15|1536|1536"; exit 1; }
  [[ "$(psql_db -c "select count(*) from documents where document_type<>'historical_budget'")" == 0 ]] || { echo "ERROR: documentos ajenos al corpus"; exit 1; }
  echo "corpus íntegro"
}

step_collect_1() { run_script "$TIMEOUT_SECONDS" "${PROJECT}-collect1" sandbox "$NET_EGRESS" scripts/eval_ragas_s11.py --collect-only --limit 1 --samples-out /evidence/samples-1.json; }
step_collect() { run_script "$TIMEOUT_SECONDS" "${PROJECT}-collect" sandbox "$NET_EGRESS" scripts/eval_ragas_s11.py --collect-only --samples-out /evidence/samples.json; }

step_collect_ids() {  # recolecta solo las consultas de EVAL_IDS (p. ej. G1,G3), sin tocar el golden set
  [[ -n "${EVAL_IDS:-}" ]] || { echo "define EVAL_IDS (p. ej. EVAL_IDS=G1,G3)" >&2; exit 2; }
  run_script "$TIMEOUT_SECONDS" "${PROJECT}-collectids" sandbox "$NET_EGRESS" scripts/eval_ragas_s11.py --collect-only --ids "$EVAL_IDS" --samples-out /evidence/samples-ids.json
}

step_score_ids() {  # puntúa con las cuatro métricas todas las muestras de collect-ids (el puntuador espera una LISTA)
  [[ -s "$RUNDIR/samples-ids.json" ]] || { echo "falta $RUNDIR/samples-ids.json: ejecuta collect-ids con el mismo RUN" >&2; exit 2; }
  python3 -c "
import json, sys
data = json.load(open(sys.argv[1], encoding='utf-8'))
json.dump(data['samples'] if isinstance(data, dict) else data, open(sys.argv[2], 'w', encoding='utf-8'), ensure_ascii=False, indent=2)
" "$RUNDIR/samples-ids.json" "$RUNDIR/samples-ids.list.json"
  run_script "$TIMEOUT_SECONDS" "${PROJECT}-scoreids" no "$NET_EGRESS" scripts/score_ragas_s11.py /evidence/samples-ids.list.json --out /evidence/scores-ids.json
}

step_score_1() {  # puntúa la muestra única de collect-1 con las cuatro métricas (el puntuador espera una LISTA de muestras)
  local samples="$RUNDIR/samples-1.json"
  [[ -s "$samples" ]] || { echo "falta $samples: ejecuta collect-1 con el mismo RUN"; exit 2; }
  python3 -c "
import json, sys
data = json.load(open(sys.argv[1], encoding='utf-8'))
samples = data['samples'] if isinstance(data, dict) else data
assert len(samples) == 1, f'se esperaba una muestra, hay {len(samples)}'
json.dump(samples, open(sys.argv[2], 'w', encoding='utf-8'), ensure_ascii=False, indent=2)
" "$samples" "$RUNDIR/samples-1.list.json"
  run_script "$TIMEOUT_SECONDS" "${PROJECT}-score1" no "$NET_EGRESS" scripts/score_ragas_s11.py /evidence/samples-1.list.json --out /evidence/scores-1.json --usage-out /evidence/usage-1.json
}

step_functional() {  # gate cuantitativo determinista sobre una recolección del RUN: offline, sin red ni claves
  local file="${EVAL_SAMPLES:-samples.json}"
  [[ -s "$RUNDIR/$file" ]] || { echo "falta $RUNDIR/$file: ejecuta collect con el mismo RUN" >&2; exit 2; }
  run_limited 300 "${PROJECT}-functional" - --network none -v "$ROOT/estimador-cag:/app:ro" -w /app -v "$RUNDIR:/evidence:ro" \
    -e PYTHONDONTWRITEBYTECODE=1 --entrypoint python "$IMAGE" scripts/eval_functional_s11.py --samples "/evidence/$file"
}

step_gate_evidence() {  # el gate real con la evidencia individual persistida en $RUNDIR/gate-$EVAL_TAG (también si es FAIL)
  [[ -n "${EVAL_TAG:-}" ]] || { echo "define EVAL_TAG (p. ej. EVAL_TAG=1)" >&2; exit 2; }
  run_script "$TIMEOUT_SECONDS" "${PROJECT}-gateev" no "$NET_EGRESS" scripts/eval_generation_s11.py --gate --evidence-dir "/evidence/gate-$EVAL_TAG"
}

step_score_file() {  # puntúa un archivo de muestras de $RUNDIR (EVAL_SAMPLES) y guarda puntuaciones y tokens (EVAL_TAG)
  [[ -n "${EVAL_SAMPLES:-}" && -n "${EVAL_TAG:-}" ]] || { echo "define EVAL_SAMPLES (archivo en el RUN) y EVAL_TAG" >&2; exit 2; }
  [[ -s "$RUNDIR/$EVAL_SAMPLES" ]] || { echo "falta $RUNDIR/$EVAL_SAMPLES" >&2; exit 2; }
  python3 -c "
import json, sys
data = json.load(open(sys.argv[1], encoding='utf-8'))
json.dump(data['samples'] if isinstance(data, dict) else data, open(sys.argv[2], 'w', encoding='utf-8'), ensure_ascii=False, indent=2)
" "$RUNDIR/$EVAL_SAMPLES" "$RUNDIR/$EVAL_TAG.samples.list.json"
  [[ ! -e "$RUNDIR/scores-$EVAL_TAG.json" ]] || { echo "ya existe scores-$EVAL_TAG.json; no se sobrescribe" >&2; exit 2; }
  run_script "$TIMEOUT_SECONDS" "${PROJECT}-scorefile" no "$NET_EGRESS" scripts/score_ragas_s11.py "/evidence/$EVAL_TAG.samples.list.json" --out "/evidence/scores-$EVAL_TAG.json" --usage-out "/evidence/usage-$EVAL_TAG.json"
}

step_baseline() {
  if [[ "$MODE" == real ]]; then
    [[ ! -e "$ROOT/estimador-cag/evals/ragas_baseline_s11.json" ]] || { echo "ERROR: ya existe la línea base; no se sobrescribe"; exit 2; }
    run_script "$TIMEOUT_SECONDS" "${PROJECT}-baseline" rw "$NET_EGRESS" scripts/eval_ragas_s11.py --write-baseline --samples-out /evidence/samples-baseline.json
  else  # el ensayo escribe SOLO en un duplicado de evals/: nunca en el repositorio
    run_script "$TIMEOUT_SECONDS" "${PROJECT}-baseline" sandbox "$NET_EGRESS" scripts/eval_ragas_s11.py --write-baseline --samples-out /evidence/samples-baseline.json
  fi
}

step_gate() {
  local baseline_mount=sandbox; [[ "$MODE" == real ]] && baseline_mount=no
  run_script "$TIMEOUT_SECONDS" "${PROJECT}-gate" "$baseline_mount" "$NET_EGRESS" scripts/eval_generation_s11.py --gate
}

# Criterio de parada EFECTIVA: no basta un código distinto de 0 (un contenedor que falla al arrancar también lo da). El
# contenedor debe haber sido detenido por el vigilante (SIGTERM/SIGKILL: 143 o 137), no seguir en ejecución y terminar en
# la ventana [límite, límite + gracia de `docker stop` + margen], muy por debajo de su duración natural.
step_selftest_timeout() {
  local limit=5 natural="${SELFTEST_SLEEP:-300}" grace=10 margin=20
  log "autoprueba del vigilante de tiempo: un contenedor de ${natural} s con límite de ${limit} s debe detenerse"
  local rc=0 t0 t1 elapsed
  t0="$(date +%s)"
  run_limited "$limit" "${PROJECT}-sleeper" - --network "$NET_INT" --entrypoint sleep "$IMAGE" "$natural" || rc=$?
  t1="$(date +%s)"; elapsed=$((t1 - t0))
  echo "selftest: código=$rc transcurrido=${elapsed}s ventana=[${limit},$((limit + grace + margin))]s"
  if [[ "$rc" == 137 || "$rc" == 143 ]] && (( elapsed >= limit && elapsed <= limit + grace + margin )); then
    echo "OK: el vigilante detuvo el contenedor (código $rc en ${elapsed} s) y ya no está en ejecución"
  else
    echo "ERROR: parada no acreditada (código $rc, ${elapsed} s): el contenedor no fue detenido por el vigilante"; exit 1
  fi
}

step_clean() {
  log "limpieza selectiva (solo recursos con el prefijo $PROJECT)"
  for name in "$API" "$FAKE" "${PROJECT}-ingest" "${PROJECT}-collect1" "${PROJECT}-score1" "${PROJECT}-collectids" "${PROJECT}-scoreids" "${PROJECT}-gateev" "${PROJECT}-functional" "${PROJECT}-scorefile" "${PROJECT}-collect" "${PROJECT}-baseline" "${PROJECT}-gate" "${PROJECT}-sleeper"; do
    docker rm -f "$name" >/dev/null 2>&1 && echo "contenedor $name eliminado" || true
  done
  # La base solo se desconecta de la red interna si esta pertenece al arnés: una red ajena homónima no se toca.
  if net_owned "$NET_INT"; then docker network disconnect "$NET_INT" "$DB_CONTAINER" >/dev/null 2>&1 || true; fi
  # Solo se retiran las redes con la etiqueta de este arnés; una red homónima sin ella (ajena o heredada) se conserva y se
  # informa. Las de Compose las retira `down`.
  for net in "$NET_INT" "${PROJECT}-egress" "${PROJECT}-egress-sim" "${PROJECT}_default"; do
    docker network inspect "$net" >/dev/null 2>&1 || continue
    if net_owned "$net"; then
      docker network rm "$net" >/dev/null && echo "red $net eliminada"
    else
      echo "red $net sin la etiqueta $NET_LABEL=$PROJECT: se conserva"
    fi
  done
  "${COMPOSE[@]}" down 2>&1 | tail -3
  docker ps -a --format '{{.Names}}' | grep "^${PROJECT}" || echo "sin contenedores ${PROJECT}"
  docker network ls --format '{{.Name}}' | grep "^${PROJECT}" || echo "sin redes ${PROJECT}"
}

case "$STEP" in
  prepare) step_prepare ;;
  ingest) step_ingest ;;
  collect-1) step_collect_1 ;;
  score-1) step_score_1 ;;
  collect-ids) step_collect_ids ;;
  score-ids) step_score_ids ;;
  gate-evidence) step_gate_evidence ;;
  functional) step_functional ;;
  score-file) step_score_file ;;
  collect) step_collect ;;
  baseline) step_baseline ;;
  gate) step_gate ;;
  selftest-timeout) step_selftest_timeout ;;
  s12-probe) step_s12 10A 10.1 gpt-5-mini gpt-5-mini ;;
  s12-retrieval) step_s12 10A 1.4 gpt-5-mini gpt-5-mini ;;
  s12-retrieval-hybrid)  # 1.4 again, hybrid + cross-encoder, resuming the ledger of the first run (never a new campaign)
    S12_OUT_NAME=s12-1.4-hybrid S12_EXTRA_ARGS="--retrieval-variant hybrid_rerank --carry-ledger /evidence/stage-10A-ledger.json" \
      step_s12 10A 1.4 gpt-5-mini gpt-5-mini -e RETRIEVAL_SEARCH_MODE=hybrid -e RERANKER_ENABLED=true -e HF_HOME=/hf -v "${PROJECT}-hfcache:/hf" ;;
  s12-agent-debug) step_s12_agent_debug ;;
  s12-academic-final) step_s12_academic_final ;;
  s12-structured-probe) step_s12_structured_probe ;;
  s12-router) step_s12_router ;;
  clean) step_clean ;;
  *) echo "paso desconocido: $STEP" >&2; exit 2 ;;
esac
guard
