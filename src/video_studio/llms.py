"""The text of GET /llms.txt: what an agent needs to use this API, following the llmstxt.org layout."""

# ruff: noqa: E501

TEXT = """# Video Studio

> API that turns a topic or script into a narrated, captioned vertical video (1080x1920 MP4), and captions videos you upload.

Base URL: {base}
Auth: send `Authorization: Bearer <api-key>` on every /v1 request. An unknown key gets 401.
Requests and responses are JSON. A 429 carries Retry-After. Another tenant's resource is 404.

## Make a video

1. POST /v1/jobs with {{"topic": "How tides work"}}. Optional: template, voice, speed, visuals, script, transition, effects, webhook_url. The answer is 202 with the job `id`. Send an Idempotency-Key header to retry safely.
2. Wait: pass webhook_url, or poll GET /v1/jobs/{{id}} until status is succeeded, failed or cancelled. A render takes minutes, so poll no faster than every 10 s.
3. GET /v1/jobs/{{id}}/files returns download links for the video and its captions.

Options: GET /v1/templates, GET /v1/voices, GET /v1/visuals, GET /v1/transitions, GET /v1/caption-styles.
Review a script first: POST /v1/drafts, PATCH /v1/drafts/{{id}}, POST /v1/drafts/{{id}}/render.
Caption your own video: POST /v1/uploads, then POST /v1/jobs with source_upload_id.

## Edit your own media

POST /v1/studio/media (multipart) or POST /v1/studio/media/import (a public https url) makes a project. POST /v1/studio/projects/<id>/transcribe, then GET /v1/studio/projects/<id>/transcript gives numbered words.
POST /v1/studio/projects/<id>/edits with a list of ops (delete_words, keep_words, move_words, remove_fillers, remove_silences ...) edits by word number and returns a diff; POST .../edits/undo takes it back. Nothing is rendered until POST .../render (or .../clips, .../cleanup, .../revoice).
Long work is a job: GET /v1/jobs/<id> with wait_s=25 waits up to 25 s. POST .../instructions with plain words ("tighten the intro") lets the server's agent do the edit. POST /v1/studio/animations makes a whole animated video from a topic when the operator enabled it. Details: docs/AGENT_API.md.

## Webhooks

POST /v1/webhooks/secret once and store the secret; it is shown one time. A job with webhook_url gets one signed POST when it finishes.
X-VS-Signature is `t=<unix seconds>,v1=<hex>`: HMAC-SHA256 with the secret over `<t>.<raw body>`. Deliveries can repeat: dedupe on X-VS-Delivery.
Delivery state: GET /v1/jobs/{{id}}/webhook.

## 3D modeling & camera shots (Sculta)

GET /v1/model3d/status checks Sculta (external GPL-3.0 binary, used instead of Blender) and headless-Chromium availability.
POST /v1/model3d/eval evaluates Sculta-Pipe source into GLB/PNG/SVG artifacts plus inspect/lint JSON.
POST /v1/model3d/shot renders a GLB mesh with Three.js camera moves (turntable, dolly, orbit, reveal) and lighting presets (studio, dramatic, warm, cool, flat) into a deterministic MP4.
CLI: `video-studio model3d status | eval <file.pipe> --out x.glb --render x.png --draw x.svg | shot <glb> --move turntable --seconds 6 -o shot.mp4` (all support `--json`). Details: docs/3D.md.

## MCP

The MCP server (`video-studio-mcp`, stdio by default or `--http --port 8765` for Streamable HTTP) exposes 142 tools covering videos (create_job, job_status, job_files, list_templates, list_voices, write_script, create_batch, create_experiment), drafts (create_draft, update_draft, render_draft), uploads (upload_file, list_uploads, create_caption_job), presets, clips (suggest_clips, make_clips), studio editing (upload_media, transcribe, edit_transcript, render, compose_project_sources, start_editing_workflow, wait_for_job), creative elements/renders/batches, conversational agent runs/schedules/memory, channels/publications, and 3D modeling (model3d_status, model3d_eval, model3d_shot). Tool errors return structured JSON with `code` and `retryable`.
Install the `mcp` extra of the video-studio package, set VS_API_URL and VS_API_KEY, and run `video-studio-mcp`. See docs/MCP.md for the full REST-to-MCP coverage table.

## Docs

Full route reference: docs/API.md in the Video Studio source. Ask the operator for a copy.
"""


def render(base_url: str) -> str:
    return TEXT.format(base=base_url.rstrip("/"))
