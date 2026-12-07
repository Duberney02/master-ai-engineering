#!/usr/bin/env bash
# Aislamiento H3 de la verificación offline (cambio `llm-model-lifecycle-management`, tareas 1.1 y 1.2).
#
#   PROJECT=verify-h3 HEAVY_LOCK=<archivo> verification/verify-h3.sh sentinels   # 1.1: tres canales con centinelas ficticios
#   PROJECT=verify-h3 HEAVY_LOCK=<archivo> verification/verify-h3.sh topology    # 1.2: red/destinos de los servicios Python REALES, con y sin fake
#   PROJECT=verify-h3 verification/verify-h3.sh clean
#
# Los tres canales de configuración operativa que podrían colarse en una suite offline:
#   1. interpolación de Compose  (`.env` del proyecto Compose)        -> `--env-file /dev/null`
#   2. dotenv de Python          (`/app/.env` leído por Settings)      -> `/dev/null:/app/.env:ro` en docker-compose.verify.yml
#   3. entorno heredado          (variables exportadas en la shell)    -> `env -i` (entorno controlado)
# `sentinels` trabaja en un árbol temporal bajo .verification/ con valores ficticios; nunca toca estimador-cag/.env ni el
# .env raíz. Nunca imprime valores: solo nombres de variables. Cada canal lleva un CONTROL POSITIVO (la misma sonda sin la
# neutralización SÍ detecta el centinela), de modo que un resultado limpio no sea una sonda ciega.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"   # ROOT, PROJECT, EVIDENCE, heavy, guard, log

STEP="${1:?indica el paso: sentinels | topology | selftest | clean}"
IMAGE="$VERIFY_API_IMAGE"
TREE="$EVIDENCE/h3-tree"
OPERATIONAL_ENV="$ROOT/estimador-cag/.env"
LOG="$EVIDENCE/h3-$STEP.log"
exec > >(tee "$LOG") 2>&1
log "paso=$STEP proyecto=$PROJECT"
guard

# Invocación aislada de Compose (la misma que documenta el README).
compose_isolated() {
  heavy env -i PATH="$PATH" HOME="$HOME" ${DOCKER_CONFIG:+DOCKER_CONFIG="$DOCKER_CONFIG"} \
    docker compose --env-file /dev/null -p "$PROJECT" "$@"
}

# Sonda Python: imprime SOLO nombres de variables/campos que contienen el centinela (nunca valores).
PROBE='
import os
from app.config import Settings
s = Settings()
env = sorted(k for k, v in os.environ.items() if "sentinel" in v.lower())
dump = {k: (v.get_secret_value() if hasattr(v, "get_secret_value") else v) for k, v in s.model_dump().items()}
cfg = sorted(k for k, v in dump.items() if "sentinel" in str(v).lower())
print("LEAKED_ENV:" + ",".join(env))
print("LEAKED_SETTINGS:" + ",".join(cfg))
print("LEAKED_OPERATIVE_DEFAULTS:" + ",".join(k for k, bad in {
    "redis_url": s.redis_url is not None, "database_url": s.database_url is not None,
    "logfire_export_enabled": s.logfire_export_enabled, "semantic_cache_mode": s.semantic_cache_mode != "active",
    "anthropic_api_key": s.anthropic_api_key is not None}.items() if bad))
print("PROBE_END")
'

prepare_tree() {
  rm -rf "$TREE"; mkdir -p "$TREE/estimador-cag"
  cp "$ROOT/docker-compose.verify.yml" "$TREE/docker-compose.verify.yml"     # el archivo REAL: es lo que se prueba
  cp -r "$ROOT/estimador-cag/app" "$TREE/estimador-cag/app"
  mkdir -p "$TREE/.verification/cache"   # la copia verificada de tiktoken que monta el Compose (ver prepare.sh)
  [[ -s "$ROOT/.verification/cache/cl100k_base.tiktoken" ]] || { echo "falta la caché de tiktoken: ejecuta verification/prepare.sh" >&2; exit 2; }
  cp "$ROOT/.verification/cache/cl100k_base.tiktoken" "$TREE/.verification/cache/"
  # Canal 1: `.env` del proyecto Compose (centinela de interpolación).
  printf 'H3_SENTINEL_INTERP=SENTINEL-H3-COMPOSE\n' > "$TREE/.env"
  # Canal 2: `.env` de Python con claves, destinos y toggles ficticios.
  cat > "$TREE/estimador-cag/.env" <<'ENVEOF'
OPENAI_API_KEY=sk-SENTINEL-H3-DOTENV
ANTHROPIC_API_KEY=sk-ant-SENTINEL-H3-DOTENV
REDIS_URL=redis://sentinel-h3-redis.invalid:6379
DATABASE_URL=postgresql+asyncpg://sentinel:sentinel@sentinel-h3-db.invalid:5432/sentinel
LLM_MODEL=sentinel-h3-model
AVAILABLE_MODELS=sentinel-h3-model
LOGFIRE_TOKEN=SENTINEL-H3-LOGFIRE
LOGFIRE_EXPORT_ENABLED=true
SEMANTIC_CACHE_MODE=log_only
ENVEOF
  # Sonda de interpolación: expone en el servicio lo que Compose interpolaría desde `.env` y desde la shell.
  cat > "$TREE/probe.yml" <<'YMLEOF'
services:
  api-test:
    environment:
      H3_PROBE_INTERP: ${H3_SENTINEL_INTERP-}
      H3_PROBE_SHELL: ${H3_SENTINEL_SHELL-}
YMLEOF
}

