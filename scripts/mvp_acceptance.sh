#!/usr/bin/env bash
# End-to-end MVP acceptance harness for Video Studio (no Docker required).
#
# Starts the local stack against host Postgres (:55432) and host Redis (:6379),
# provisions a tenant + API key, exercises the full agent CLI + Studio + creative/estimate
# + drafts + MCP stdio flow, verifies the MP4 with ffprobe and captions, prints a
# PASS/FAIL table, and exits non-zero on any failure.
#
# Usage:
#   scripts/mvp_acceptance.sh
#   MVP_OFFLINE=1 scripts/mvp_acceptance.sh
#   MVP_WORKER_MODE=eager scripts/mvp_acceptance.sh
set -uo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$REPO_ROOT"

export VS_GATE_REMOTE=0

MVP_PORT="${MVP_PORT:-18080}"
MVP_WORKER_MODE="${MVP_WORKER_MODE:-worker}"   # worker | eager
MVP_OFFLINE="${MVP_OFFLINE:-0}"
MVP_KEEP_WORKDIR="${MVP_KEEP_WORKDIR:-0}"
MVP_STARTUP_TIMEOUT_S="${MVP_STARTUP_TIMEOUT_S:-300}"
MVP_PROMPT="${MVP_PROMPT:-How ocean tides are shaped by the moon}"

WORKDIR="$(mktemp -d "${TMPDIR:-/tmp}/vs-mvp-acceptance.XXXXXX")"
API_LOG="${WORKDIR}/api.log"
WORKER_LOG="${WORKDIR}/worker.log"
RESULTS_TSV="${WORKDIR}/results.tsv"
: > "$RESULTS_TSV"

API_PID=""
WORKER_PID=""

cleanup() {
  local rc=$?
  if [[ -n "${WORKER_PID:-}" ]] && kill -0 "$WORKER_PID" 2>/dev/null; then
    kill -TERM "$WORKER_PID" 2>/dev/null || true
    wait "$WORKER_PID" 2>/dev/null || true
  fi
  if [[ -n "${API_PID:-}" ]] && kill -0 "$API_PID" 2>/dev/null; then
    kill -TERM "$API_PID" 2>/dev/null || true
    wait "$API_PID" 2>/dev/null || true
  fi
  if [[ "$MVP_KEEP_WORKDIR" == "1" ]]; then
    echo "Kept workdir: $WORKDIR"
  else
    rm -rf "$WORKDIR"
  fi
  return "$rc"
}
trap cleanup EXIT

STEP_TOTAL=0
STEP_PASSED=0
STEP_FAILED=0

record_step() {
  local name="$1" status="$2" duration="$3" detail="$4"
  STEP_TOTAL=$((STEP_TOTAL + 1))
  if [[ "$status" == "PASS" ]]; then
    STEP_PASSED=$((STEP_PASSED + 1))
  else
    STEP_FAILED=$((STEP_FAILED + 1))
  fi
  # Sanitize tabs/newlines in detail for TSV storage
  detail="$(printf '%s' "$detail" | tr '\t\r\n' '   ' | cut -c1-140)"
  printf '%s\t%s\t%s\t%s\n' "$name" "$status" "$duration" "$detail" >> "$RESULTS_TSV"
  printf '[%s] %-36s (%ss) %s\n' "$status" "$name" "$duration" "$detail"
}

now_s() {
  date +%s
}

# Ensure .venv exists with all extras
if [[ ! -x "${REPO_ROOT}/.venv/bin/video-studio" || ! -x "${REPO_ROOT}/.venv/bin/video-studio-mcp" ]]; then
  echo "Installing Python environment via uv sync --all-extras..."
  uv sync -q --all-extras
fi

PY="${REPO_ROOT}/.venv/bin/python"
# Use system python3 (local SSD) for stdlib-only JSON/ffprobe helpers to avoid extra .venv cold-import latency.
SYS_PY="$(command -v python3 || echo "$PY")"
VS="${REPO_ROOT}/.venv/bin/video-studio"
VS_MCP="${REPO_ROOT}/.venv/bin/video-studio-mcp"
ALEMBIC="${REPO_ROOT}/.venv/bin/alembic"
UVICORN="${REPO_ROOT}/.venv/bin/uvicorn"
CELERY="${REPO_ROOT}/.venv/bin/celery"

