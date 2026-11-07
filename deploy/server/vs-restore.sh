#!/usr/bin/env bash
# Download, verify and (only with --apply --yes) restore an off-site Video Studio backup.
#   vs-restore.sh --from-offsite DATE              download + verify; production is not touched
#   vs-restore.sh --from-offsite DATE --dry-run    same, and print the commands --apply would run
#   vs-restore.sh --from-offsite DATE --apply --yes
#       verify, take a safety dump of the live database, stop api+worker, pg_restore --clean into video_studio,
#       download media files missing from /data (existing files are never overwritten or deleted), start api+worker.
# DATE: YYYYMMDD, YYYY-MM-DD, a full stamp (20261105T033000Z) or "latest"; the newest set of that date is used.
# Verification: sha256 of the encrypted file (MANIFEST.json), gpg decrypt, sha256 of the plain dump, and
# pg_restore --list in a throwaway container with no database. Exit codes: 2 usage, 3 config, 4 not found, 5 verify.
set -euo pipefail

APP_DIR=${VS_APP_DIR:-/opt/video-studio}
DEST=${VS_BACKUP_DIR:-/var/backups/video-studio}
OFFSITE_ENV=${VS_BACKUP_OFFSITE_ENV:-/etc/video-studio/offsite.env}
USAGE="usage: vs-restore.sh --from-offsite DATE [--dry-run | --apply --yes]"

log() { echo "$(date -u +%FT%TZ) $*"; }
usage() { echo "$USAGE" >&2; [[ -n "${1:-}" ]] && echo "$1" >&2; exit 2; }

date_arg="" mode=verify yes=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --from-offsite) [[ $# -ge 2 && "$2" != --* ]] || usage "--from-offsite needs a DATE"; date_arg="$2"; shift 2 ;;
    --dry-run) [[ $mode == verify ]] || usage "--dry-run and --apply exclude each other"; mode=dry-run; shift ;;
    --apply) [[ $mode == verify ]] || usage "--dry-run and --apply exclude each other"; mode=apply; shift ;;
    --yes) yes=1; shift ;;
    *) usage "unknown argument: $1" ;;
  esac
done
[[ -n "$date_arg" ]] || usage "--from-offsite DATE is required"
[[ "$date_arg" =~ ^(latest|[0-9]{8}|[0-9]{4}-[0-9]{2}-[0-9]{2}|[0-9]{8}T[0-9]{6}Z)$ ]] || usage "bad DATE: $date_arg"
[[ $mode != apply || $yes == 1 ]] || usage "--apply replaces the production database; add --yes to confirm"

if [[ ! -r "$OFFSITE_ENV" ]]; then
  echo "off-site backup is not configured: $OFFSITE_ENV is missing (template: offsite.env.example)" >&2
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
  echo "off-site backup is not configured: $OFFSITE_ENV does not set ${missing[*]}" >&2
  exit 3
fi
[[ -r "$VS_BACKUP_GPG_PASSPHRASE_FILE" ]] || {
  echo "off-site backup is not configured: cannot read $VS_BACKUP_GPG_PASSPHRASE_FILE" >&2; exit 3; }

cd "$APP_DIR"
tag="$(cat "$APP_DIR/CURRENT_TAG")"
compose() { VS_IMAGE_TAG="$tag" docker compose -f compose.prod.yaml "$@"; }
RUN_STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
WORK=${VS_RESTORE_DIR:-$DEST/restore/$RUN_STAMP}
mkdir -p "$DEST" "$WORK" && chmod 700 "$WORK"

