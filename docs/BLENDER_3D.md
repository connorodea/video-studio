# Headless Blender 3D Cinematic Loops (`video_studio.blender3d`)

Video Studio integrates a clean-room procedural Blender 3D loop pipeline so both humans and AI
agents (via HTTP API, CLI, MCP, and the Agentic Director) can produce seamless, verified 3D
motion loops and multi-pass breakdown reels.

## Inspiration & Clean-Room Licensing Rule

- **Idea inspiration only:** General 3D loop workflow concepts (shot-plan-first, real-scale
  blocking, low-res timing proofs before final renders, light-led materials, versioned `.blend`
  archiving, `F..F+N` render / `F..F+N-1` export loop math, separated camera rig, and
  synchronized multi-pass breakdown reels) were inspired by reading
  `github.com/amirmushichge/blender-cinematic-loops`.
- **Clean-room rule (strictly enforced):** That inspiration repository has **no license**
  (`all rights reserved`). **Zero code, Blender scripts, prompts, templates, or prose** are
  fetched, copied, paraphrased line-by-line, or vendored from it. Every module, `bpy` script
  template, math helper, and document in `src/video_studio/blender3d/` is authored from scratch
  by Video Studio.
- **Blender GPL isolation:** Blender is licensed under **GPL-3.0-or-later**. Video Studio
  **never imports `bpy` into the application process** and never vendors Blender source code.
  Blender is invoked exclusively as an isolated external headless subprocess:
  ```bash
  blender -b --factory-startup --python-exit-code 1 --python <scene_render.py> -- --config <render_config.json>
  ```
  All rendered images, MP4 exports, and `.blend` scene files produced by running Blender belong
  to the user/tenant.
- **External asset licensing:** Every asset listed in `ShotSpec.assets` MUST carry an approved
  open license: **`CC0-1.0`** (`cc0`) or **`CC-BY-4.0`** (`cc-by-4.0`, with mandatory non-empty
  `attribution`), plus a public `https://` `source_url` (e.g., Poly Haven CC0 HDRIs/textures).
  Any other license (`all-rights-reserved`, `CC-BY-NC-4.0`, proprietary, blank) is refused at
  schema validation with HTTP `422`.

## Configuration & Compute Backends

| Environment Variable | Default | Description |
|---|---|---|
| `VS_BLENDER_BIN` | `""` | Explicit path to headless Blender binary. When empty, Video Studio probes `/Applications/Blender.app/Contents/MacOS/Blender`, `~/.local/bin/blender`, and `PATH` (resolving symlinks so macOS `.app` bundle resources load cleanly). |
| `VS_BLENDER_REMOTE` | `local` | Default compute target (`local` or `colab`). Local headless Blender is the default. |
| `VS_BLENDER_MAX_FRAMES_FREE` | `180` | Per-shot cycle frame cap for the `free` plan. |
| `VS_BLENDER_MAX_FRAMES_PRO` | `450` | Per-shot cycle frame cap for `creator` / `pro` plans. |
| `VS_BLENDER_MAX_FRAMES_BUSINESS` | `900` | Per-shot cycle frame cap for `business` / `self_hosted` plans. |

### Owner-Only Colab GPU Hook (`VS_BLENDER_REMOTE=colab`)

When `VS_BLENDER_REMOTE=colab` (or `"remote": "colab"` on a request), Video Studio enforces the
exact same owner-only policy as VS-17-002 (`src/video_studio/colab_compute.py`):

1. `VS_COLAB_ENABLED=true` must be enabled by the operator (default `false`, returning `503`).
2. If `VS_COLAB_OWNER_TENANT_IDS` is configured, only those owner/internal tenant UUIDs may
   dispatch Colab GPU renders (non-owners receive `403`).
3. Consumer Google Colab compute units are strictly for owner production and R&D — never as a
   multi-tenant serving backend for paying customers.
4. Sessions auto-disconnect in `finally` to prevent idle GPU burn.

## Seamless Loop Math & QA

For a shot with start frame `F`, `duration_s`, `fps`, and `shutter_handles = H`:

- **Cycle length:** `N = max(2, round(duration_s * fps))`
- **Continuous phase:** `t = (frame - F) / N` (with exact integer harmonic turns `2π·k·t` so
  positions, rotations, camera rig, and lights wrap cleanly without jumps)
- **Render range:** `F - H .. F + N + H` (renders both seam frames `F` and `F + N` plus shutter
  handles)
- **Export range:** `F .. F + N - 1` (exactly `N` frames encoded into MP4 so the seam frame is
  never double-held)
- **Seam check:** Compares rendered frame `F + N` against frame `F` on both:
  1. Normalized RGB pixel MAE (`seam_pixel_threshold`, default `0.04`)
  2. Per-object & camera rig world transforms with quaternion sign continuity
     (`seam_transform_threshold`, default `1e-4`)
  Any violation records concrete defects in `verify.json`.