# Load .env safely (without printing values) so real keys are available for probing
if [[ -f "${REPO_ROOT}/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "${REPO_ROOT}/.env"
  set +a
fi

# Host Postgres (:55432) and host Redis (:6379) overrides (no Docker)
export VS_DATABASE_URL="${VS_DATABASE_URL:-postgresql+psycopg://video:video@127.0.0.1:55432/video_studio}"
export VS_REDIS_URL="${VS_REDIS_URL:-redis://127.0.0.1:6379/0}"
# Replace Docker Compose placeholder URL if it came from .env.example
if [[ "$VS_REDIS_URL" == *"<VS_REDIS_PASSWORD>"* || "$VS_REDIS_URL" == *":56379/"* ]]; then
  export VS_REDIS_URL="redis://127.0.0.1:6379/0"
fi
export VS_PUBLIC_BASE_URL="http://127.0.0.1:${MVP_PORT}"
export VS_DATA_DIR="${WORKDIR}/data"
export VS_OPENROUTER_MODEL="${VS_OPENROUTER_MODEL:-anthropic/claude-haiku-5.5}"
export VS_PIPELINE="legacy"
export VS_RATE_LIMIT_BACKEND="redis"
export VS_CLI_CONFIG="${WORKDIR}/cli-config.json"

if [[ -z "${VS_SIGNING_SECRET:-}" || "${#VS_SIGNING_SECRET}" -lt 32 ]]; then
  VS_SIGNING_SECRET="$("$SYS_PY" -c 'import secrets; print(secrets.token_urlsafe(48))')"
  export VS_SIGNING_SECRET
fi

if [[ "$MVP_WORKER_MODE" == "eager" ]]; then
  export VS_CELERY_EAGER="true"
else
  export VS_CELERY_EAGER="false"
fi

echo "=== Video Studio MVP Acceptance ==="
echo "Workdir:      $WORKDIR"
echo "API URL:      $VS_PUBLIC_BASE_URL"
echo "Worker mode:  $MVP_WORKER_MODE"
echo "Database:     ${VS_DATABASE_URL##*@}"
echo "Redis:        $VS_REDIS_URL"

# ---------------------------------------------------------------------------
# Provider probe (real from .env when key works; offline fallback otherwise)
# ---------------------------------------------------------------------------
t0="$(now_s)"
PROVIDER_JSON="${WORKDIR}/providers.json"
"$PY" - "$MVP_OFFLINE" > "$PROVIDER_JSON" <<'PY'
import json
import os
import sys
import httpx

offline_forced = sys.argv[1] == "1"
result = {
    "script": {"provider": "deterministic", "mode": "offline", "reason": "MVP_OFFLINE=1"},
    "tts": {"provider": "espeak", "mode": "offline", "reason": "MVP_OFFLINE=1"},
    "media": {"provider": "procedural", "mode": "offline", "reason": "MVP_OFFLINE=1"},
}

if not offline_forced:
    # 1. Script: OpenRouter (anthropic/claude-haiku-5.5)
    or_key = os.environ.get("VS_OPENROUTER_API_KEY", "").strip()
    or_model = os.environ.get("VS_OPENROUTER_MODEL", "anthropic/claude-haiku-5.5").strip()
    if not or_key:
        result["script"] = {"provider": "deterministic", "mode": "offline", "reason": "VS_OPENROUTER_API_KEY missing"}
    else:
        try:
            r = httpx.post(
                "https://openrouter.ai/api/v1/chat/completions",
                headers={"Authorization": f"Bearer {or_key}", "X-Title": "Video Studio MVP"},
                json={"model": or_model, "messages": [{"role": "user", "content": "Say ok"}], "max_tokens": 4},
                timeout=15.0,
            )
            if r.status_code == 200:
                result["script"] = {
                    "provider": "openrouter",
                    "mode": "real",
                    "model": or_model,
                    "reason": f"OpenRouter {or_model} HTTP 200",
                }
            else:
                result["script"] = {
                    "provider": "deterministic",
                    "mode": "offline",
                    "reason": f"OpenRouter HTTP {r.status_code}; fell back to deterministic",
                }
        except Exception as exc:
            result["script"] = {
                "provider": "deterministic",
                "mode": "offline",
                "reason": f"OpenRouter error ({type(exc).__name__}); fell back to deterministic",
            }

    # 2. TTS: Fish Audio -> Deepgram -> espeak
    fish_key = os.environ.get("VS_FISH_API_KEY", "").strip()
    fish_model = os.environ.get("VS_FISH_AUDIO_TTS_MODEL", "s2.1-pro-free").strip()
    fish_voice = os.environ.get("VS_FISH_AUDIO_VOICE", "").strip()
    dg_key = os.environ.get("VS_DEEPGRAM_API_KEY", "").strip()
    dg_model = os.environ.get("VS_DEEPGRAM_TTS_MODEL", "aura-2-thalia-en").strip()

    tts_picked = False
    tts_reasons = []
    if fish_key:
        try:
            body = {"text": "Hi.", "format": "wav", "sample_rate": 24000}
            if fish_voice:
                body["reference_id"] = fish_voice
            r = httpx.post(
                "https://api.fish.audio/v1/tts",
                headers={"Authorization": f"Bearer {fish_key}", "model": fish_model},
                json=body,
                timeout=15.0,
            )
            if r.status_code == 200 and len(r.content) > 44:
                result["tts"] = {
                    "provider": "fish_audio",
                    "mode": "real",
                    "model": fish_model,
                    "reason": f"Fish Audio ({fish_model}) HTTP 200",
                }
                tts_picked = True
            else:
                tts_reasons.append(f"Fish Audio HTTP {r.status_code}")
        except Exception as exc:
            tts_reasons.append(f"Fish Audio {type(exc).__name__}")
    else:
        tts_reasons.append("VS_FISH_API_KEY missing")

    if not tts_picked and dg_key:
        try:
            r = httpx.post(
                "https://api.deepgram.com/v1/speak",
                params={"model": dg_model, "encoding": "linear16", "container": "wav", "sample_rate": 24000},
                headers={"Authorization": f"Token {dg_key}"},
                json={"text": "Hi."},
                timeout=15.0,
            )
            if r.status_code == 200 and len(r.content) > 44:
                result["tts"] = {
                    "provider": "deepgram",
                    "mode": "real",
                    "model": dg_model,
                    "reason": f"Deepgram ({dg_model}) HTTP 200",
                }
                tts_picked = True
            else:
                tts_reasons.append(f"Deepgram HTTP {r.status_code}")
        except Exception as exc:
            tts_reasons.append(f"Deepgram {type(exc).__name__}")
    elif not tts_picked:
        tts_reasons.append("VS_DEEPGRAM_API_KEY missing")

    if not tts_picked:
        result["tts"] = {
            "provider": "espeak",
            "mode": "offline",
            "reason": "; ".join(tts_reasons) + "; fell back to espeak",
        }

    # 3. Stock media: Pexels -> Pixabay -> procedural
    pexels_key = os.environ.get("VS_PEXELS_API_KEY", "").strip()
    pixabay_key = os.environ.get("VS_PIXABAY_API_KEY", "").strip()
    media_picked = False
    media_reasons = []
    if pexels_key:
        try:
            r = httpx.get(
                "https://api.pexels.com/videos/search",
                params={"query": "ocean", "orientation": "portrait", "per_page": 1},
                headers={"Authorization": pexels_key},
                timeout=15.0,
            )
            if r.status_code == 200 and r.json().get("videos"):
                result["media"] = {"provider": "pexels", "mode": "real", "reason": "Pexels HTTP 200"}
                media_picked = True
            else:
                media_reasons.append(f"Pexels HTTP {r.status_code}")
        except Exception as exc:
            media_reasons.append(f"Pexels {type(exc).__name__}")
    else:
        media_reasons.append("VS_PEXELS_API_KEY missing")

    if not media_picked and pixabay_key:
        try:
            r = httpx.get(
                "https://pixabay.com/api/videos/",
                params={"key": pixabay_key, "q": "ocean", "per_page": 3},
                timeout=15.0,
            )
            if r.status_code == 200 and r.json().get("hits"):
                result["media"] = {"provider": "pixabay", "mode": "real", "reason": "Pixabay HTTP 200"}
                media_picked = True
            else:
                media_reasons.append(f"Pixabay HTTP {r.status_code}")
        except Exception as exc:
            media_reasons.append(f"Pixabay {type(exc).__name__}")
    elif not media_picked:
        media_reasons.append("VS_PIXABAY_API_KEY missing")

    if not media_picked:
        result["media"] = {
            "provider": "procedural",
            "mode": "offline",
            "reason": "; ".join(media_reasons) + "; fell back to procedural",
        }

print(json.dumps(result, indent=2))
PY

VS_SCRIPT_PROVIDER="$("$SYS_PY" -c "import json; d=json.load(open('$PROVIDER_JSON')); print(d['script']['provider'])")"
VS_TTS_PROVIDER="$("$SYS_PY" -c "import json; d=json.load(open('$PROVIDER_JSON')); print(d['tts']['provider'])")"
VS_MEDIA_PROVIDER="$("$SYS_PY" -c "import json; d=json.load(open('$PROVIDER_JSON')); print(d['media']['provider'])")"
export VS_SCRIPT_PROVIDER VS_TTS_PROVIDER VS_MEDIA_PROVIDER

PROVIDER_SUMMARY="$("$SYS_PY" -c "
import json
d = json.load(open('$PROVIDER_JSON'))
parts = [f\"{k}={d[k]['provider']}({d[k]['mode']})\" for k in ('script', 'tts', 'media')]
print(', '.join(parts))
")"
record_step "0. Provider selection" "PASS" "$(( $(now_s) - t0 ))" "$PROVIDER_SUMMARY"

# ---------------------------------------------------------------------------
# Step 1: Local stack (no Docker) — Postgres, Redis, migrations, API + worker
# ---------------------------------------------------------------------------
t0="$(now_s)"
if "$PY" -c "
import os, psycopg, redis
with psycopg.connect(os.environ['VS_DATABASE_URL'].replace('postgresql+psycopg://', 'postgresql://'), connect_timeout=5) as c:
    c.execute('SELECT 1')
redis.from_url(os.environ['VS_REDIS_URL'], socket_connect_timeout=5).ping()
" 2>"${WORKDIR}/deps.err"; then
  record_step "1a. Host Postgres + Redis" "PASS" "$(( $(now_s) - t0 ))" "Postgres + Redis reachable"
else
  record_step "1a. Host Postgres + Redis" "FAIL" "$(( $(now_s) - t0 ))" "$(cat "${WORKDIR}/deps.err")"
fi

t0="$(now_s)"
if "$ALEMBIC" upgrade head >"${WORKDIR}/alembic.log" 2>&1; then
  HEAD_REV="$("$ALEMBIC" current 2>/dev/null | head -n1 | tr -d '\r')"
  record_step "1b. Alembic upgrade head" "PASS" "$(( $(now_s) - t0 ))" "${HEAD_REV:-migrated}"
else
  record_step "1b. Alembic upgrade head" "FAIL" "$(( $(now_s) - t0 ))" "$(tail -n 3 "${WORKDIR}/alembic.log")"
fi

t0="$(now_s)"
mkdir -p "$VS_DATA_DIR"
"$UVICORN" video_studio.api:app --host 127.0.0.1 --port "$MVP_PORT" --log-level warning >"$API_LOG" 2>&1 &
API_PID=$!

if [[ "$MVP_WORKER_MODE" != "eager" ]]; then
  "$CELERY" -A video_studio.worker worker --loglevel=INFO -P threads --concurrency=2 >"$WORKER_LOG" 2>&1 &
  WORKER_PID=$!
fi

READY_OK=0
READY_BODY=""
WORKER_OK=1
if [[ "$MVP_WORKER_MODE" != "eager" ]]; then
  WORKER_OK=0
fi
DEADLINE=$(( $(now_s) + MVP_STARTUP_TIMEOUT_S ))
while (( $(now_s) < DEADLINE )); do
  if ! kill -0 "$API_PID" 2>/dev/null; then
    break
  fi
  if [[ "$MVP_WORKER_MODE" != "eager" ]] && ! kill -0 "$WORKER_PID" 2>/dev/null; then
    break
  fi
  if [[ "$READY_OK" == "0" ]]; then
    if READY_BODY="$(curl -fsS --max-time 30 "${VS_PUBLIC_BASE_URL}/ready" 2>/dev/null)"; then
      if "$SYS_PY" -c "import json,sys; d=json.loads(sys.argv[1]); sys.exit(0 if d.get('status')=='ok' else 1)" "$READY_BODY"; then
        READY_OK=1
      fi
    fi
  fi
  if [[ "$WORKER_OK" == "0" ]] && grep -q "ready\." "$WORKER_LOG" 2>/dev/null; then
    WORKER_OK=1
  fi
  if [[ "$READY_OK" == "1" && "$WORKER_OK" == "1" ]]; then
    break
  fi
  sleep 1
done

if [[ "$READY_OK" == "1" && "$WORKER_OK" == "1" ]]; then
  record_step "1c. Start API + worker (/ready)" "PASS" "$(( $(now_s) - t0 ))" "mode=${MVP_WORKER_MODE} ${READY_BODY}"
else
  ERR_HINT="$(tail -n 3 "$API_LOG" 2>/dev/null) $(tail -n 2 "$WORKER_LOG" 2>/dev/null)"
  record_step "1c. Start API + worker (/ready)" "FAIL" "$(( $(now_s) - t0 ))" "ready=${READY_OK} worker=${WORKER_OK} ${ERR_HINT}"
fi

# Helper: run CLI with --json --no-input and validate stdout is a single JSON doc
run_cli_json() {
  local outfile="$1" errfile="$2"
  shift 2
  "$VS" --json --no-input --timeout 120 "$@" >"$outfile" 2>"$errfile"
  local rc=$?
  if [[ "$rc" -ne 0 ]]; then
    return "$rc"
  fi
  "$SYS_PY" -c "import json, sys; json.load(open(sys.argv[1]))" "$outfile" 2>>"$errfile"
}

# ---------------------------------------------------------------------------
# Step 2: create-tenant + agent CLI video generation & verification
# ---------------------------------------------------------------------------
t0="$(now_s)"
TENANT_JSON="${WORKDIR}/tenant.json"
if "$VS" create-tenant "MVP Acceptance $(date -u +%Y%m%dT%H%M%SZ)" --plan pro >"$TENANT_JSON" 2>"${WORKDIR}/tenant.err"; then
  TENANT_ID="$("$SYS_PY" -c "import json; print(json.load(open('$TENANT_JSON'))['tenant_id'])")"
  VS_API_KEY="$("$SYS_PY" -c "import json; print(json.load(open('$TENANT_JSON'))['api_key'])")"
  export VS_API_URL="$VS_PUBLIC_BASE_URL"
  export VS_API_KEY
  record_step "2a. create-tenant + API key" "PASS" "$(( $(now_s) - t0 ))" "tenant=${TENANT_ID}"
else
  record_step "2a. create-tenant + API key" "FAIL" "$(( $(now_s) - t0 ))" "$(cat "${WORKDIR}/tenant.err")"
fi

t0="$(now_s)"
if run_cli_json "${WORKDIR}/doctor.json" "${WORKDIR}/doctor.err" doctor; then
  DOC_DETAIL="$("$SYS_PY" -c "import json; d=json.load(open('${WORKDIR}/doctor.json')); assert d['ok']; print(f\"{d['passed']}/{d['total']} checks ok\")" 2>&1)" && \
    record_step "2b. CLI doctor --json" "PASS" "$(( $(now_s) - t0 ))" "$DOC_DETAIL" || \
    record_step "2b. CLI doctor --json" "FAIL" "$(( $(now_s) - t0 ))" "$DOC_DETAIL"
else
  record_step "2b. CLI doctor --json" "FAIL" "$(( $(now_s) - t0 ))" "$(cat "${WORKDIR}/doctor.err") $(cat "${WORKDIR}/doctor.json")"
fi

t0="$(now_s)"
if run_cli_json "${WORKDIR}/voices.json" "${WORKDIR}/voices.err" voices; then
  V_COUNT="$("$SYS_PY" -c "import json; d=json.load(open('${WORKDIR}/voices.json')); assert isinstance(d, list); print(f'{len(d)} voices')")"
  record_step "2c. CLI voices --json" "PASS" "$(( $(now_s) - t0 ))" "$V_COUNT"
else
  record_step "2c. CLI voices --json" "FAIL" "$(( $(now_s) - t0 ))" "$(cat "${WORKDIR}/voices.err")"
fi

t0="$(now_s)"
if run_cli_json "${WORKDIR}/templates.json" "${WORKDIR}/templates.err" templates; then
  T_DETAIL="$("$SYS_PY" -c "import json; d=json.load(open('${WORKDIR}/templates.json')); assert isinstance(d, list) and len(d) > 0; print(f'{len(d)} templates (e.g. {d[0][\"id\"]})')")"
  record_step "2d. CLI templates --json" "PASS" "$(( $(now_s) - t0 ))" "$T_DETAIL"
else
  record_step "2d. CLI templates --json" "FAIL" "$(( $(now_s) - t0 ))" "$(cat "${WORKDIR}/templates.err")"
fi

JOB_ID=""
MP4_PATH=""
SRT_PATH=""
TIMELINE_PATH=""

t0="$(now_s)"
if run_cli_json "${WORKDIR}/make.json" "${WORKDIR}/make.err" make "$MVP_PROMPT" --visuals stock --wait --out "${WORKDIR}/make-out"; then
  JOB_ID="$("$SYS_PY" -c "import json; d=json.load(open('${WORKDIR}/make.json')); assert d['status']=='succeeded'; print(d['id'])")"
  MP4_PATH="$("$SYS_PY" -c "import json; d=json.load(open('${WORKDIR}/make.json')); print(d['files']['output.mp4'])")"
  SRT_PATH="$("$SYS_PY" -c "import json; d=json.load(open('${WORKDIR}/make.json')); print(d['files']['captions.srt'])")"
  TIMELINE_PATH="$("$SYS_PY" -c "import json; d=json.load(open('${WORKDIR}/make.json')); print(d['files']['timeline.json'])")"
  MAKE_INFO="$("$SYS_PY" -c "
import json, pathlib
tl = json.loads(pathlib.Path('$TIMELINE_PATH').read_text())
narr = [a.get('provenance', {}).get('engine') or a.get('provenance', {}).get('source') for a in tl.get('assets', []) if a.get('kind') == 'audio']
vis = sorted({a.get('provenance', {}).get('source', '?') for a in tl.get('assets', []) if a.get('kind') in ('video', 'image')})
sz = pathlib.Path('$MP4_PATH').stat().st_size
print(f'job={\"$JOB_ID\"[:8]} size={sz}B tts={narr} media={vis}')
")"
  record_step "2e. CLI make --wait" "PASS" "$(( $(now_s) - t0 ))" "$MAKE_INFO"
else
  record_step "2e. CLI make --wait" "FAIL" "$(( $(now_s) - t0 ))" "$(cat "${WORKDIR}/make.err")"
fi

t0="$(now_s)"
if [[ -n "$JOB_ID" ]] && run_cli_json "${WORKDIR}/jobs_show.json" "${WORKDIR}/jobs_show.err" jobs show "$JOB_ID"; then
  JS_INFO="$("$SYS_PY" -c "import json; d=json.load(open('${WORKDIR}/jobs_show.json')); assert d['id']=='$JOB_ID' and d['status']=='succeeded'; print(f'status={d[\"status\"]} progress={d[\"progress\"]}')")"
  record_step "2f. CLI jobs show" "PASS" "$(( $(now_s) - t0 ))" "$JS_INFO"
else
  record_step "2f. CLI jobs show" "FAIL" "$(( $(now_s) - t0 ))" "$(cat "${WORKDIR}/jobs_show.err" 2>/dev/null || echo 'no job_id')"
fi

EXPORT_MP4=""
t0="$(now_s)"
if [[ -n "$JOB_ID" ]] && run_cli_json "${WORKDIR}/export.json" "${WORKDIR}/export.err" export "$JOB_ID" --preset vertical --wait --out "${WORKDIR}/export-out"; then
  EXPORT_MP4="$("$SYS_PY" -c "import json, pathlib; d=json.load(open('${WORKDIR}/export.json')); assert d['status']=='succeeded'; p=pathlib.Path(d['files']['output.mp4']); assert p.is_file() and p.stat().st_size > 0; print(p)")"
  record_step "2g. CLI export + download MP4" "PASS" "$(( $(now_s) - t0 ))" "file=${EXPORT_MP4} ($(stat -f%z "$EXPORT_MP4")B)"
else
  record_step "2g. CLI export + download MP4" "FAIL" "$(( $(now_s) - t0 ))" "$(cat "${WORKDIR}/export.err" 2>/dev/null || echo 'no job_id')"
fi

t0="$(now_s)"
FFPROBE_JSON="${WORKDIR}/ffprobe.json"
TARGET_MP4="${EXPORT_MP4:-$MP4_PATH}"
if [[ -n "$TARGET_MP4" && -f "$TARGET_MP4" ]]; then
  ffprobe -v error -show_format -show_streams -of json "$TARGET_MP4" >"$FFPROBE_JSON" 2>"${WORKDIR}/ffprobe.err"
  if PROBE_MSG="$("$SYS_PY" - "$FFPROBE_JSON" "$SRT_PATH" "$TIMELINE_PATH" <<'PY'
import json, pathlib, re, sys

info = json.loads(pathlib.Path(sys.argv[1]).read_text())
srt_path = pathlib.Path(sys.argv[2])
tl_path = pathlib.Path(sys.argv[3])

v = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), None)
a = next((s for s in info.get("streams", []) if s.get("codec_type") == "audio"), None)
dur = float(info.get("format", {}).get("duration") or 0)
assert v is not None, "no video stream"
assert a is not None, "no audio stream"
assert dur > 0, f"duration={dur}"
assert (v.get("width"), v.get("height")) == (1080, 1920), f"size={v.get('width')}x{v.get('height')}"

srt_text = srt_path.read_text(encoding="utf-8")
cues = re.findall(r"^\d+\n\d\d:\d\d:\d\d,\d{3} --> ", srt_text, re.M)
assert len(cues) > 0, "no SRT caption cues"
tl = json.loads(tl_path.read_text(encoding="utf-8"))
tl_caps = [i for i in tl.get("items", []) if i.get("type") == "caption"]
assert len(tl_caps) == len(cues), f"SRT cues ({len(cues)}) != timeline captions ({len(tl_caps)})"

print(f"{v['width']}x{v['height']} {v['codec_name']} + {a['codec_name']} dur={dur:.2f}s captions={len(cues)}")
PY
  )"; then
    record_step "2h. ffprobe + captions check" "PASS" "$(( $(now_s) - t0 ))" "$PROBE_MSG"
  else
    record_step "2h. ffprobe + captions check" "FAIL" "$(( $(now_s) - t0 ))" "$PROBE_MSG"
  fi