# fetch runs as root in the container (it writes into the root-owned $WORK); fetch-media runs as the app user so
# restored files get the same owner the worker writes with.
offsite() {
  local user=()
  [[ "$1" == fetch ]] && user=(--user 0:0)
  compose run --rm --no-deps -T ${user[@]+"${user[@]}"} -v "$WORK:/restore" \
    -e VS_BACKUP_S3_BUCKET -e VS_BACKUP_S3_ENDPOINT_URL -e VS_BACKUP_S3_REGION -e VS_BACKUP_S3_PREFIX \
    -e VS_BACKUP_S3_ACCESS_KEY -e VS_BACKUP_S3_SECRET_KEY \
    --entrypoint python worker -m video_studio.offsite_backup "$@"
}
# manifest_field KEY [KEY...]: walk MANIFEST.json one key per argument (dump names contain dots).
manifest_field() { python3 -c 'import json,sys; v=json.load(open(sys.argv[1]))
for k in sys.argv[2:]: v=v[k]
print(v)' "$WORK/MANIFEST.json" "$@"; }
fail_verify() { echo "VERIFY FAILED: $*" >&2; exit 5; }

log "[1/4] downloading off-site backup for $date_arg into $WORK"
offsite fetch --date "$date_arg" --dest /restore
[[ -f "$WORK/MANIFEST.json" ]] || fail_verify "no MANIFEST.json downloaded"
stamp="$(manifest_field stamp)"
dump_name="$(manifest_field dump)"
enc="$WORK/$dump_name"
[[ "$dump_name" =~ ^[A-Za-z0-9._-]+$ && -f "$enc" ]] || fail_verify "dump file missing from download"

log "[2/4] checking checksums of $stamp"
want="$(manifest_field files "$dump_name" sha256)"
got="$(sha256sum "$enc" | cut -d' ' -f1)"
[[ "$want" == "$got" ]] || fail_verify "encrypted dump checksum mismatch (manifest $want, file $got)"
plain="${enc%.gpg}"
gpg --batch --yes --pinentry-mode loopback --passphrase-file "$VS_BACKUP_GPG_PASSPHRASE_FILE" \
  --decrypt -o "$plain" "$enc" || fail_verify "gpg could not decrypt $enc (wrong passphrase file?)"
chmod 600 "$plain"
want="$(manifest_field plain_sha256)"
got="$(sha256sum "$plain" | cut -d' ' -f1)"
[[ "$want" == "$got" ]] || fail_verify "decrypted dump checksum mismatch (manifest $want, file $got)"

log "[3/4] reading the dump's table of contents (no database involved)"
docker run --rm -i --network none postgres:17-alpine pg_restore --list < "$plain" > "$WORK/toc.txt" \
  || fail_verify "pg_restore --list could not read the dump"
tables="$(grep -c ' TABLE ' "$WORK/toc.txt" || true)"
(( tables > 0 )) || fail_verify "dump lists no tables"
log "verified: $stamp, $tables table entries, $(wc -c < "$plain" | tr -d ' ') bytes -> $plain"

if [[ $mode != apply ]]; then
  if [[ $mode == dry-run ]]; then
    echo "would run (with --apply --yes):"
    echo "  compose exec -T postgres pg_dump -U video -d video_studio -Fc --no-owner > $DEST/pre-restore-$RUN_STAMP.dump"
    echo "  compose stop api worker"
    echo "  compose exec -T postgres pg_restore -U video -d video_studio --clean --if-exists --no-owner < $plain"
    echo "  offsite fetch-media --dest /data   (missing files only)"
    echo "  compose up -d --wait api worker"
    offsite fetch-media --dest /data --dry-run
  fi
  log "production untouched. Restore with: $0 --from-offsite $stamp --apply --yes"
  exit 0
fi

log "[4/4] restoring $stamp into production"
safety="$DEST/pre-restore-$RUN_STAMP.dump"
compose exec -T postgres pg_dump -U video -d video_studio -Fc --no-owner > "$safety"
chmod 600 "$safety"
[[ -s "$safety" ]] || { echo "safety dump of the live database is empty; not restoring" >&2; exit 1; }
log "safety dump of the live database: $safety"
compose stop api worker
trap 'echo "RESTORE FAILED at line $LINENO; api/worker left stopped. Live data before the restore: $safety" >&2' ERR
compose exec -T postgres pg_restore -U video -d video_studio --clean --if-exists --no-owner < "$plain"
offsite fetch-media --dest /data
compose up -d --wait api worker
log "restore ok: $stamp; jobs=$(compose exec -T postgres psql -U video -d video_studio -Atc 'select count(*) from jobs')"
