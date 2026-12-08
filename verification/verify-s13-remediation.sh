#!/usr/bin/env bash
# Suites offline de Python para la remediación de S13, tras acreditar H3.
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root"

mode="${1:-}"
[[ "$mode" =~ ^(api|lint|integration|web|react|clean)$ ]] || {
  echo 'Uso: verify-s13-remediation.sh {api|lint|integration|web|react|clean} <proyecto> <evidencia> [argumentos]' >&2; exit 2;
}
project="${2:?proyecto requerido}"
evidence="${3:?identificador de evidencia requerido}"
shift 3
[[ "$project" =~ ^verify-s13r-[a-z0-9][a-z0-9-]*$ && "$evidence" =~ ^[a-z0-9][a-z0-9-]*$ ]] || exit 2
evidence_dir=".verification/evidence/$project"
for probe in selftest sentinels topology; do
  grep -Fxq "RESULTADO $probe: PASS" "$evidence_dir/h3-$probe.log"
done
client_config="$root/.verification/docker-config"
cmp -s "$client_config/config.json" <(printf '{}\n')

exec env -i PATH="$PATH" HOME=/home/dccadmin DOCKER_CONFIG="$client_config" \
  flock /home/dccadmin/.homelab-heavy.lock bash -c '
    set -euo pipefail
    mode="$1"
    project="$2"
    log="$3"
    shift 3
    counter=/sys/fs/ext4/sda2/errors_count
    test "$(cat "$counter")" = 0
    base=(docker compose --env-file /dev/null -p "$project" -f docker-compose.verify.yml)
    integrated=("${base[@]}" -f verification/compose.integration.yml)
    run=(run --pull never --no-deps --rm -T)
    guard() { test "$(cat "$counter")" = 0; }
    network() {
      test "$(docker network inspect "${project}_$1" -f "{{.Internal}} {{index .Labels \"com.docker.compose.project\"}}")" = "true $project"
    }
    owned_db() {
      local id
      id=$(docker ps -q --filter label=com.docker.compose.project="$project" --filter label=com.docker.compose.service="$1" --filter network="${project}_$2")
      test -n "$id" || return
      test "$(docker inspect -f "{{.State.Health.Status}} {{len .HostConfig.PortBindings}}" "$id")" = "healthy 0" || return
      echo "Recurso propio: $1 $id, red $2, healthy, sin puertos publicados"
    }
    record() { printf "%q " "$@"; printf "\n"; "$@"; }
    initialise_integration() {
      record "${integrated[@]}" up -d --no-build --pull never --wait --wait-timeout 120 "$@" || return
      guard || return
      network integration || return
      owned_db web-db integration
    }
    suite() {
      case "$mode" in
        api) network offline && owned_db api-db offline && record "${base[@]}" "${run[@]}" api-test "$@" ;;
        lint) network offline && record "${base[@]}" "${run[@]}" api-lint "$@" ;;
        react) record "${base[@]}" "${run[@]}" react-test "$@" ;;
        web) initialise_integration web-db && record "${integrated[@]}" "${run[@]}" web-test "$@" ;;
        integration)
          test_pattern="${1:-^Test((SSE|REST|Lab)CancellationThroughPython|S13CancellationThroughPython)$}"
          initialise_integration api-db web-db integration-redis || return
          owned_db api-db integration && owned_db integration-redis integration || return
          record "${integrated[@]}" up -d --no-build --pull never --wait --wait-timeout 120 \
            integration-fixture integration-s13-fixture || return
          guard || return
          record "${integrated[@]}" restart integration-s13-fixture || return
          guard || return
          record "${integrated[@]}" up -d --no-build --pull never --wait --wait-timeout 120 integration-s13-fixture || return
          guard || return
          record "${integrated[@]}" "${run[@]}" -e PYTHON_S13_FIXTURE_URL=http://integration-s13-fixture:8000 \
            go-integration-test ./internal/web -run "$test_pattern"
          ;;
        clean)
          record "${integrated[@]}" down --volumes || return
          docker ps -a --filter label=com.docker.compose.project="$project" --format "{{.Names}}"
          docker network ls --filter label=com.docker.compose.project="$project" --format "{{.Name}}"
          ;;
      esac
    }
    rc=0
    (set -e; suite "$@") 2>&1 | tee "$log" || rc=$?
    guard
    printf "exit=%s\n" "$rc" | tee -a "$log"
    exit "$rc"
  ' bash "$mode" "$project" "$evidence_dir/$evidence.log" "$@"