# Salida de una sonda: exige código cero Y la línea `PROBE_END` (una sonda que falla o se corta no puede pasar por «limpia»).
run_probe() {  # run_probe <args de compose isolated…> -> imprime la salida; devuelve 1 si la sonda no terminó bien
  local out rc=0
  out="$("$@" 2>&1)" || rc=$?
  if [[ "$rc" != 0 ]] || ! grep -q '^PROBE_END$' <<<"$out"; then
    echo "FALLO la sonda no terminó correctamente (código $rc)" >&2; echo "$out" | grep -v "^ Container\|^ Network" | tail -5 >&2; FAILED=1; return 1
  fi
  echo "$out"
}

expect() {  # expect <clave> <vacío|no-vacío> <salida> <descripción>: la línea `clave:` DEBE existir
  local key="$1" want="$2" out="$3" what="$4" line got
  line="$(grep "^$key:" <<<"$out" | head -1 || true)"
  if [[ -z "$line" ]]; then echo "FALLO $what [falta la línea $key: la sonda no acredita nada]" >&2; FAILED=1; return; fi
  got="${line#*:}"
  if [[ "$want" == vacío && -z "$got" ]] || [[ "$want" == no-vacío && -n "$got" ]]; then
    echo "OK   $what [$key=${got:-<ninguno>}]"
  else
    echo "FALLO $what [$key=${got:-<ninguno>}, se esperaba $want]" >&2; FAILED=1
  fi
}

step_sentinels() {
  FAILED=0
  local before after
  before="$([[ -f "$OPERATIONAL_ENV" ]] && sha256sum "$OPERATIONAL_ENV" | cut -d' ' -f1 || echo ausente)"
  prepare_tree
  export H3_SENTINEL_SHELL=SENTINEL-H3-SHELL OPENAI_API_KEY=sk-SENTINEL-H3-SHELL REDIS_URL=redis://sentinel-h3-shell.invalid:6379 \
         DATABASE_URL=postgresql://sentinel-h3-shell.invalid/x OPENAI_BASE_URL=http://sentinel-h3-shell.invalid/v1
  local cf=(-f "$TREE/docker-compose.verify.yml" -f "$TREE/probe.yml") out

  log "CONTROL POSITIVO canales 1 y 3: invocación habitual (sin --env-file ni env -i)"
  out="$(run_probe heavy docker compose -p "$PROJECT" "${cf[@]}" run --rm --no-deps -T --entrypoint sh api-test -c \
        'echo "LEAKED_ENV:$(env | grep -i sentinel | cut -d= -f1 | sort | tr "\n" ",")"; echo PROBE_END')" || FAILED=1
  expect LEAKED_ENV no-vacío "$out" "control: la interpolación habitual SÍ propaga los centinelas de Compose y de la shell"

  log "CONTROL POSITIVO canal 2: Settings sin máscara lee el dotenv de Python"
  out="$(run_probe heavy docker run --rm --network none -v "$TREE/estimador-cag:/app:ro" -w /app -e OPENAI_API_KEY=sk-test-dummy \
        --entrypoint python "$IMAGE" -c "$PROBE")" || FAILED=1
  expect LEAKED_SETTINGS no-vacío "$out" "control: sin máscara Settings SÍ incorpora el dotenv de Python"

  log "NEUTRALIZACIÓN con la invocación aislada, en los cuatro servicios Python"
  for svc in api-test api-eval api-stress api-uv; do
    # api-uv declara su propio `environment` (sin clave ficticia): se le da la de prueba explícita.
    out="$(run_probe compose_isolated "${cf[@]}" run --rm --no-deps -T -e OPENAI_API_KEY=sk-test-dummy --entrypoint python "$svc" -c "$PROBE")" || FAILED=1
    expect LEAKED_ENV vacío "$out" "$svc: entorno del proceso sin centinelas (canales 1 y 3)"
    expect LEAKED_SETTINGS vacío "$out" "$svc: Settings sin centinelas (canal 2)"
    expect LEAKED_OPERATIVE_DEFAULTS vacío "$out" "$svc: Redis, BD, Logfire, caché semántica y Anthropic en su valor de prueba"
  done
  out="$(run_probe compose_isolated "${cf[@]}" run --rm --no-deps -T --entrypoint sh api-test -c 'echo "LEAKED_ENV:$(env | grep -E "^H3_PROBE_" | grep -v "=$" | cut -d= -f1 | tr "\n" ",")"; echo PROBE_END')" || FAILED=1
  expect LEAKED_ENV vacío "$out" "api-test: la interpolación aislada deja vacías las sondas de Compose y de la shell"
  for svc in api-test api-lint api-eval api-stress api-uv; do
    compose_isolated "${cf[@]}" run --rm --no-deps -T --entrypoint sh "$svc" -c 'test -e /app/.env && ! test -s /app/.env' \
      && echo "OK   $svc: /app/.env está enmascarado (/dev/null)" || { echo "FALLO $svc: /app/.env no está enmascarado" >&2; FAILED=1; }
  done

  after="$([[ -f "$OPERATIONAL_ENV" ]] && sha256sum "$OPERATIONAL_ENV" | cut -d' ' -f1 || echo ausente)"
  [[ "$before" == "$after" ]] && echo "OK   estimador-cag/.env sin cambios (hash comparado, no impreso)" \
    || { echo "FALLO estimador-cag/.env cambió" >&2; FAILED=1; }
  [[ -z "$(git -C "$ROOT" status --porcelain -- .env estimador-cag/.env.example)" ]] && echo "OK   .env* versionados intactos"
  guard
  [[ "$FAILED" == 0 ]] && echo "RESULTADO sentinels: PASS" || { echo "RESULTADO sentinels: FAIL" >&2; exit 1; }
}

