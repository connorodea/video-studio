#!/usr/bin/env bash
# Switch the running stack to an already-loaded image tag, with a health check and schema-aware rollback.
#   /opt/video-studio/vs-deploy.sh <tag>
# Run by scripts/release.sh over SSH after it loads video-studio-{api,web}:<tag>. Safe to re-run.
set -euo pipefail

APP_DIR="${VS_DEPLOY_APP_DIR:-/opt/video-studio}"
TAG="${1:?usage: vs-deploy.sh <tag>}"
CURRENT_FILE="$APP_DIR/CURRENT_TAG"
HEALTH_TIMEOUT_S="${VS_DEPLOY_HEALTH_TIMEOUT_S:-180}"
HEALTH_POLL_INTERVAL_S="${VS_DEPLOY_HEALTH_POLL_INTERVAL_S:-3}"
API_READY_URL="${VS_DEPLOY_API_READY_URL:-http://127.0.0.1:8080/ready}"
WEB_URL="${VS_DEPLOY_WEB_URL:-http://127.0.0.1:3100}"
WEB_BASE_URL="${WEB_URL%/}"
WORKER_CONTAINER="${VS_DEPLOY_WORKER_CONTAINER:-video-studio-worker-1}"

cd "$APP_DIR"
exec 9>"$APP_DIR/.deploy.lock"
flock -n 9 || { echo "another deploy is running" >&2; exit 1; }

log() { echo "$(date -u +%FT%TZ) $*"; }

for image in "video-studio-api:$TAG" "video-studio-web:$TAG"; do
  docker image inspect "$image" >/dev/null 2>&1 || { log "image $image is not loaded"; exit 1; }
done

previous="$(tr -d '[:space:]' < "$CURRENT_FILE" 2>/dev/null || true)"

worker_ok() {
  local state
  state="$(docker inspect -f '{{.State.Running}} {{.RestartCount}}' "$WORKER_CONTAINER" 2>/dev/null)" || return 1
  [[ "$state" == "true 0" ]]
}

healthy() {
  local deadline=$((SECONDS + HEALTH_TIMEOUT_S))
  while :; do
    # /login is prerendered and never runs the proxy; / must redirect a logged-out visitor (307), not 500.
    if curl -fsS -o /dev/null "$API_READY_URL" && curl -fsS -o /dev/null "$WEB_BASE_URL/login" \
      && [[ "$(curl -s -o /dev/null -w '%{http_code}' "$WEB_BASE_URL/")" == 307 ]] && worker_ok; then
      return 0
    fi
    (( SECONDS >= deadline )) && break
    sleep "$HEALTH_POLL_INTERVAL_S"
  done
  return 1
}

log "deploying $TAG (previous: ${previous:-none})"
# Each release keeps its own compose file, so a rollback runs the previous release with the file it shipped with.
cp compose.prod.yaml "compose.prod.$TAG.yaml"
compose_for() { local f="compose.prod.$1.yaml"; [[ -f "$f" ]] && echo "$f" || echo compose.prod.yaml; }
compose() { VS_IMAGE_TAG="$1" docker compose -f "$(compose_for "$1")" "${@:2}"; }

db_rev() {
  compose "$1" exec -T postgres psql -U video -d video_studio -At -c \
    "SELECT COALESCE(string_agg(version_num, ',' ORDER BY version_num), '') FROM alembic_version" 2>/dev/null \
    | tr -d '[:space:]' || true
}

# Capture alembic_version before migrating so a failed migration or post-migration health check can downgrade
# the schema back to $pre_rev via $TAG's migrate image (which carries the new migration's downgrade()) before
# bringing $previous back up.
compose "$TAG" up -d postgres redis
# A verified dump right before migrating bounds data loss from a bad migration to zero (RPO 0 for the schema step).
if [[ -n "$previous" && -x "$APP_DIR/vs-backup.sh" ]]; then
  log "pre-migration backup"
  "$APP_DIR/vs-backup.sh"
fi

pre_rev="$(db_rev "$TAG")"
post_rev=""
if compose "$TAG" --profile migrate run --rm migrate; then
  post_rev="$(db_rev "$TAG")"
  compose "$TAG" up -d --remove-orphans api worker web
  if healthy; then
    echo "$TAG" > "$CURRENT_FILE"
    log "deployed $TAG (schema: ${post_rev:-none})"
    exit 0
  fi
  log "health check failed for $TAG"
else
  log "migration failed for $TAG"
fi

if [[ -n "$previous" && "$previous" != "$TAG" ]]; then
  cur_rev="$(db_rev "$TAG")"
  if [[ -n "$pre_rev" && -n "$cur_rev" && "$cur_rev" != "$pre_rev" && "${VS_DEPLOY_SKIP_SCHEMA_ROLLBACK:-0}" != "1" ]]; then
    log "rolling back schema from $cur_rev to $pre_rev"
    compose "$TAG" stop api worker >/dev/null 2>&1 || true
    if ! compose "$TAG" --profile migrate run --rm migrate alembic downgrade "$pre_rev"; then
      after_rev="$(db_rev "$TAG")"
      log "schema rollback failed (expected $pre_rev, got ${after_rev:-unknown}); restore pre-migration backup before starting $previous"
      exit 1
    fi
    after_rev="$(db_rev "$TAG")"
    if [[ "$after_rev" != "$pre_rev" ]]; then
      log "schema rollback failed (expected $pre_rev, got ${after_rev:-unknown}); restore pre-migration backup before starting $previous"
      exit 1
    fi
  fi

  log "rolling back to $previous"
  compose "$previous" up -d --remove-orphans api worker web
  if healthy; then
    log "rolled back to $previous"
  else
    log "rollback to $previous is unhealthy too; check: docker compose -f compose.prod.yaml logs"
  fi
fi
exit 1