else
  record_step "2h. ffprobe + captions check" "FAIL" "$(( $(now_s) - t0 ))" "MP4 missing"
fi

# ---------------------------------------------------------------------------
# Step 3: Studio (upload, projects create, transcribe, transcript show, render),
#         creative/estimate, and drafts
# ---------------------------------------------------------------------------
UPLOAD_ID=""
STUDIO_PROJECT_ID=""

t0="$(now_s)"
if [[ -n "$MP4_PATH" && -f "$MP4_PATH" ]] && run_cli_json "${WORKDIR}/studio_upload.json" "${WORKDIR}/studio_upload.err" studio media add "$MP4_PATH" --name "MVP Uploaded MP4" --folder /mvp; then
  UPLOAD_ID="$("$SYS_PY" -c "import json; d=json.load(open('${WORKDIR}/studio_upload.json')); print(d['upload_id'])")"
  record_step "3a. studio media add (upload MP4)" "PASS" "$(( $(now_s) - t0 ))" "upload_id=${UPLOAD_ID}"
else
  record_step "3a. studio media add (upload MP4)" "FAIL" "$(( $(now_s) - t0 ))" "$(cat "${WORKDIR}/studio_upload.err" 2>/dev/null || echo 'no MP4')"
fi

t0="$(now_s)"
if [[ -n "$UPLOAD_ID" ]] && run_cli_json "${WORKDIR}/studio_project.json" "${WORKDIR}/studio_project.err" studio projects create --upload-id "$UPLOAD_ID" --name "MVP Studio Project" --folder /mvp; then
  STUDIO_PROJECT_ID="$("$SYS_PY" -c "import json; d=json.load(open('${WORKDIR}/studio_project.json')); print(d['id'])")"
  record_step "3b. studio projects create" "PASS" "$(( $(now_s) - t0 ))" "project_id=${STUDIO_PROJECT_ID}"