- **Proxy-first & resumable frames:** `quality: "proxy"` renders fast low-res EEVEE timing proofs
  (`360x640` for 9:16, `640x360` for 16:9, `480x480` for 1:1) plus seam stills (`seam_start.png`,
  `seam_end.png`). `quality: "final"` renders Cycles (or explicit EEVEE) at full resolution
  (`1080x1920`, `1920x1080`, `1080x1080`). Existing non-empty frames in `frames/<pass>/` are
  automatically skipped on resume.
- **TV-range BT.709 encode & Movie QA (`verify.json`):** Encodes H.264 `yuv420p`, `color_range=tv`,
  `bt709` primaries/transfer/matrix with `+faststart`, then decodes and verifies fps, dimensions,
  frame count, orientation, color tags, audio stream, and first-vs-last frame delta via `ffprobe`
  and `ffmpeg`. Measured checks are reported separately from `not_verified` human playback items.
- **Versioned finish:** Every job saves `scene.blend` (re-opened in a fresh Blender subprocess to
  verify self-containment), `render_settings.json`, `credits.json`, `verify.json`, and `manifest.json`.

## Breakdown Wipe Reel

Set `breakdown: true` (or `--breakdown` on the CLI) to render four passes for the exact same
export frames (`F .. F + N - 1`):

1. `solid` — Workbench clay geometry
2. `wireframe` — Topology wireframe overlay
3. `lighting` — Neutral 50% grey clay under full studio lighting (pure light & shadow study)
4. `final` — Full shaded materials and lighting

Video Studio composites them into a synchronized horizontal wipe reel (`breakdown.mp4`) encoded
with the same TV-range BT.709 profile and verified with `ffprobe`.

## Custom `bpy` Code Sandbox

Optional Director/LLM-authored `custom_bpy_code` is AST-validated (`video_studio.blender3d.safety`)
before script generation and before execution:

- Whitelisted imports only: `bpy`, `bmesh`, `mathutils`, `math`, `random`, `colorsys`,
  `itertools`, `functools`, `dataclasses`, `typing`.
- Refuses network, OS, subprocess, file I/O (`open`, `os`, `sys`, `subprocess`, `socket`,
  `urllib`, `pathlib`, `ctypes`, `importlib`, `exec`, `eval`, `__subclasses__`, etc.) and
  Blender I/O operators (`bpy.ops.wm.*`, `bpy.ops.script.*`, `bpy.ops.preferences.*`,
  `bpy.ops.render.render`, `bpy.data.libraries.*`).
- Executed with `proc.run_bounded`, `media_timeout`, per-tenant CPU concurrency slots, and an
  allow-listed environment containing zero provider secrets.

## HTTP API, CLI, MCP, and Agentic Director

### HTTP API (`/v1/blender/*`, tenant-authenticated, strict 404 isolation)

- `GET /v1/blender/status` — Binary availability, version, compute mode, and plan frame limit.
- `POST /v1/blender/check` — Validate a `ShotSpec`, asset licenses, AST safety, and loop math.
- `POST /v1/blender/shots` — Queue an async `blender_3d` job (`202 JobOut`, `Idempotency-Key`).
- `GET /v1/blender/shots` — List tenant shot jobs.
- `GET /v1/blender/shots/{job_id}` — Inspect status, plan, QA report, credits, and signed links.
- `GET /v1/blender/shots/{job_id}/check` — Read `verify.json` for a succeeded shot.
- `GET /v1/blender/shots/{job_id}/files/{filename}` — Download `output.mp4`, `breakdown.mp4`,
  `scene.blend`, `render_settings.json`, `credits.json`, `verify.json`, `seam_start.png`,
  `seam_end.png`, `manifest.json`, or `scene_render.py`.

### CLI (`video-studio blender`)

```bash
video-studio blender status --json
video-studio blender check --subject "Brushed brass kinetic torus" --action "Smooth orbital rotation" --aspect 9:16 --duration 3 --fps 30 --json
video-studio blender shot --subject "Brushed brass kinetic torus" --action "Smooth orbital rotation" --mood cinematic --camera-move orbit --aspect 9:16 --duration 3 --fps 30 --quality proxy --breakdown --wait --json
video-studio blender list --json
video-studio blender status <job_id> --json
video-studio blender check <job_id> --json
video-studio blender download <job_id> --all -o ./out --yes --json
```

### MCP Tools (`video-studio-mcp`)

`blender_status`, `blender_check_shot_spec`, `blender_create_shot`, `blender_list_shots`,
`blender_get_shot`, `blender_get_shot_check`, `blender_download_shot_file`.

### Agentic Director & Storyboard Integration

`blender_3d` is a first-class scene kind (`agentic_director.models.SceneKind`) and storyboard
visual asset kind (`storyboard.AssetRef.kind`), allowing the Agentic Director to request
seamless 3D loop shots directly inside multi-scene productions with deterministic fallback when
running in offline fixture mode or on hosts without Blender installed.
