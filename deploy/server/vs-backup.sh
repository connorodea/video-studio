#!/usr/bin/env bash
# Nightly logical backup of the Video Studio database, verified by restoring it into a throwaway Postgres,
# then copied off the server together with the /data media volume.
#   /opt/video-studio/vs-backup.sh            (run by vs-backup.timer)
#   VS_BACKUP_LOCAL_ONLY=1 vs-backup.sh       (local dump only; vs-deploy.sh uses this before migrating)
# 1. Writes /var/backups/video-studio/video_studio-<UTC timestamp>.dump (pg_dump custom format) + .sha256, verifies it.
# 2. Encrypts the dump with gpg (AES256, passphrase file) into /var/backups/video-studio/offsite/, uploads it,
#    uploads new or changed files under /data, and runs off-site retention, which deletes nothing unless both
#    VS_BACKUP_KEEP_DAILY and VS_BACKUP_KEEP_WEEKLY are set (legal hold: needs Connor's written OK).
#    Off-site settings: /etc/video-studio/offsite.env (see offsite.env.example). Missing settings: exit 3 after
#    step 1, so the service fails and OffsiteBackupStale fires.
# Nothing on this disk is deleted automatically; the disk alert (HostDiskSpaceLow) warns before space runs out.
# Whole-server copies also come from Hetzner's daily backups (hcloud server enable-backup).
set -euo pipefail

APP_DIR=${VS_APP_DIR:-/opt/video-studio}
DEST=${VS_BACKUP_DIR:-/var/backups/video-studio}
TEXTFILE_DIR=${VS_TEXTFILE_DIR:-/var/lib/node_exporter/textfile}
OFFSITE_ENV=${VS_BACKUP_OFFSITE_ENV:-/etc/video-studio/offsite.env}
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OUT="$DEST/video_studio-$STAMP.dump"
VERIFY_NAME="vs-backup-verify-$STAMP"

log() { echo "$(date -u +%FT%TZ) $*"; }

cd "$APP_DIR"
mkdir -p "$DEST" && chmod 700 "$DEST"
tag="$(cat "$APP_DIR/CURRENT_TAG")"
compose() { VS_IMAGE_TAG="$tag" docker compose -f compose.prod.yaml "$@"; }

compose exec -T postgres pg_dump -U video -d video_studio -Fc --no-owner > "$OUT.part"
mv "$OUT.part" "$OUT"
chmod 600 "$OUT"
sha256sum "$OUT" > "$OUT.sha256"

# Prove the dump restores: load it into a disposable Postgres and compare table counts with production.
cleanup() { docker rm -f "$VERIFY_NAME" >/dev/null 2>&1 || true; }
trap cleanup EXIT
docker run -d --name "$VERIFY_NAME" -e POSTGRES_PASSWORD=verify -e POSTGRES_DB=verify postgres:17-alpine >/dev/null
for _ in $(seq 1 60); do
  docker exec "$VERIFY_NAME" pg_isready -U postgres -d verify >/dev/null 2>&1 && break
  sleep 1
done
docker exec -i "$VERIFY_NAME" pg_restore -U postgres -d verify --no-owner < "$OUT"

tables_sql="select count(*) from pg_stat_user_tables"
# Rows can be added while the dump runs, so a restored count may trail the live one but never exceed it.
exact_sql="select (select count(*) from tenants) || ' ' || (select count(*) from jobs) || ' ' || (select count(*) from api_keys)"
read -r -a live <<<"$(compose exec -T postgres psql -U video -d video_studio -At -c "$exact_sql")"
read -r -a restored <<<"$(docker exec "$VERIFY_NAME" psql -U postgres -d verify -At -c "$exact_sql")"
tables="$(docker exec "$VERIFY_NAME" psql -U postgres -d verify -At -c "$tables_sql")"

for i in 0 1 2; do
  if [[ -z "${restored[$i]:-}" ]] || (( restored[i] > live[i] )); then
    log "VERIFY FAILED: live tenants/jobs/api_keys=${live[*]} restored=${restored[*]:-none} ($OUT)"
    exit 1
  fi
done
log "backup ok: $OUT ($(du -h "$OUT" | cut -f1), $tables tables, restored tenants/jobs/api_keys=${restored[*]})"

# Exposed by node-exporter's textfile collector; the BackupStale alert fires when this stops advancing.
mkdir -p "$TEXTFILE_DIR"
printf '# HELP vs_backup_last_success_timestamp_seconds Unix time of the last verified database backup.\n# TYPE vs_backup_last_success_timestamp_seconds gauge\nvs_backup_last_success_timestamp_seconds %s\n' \
  "$(date -u +%s)" > "$TEXTFILE_DIR/vs_backup.prom.tmp"
mv "$TEXTFILE_DIR/vs_backup.prom.tmp" "$TEXTFILE_DIR/vs_backup.prom"

