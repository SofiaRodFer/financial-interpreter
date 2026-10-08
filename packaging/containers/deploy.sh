#!/usr/bin/env bash
# Runs on the OCI host. Registry authentication is provided externally, never as an argument.
set -Eeuo pipefail
# OCI Run Command runs as ocarun. Only deployments explicitly launched by the
# Vault wrapper use the separately approved Docker sudo permission.
docker() {
  if [[ "${FI_DOCKER_SUDO:-0}" == 1 ]]; then
    : "${FI_DOCKER_CONFIG:?Set FI_DOCKER_CONFIG}"
    if [[ "$1" == compose ]]; then
      shift
      # sudo resets env. Forward only Compose's public paths, image and limits;
      # regenerate for each call so rollback receives the previous image.
      python3 - <<'PYENV' > "$FI_DOCKER_CONFIG/compose.env"
import json, os
for key in ("FI_IMAGE", "FI_RUNTIME_ENV", "FI_POSTGRES_CA", "FI_API_MEMORY",
            "FI_INTAKE_MEMORY", "FI_DRIVE_MEMORY", "FI_INTAKE_CPUS", "FI_TMPFS_BYTES"):
    if key in os.environ:
        print(key + "=" + json.dumps(os.environ[key]))
PYENV
      sudo -n /usr/bin/docker --config "$FI_DOCKER_CONFIG" compose --env-file "$FI_DOCKER_CONFIG/compose.env" "$@"
    else
      sudo -n /usr/bin/docker --config "$FI_DOCKER_CONFIG" "$@"
    fi
  else
    command docker "$@"
  fi
}
: "${FI_RUNTIME_ENV:?Set FI_RUNTIME_ENV}"
: "${FI_POSTGRES_CA:?Set FI_POSTGRES_CA}"
IMAGE="${1:?Usage: deploy.sh ghcr.io/sofiarodfer/financial-interpreter@sha256:<digest>}"
if [[ ! "$IMAGE" =~ ^ghcr\.io/sofiarodfer/financial-interpreter@sha256:[a-f0-9]{64}$ ]]; then
  echo 'Deployment requires an immutable digest from this project registry' >&2
  exit 2
fi
STATE_DIR="${FI_DEPLOY_STATE_DIR:-/var/lib/financial-interpreter/deploy}"
COMPOSE="$(cd "$(dirname "$0")" && pwd)/compose.yaml"
install -d -m 0700 "$STATE_DIR"
exec 9>"$STATE_DIR/lock"
flock -n 9 || { echo 'Another deployment is running' >&2; exit 1; }
export FI_IMAGE="$IMAGE"
PREVIOUS=""
if [[ -f "$STATE_DIR/current-image" ]]; then
  PREVIOUS="$(cat "$STATE_DIR/current-image")"
  [[ "$PREVIOUS" =~ ^ghcr\.io/sofiarodfer/financial-interpreter@sha256:[a-f0-9]{64}$ ]] || exit 2
elif [[ -n "$(docker compose -f "$COMPOSE" ps -aq)" ]]; then
  echo 'Existing deployment has no recorded image; refusing to replace it' >&2
  exit 1
fi
# Validate configuration and fetch before interrupting running services.
docker compose -f "$COMPOSE" config --quiet
docker pull "$IMAGE"
rollback() {
  trap - ERR INT TERM
  if [[ -n "$PREVIOUS" ]]; then
    export FI_IMAGE="$PREVIOUS"
    docker compose -f "$COMPOSE" up -d --wait --wait-timeout 120 || {
      echo 'Rollback could not restore healthy services; intervention required' >&2
      exit 1
    }
    echo 'Deployment failed; previous image restored' >&2
  else
    docker compose -f "$COMPOSE" down
    echo 'Initial deployment failed; new containers stopped' >&2
  fi
  exit 1
}
trap rollback ERR INT TERM
docker compose -f "$COMPOSE" up -d --wait --wait-timeout 120
# Workers have no HTTP endpoint. Detect immediate crash/restart after startup.
sleep 10
for SERVICE in intake drive; do
  CONTAINER="$(docker compose -f "$COMPOSE" ps -q "$SERVICE")"
  [[ -n "$CONTAINER" ]]
  [[ "$(docker inspect --format '{{.State.Running}} {{.RestartCount}}' "$CONTAINER")" == 'true 0' ]]
done
[[ -z "$PREVIOUS" ]] || printf '%s\n' "$PREVIOUS" > "$STATE_DIR/previous-image"
printf '%s\n' "$IMAGE" > "$STATE_DIR/current-image.tmp"
mv "$STATE_DIR/current-image.tmp" "$STATE_DIR/current-image"
trap - ERR INT TERM
echo 'Deployment healthy; immutable image recorded. No migrations were run.'
