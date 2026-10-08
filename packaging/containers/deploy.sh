#!/usr/bin/env bash
# Runs on the OCI host. Registry authentication is provided externally, never as an argument.
set -euo pipefail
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
