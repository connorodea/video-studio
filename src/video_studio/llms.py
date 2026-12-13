"""The text of GET /llms.txt: what an agent needs to use this API, following the llmstxt.org layout."""

# ruff: noqa: E501

TEXT = """# Video Studio

> API that turns a topic or script into a narrated, captioned vertical video (1080x1920 MP4), and captions videos you upload.

Base URL: {base}
Auth: send `Authorization: Bearer <api-key>` on every /v1 request. An unknown key gets 401.
Requests and responses are JSON. A 429 carries Retry-After. Another tenant's resource is 404.
Every response includes an `X-Request-ID` header (send 8-64 ASCII letters, digits, or `._-` to correlate requests).

## Make a video

1. POST /v1/jobs with {{"topic": "How tides work"}}. Optional: template, voice, speed, visuals, script, transition, effects, webhook_url, webhook_events. The answer is 202 with the job `id`. Send an Idempotency-Key header to retry safely.
2. Wait: stream live SSE progress from GET /v1/jobs/{{id}}/events (supports Last-Event-ID resume, 15 s heartbeats, closes on terminal state) or `video-studio jobs events <id> [--json] [--from-event-id ID]` (exits 0 succeeded, 1 failed, 10 cancelled), pass webhook_url, or poll GET /v1/jobs/{{id}} (`?wait_s=25` long-polls up to 25 s) until status is succeeded, failed or cancelled. A render takes minutes, so poll no faster than every 10 s without wait_s. `video-studio make --wait` and `video-studio export --wait` prefer SSE and fall back to polling.
3. GET /v1/jobs/{{id}}/files returns download links for the video and its captions.

Options: GET /v1/templates, GET /v1/voices, GET /v1/visuals, GET /v1/transitions, GET /v1/caption-styles.
Review a script first: POST /v1/drafts, PATCH /v1/drafts/{{id}}, POST /v1/drafts/{{id}}/render.
Caption your own video: POST /v1/uploads, then POST /v1/jobs with source_upload_id.
Creative renders: POST /v1/creative/renders/estimate, POST /v1/creative/renders (requires Idempotency-Key; returns 202), and POST /v1/creative/batches.

## Edit your own media

POST /v1/studio/media (multipart) or POST /v1/studio/media/import (a public https url) makes a project. POST /v1/studio/projects/<id>/transcribe, then GET /v1/studio/projects/<id>/transcript gives numbered words.
POST /v1/studio/projects/<id>/edits with a list of ops (delete_words, keep_words, move_words, remove_fillers, remove_silences ...) edits by word number and returns a diff; POST .../edits/undo takes it back. Nothing is rendered until POST .../render (or .../clips, .../cleanup, .../revoice).
Long work is a job: GET /v1/jobs/<id> with wait_s=25 waits up to 25 s. POST .../instructions with plain words ("tighten the intro") lets the server's agent do the edit; conversational agent run events follow GET /v1/agent/conversations/{{id}}/events?after=0. POST /v1/studio/animations makes a whole animated video from a topic when the operator enabled it. Details: docs/AGENT_API.md.

## Errors

Every native 4xx/5xx response returns the uniform `ErrorResponse` JSON envelope with both legacy top-level `detail` and structured `error`: `error.code` (stable snake_case), `error.message`, `error.status`, `error.retryable` (boolean), `error.request_id` (matching the `X-Request-ID` header), and optional `error.details`.
Use `error.code` and `error.retryable` to decide whether to retry: `unauthorized` (401), `not_found` (404, including cross-tenant), `conflict` / `idempotency_conflict` (409), and `validation_error` (422, field errors in `error.details.errors`, submitted values stripped so secrets never echo) are not retryable; `rate_limited`, `concurrency_limit_reached`, and `quota_exceeded` (429), `internal_error` (500), and `service_unavailable` / `database_unavailable` / `server_busy` / `storage_unavailable` (503) are retryable — honor `Retry-After` / `error.details.retry_after_s`.
Compatibility exceptions: `/v1/descript/*` keeps its `DescriptError` body for 400/401/403/404/409/429 responses, and `GET /ready` returns its dependency status object on 503. Full catalog: docs/ERRORS.md.

## Webhooks

POST /v1/webhooks/secret once and store the secret; it is shown one time. A job with webhook_url gets one signed POST when it finishes.
Opt into signed job.stage webhooks per API key or tenant via PUT /v1/webhooks/config (GET /v1/webhooks/config reads current flags) or per job via webhook_events.
X-VS-Signature is `t=<unix seconds>,v1=<hex>`: HMAC-SHA256 with the secret over `<t>.<raw body>`. Deliveries can repeat: dedupe on X-VS-Delivery.
Delivery state: GET /v1/jobs/{{id}}/webhook.

## CLI

Install the `video-studio` CLI and configure it non-interactively with `VS_API_URL` and `VS_API_KEY` (or `video-studio login`), plus `--no-color` / `NO_COLOR=1`.
Pass `--yes` to skip confirmation prompts on destructive or state-changing commands (`purge`, `keys revoke`, `keys rotate`, `assets delete`, `drafts delete`, `uploads delete`, `channels credential remove`, `webhooks rotate`, `publications approve`), and `--json` for raw JSON output where supported (`jobs events`, `account`, `assets list`, `clips`, `webhooks status`, `production costs`, `creative compositions/still/render`).
Core commands: `video-studio make "<topic>"`, `video-studio watch <id>`, `video-studio jobs events <id>`, `video-studio show <id>`, `video-studio jobs`, `video-studio batch <file>`, `video-studio export <id> --preset vertical|square|landscape`, `video-studio ask "<text>"`, and `video-studio creative ...`. See docs/CLI.md.

## MCP

The MCP server (`video-studio-mcp`, stdio by default or `--http --port 8765` for Streamable HTTP) exposes 139 tools covering videos (create_job, job_status, job_files, list_templates, list_voices, write_script, create_batch, create_experiment), drafts (create_draft, update_draft, render_draft), uploads (upload_file, list_uploads, create_caption_job), presets, clips (suggest_clips, make_clips), studio editing (upload_media, transcribe, edit_transcript, render, compose_project_sources, start_editing_workflow, wait_for_job), creative elements/renders/batches, conversational agent runs/schedules/memory, and channels/publications. Tool errors return structured JSON with `code` and `retryable`.
Install the `mcp` extra of the video-studio package, set VS_API_URL and VS_API_KEY, and run `video-studio-mcp`. See docs/MCP.md for the full REST-to-MCP coverage table.

## Docs

Full route reference: docs/API.md. Error catalog: docs/ERRORS.md. Agent editing API: docs/AGENT_API.md. CLI reference: docs/CLI.md. MCP coverage: docs/MCP.md. Ask the operator for a copy.
"""


def render(base_url: str) -> str:
    return TEXT.format(base=base_url.rstrip("/"))