else
  record_step "3b. studio projects create" "FAIL" "$(( $(now_s) - t0 ))" "$(cat "${WORKDIR}/studio_project.err" 2>/dev/null || echo 'no upload_id')"
fi

t0="$(now_s)"
if [[ -n "$STUDIO_PROJECT_ID" ]] && run_cli_json "${WORKDIR}/studio_transcribe.json" "${WORKDIR}/studio_transcribe.err" studio transcribe "$STUDIO_PROJECT_ID" --model tiny.en --wait --timeout 300; then
  TR_STATUS="$("$SYS_PY" -c "import json; d=json.load(open('${WORKDIR}/studio_transcribe.json')); assert d['status']=='succeeded'; print(d['status'])")"
  record_step "3c. studio transcribe --wait" "PASS" "$(( $(now_s) - t0 ))" "status=${TR_STATUS} model=tiny.en"
else
  record_step "3c. studio transcribe --wait" "FAIL" "$(( $(now_s) - t0 ))" "$(cat "${WORKDIR}/studio_transcribe.err" 2>/dev/null || echo 'no project_id')"
fi

t0="$(now_s)"
if [[ -n "$STUDIO_PROJECT_ID" ]] && run_cli_json "${WORKDIR}/studio_transcript.json" "${WORKDIR}/studio_transcript.err" studio transcript show "$STUDIO_PROJECT_ID" --format json; then
  TR_INFO="$("$SYS_PY" -c "import json; d=json.load(open('${WORKDIR}/studio_transcript.json')); words=d.get('words') or []; assert len(words)>0; print(f'{len(words)} words, sample={\" \".join(w[\"text\"] for w in words[:5])!r}')")"
  record_step "3d. studio transcript show" "PASS" "$(( $(now_s) - t0 ))" "$TR_INFO"
