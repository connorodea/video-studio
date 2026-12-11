# Declarative Render Spec (v1)

The declarative render API (`/v1/renders`) lets agents describe a multi-track timeline as versioned JSON (`schema_version: "1"`), validate every field with RFC 6901 JSON pointers, estimate duration/quota/provider cost, preview any frame as PNG, and render deterministically through the existing FFmpeg compositor.

## Endpoints

| Method & Path | Purpose |
|---|---|
| `GET /v1/schemas/render-spec/1` | Published Draft 2020-12 JSON Schema for `RenderSpec` v1 |
| `POST /v1/renders/validate` | Collect all schema, semantic, motion, tenant-asset, and plan errors with JSON pointers |
| `POST /v1/renders/estimate` | Compute duration, frame count, live quota impact, and dynamic provider cost (`null` + reason if unknown) |
| `POST /v1/renders` | Validate and enqueue a `timeline_render` job (`202`, supports `Idempotency-Key`) |
| `GET /v1/renders/{render_id}` | Poll status, output metadata, result, and signed download links (`?wait_s=0..30`) |
| `GET /v1/renders/{render_id}/frame?t=` | Single-frame preview PNG at timestamp `t` (seconds) |

## Spec Structure (`schema_version: "1"`)

- **`output`**: `width` (even, 240–4096), `height` (even, 240–4096), `fps` (12–60), `format` (`mp4` | `mov` | `webm`), `background` (`#RRGGBB[AA]`), `audio_sample_rate` (`44100` | `48000`), `audio_channels` (`1` | `2`).
- **`seed`**: fixed non-negative integer seed for deterministic rendering.
- **`tracks`**: ordered list of tracks (`video`, `image`, `audio`, `caption`, `text`, `motion`) with `z_index` and `muted`.
  - Each clip sets `start_ms` (timeline position), `in_ms` (source trim start, default `0`), and `out_ms` (source trim end; or `duration_ms`).
  - `video` clips reference a tenant `upload_id` or `asset_name` (optional `sha256` pin), `motion` (`timeline.Motion`), `fit`, `volume_db`, `muted`, `opacity`.
  - `image` clips reference a tenant `upload_id` or deterministic `solid_color`, `motion`, `fit`, `opacity`.
  - `audio` clips reference a tenant `upload_id`, deterministic `tone_hz`, or `silence: true`, plus `gain_db`, `fade_in_ms`, `fade_out_ms`.
  - `caption` clips adapt `timeline.Caption` (`text`, optional per-word `words`).
  - `text` clips adapt `timeline.Card` (`role`, `text`, `lines`, `footer`, optional custom `CaptionStyle`).
  - `motion` clips adapt `graphics.creative_spec.CreativeSpec` (`layers`, `background`, `variables`).
- **`transitions`**: list of `{at_ms, name, duration_ms}` adapting `timeline.CutFx` (`Xfade` transitions).

## Determinism

Every declarative render runs through `video_studio.render.render(..., deterministic=True)` with single-threaded deterministic x264 (`threads=1:sliced-threads=0:non-deterministic=0`), `-fflags +bitexact`, `-flags:v +bitexact`, `-flags:a +bitexact`, `-map_metadata -1`, and `-sws_flags accurate_rnd+bitexact`. Re-rendering the same spec with the same inputs produces identical SHA-256 hashes.