# Topología EFECTIVA de las suites: servicios Python reales de docker-compose.verify.yml (el mismo archivo), su red y su base.
step_topology() {
  FAILED=0
  local net="${PROJECT}_offline" fake="${PROJECT}-fake" out
  prepare_tree
  local cf=(-f "$TREE/docker-compose.verify.yml")
  log "configuración renderizada: los servicios Python offline y su base solo están en una red interna"
  out="$(compose_isolated "${cf[@]}" config --format json | docker run -i --rm --network none --entrypoint python "$IMAGE" -c '
import json, sys
cfg = json.load(sys.stdin)
for svc in ("api-test", "api-lint", "api-eval", "api-stress", "api-db"):
    nets = sorted(cfg["services"][svc].get("networks", {"default": {}}))
    print(f"NETS_{svc}:" + ",".join(nets))
print("NET_OFFLINE_INTERNAL:" + str(cfg["networks"]["offline"].get("internal", False)))
print("PROBE_END")')"
  for svc in api-test api-lint api-eval api-stress api-db; do
    got="$(grep "^NETS_$svc:" <<<"$out" | cut -d: -f2- || true)"
    [[ "$got" == offline ]] && echo "OK   $svc solo en la red offline" || { echo "FALLO $svc en redes '$got'" >&2; FAILED=1; }
  done
  grep -q '^NET_OFFLINE_INTERNAL:True' <<<"$out" && echo "OK   la red offline es interna" || { echo "FALLO la red offline no es interna" >&2; FAILED=1; }

  log "levantando la base efímera del proyecto y el fake en la MISMA red que usan las suites"
  compose_isolated "${cf[@]}" up -d --wait api-db >/dev/null
  docker network inspect "$net" -f '{{.Internal}}' | grep -qx true && echo "OK   docker inspect: $net es interna" || { echo "FALLO $net no es interna" >&2; FAILED=1; }
  docker rm -f "$fake" >/dev/null 2>&1 || true
  docker run -d --name "$fake" --network "$net" --network-alias fake -v "$ROOT/verification:/tools:ro" -w /tools \
    "$VERIFY_NODE_IMAGE" node openai-fake.mjs >/dev/null
  sleep 2
  local code='
import os, socket
from openai import OpenAI, APIConnectionError
def tcp(target):
    try: socket.create_connection(target, timeout=3).close(); return "reachable"
    except OSError as e: return "blocked:" + type(e).__name__
print("EGRESS_DNS_OPENAI:" + tcp(("api.openai.com", 443)))
print("EGRESS_DNS_ANTHROPIC:" + tcp(("api.anthropic.com", 443)))
print("EGRESS_IP:" + tcp(("1.1.1.1", 443)))
print("DB:" + tcp(("api-db", 5432)))
try:
    import tiktoken
    tiktoken.get_encoding("cl100k_base"); print("TIKTOKEN:ok")
except Exception as e:
    print("TIKTOKEN:failed:" + type(e).__name__)
client = OpenAI(max_retries=0, timeout=5)
try:
    r = client.chat.completions.create(model="fake-model", messages=[{"role": "user", "content": "ping"}])
    print("FAKE_CALL:ok:" + str(r.object))
except APIConnectionError as e:
    print("FAKE_CALL:local_failure:" + type(e.__cause__).__name__)
print("PROBE_END")'
  local envs=(-e OPENAI_API_KEY=sk-test-dummy -e OPENAI_BASE_URL=http://fake:8080/v1 -e PYTHONDONTWRITEBYTECODE=1)
  log "con el fake presente, en cada servicio Python real"
  for svc in api-test api-eval api-stress api-lint; do
    out="$(run_probe compose_isolated "${cf[@]}" run --rm --no-deps -T "${envs[@]}" --entrypoint python "$svc" -c "$code")" || { FAILED=1; continue; }
    for k in EGRESS_DNS_OPENAI EGRESS_DNS_ANTHROPIC EGRESS_IP; do
      grep -q "^$k:blocked" <<<"$out" && echo "OK   $svc $k bloqueado" || { echo "FALLO $svc: $k no bloqueado" >&2; FAILED=1; }
    done
    grep -q '^TIKTOKEN:ok' <<<"$out" && echo "OK   $svc: tiktoken funciona sin red (copia verificada)" || { echo "FALLO $svc: tiktoken necesita red" >&2; FAILED=1; }
    grep -q '^FAKE_CALL:ok' <<<"$out" && echo "OK   $svc alcanza el fake" || { echo "FALLO $svc no alcanza el fake" >&2; FAILED=1; }
  done
  out="$(run_probe compose_isolated "${cf[@]}" run --rm --no-deps -T "${envs[@]}" --entrypoint python api-test -c "$code")" || FAILED=1
  grep -q '^DB:reachable' <<<"$out" && echo "OK   api-test alcanza la base efímera" || { echo "FALLO api-test no alcanza la base" >&2; FAILED=1; }

  log "sin el fake: la suite falla localmente, sin salir a ningún proveedor"
  docker rm -f "$fake" >/dev/null
  out="$(run_probe compose_isolated "${cf[@]}" run --rm --no-deps -T "${envs[@]}" --entrypoint python api-test -c "$code")" || FAILED=1
  grep -q '^FAKE_CALL:local_failure' <<<"$out" && echo "OK   falla local (APIConnectionError)" || { echo "FALLO no falló localmente" >&2; FAILED=1; }
  grep -q '^EGRESS_IP:blocked' <<<"$out" && echo "OK   sigue sin egreso" || { echo "FALLO hay egreso sin fake" >&2; FAILED=1; }
  guard
  [[ "$FAILED" == 0 ]] && echo "RESULTADO topology: PASS" || { echo "RESULTADO topology: FAIL" >&2; exit 1; }
}

# Autoprueba del arnés: una sonda que falla, se corta o no emite su línea NO puede pasar por «limpia».
step_selftest() {
  FAILED=0
  run_probe sh -c 'echo "LEAKED_ENV:"; exit 3' >/dev/null 2>&1 && { echo "FALLO: una sonda con código 3 pasó" >&2; exit 1; }
  echo "OK   sonda con código distinto de cero rechazada"
  run_probe sh -c 'echo "LEAKED_ENV:"' >/dev/null 2>&1 && { echo "FALLO: una sonda sin PROBE_END pasó" >&2; exit 1; }
  echo "OK   sonda cortada (sin PROBE_END) rechazada"
  FAILED=0; expect LEAKED_ENV vacío "PROBE_END" "salida sin la línea esperada" 2>/dev/null
  [[ "$FAILED" == 1 ]] || { echo "FALLO: salida ausente aceptada como vacía" >&2; exit 1; }
  echo "OK   salida sin la línea esperada no cuenta como vacía"
  echo "RESULTADO selftest: PASS"
}

step_clean() {
  docker rm -f "${PROJECT}-fake" "${PROJECT}-probe" >/dev/null 2>&1 || true
  docker compose -p "$PROJECT" -f "$ROOT/docker-compose.verify.yml" down -v --remove-orphans >/dev/null 2>&1 || true
  rm -rf "$TREE"; echo "limpio: recursos con prefijo $PROJECT"
}

case "$STEP" in sentinels) step_sentinels ;; topology) step_topology ;; selftest) step_selftest ;; clean) step_clean ;; *) echo "paso desconocido: $STEP" >&2; exit 2 ;; esac