else
  record_step "3d. studio transcript show" "FAIL" "$(( $(now_s) - t0 ))" "$(cat "${WORKDIR}/studio_transcript.err" 2>/dev/null || echo 'no project_id')"
fi

t0="$(now_s)"
if [[ -n "$STUDIO_PROJECT_ID" ]] && run_cli_json "${WORKDIR}/studio_render.json" "${WORKDIR}/studio_render.err" studio render start "$STUDIO_PROJECT_ID" --aspect 9:16 --caption-style pop --wait --timeout 300 --download "${WORKDIR}/studio-render-out"; then
  SR_INFO="$("$SYS_PY" -c "
import json, pathlib, subprocess
d = json.load(open('${WORKDIR}/studio_render.json'))
assert d['status'] == 'succeeded'
mp4 = pathlib.Path(d['downloaded']['output.mp4'])
assert mp4.is_file() and mp4.stat().st_size > 0
probe = json.loads(subprocess.check_output(['ffprobe','-v','error','-show_format','-show_streams','-of','json',str(mp4)]))
v = next(s for s in probe['streams'] if s['codec_type']=='video')
a = next(s for s in probe['streams'] if s['codec_type']=='audio')
dur = float(probe['format']['duration'])
assert dur > 0 and (v['width'], v['height']) == (1080, 1920)
print(f'{v[\"width\"]}x{v[\"height\"]} {v[\"codec_name\"]}+{a[\"codec_name\"]} dur={dur:.2f}s size={mp4.stat().st_size}B')
")"
  record_step "3e. studio render start --wait" "PASS" "$(( $(now_s) - t0 ))" "$SR_INFO"
