"""The text of GET /llms.txt: what an agent needs to use this API, following the llmstxt.org layout."""

# ruff: noqa: E501

from functools import lru_cache

TEXT = """# Video Studio

> API that turns a topic or script into a narrated, captioned vertical video (1080x1920 MP4), and captions videos you upload.

Base URL: {base}
Auth: send `Authorization: Bearer <api-key>` on every /v1 request. An unknown key gets 401.
Requests and responses are JSON. A 429 carries Retry-After. Another tenant's resource is 404.

## Make a video

1. POST /v1/jobs with {{"topic": "How tides work"}}. Optional: template, voice, speed, visuals, script, transition, effects, webhook_url, webhook_events. The answer is 202 with the job `id`. Send an Idempotency-Key header to retry safely.
2. Wait: stream live SSE progress from GET /v1/jobs/{{id}}/events (supports Last-Event-ID resume, 15 s heartbeats, closes on terminal state) or `video-studio jobs events <id> [--json] [--from-event-id ID]` (exits 0 succeeded, 1 failed, 10 cancelled), pass webhook_url, or poll GET /v1/jobs/{{id}} until status is succeeded, failed or cancelled. A render takes minutes, so poll no faster than every 10 s. `video-studio make --wait` and `video-studio export --wait` prefer SSE and fall back to polling.
3. GET /v1/jobs/{{id}}/files returns download links for the video and its captions.

Options: GET /v1/templates, GET /v1/voices, GET /v1/visuals, GET /v1/transitions, GET /v1/caption-styles.
Dry-run estimate (quota, duration, provider cost): POST /v1/jobs/estimate (or `video-studio estimate` / `video-studio make --dry-run`).
Presets & brand kits: GET/POST /v1/presets, GET/PATCH/DELETE /v1/presets/{{id}} (`video-studio presets list|create|show|update|delete`).
Review a script first: POST /v1/scripts (`video-studio scripts create`), or POST /v1/drafts, PATCH /v1/drafts/{{id}}, POST /v1/drafts/{{id}}/render.
Edit or translate finished captions: POST /v1/jobs/{{id}}/edits (`video-studio jobs edit`), POST /v1/jobs/{{id}}/translations (`video-studio jobs translate`).
Caption your own video: POST /v1/uploads, then POST /v1/jobs with source_upload_id.
Suggest clips from a transcript: POST /v1/clips/suggest (`video-studio clips suggest`).
Voicebox & billing: `video-studio voicebox show|set|delete|test`, `video-studio billing checkout|portal`, `video-studio batches show`.

## Edit your own media

POST /v1/studio/media (multipart) or POST /v1/studio/media/import (a public https url) makes a project. POST /v1/studio/projects/<id>/transcribe, then GET /v1/studio/projects/<id>/transcript gives numbered words.
POST /v1/studio/projects/<id>/edits with a list of ops (delete_words, keep_words, move_words, remove_fillers, remove_silences ...) edits by word number and returns a diff; POST .../edits/undo takes it back. Nothing is rendered until POST .../render (or .../clips, .../cleanup, .../revoice).
Long work is a job: GET /v1/jobs/<id> with wait_s=25 waits up to 25 s. POST .../instructions with plain words ("tighten the intro") lets the server's agent do the edit. POST /v1/studio/animations makes a whole animated video from a topic when the operator enabled it. Details: docs/AGENT_API.md.
CLI: `video-studio studio` wraps every Studio and editing-workflow route (projects, folders, media, transcribe, transcript, edits, render, clips, cleanup, revoice, timeline, instructions, markers, compositions, audio-effects, animate, usage, capabilities, workflow) with `--json` output (docs/CLI.md).

## Webhooks

POST /v1/webhooks/secret once and store the secret; it is shown one time. A job with webhook_url gets one signed POST when it finishes.
Opt into signed job.stage webhooks per API key or tenant via PUT /v1/webhooks/config (GET /v1/webhooks/config reads current flags) or per job via webhook_events.
X-VS-Signature is `t=<unix seconds>,v1=<hex>`: HMAC-SHA256 with the secret over `<t>.<raw body>`. Deliveries can repeat: dedupe on X-VS-Delivery.
Delivery state: GET /v1/jobs/{{id}}/webhook.

## MCP

The MCP server (`video-studio-mcp`, stdio by default or `--http --port 8765` for Streamable HTTP) exposes 139 tools covering videos (create_job, job_status, job_files, list_templates, list_voices, write_script, create_batch, create_experiment), drafts (create_draft, update_draft, render_draft), uploads (upload_file, list_uploads, create_caption_job), presets, clips (suggest_clips, make_clips), studio editing (upload_media, transcribe, edit_transcript, render, compose_project_sources, start_editing_workflow, wait_for_job), creative elements/renders/batches, conversational agent runs/schedules/memory, and channels/publications. Tool errors return structured JSON with `code` and `retryable`.
Install the `mcp` extra of the video-studio package, set VS_API_URL and VS_API_KEY, and run `video-studio-mcp`. See docs/MCP.md for the full REST-to-MCP coverage table.

## CLI

Agents can drive all commands via `video-studio` with global flags `--json` (one JSON doc on stdout, structured JSON error envelope with code, message, status, retryable, and request_id on stderr), `--no-input` (auto when stdin is not a TTY), `--url`, `--api-key`, `--idempotency-key` (forwarded on POST-creating commands), `--timeout` (HTTP request timeout in seconds, default 30), `--quiet`, and `--wait`/`--no-wait` on `make`, `batch`, and `export`. Semantic exit codes: 0 ok, 1 generic, 2 usage, 3 auth (401/403), 4 not found, 5 conflict (409), 6 rate limited (429), 7 validation (422), 8 server/network (5xx or transport error), 9 timeout, 130 interrupted.
Command groups include `ask --once --json` and `agent` (status, tools, conversations, send, events, runs, interrupt, steer, answer, actions, outcomes, trace, grants, tool-modes, memory, schedules, alerts, costs), `studio` (all 34 Studio and editing-workflow routes), `descript` (Descript-compatible adapter, drive media, publications, handoffs), `creative remote` (elements, resolve, estimate, render, batch), `uploads` (list, show, add --resume, put, delete), `presets`, `scripts`, `jobs edit|translate|events`, `batches show`, `clips suggest`, `voicebox`, `billing`, `estimate`, `version --json`, and `completion bash|zsh|fish`.
Run `video-studio commands --json` for the complete machine-readable catalog of every command path, argument schema, global flag, exit code, and example, or `video-studio commands --markdown` for the full Markdown reference.

{cli_catalog}

## Docs

Full route reference: docs/API.md in the Video Studio source. CLI reference: docs/CLI_REFERENCE.md. Ask the operator for a copy.
"""


@lru_cache(maxsize=1)
def _cli_catalog_section() -> str:
    from video_studio.cli_catalog import render_llms_section

    return render_llms_section()


def render(base_url: str) -> str:
    return TEXT.format(base=base_url.rstrip("/"), cli_catalog=_cli_catalog_section())