if [[ "${VS_BACKUP_LOCAL_ONLY:-0}" == 1 ]]; then
  log "off-site copy skipped (VS_BACKUP_LOCAL_ONLY=1)"
  exit 0
fi

# --- off-site copy -------------------------------------------------------------------------------------------
offsite_fail() { log "OFFSITE FAILED: $1" >&2; exit 1; }
if [[ ! -r "$OFFSITE_ENV" ]]; then
  log "off-site backup is not configured: $OFFSITE_ENV is missing (template: offsite.env.example)" >&2
  exit 3
fi
set -a
# shellcheck disable=SC1090
. "$OFFSITE_ENV"
set +a
missing=()
for var in VS_BACKUP_S3_BUCKET VS_BACKUP_S3_ACCESS_KEY VS_BACKUP_S3_SECRET_KEY VS_BACKUP_GPG_PASSPHRASE_FILE; do
  [[ -n "${!var:-}" ]] || missing+=("$var")
done
if (( ${#missing[@]} )); then
  log "off-site backup is not configured: $OFFSITE_ENV does not set ${missing[*]}" >&2
  exit 3
fi
if [[ ! -r "$VS_BACKUP_GPG_PASSPHRASE_FILE" ]]; then
  log "off-site backup is not configured: cannot read VS_BACKUP_GPG_PASSPHRASE_FILE ($VS_BACKUP_GPG_PASSPHRASE_FILE)" >&2
  exit 3
fi

# The upload runs in the app image (boto3 is already there). Credentials go in by name (-e VAR), never by value.
offsite() {
  compose run --rm --no-deps -T -v "$STAGE:/backups:ro" \
    -e VS_BACKUP_S3_BUCKET -e VS_BACKUP_S3_ENDPOINT_URL -e VS_BACKUP_S3_REGION -e VS_BACKUP_S3_PREFIX \
    -e VS_BACKUP_S3_ACCESS_KEY -e VS_BACKUP_S3_SECRET_KEY -e VS_BACKUP_KEEP_DAILY -e VS_BACKUP_KEEP_WEEKLY \
    --entrypoint python worker -m video_studio.offsite_backup "$@"
}
json_int() { sed -n "s/.*\"$1\": *\([0-9][0-9]*\).*/\1/p" | tail -1; }

# Encrypted copies are readable by the app container's non-root user; the plaintext dump stays 600.
STAGE="$DEST/offsite"
mkdir -p "$STAGE" && chmod 755 "$STAGE"
ENC="$STAGE/$(basename "$OUT").gpg"
gpg --batch --yes --pinentry-mode loopback --passphrase-file "$VS_BACKUP_GPG_PASSPHRASE_FILE" \
  --symmetric --cipher-algo AES256 -o "$ENC" "$OUT" || offsite_fail "gpg encryption of $OUT"
chmod 644 "$ENC"
plain_sha="$(cut -d' ' -f1 "$OUT.sha256")"

push_out="$(offsite push-dump --stamp "$STAMP" --file "/backups/$(basename "$ENC")" --plain-sha256 "$plain_sha")" \
  || offsite_fail "dump upload"
dump_bytes="$(json_int bytes <<<"$push_out")"
media_out="$(offsite sync-media --root /data --stamp "$STAMP")" || offsite_fail "media upload"
media_bytes="$(json_int uploaded_bytes <<<"$media_out")"
prune_out="$(offsite prune)" || offsite_fail "off-site retention"
log "off-site retention: $prune_out"
log "off-site ok: dump ${dump_bytes:-?} bytes, media $(json_int uploaded <<<"$media_out") files / ${media_bytes:-?} bytes new"

# OffsiteBackupStale fires when this stops advancing (26 h).
{
  echo '# HELP vs_offsite_backup_last_success_timestamp_seconds Unix time of the last completed off-site backup.'
  echo '# TYPE vs_offsite_backup_last_success_timestamp_seconds gauge'
  echo "vs_offsite_backup_last_success_timestamp_seconds $(date -u +%s)"
  echo '# HELP vs_offsite_backup_last_dump_bytes Size of the last encrypted dump uploaded off-site.'
  echo '# TYPE vs_offsite_backup_last_dump_bytes gauge'
  echo "vs_offsite_backup_last_dump_bytes ${dump_bytes:-0}"
  echo '# HELP vs_offsite_backup_last_media_uploaded_bytes Bytes of new or changed media uploaded by the last run.'
  echo '# TYPE vs_offsite_backup_last_media_uploaded_bytes gauge'
  echo "vs_offsite_backup_last_media_uploaded_bytes ${media_bytes:-0}"
} > "$TEXTFILE_DIR/vs_offsite_backup.prom.tmp"
mv "$TEXTFILE_DIR/vs_offsite_backup.prom.tmp" "$TEXTFILE_DIR/vs_offsite_backup.prom"