else
  record_step "3e. studio render start --wait" "FAIL" "$(( $(now_s) - t0 ))" "$(cat "${WORKDIR}/studio_render.err" 2>/dev/null || echo 'no project_id')"
fi

t0="$(now_s)"
if run_cli_json "${WORKDIR}/estimate.json" "${WORKDIR}/estimate.err" estimate "$MVP_PROMPT" --visuals stock; then
  EST_INFO="$("$SYS_PY" -c "import json; d=json.load(open('${WORKDIR}/estimate.json')); assert d['quota']['allowed'] is True; print(f\"allowed=True template={d['resolved']['template']} exp={d['duration']['expected_seconds']}s\")")"
  record_step "3f. CLI estimate (dry-run)" "PASS" "$(( $(now_s) - t0 ))" "$EST_INFO"
else
  record_step "3f. CLI estimate (dry-run)" "FAIL" "$(( $(now_s) - t0 ))" "$(cat "${WORKDIR}/estimate.err")"
fi

t0="$(now_s)"
CREATIVE_OK=1
CREATIVE_ERR=""
if ! run_cli_json "${WORKDIR}/creative_comp.json" "${WORKDIR}/creative_comp.err" creative compositions examples/creative-batch/departures.design.json; then
  CREATIVE_OK=0; CREATIVE_ERR="$(cat "${WORKDIR}/creative_comp.err")"
