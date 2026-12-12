# Media Tools

Single-purpose media processing tools behind one shared Python contract (`video_studio.tools.base.Tool`), one HTTP API (`/v1/tools`), one CLI group (`video-studio tools`), and two MCP tools (`tools_list`, `tools_run`).

## Surfaces

- **HTTP API**: `GET /v1/tools`, `GET /v1/tools/{name}`, `POST /v1/tools/{name}/runs` (202 async job via the worker, tenant-scoped, quota-checked, inputs may be upload UUIDs, B-roll asset names, or public `https://` URLs; outputs are stored as tenant assets and downloadable via `GET /v1/jobs/{id}/files` and `GET /v1/tools/runs/{job_id}/files/{filename}`).
- **CLI**:
  - `video-studio tools list [--category video|audio|image] [--local] [--json]`
  - `video-studio tools show <name> [--local] [--json]`
  - `video-studio tools run <name> --in FILE|ASSET [--param k=v ...] [--params JSON] [-o OUT] [--wait] [--local] [--json]`
- **MCP**: `tools_list`, `tools_run`.

## Built-in FFmpeg CPU Tools (`video_studio.tools.video_basic`)

All tools below run locally on CPU using `ffmpeg`/`ffprobe` (and Pillow/NumPy for overlays and visual analysis), requiring no GPU or external paid APIs.

| Tool | Category | Description |
|---|---|---|
| `video-trim` | video | Cuts a video to a start/end or start/duration window using either frame-accurate H.264/AAC re-encoding or fast stream copy. |
| `clip-merge` | video | Normalizes resolution, frame rate, pixel format, and stereo audio across two or more clips, then joins them with hard cuts or an ffmpeg `xfade`/`acrossfade` transition. |
| `speed-ramp` | video | Retimes a clip along a constant speed or keyframed speed curve while keeping audio pitch intact through chained `atempo` filters. |
| `frame-extract` | video | Exports PNG frames at fixed intervals, explicit timestamps, or detected scene cuts (wrapping `video_studio.scenes.detect_scenes`). |
| `gif-studio` | video | Converts a video clip into a palette-optimized animated GIF with configurable fps, width, loop count, dithering, and optional burned text overlay. |
| `extract-audio` | audio | Strips the primary audio stream from video or audio media into MP3, WAV, or AAC with optional bitrate, sample rate, channel count, and time window. |
| `audio-separate` | audio | Splits multi-track or multi-channel media into individual track files and/or per-channel mono audio files (`wav`, `mp3`, or `aac`). |
| `green-screen` | video | Keys out a green or blue backdrop via `chromakey` or `colorkey` with optional `despill` suppression and composites the subject over a solid color, still image, or looping video. |
| `color-correct` | video | Applies ffmpeg auto-levels (`normalize`), gray-world auto white balance (`colorbalance`), manual exposure/saturation/gamma (`eq`), and optional `.cube` 3D LUT grading (`lut3d`). |
| `video-diff` | video | Measures per-frame SSIM and PSNR between two videos, writes a JSON quality report, and optionally renders an amplified difference heatmap MP4. |
| `safe-zone-check` | video | Checks a video frame or image against TikTok, Instagram Reels, and YouTube Shorts UI exclusion zones, detects faces/text/high-contrast graphics in unsafe regions, and outputs an annotated overlay PNG plus JSON warnings. |
