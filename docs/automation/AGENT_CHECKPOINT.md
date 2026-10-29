# Agent checkpoint — YouTube channel-ops 24 h loop

| Field | Value |
|---|---|
| Spec | `/Volumes/ToshibaODEA/agent-runs/yt-24h/SPEC.md` |
| Window | 2026-10-29T21:01:20Z → 2026-10-30T21:01:20Z (handoff starts by 20:01Z) |
| Loop log | `/Volumes/ToshibaODEA/agent-runs/yt-24h/loop.log` |
| Checkpoint copy | `/Volumes/ToshibaODEA/agent-runs/yt-24h/AGENT_CHECKPOINT.md` |
| Authorization | Draft PRs only. No merge, no deploy, no YouTube upload without a test-channel OAuth client + token. Paid calls ≤ $3 total, logged in `spend.log` |
| Spend so far | $0.00 |
| Last updated | iteration 4 (2026-10-29T23:15Z) |

## Branches / PRs

| Cluster | Branch | Worktree | PR | State |
|---|---|---|---|---|
| P0 uploader | `fix/youtube-upload-contract` (from `origin/main` 0e8344e) | `/Volumes/ToshibaODEA/worktrees/FilmFusion/fix-youtube-upload-contract` | https://github.com/connorodea/video-studio/pull/96 | draft |
| P1 channel profiles | `feat/channel-profiles` (from `origin/main`, independent of #96) | `/Volumes/ToshibaODEA/worktrees/FilmFusion/feat-channel-profiles` | https://github.com/connorodea/video-studio/pull/97 | draft, head 24774ad |
| P1 publication records | `feat/publication-records` (stacked on `feat/channel-profiles`, merges `fix/youtube-upload-contract`) | `/Volumes/ToshibaODEA/worktrees/FilmFusion/feat-publication-records` | https://github.com/connorodea/video-studio/pull/98 | draft, head 58fd231 (+checkpoint) |

plan.json VS-12 entries and this checkpoint now live on `feat/publication-records` (latest), and on the P0 branch up to iteration 2.

## Repository reality (verified iteration 1 at 0e8344e)

| Finding from the spec | Verified? | Evidence |
|---|---|---|
| `youtube.py` unpacked `next_chunk()` as `(response, status)` | Yes — fixed in VS-12-001 | installed `googleapiclient/http.py` `next_chunk` returns `(status, body)`; old code fails `tests/test_youtube_contract.py` (`evidence/iter-1/old-code-vs-real-contract.txt`) |
| Director "publish" stage only writes artifacts | Yes | `director/assemble.py:424 run_publish` |
| Director is portrait-only | Yes | hard-coded 1080x1920 in `director/assemble.py:179`, `director/media.py` |
| `longvideo.py` cuts vertical clips from existing videos | Yes | module docstring |
| Analytics = production jobs only; experiments fed externally | Not re-checked in depth (no YouTube code in `analytics.py` / `experiments.py`) | grep |

## Tasks (plan.json phase P10, Todoist "AIVIDIO - AI Video Automation")

| Task | Title | Status | Todoist |
|---|---|---|---|
| VS-12-001 | Repair YouTube uploader | In Review (code done; live upload BLOCKED) | 6hrjpM4RFVPW49JC |
| VS-12-002 | Channel profiles | In Review (PR #97) | 6hrjpM8QHF6hQgjj |
| VS-12-003 | Publication records + scheduling + reconciliation | In Progress (slices 1-2 in PR #98) | 6hrjpMH94CjqQQ8C |
| VS-12-004 | OPERATOR DAILY pilot package | Backlog | 6hrjpMJqHg7cqH5j |
| VS-12-005 | General research + originality | Backlog | 6hrjpMVwhwq7pgCC |
| VS-12-006 | Playwright demo capture | Backlog | 6hrjpMggmQpjq27j |
| VS-12-007 | YouTube Analytics ingestion | Backlog | 6hrjpMmjC8c7g27j |
| VS-12-008 | Long-form landscape pilot | Backlog | 6hrjpMvQcMCRwqgC |

## Completed

### VS-12-001 (iteration 1)
- `src/video_studio/youtube.py`: `(status, body)` contract; `PublishError.kind` (`missing_file|auth|quota|rejected|network|bad_response`) and `.outcome_unknown`; transport/429/5xx/403-rate retries in the same resumable session; quota and auth stop; programming errors propagate; `on_session` callback exposes the session URI (a secret).
- `src/video_studio/cli.py`: `publish` appends job id + video id to `~/.config/video-studio/publications.jsonl` (0600).
- Tests: `tests/test_youtube_contract.py` (11, real googleapiclient over fake transport), old mocks switched to the real order; `pytest tests/test_youtube*.py tests/test_cli_more.py` → 106 passed.
- Docs: `docs/CLI.md` failure table + in-process vs restart resumability.
- DB-backed related run (api, metadata_api, youtube*, cli_more): 130 passed, 0 skipped (`evidence/iter-1/pytest-related.txt`).
- Full serial suite NOT completed: stalled at test 385 (`tests/test_effects.py` render tests, unrelated ffmpeg work) while another agent's gate loaded the CPU; harness killed it at 10 min (`evidence/iter-1/pytest-full.txt`). Re-run the full suite when the machine is quiet (try `-p xdist` is not installed; run by file groups).

### VS-12-002 (iteration 2)
- Migration `0015`: `channel_profiles` (slug unique per tenant, `youtube_channel_id`, sealed credential + `credential_channel_id`), immutable `channel_profile_versions`, `jobs.channel_profile_id`.
- `src/video_studio/channels.py` (`ChannelConfig`, versioning, `bind_credential`, `open_credential`, `job_snapshot`), `channel_api.py` (`/v1/channels` CRUD + `PUT/DELETE .../credential`), `api.py` `JobCreate.channel_id` → `options.channel`.
- `youtube.channel_id_for` (channels.list mine=true); `SCOPES` adds `youtube.readonly` (old tokens need a new login to bind).
- CLI `video-studio channels list|show|create|edit`; docs `CHANNELS.md`, API.md, CLI.md.
- Tests: `tests/test_channels.py` 15 passed; related 202 passed; post-merge 53 passed (`evidence/iter-2/`). alembic up/check/down/up clean.
- Not enforced yet: spend limits, cadence. No `--channel` on `make`.

### VS-12-003 slice 1 (iteration 3, PR #98, commit 16198cf)
- Migration `0016` `publications` (partial unique `uq_publications_live_intent` on channel + artifact sha where state <> canceled).
- `src/video_studio/publications.py`: create/submit/edit/approve/cancel, `claim_next` (SKIP LOCKED + lease), `expire_leases`, `run_upload` (each state change its own transaction; sealed session URI via `on_session`), `record_processing`, `reconcile` (via `youtube.probe_session`), `resolve`, `local_to_utc` / `next_slots` (DST).
- `youtube.build_metadata(publish_at=, contains_synthetic_media=)`, `youtube.probe_session`.
- `docs/PUBLICATIONS.md`.
- Tests: `tests/test_publications.py` 29 passed (DB, 0 skipped); related 169 passed (`evidence/iter-3/pytest-related.txt`); alembic round-trip clean (`evidence/iter-3/alembic.txt`).

### VS-12-003 slice 2 (iteration 4, PR #98, commit 58fd231)
- `src/video_studio/publication_api.py` mounted in `api.py`: `POST/GET /v1/publications`, `GET/PATCH /v1/publications/{id}`, `POST .../submit|approve|cancel|reconcile|resolve`.
- Create takes a succeeded, unpurged job's local `output.mp4`; channel defaults to the job's; a job made for channel A cannot go to B (409); defaults from `metadata.json`, else topic; `next_slot` uses cadence. Duplicate intent → 409 `detail.existing_id`. Session URI never returned (`has_upload_session` only).
- Docs: `docs/API.md` "Publications", `docs/PUBLICATIONS.md` status.
- Tests: `tests/test_publication_api.py` 10 passed; related (publication_api, publications, channels, api, youtube*, metadata_api) 142 passed, 0 skipped (`evidence/iter-4/pytest-related.txt`). Full gate not run.
- Limit: S3 storage backend with no local `output.mp4` → 409 (worker needs the local file).

## Blockers
- **Internal disk FULL (116 MiB free) at 2026-10-29 ~22:45Z.** Consequences: OrbStack VM stopped on write I/O errors at 16:45 local (all Docker containers down, incl. `video-studio-postgres-2`); zsh heredocs fail (use the Write tool + `git commit -F <file on $TMPDIR>`); the shared `.git` is on the internal disk, so `git push` could not update the local tracking ref (remote push still succeeded; verify with `git ls-remote`). Not fixed: freeing space means deleting, which needs Connor (litigation hold). Do NOT restart OrbStack until space is freed.
- **Test DB workaround:** native Homebrew PostgreSQL 16 cluster on the Toshiba disk: data `/Volumes/ToshibaODEA/agent-runs/yt-24h/pgdata`, port **55433**, user/password `video`/`video`, log `agent-runs/yt-24h/pg.log`. Start: `/opt/homebrew/bin/pg_ctl -D /Volumes/ToshibaODEA/agent-runs/yt-24h/pgdata -l /Volumes/ToshibaODEA/agent-runs/yt-24h/pg.log -o "-p 55433 -k /Volumes/ToshibaODEA/agent-runs/yt-24h/pgdata -c listen_addresses=localhost" -w start`. Left running after iteration 3.
- **Live private upload (TASK-0002):** no `~/.config/gcloud/video-studio-youtube-client.json` and no `~/.config/video-studio/youtube_token.json`. Do not retry each iteration; check once only if Connor says the client exists.
- **Local Postgres crashed 2026-10-29 ~22:09Z** (recovery hung, container exited). Docker kept a stale network endpoint named `video-studio-postgres-1`, so the container could not start. Fix used: renamed the container to **`video-studio-postgres-2`**, `docker network connect --alias postgres video-studio_default video-studio-postgres-2`, start. Data volume `video-studio_pg_data` unchanged. A later `docker compose up postgres` may hit the stale endpoint again; a Docker Desktop restart clears it.
- Full `scripts/gate.sh` skipped in iterations 1 and 2: `/Volumes/ToshibaODEA/agent-runs/gate-merge/gate.lock` held by another agent.

## Next action
VS-12-003 slice 3 on `feat/publication-records`: (a) `youtube.credentials_from(authorized_user)` + `youtube.video_status(creds, ids)` (videos.list part=status,processingDetails); (b) Celery task `video_studio.publish_due` that claims its own row (`claim_next` with a per-run token, so duplicate deliveries cannot double-upload), runs `run_upload` with `channels.open_credential`; (c) `periodic_pass` adds `expire_leases`, enqueues `publish_due` when approved rows are due, polls `processing` rows into `record_processing`; (d) CLI `video-studio publications list|show|create|submit|approve|cancel|reconcile|resolve` via the client. Then VS-12-004 OPERATOR DAILY pilot package (local `.venv` render; Docker is down).

## Commands
- Tests (Docker down, use native PG): `VS_TEST_DATABASE_URL=postgresql+psycopg://video:video@localhost:55433/video_studio_test_yt24 .venv/bin/pytest -q -p no:cacheprovider --basetemp="$TMPDIR/pytest/yt24"`. Full suite takes ~35 min serially.
- Lint: `.venv/bin/ruff check . && .venv/bin/ruff format --check .`

## Risks / assumptions
- The CLI `publish` command still uses the old in-memory path (no publication record); PR #98 persists the session only through `publications.run_upload`.
- `reconcile`: "308 incomplete → safe to re-upload" assumes YouTube creates the video only on the last byte of a resumable upload.
- `ruff format --check .` flags `services/kokoro_tts/synth.py` — pre-existing on main, not ours.
- `uploadLimitExceeded` now counts as quota (retry later), not a permanent rejection.