else
  # Build a valid ElementManifest + RenderRequest from the local example design (no Chromium/Playwright needed)
  if ! "$PY" - "${WORKDIR}/creative_manifest.json" "${WORKDIR}/creative_render_req.json" <<'PY' 2>"${WORKDIR}/creative_prep.err"
import json, pathlib, sys
from video_studio.graphics.creative_files import load_design_file

design = load_design_file(pathlib.Path("examples/creative-batch/departures.design.json"))
ref = design.reference.model_dump(mode="json")
manifest = {
    "format_version": 1,
    "library_id": "mvp",
    "reference": ref,
    "title": "Departures board",
    "license": "CC0-1.0",
    "source_url": "https://example.com/departures",
    "design": design.model_dump(mode="json"),
    "asset_bindings": {},
}
render_req = {"library_id": "mvp", "reference": ref, "format": "mp4"}
pathlib.Path(sys.argv[1]).write_text(json.dumps(manifest), encoding="utf-8")
pathlib.Path(sys.argv[2]).write_text(json.dumps(render_req), encoding="utf-8")
PY
  then
    CREATIVE_OK=0; CREATIVE_ERR="$(cat "${WORKDIR}/creative_prep.err")"
  elif ! run_cli_json "${WORKDIR}/creative_upload.json" "${WORKDIR}/creative_upload.err" creative remote upload "${WORKDIR}/creative_manifest.json"; then
    CREATIVE_OK=0; CREATIVE_ERR="$(cat "${WORKDIR}/creative_upload.err")"
  elif ! run_cli_json "${WORKDIR}/creative_remote.json" "${WORKDIR}/creative_remote.err" creative remote elements --library-id mvp; then
    CREATIVE_OK=0; CREATIVE_ERR="$(cat "${WORKDIR}/creative_remote.err")"
  elif ! run_cli_json "${WORKDIR}/creative_est.json" "${WORKDIR}/creative_est.err" creative remote estimate "${WORKDIR}/creative_render_req.json"; then
    CREATIVE_OK=0; CREATIVE_ERR="$(cat "${WORKDIR}/creative_est.err")"
  fi
fi
if [[ "$CREATIVE_OK" == "1" ]]; then
  CR_INFO="$("$SYS_PY" -c "
