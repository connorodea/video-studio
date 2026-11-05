# Agent edit surface

What the agent can create and edit, what it leaves to the user, and what the API itself cannot do yet. The ruling of
2026-10-31 says editing is first class and that a missing ability goes here, not into a claim. `tests/test_agent_surface.py`
reads the route table below: it fails if a route is missing or a tool does not exist.

## By subject

| Subject | The agent can | The API cannot yet |
|---|---|---|
| Script | write, store, change and delete a draft; narrate given text | |
| Scenes | choose template and transition when it starts a video | reorder scenes, replace or remake one scene after render (VS-08-004) |
| Captions | change words, timing and the look of all captions; style, font and icons at start; caption and cut an upload, including the pause length | change one caption's look alone; translate (VS-07-006) |
| Effects | turn the template's effects on or off at start | change effects on a finished video: make a new one |
| Voice | choose voice and speed, or narrate with an audio upload, at start | change the voice of a finished video: make a new one (the edit reuses the narration) |
| Visuals | choose AI or stock at start; read the cost of each | swap visuals on a finished video (VS-08-004); use a tenant media library (VS-08-006) |
| Exports | vertical, square, landscape | 4:5, 60 fps, GIF, VTT (VS-08-009) |
| Trim | cut pauses and filler words of an upload at start | trim or split any finished video (VS-08-002, VS-08-005) |
| Upload-made videos | caption and cut once | edit or export them afterward: the API answers 409 |
| Studio projects | transcribe; edit by words (delete, keep, move, fillers, silences); undo; render, clip, clean the sound, say a phrase again, make an animated video from a topic | upload or import media, and export a timeline file: the user does these |

To restyle only, `edit_job` still needs one caption named, because `POST /v1/jobs/{id}/edits` requires one. The tool tells
the model to send that caption's present words.

## Routes

`/v1/agent/*` is the user's control of the agent and is never a tool, so the model cannot change its own grants or limits.