import json
comp = json.load(open('${WORKDIR}/creative_comp.json'))
elems = json.load(open('${WORKDIR}/creative_remote.json'))
est = json.load(open('${WORKDIR}/creative_est.json'))
assert len(comp) == 1 and len(elems) >= 1 and est['width'] == 720 and est['height'] == 1280
print(f\"compositions={len(comp)} remote_elements={len(elems)} estimate={est['width']}x{est['height']} ({est['duration_ms']}ms)\")
")"
  record_step "3g. CLI creative (local + remote)" "PASS" "$(( $(now_s) - t0 ))" "$CR_INFO"
else
  record_step "3g. CLI creative (local + remote)" "FAIL" "$(( $(now_s) - t0 ))" "$CREATIVE_ERR"
fi

t0="$(now_s)"
DRAFTS_OK=1
DRAFTS_ERR=""
DRAFT_ID=""
if ! run_cli_json "${WORKDIR}/draft_create.json" "${WORKDIR}/draft_create.err" drafts create "Why coral reefs glow at night"; then
  DRAFTS_OK=0; DRAFTS_ERR="$(cat "${WORKDIR}/draft_create.err")"
else
  DRAFT_ID="$("$SYS_PY" -c "import json; d=json.load(open('${WORKDIR}/draft_create.json')); assert d['script']; print(d['id'])")"
  if ! run_cli_json "${WORKDIR}/draft_show.json" "${WORKDIR}/draft_show.err" drafts show "$DRAFT_ID"; then
    DRAFTS_OK=0; DRAFTS_ERR="$(cat "${WORKDIR}/draft_show.err")"
  elif ! run_cli_json "${WORKDIR}/draft_edit.json" "${WORKDIR}/draft_edit.err" drafts edit "$DRAFT_ID" --title "Why coral reefs glow"; then
    DRAFTS_OK=0; DRAFTS_ERR="$(cat "${WORKDIR}/draft_edit.err")"
  elif ! run_cli_json "${WORKDIR}/draft_list.json" "${WORKDIR}/draft_list.err" drafts list; then
    DRAFTS_OK=0; DRAFTS_ERR="$(cat "${WORKDIR}/draft_list.err")"
  elif ! run_cli_json "${WORKDIR}/draft_del.json" "${WORKDIR}/draft_del.err" drafts delete "$DRAFT_ID" --yes; then
    DRAFTS_OK=0; DRAFTS_ERR="$(cat "${WORKDIR}/draft_del.err")"
  fi
fi
if [[ "$DRAFTS_OK" == "1" ]]; then
  DR_INFO="$("$SYS_PY" -c "import json; c=json.load(open('${WORKDIR}/draft_create.json')); l=json.load(open('${WORKDIR}/draft_list.json')); assert any(x['id']==c['id'] for x in l); print(f'create/show/edit/list/delete ok (provider={c[\"provider\"]})')")"
  record_step "3h. CLI drafts lifecycle" "PASS" "$(( $(now_s) - t0 ))" "$DR_INFO"
else
  record_step "3h. CLI drafts lifecycle" "FAIL" "$(( $(now_s) - t0 ))" "$DRAFTS_ERR"
fi

# ---------------------------------------------------------------------------
# Step 4: MCP server over stdio — list tools, call render + wait_for_job
# ---------------------------------------------------------------------------
t0="$(now_s)"
if [[ -n "$STUDIO_PROJECT_ID" ]]; then
  if MCP_OUT="$("$PY" - "$VS_MCP" "$STUDIO_PROJECT_ID" <<'PY' 2>"${WORKDIR}/mcp.err"
import json
import os
import sys
import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

mcp_bin = sys.argv[1]
project_id = sys.argv[2]

async def run():
    env = dict(os.environ)
    params = StdioServerParameters(command=mcp_bin, args=[], env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = (await session.list_tools()).tools
            tool_names = {t.name for t in tools}
            required = {"create_job", "render", "wait_for_job", "job_files", "list_templates", "list_voices"}
            missing = required - tool_names
            assert not missing, f"missing MCP tools: {sorted(missing)}"

            # Call Studio render tool via MCP and wait for completion
            res = await session.call_tool("render", {"project_id": project_id, "aspect": "9:16"})
            assert not res.isError, f"MCP render error: {res.content}"
            job = json.loads(res.content[0].text)
            job_id = job["id"]

            waited = await session.call_tool("wait_for_job", {"job_id": job_id, "timeout_seconds": 300})
            assert not waited.isError, f"MCP wait_for_job error: {waited.content}"
            done = json.loads(waited.content[0].text)
            assert done["status"] == "succeeded", f"MCP render job status={done['status']}: {done.get('error')}"

            files_res = await session.call_tool("job_files", {"job_id": job_id})
            assert not files_res.isError, f"MCP job_files error: {files_res.content}"
            files = json.loads(files_res.content[0].text)
            assert "output.mp4" in files, f"output.mp4 missing from MCP job_files: {list(files)}"

            print(f"tools={len(tools)} render_job={job_id[:8]} status={done['status']} files={len(files)}")

anyio.run(run)
PY
  )"; then
    record_step "4. MCP stdio list_tools + render" "PASS" "$(( $(now_s) - t0 ))" "$MCP_OUT"
  else
    record_step "4. MCP stdio list_tools + render" "FAIL" "$(( $(now_s) - t0 ))" "$(cat "${WORKDIR}/mcp.err")"
  fi
else
  record_step "4. MCP stdio list_tools + render" "FAIL" "$(( $(now_s) - t0 ))" "skipped: no studio project_id"
fi

# ---------------------------------------------------------------------------
# Step 5: PASS/FAIL summary table
# ---------------------------------------------------------------------------
echo ""
echo "===================================================================================================="
echo "Provider Selection Summary:"
"$SYS_PY" - "$PROVIDER_JSON" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
for k in ("script", "tts", "media"):
    item = d[k]
    print(f"  - {k:<6}: {item['provider']:<14} [{item['mode'].upper():<7}] ({item['reason']})")
PY
echo "----------------------------------------------------------------------------------------------------"
printf "%-36s | %-6s | %-6s | %s\n" "STEP" "STATUS" "TIME" "DETAIL"
echo "----------------------------------------------------------------------------------------------------"
while IFS=$'\t' read -r name status dur detail; do
  printf "%-36s | %-6s | %5ss | %s\n" "$name" "$status" "$dur" "$detail"
done < "$RESULTS_TSV"
echo "===================================================================================================="
echo "TOTAL: ${STEP_PASSED}/${STEP_TOTAL} passed, ${STEP_FAILED} failed"

if [[ "$STEP_FAILED" -ne 0 ]]; then
  echo ""
  echo "Recent API log (${API_LOG}):"
  tail -n 20 "$API_LOG" 2>/dev/null || true
  if [[ "$MVP_WORKER_MODE" != "eager" ]]; then
    echo ""
    echo "Recent Worker log (${WORKER_LOG}):"
    tail -n 20 "$WORKER_LOG" 2>/dev/null || true
  fi
  exit 1
fi
exit 0