| Route | Tool | Why none |
|---|---|---|
| `POST /v1/jobs` | `create_job`, `caption_upload` | |
| `GET /v1/jobs` | `list_jobs` | |
| `GET /v1/jobs/{job_id}` | `get_job` | |
| `POST /v1/jobs/{job_id}/cancel` | `cancel_job` | |
| `POST /v1/jobs/{job_id}/edits` | `edit_job` | |
| `POST /v1/jobs/{job_id}/exports` | `export_job` | |
| `POST /v1/jobs/{job_id}/purge` | `purge_job` | |
| `GET /v1/jobs/{job_id}/files` | `list_job_files` | |
| `GET /v1/jobs/{job_id}/webhook` | none | webhook set-up stays with the user |
| `GET /v1/media/{token}` | none | a download link works for anyone who holds it |
| `POST /v1/scripts` | `write_script` | |
| `POST /v1/drafts` | `create_draft` | |
| `GET /v1/drafts` | `list_drafts` | |
| `GET /v1/drafts/{draft_id}` | `get_draft` | |
| `PATCH /v1/drafts/{draft_id}` | `update_draft` | |
| `DELETE /v1/drafts/{draft_id}` | `delete_draft` | |
| `POST /v1/drafts/{draft_id}/render` | `render_draft` | |
| `POST /v1/uploads` | none | only the user sends a file |
| `GET /v1/uploads` | `list_uploads` | |
| `GET /v1/uploads/{upload_id}` | `get_upload` | |
| `PATCH /v1/uploads/{upload_id}` | none | only the user sends a file |
| `POST /v1/uploads/{upload_id}/complete` | none | only the user sends a file |
| `DELETE /v1/uploads/{upload_id}` | `delete_upload` | |
| `GET /v1/caption-styles` | `list_caption_styles` | |
| `GET /v1/caption-styles/{style_id}/preview.png` | none | a picture; the model reads text |
| `POST /v1/caption-fonts` | none | only the user sends a file |
| `GET /v1/caption-fonts` | `list_caption_fonts` | |
| `GET /v1/caption-fonts/{font_id}` | none | `list_caption_fonts` returns the same fields |
| `DELETE /v1/caption-fonts/{font_id}` | `delete_caption_font` | |
| `GET /v1/templates` | `list_templates` | |
| `GET /v1/transitions` | `list_transitions` | |
| `GET /v1/visuals` | `list_visuals` | |
| `GET /v1/voices` | `list_voices` | |
| `GET /v1/voices/{voice_id}/preview` | none | audio; the model reads text |
| `POST /v1/batches` | none | not yet: the cost view links one job to one tool call, so a batch's money would not count as the agent's. `create_job` once per topic works, inside the per-run limit |
| `GET /v1/batches/{batch_id}` | `get_batch` | |
| `POST /v1/experiments` | none | not yet: same reason as batches |
| `POST /v1/experiments/{experiment_id}/observations` | none | not yet: these numbers steer later template advice, and a fooled model must not write them |
| `GET /v1/experiments/{experiment_id}` | `get_experiment` | |
| `GET /v1/recommendations` | `get_recommendation` | |
| `GET /v1/analytics` | `get_analytics` | |
| `GET /v1/account` | `get_account` | |
| `GET /v1/integrations/voicebox` | none | holds a private address; the user's set-up |
| `PUT /v1/integrations/voicebox` | none | makes the server call an address; the user's set-up |
| `DELETE /v1/integrations/voicebox` | none | the user's set-up |
| `POST /v1/integrations/voicebox/test` | none | makes the server call an address |
| `POST /v1/webhooks/secret` | none | a secret must not reach the model |
| `GET /v1/webhooks/secret` | none | webhook set-up stays with the user |
| `POST /v1/billing/checkout` | none | money: the user's act |
| `POST /v1/billing/portal` | none | money: the user's act |
| `POST /v1/billing/webhook` | none | called by Stripe |
| `POST /v1/studio/media` | none | only the user sends a file |
| `POST /v1/studio/media/import` | none | a link makes the server fetch from the network; only the user names one |
| `POST /v1/studio/projects` | none | a project is made from an upload the user sent, or from a finished video: the user picks which |
| `GET /v1/studio/projects` | `list_projects` | |
| `GET /v1/studio/folders` | none | a folder is where the user files a project; every project in the list shows its folder |
| `GET /v1/studio/projects/{project_id}` | `get_project` | |
| `PATCH /v1/studio/projects/{project_id}` | none | renaming and moving are the user's filing |
| `DELETE /v1/studio/projects/{project_id}` | `delete_project` | |
| `POST /v1/studio/projects/{project_id}/transcribe` | `transcribe_project` | |
| `GET /v1/studio/projects/{project_id}/transcript` | `get_transcript` | |
| `POST /v1/studio/projects/{project_id}/edits` | `edit_transcript` | |
| `GET /v1/studio/projects/{project_id}/edits` | `list_edits` | |
| `POST /v1/studio/projects/{project_id}/edits/undo` | `undo_edit` | |
| `POST /v1/studio/projects/{project_id}/instructions` | none | it starts another agent conversation; the agent is already in one and has the edit tools |
| `POST /v1/studio/projects/{project_id}/render` | `render_project` | |
| `POST /v1/studio/projects/{project_id}/clips` | `make_clips` | |
| `POST /v1/studio/projects/{project_id}/cleanup` | `clean_audio` | |
| `POST /v1/studio/projects/{project_id}/revoice` | `revoice_phrase` | |
| `GET /v1/studio/projects/{project_id}/timeline` | none | a timeline file is for a desktop editor; the user downloads it, and a render job also writes it |
| `POST /v1/studio/animations` | `make_animated_video` | |
| `GET /v1/studio/usage` | `get_studio_usage` | |
| `GET /v1/studio/capabilities` | `get_studio_capabilities` | |
