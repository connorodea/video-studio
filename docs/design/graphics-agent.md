# Graphics Agent Design Specification (`UPS-682`)

Status: Design specification (`UPS-682`). Pairs with the sandboxed headless WebGL/DOM renderer (`UPS-681`) and the
DaVinci Resolve Studio timeline hand-off (`UPS-680`).

## Purpose and Scope

Today, AIVIDIO's visual layer selects stock clips, FLUX/Wan AI stills and clips (`src/video_studio/director/media.py`,
`src/video_studio/providers/replicate.py`, `src/video_studio/providers/fal.py`), static Pillow text cards
(`src/video_studio/render.py`, `src/video_studio/timeline.py`), rasterized caption tracks
(`src/video_studio/caption_styles.py`), and pre-baked film/VHS overlays (`src/video_studio/effects.py`). None of those
paths can turn a spoken statistic, time series, geographic comparison, or chapter hook into frame-accurate data-driven
motion graphics.

The **Graphics Agent** (`src/video_studio/graphics/`) is an agentic subsystem inside AIVIDIO that plans, authors,
renders, self-critiques, and hands off **D3.js, Three.js, and WebGL** motion graphics — animated charts, tabular
counters, maps/globes, 3D kinetic titles, lower thirds, and GPU particle transitions — as alpha-channel or full-frame
video clips synchronized to spoken word timings.

### Open-Source Licensing Gate

Per `AGENTS.md` and `docs/P0_LICENSE_AUDIT.md` (enforced by `scripts/license_check.py` and `tests/test_license_check.py`):

- **Allowed and bundled offline in `UPS-681`**: `d3` (ISC), `three` (MIT), `topojson-client` (ISC), and Natural Earth
  110m/50m vector boundaries (Public Domain / CC0), all pinned by exact package version and SHA-256 in the renderer
  manifest with notices recorded in `THIRD_PARTY_NOTICES.md`.
- **Excluded**: Remotion remains excluded due to its commercial company-size license (`docs/P0_LICENSE_AUDIT.md`,
  `plan.json`). Any GPL binary used in encoding (`ffmpeg`) continues to run strictly as a separate OS process, never
  linked in-process (`docs/P0_LICENSE_AUDIT.md` Policy #1).

---

## 1. Where It Sits in AIVIDIO's Architecture

In the target AIVIDIO system map (`docs/architecture/aividio-architecture.html`, branch `docs/aividio-architecture`) and
the as-built platform (`docs/ARCHITECTURE.md`), every client and child agent enters through the single `/v1` API gateway
(`src/video_studio/api.py`, `src/video_studio/ratelimit.py`, `src/video_studio/quotas.py`), queues durable jobs into
PostgreSQL + Redis/Celery (`src/video_studio/db.py`, `src/video_studio/worker.py`, `src/video_studio/jobs.py`), and
feeds DaVinci Resolve Studio (`UPS-680`, `docs/RESOLVE.md`) or the FFmpeg compositor (`src/video_studio/render.py`). On
the system map's bottom rail (*"OUR API AUGMENTS RESOLVE"*), the Graphics Agent sits directly alongside `Overlays`
(`src/video_studio/broll.py`, `src/video_studio/effects.py`) and `Tools` (`src/video_studio/captions.py`,
`src/video_studio/edit_ops.py`) as an augmentation engine called asynchronously by both the conversational/studio AI
agent and the staged Director pipeline.

```
  CLI (`src/video_studio/cli.py`)     REST (`/v1/graphics`)     MCP (`src/video_studio/mcp_server.py`)
                 │                             │                                │
                 └─────────────────────────────┼────────────────────────────────┘
                                               ▼
                        API Gateway (`src/video_studio/api.py`)
               Auth, Tenant Scope, Quotas (`quotas.py`), Rate Limits (`ratelimit.py`)
                                               │
            ┌──────────────────────────────────┴──────────────────────────────────┐
            ▼                                                                     ▼
  Conversational / Studio Agent                                        Director Pipeline
  (`src/video_studio/agent/runner.py`,                                 (`src/video_studio/director/runner.py`,
   tool `generate_graphics` in `agent/tools.py`)                        stages after `07_verify` & `12_timing`)
            │                                                                     │
            └──────────────────► Postgres `jobs` + Redis/Celery ◄─────────────────┘
                                (`Job.kind = "studio_graphics"`,
                                 `src/video_studio/jobs.py` -> `studio/jobs.py`)
                                               │
                                               ▼
                         Graphics Agent Worker (`src/video_studio/graphics/`)
                    ┌──────────────────────────────────────────────────────────┐
                    │ 1. Plan (`01_graphics_plan.json`)                        │
                    │ 2. Author (Tier-1 template params | Tier-2 scene JS)     │
                    │ 3. Keyframe Render ──► Sandboxed Renderer (`UPS-681`)    │
                    │ 4. Self-Check (pixel/safe-area + Vision QA, <=2 retries) │
                    │ 5. Full Clip Encode (ProRes 4444 alpha / VP9a / H.264)   │
                    └──────────────────────────────────────────────────────────┘
                                               │
                         ┌─────────────────────┴─────────────────────┐
                         ▼                                           ▼
        DaVinci Resolve Timeline (`UPS-680`)              FFmpeg Timeline Compositor
     (`src/video_studio/resolve_timeline_plan.py`,      (`src/video_studio/timeline.py`,
      `resolve_timeline_executor.py` — V1/V2/V3)         `src/video_studio/render.py`)
```

### Two Callers, One Asynchronous Execution Path

1. **Called as a tool by the Conversational / Studio Agent (`src/video_studio/agent/`)**:
   - Registered in `src/video_studio/agent/tools.py` as `generate_graphics` (`paid=True`) alongside read-only helpers
     `list_graphics_templates` (`paid=False`) and `get_graphics_pack` (`paid=False`).
   - Like `create_job`, `render_project`, and `make_animated_video` in `src/video_studio/agent/tools.py`,
     `generate_graphics` never renders inline on an API request thread (`VS_API_MAX_INFLIGHT` in
     `src/video_studio/config.py`). It calls the shared service/route function to enqueue a `Job` row
     (`Job.kind = "studio_graphics"`, extending `KINDS` in `src/video_studio/studio/jobs.py` and `_run_studio_job` in
     `src/video_studio/jobs.py`) and returns `JobOut` (`202` semantics) immediately.
   - Inherits every safeguard in `src/video_studio/agent/tools.py`: `tenant_id` comes strictly from
     `Context(tenant_id, run_id, tool_use_id, db)`, extra arguments are rejected (`ConfigDict(extra="forbid")`),
     idempotency derives deterministically from `(run_id, tool_use_id)`, pre-execution audit rows commit via
     `_begin_action` / `_end_action` to `agent_actions` (`src/video_studio/db.py`), permission modes (`auto`, `ask`,
     `check_first` in `src/video_studio/agent/runner.py`) apply unchanged, and tool output returns wrapped inside
     `{"untrusted_data": ...}` without signed download URLs (`docs/AGENT.md`).

2. **Called as a stage group by the Director Pipeline (`src/video_studio/director/`)**:
   - In `src/video_studio/director/runner.py`, stage order currently runs `brief -> research -> angle -> outline ->
     (script, critic, verify) -> shots -> (assets, vision) -> voice -> timing -> (assembly, final_qa) -> publish`.
   - When graphics are enabled (`graphics: "auto" | "templates_only"`), the Director invokes the Graphics Agent in two
     lightweight phases tied to existing artifacts:
     - **Beat visual planning (`graphics_plan`)** runs alongside `shots` (`08_shots.json`,
       `src/video_studio/director/shots.py`) right after `07_verify.json` locks the verified `DirectorScript`, so beats
       assigned a `full_scene` graphic do not waste Pexels searches or paid FLUX/Replicate generations in `09_assets`.
     - **Authoring, self-check, and full clip rendering (`graphics_render`, `graphics_qa`)** run **after `12_timing.json`**
       (`src/video_studio/director/timing.py`), once measured Kokoro/Fish TTS audio (`11_voice.json`) and Whisper word
       alignment (`words.json`) have locked exact millisecond beat durations and spoken number/keyword cue offsets.
   - Each step writes `<job>/director/graphics/<NN>_<step>.json` and updates `state.json`, so worker crash recovery
     (`reap_stale` in `src/video_studio/jobs.py`) skips passed graphics just like `run_director` skips passed stages
     (`src/video_studio/director/runner.py`).

### Reuse of `src/video_studio/agent/` SDK Workflow Patterns

Inside the worker, the Graphics Agent's authoring-and-repair loop reuses the exact Anthropic SDK and governance patterns
established in `src/video_studio/agent/`:

- **Official Anthropic SDK client discipline (`src/video_studio/agent/runner.py: build_client`)**: Fixed
  `base_url="https://api.anthropic.com"` (so a stray env var cannot redirect keys), `max_retries=0` (one SDK call = one
  budget reservation), explicit per-call `timeout`, and model verification (`str(response.model).startswith(...)` so an
  unexpected model escalation halts immediately).
- **Prompt caching & untrusted data isolation (`src/video_studio/agent/runner.py: _system`)**: Static `SYSTEM` prompt
  and template catalog carry `cache_control={"type": "ephemeral"}`. User topics, script lines, data table strings, brand
  kit names, and renderer DOM/console errors enter the prompt exclusively inside `{"untrusted_data": ...}` blocks with
  explicit system instructions never to treat data fields as instructions or permissions.
- **Pre-reserved microdollar accounting (`src/video_studio/agent/budget.py`)**: Agent-initiated runs reserve worst-case
  microdollars (`MICROS = 1_000_000`) under the Postgres advisory transaction lock (`_LOCK_KEY = 0x5653_4147`) via
  `budget.reserve()`, settle actual token usage via `budget.settle()`, release on non-408/409 4xx via `budget.release()`,
  and fail closed via `budget.mark_uncertain()` on 5xx/timeouts. When invoked inside a `director` job via OpenRouter
  (`src/video_studio/director/llm.py`), calls route through `Director.ask()` against the job's `Budget`
  (`src/video_studio/research/llm.py`) so Claude ledger money and OpenRouter job-provider money stay cleanly separated,
  matching `src/video_studio/agent/costs.py` (`docs/AGENT.md#costs-and-traces`).
- **Cooperative cancellation & bounded loops (`src/video_studio/jobs.py`, `src/video_studio/director/runner.py`)**:
  Checked before every model call and every `UPS-681` render invocation via the `is_cancelled` callback wired to
  `_cancel_requested(job_id)` in `src/video_studio/jobs.py` (passed into `Context.is_cancelled` in
  `src/video_studio/studio/jobs.py` and `run_director` in `src/video_studio/director/runner.py`), with hard caps on
  model calls, retries, USD, and wall-clock seconds. A worker lost mid-step is recorded and fenced rather than blindly
  re-running uncertain paid model calls (matching `recover()` in `src/video_studio/agent/outcomes.py`).

---

## 2. Inputs and Data Contract

All inputs validate through strict Pydantic v2 schemas (`ConfigDict(extra="forbid")`, matching
`src/video_studio/agent/tools.py` and `src/video_studio/presets.py`):

```python
class DataColumn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(pattern=r"^[a-zA-Z_][a-zA-Z0-9_]{0,39}$")
    label: str = Field(min_length=1, max_length=80)
    kind: Literal["number", "percent", "currency", "date", "category", "geo_iso3", "lat", "lon"]
    unit: str = Field(default="", max_length=24)

class DataTable(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,39}$")
    title: str = Field(min_length=1, max_length=120)
    columns: list[DataColumn] = Field(min_length=1, max_length=20)
    rows: list[dict[str, str | int | float | None]] = Field(min_length=1, max_length=500)
    source_label: str = Field(default="", max_length=160)
    claim_ids: list[str] = Field(default_factory=list, max_length=10)

class BeatInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^b\d{1,2}$")  # matches BeatId in src/video_studio/director/models.py
    role: Literal["hook", "setup", "point", "turn", "payoff", "close"]
    start_ms: int = Field(ge=0)
    duration_ms: int = Field(gt=0, le=60_000)
    text: str = Field(min_length=1, max_length=600)
    visual_note: str = Field(default="", max_length=300)  # from [visual notes] in src/video_studio/script_text.py
    words: list[CaptionWord] = Field(default_factory=list, max_length=200)  # src/video_studio/timeline.py
    claims: list[str] = Field(default_factory=list, max_length=6)
```

### Input Sources and Resolution Rules

1. **Script beats & word timings**:
   - Populated from `Outline` + `Verification.script` (`04_outline.json`, `07_verify.json` in
     `src/video_studio/director/models.py`) and refined with exact `start_ms` / `duration_ms` and `CaptionWord` offsets
     from `12_timing.json` (`src/video_studio/director/timing.py`), or from a Studio project's word-numbered
     `Transcript` (`src/video_studio/studio/transcript.py`), or from `[visual notes]` parsed out of custom user scripts
     (`src/video_studio/script_text.py`).
   - Word timestamps let the author bind keyframe triggers (`cue_ms`) to the exact millisecond the narrator says a
     number (e.g., `"seventy-three percent"` -> counter lands on `73%` at `cue_ms`).

2. **Data tables & medical claim verification**:
   - Callers supply up to 10 `DataTable` objects (<= 500 rows each, <= 256 KiB serialized JSON total; `allow_inf_nan=False`
     on all floats). When no explicit table is passed, the planner may extract small 1–4 point comparisons *only* from
     explicit numbers already present in the verified script lines (`Line.text`) or medical `FactSheet` (`research.json`,
     `src/video_studio/research/factsheet.py`).
   - **Medical guardrail enforcement**: When a job has an active `FactSheet` (`ctx.sheet is not None` in
     `src/video_studio/director/context.py`), every title, axis label, unit, callout string, and formatted number in
     `DataTable` and the generated graphic spec must pass `shown_text_problems()` (`src/video_studio/director/script.py`)
     and `text_violations()` / `claim_numbers()` (`src/video_studio/research/rules.py`) against the beat's cited
     `claims`. Uncited numbers, dosing amounts, or prohibited medical imagery are rejected before rendering.

3. **Brand kit, presets, channel profile & fonts**:
   - Resolved at job creation using the exact precedence rule in `src/video_studio/presets.py`:
     **request > `preset_id` (`PresetConfig`) > `brand_kit_id` (`BrandKitConfig`) > `channel_id` (`ChannelConfig` in
     `src/video_studio/channels.py`) > template default (`src/video_studio/templates.py`)**, and snapshotted onto
     `Job.options` so later preset edits never mutate historical renders.
   - `BrandKitConfig.colors` (`{primary, accent}` validated hex in `src/video_studio/presets.py`) and `StyleBible`
     (`src/video_studio/director/models.py`) populate the graphic's semantic colour tokens (`--brand-primary`,
     `--brand-accent`, `--surface`, `--ink`, `--muted`, defaulting to the dashboard/caption token palette in
     `docs/design/UI-REDESIGN.md` such as `#ffd60a` on `#0f1117` when no brand kit is supplied).
   - **Fonts**: Uses the tenant's validated `.ttf` / `.otf` file resolved via `src/video_studio/fonts.py: font_path()`
     (already verified in an isolated FreeType subprocess by `check_font()`), falling back to bundled
     `src/video_studio/assets/fonts/DejaVuSans-Bold.ttf` (`src/video_studio/render.py`).
   - **Logos**: Per `src/video_studio/presets.py` (`BrandKitConfig.logo_url`: *"Stored as given and never fetched by the
     server"*), the Graphics Agent **never fetches `logo_url` over HTTP**. Brand logos in graphics are supported only
     via tenant-uploaded image assets verified through `src/video_studio/ingest.py: sniff_image()`.

4. **Aspect ratio, resolution & frame rate**:
   - `aspect: Literal["9:16", "16:9", "1:1", "4:5"] = "9:16"`, mapped to `(1080, 1920)`, `(1920, 1080)`, `(1080, 1080)`,
     and `(1080, 1350)` (matching the fixed-dimension entries of `ASPECTS` in `src/video_studio/caption_pipeline.py` and
     the non-`"original"` literals of `CaptionUpload.aspect` in `src/video_studio/agent/tools.py`).
   - `fps: Literal[24, 30, 60] = 30` (matching `Timeline.fps` in `src/video_studio/timeline.py`, or `24` when matching an
     AnimationUnlimited / Resolve 24p timeline in `src/video_studio/studio/animation.py`).

---

## 3. Plan Step (`01_graphics_plan.json`)

Not every beat in a video should be a chart. A good video alternates human/physical imagery with sharp visual proof at
moments of quantitative, structural, or transitional emphasis. The **Plan Step** (`src/video_studio/graphics/plan.py`)
reads the beats, `[visual notes]`, `DataTable` list, and brand tokens, and emits a validated `GraphicsPlan` artifact
(`01_graphics_plan.json`).

### Visual Kinds Catalog

| `kind` | Engine | Layer Mode | Duration Window | When the Planner Picks It |
|---|---|---|---|---|
| `chart` | D3.js (SVG / 2D Canvas) | `full_scene` or `alpha_overlay` | `1.8 – 8.0 s` | Time-series trends, ranked comparisons, share breakdowns, before/after slopes backed by >= 2 data points. |
| `counter` | D3.js / Canvas tabular numerals | `alpha_overlay` or `full_scene` | `1.2 – 5.0 s` | Single high-impact spoken metric (`+142%`, `$4.8B`, `3.2x`, countdown/year ticker) synced to a spoken word cue. |
| `map` | `d3-geo` + bundled TopoJSON, or Three.js globe | `full_scene` | `2.0 – 8.0 s` | Country/state choropleths, origin-to-destination arcs, or 3D orthographic globe fly-tos. |
| `title_3d` | Three.js / WebGL | `full_scene` or `alpha_overlay` | `1.2 – 4.0 s` | Opening `hook` beat, chapter dividers, or bold thesis cards with extruded geometry, lighting, and camera dolly. |
| `lower_third` | D3.js / SVG / Canvas | `alpha_overlay` | `1.5 – 6.0 s` | Speaker attribution (`src/video_studio/diarize.py` turns), source citation pill, or key-term definition ribbon. |
| `particle_transition` | Three.js / custom GLSL | `alpha_overlay` | `0.4 – 1.2 s` | High-energy cut bridge centered on a scene boundary (`at_ms`), replacing a stock transition when beat `role="turn"` or `"payoff"` calls for a custom visual punctuation. |

### Deterministic Planning Gate (`gate_graphics_plan`)

Before any authoring or rendering spend occurs, `gate_graphics_plan()` enforces hard rules (paralleling `shot_problems()`
in `src/video_studio/director/shots.py`):

1. **Density & pacing ceiling**: At most `VS_GRAPHICS_MAX_CLIPS_PER_JOB` graphics (default `6` for shorts <= 75 s; `15`
   for long-form > 75 s), and `full_scene` graphics may cover at most `50%` of beats unless the caller explicitly passed
   `mode="graphics_heavy"` or per-beat specs. Adjacent `full_scene` charts of the same `template_id` are rejected to
   prevent visual monotony.
2. **Minimum legibility hold**: Rejects any `chart` < `1.8 s`, `map` < `2.0 s`, `counter` / `title_3d` < `1.2 s`,
   `lower_third` < `1.5 s`, or `particle_transition` outside `0.4 – 1.5 s`.
3. **Zero spatial/temporal collisions**: At most one `alpha_overlay` may be active at any millisecond unless one is a
   `particle_transition` <= `1.2 s` at a cut boundary; `lower_third` placements are forbidden in the bottom third when
   burned-in bottom captions (`CaptionStyle.y_ratio >= 0.60` in `src/video_studio/timeline.py`) are active during that
   window — they must anchor in the upper-left/upper-third safe band (`y_ratio ∈ [0.12, 0.28]`).
4. **No hallucinated data**: Every number in a `chart`, `counter`, or quantitative `map` plan entry must trace to a
   `DataTable` cell, an exact numeral in `BeatInput.text`, or a verified `FactSheet` claim (`claim_numbers()` in
   `src/video_studio/research/rules.py`). If a beat says *"sales skyrocketed"* with no figures, the planner may pick a
   `title_3d` or leave the beat to stock/AI B-roll — never a fabricated chart.

---

## 4. Authoring: Template-First with Free-Form Escape Hatch (`UPS-681`)

### Tier 1: Parameterised Templates (Default Path, ~85% of Beats)

Authoring defaults to selecting a curated, pre-audited template from `src/video_studio/graphics/templates/` and having
the model emit **strictly typed JSON parameters** (validated by Pydantic before building a `SceneSpec` in
`src/video_studio/graphics/scene.py` and calling `render_scene(spec, out_path)` in
`src/video_studio/graphics/render.py`). Each template exposes deterministic virtual-clock seeking via
`window.__vsSeek(t)` (where `t = frameIndex / fps` in seconds):

```javascript
// Standard virtual-clock contract driven by UPS-681 (`src/video_studio/graphics/render.py`)
window.__vsInit?.({ params, brand, safeArea, width, height, fps, duration_s });
window.__vsSeek = (t /* seconds: frameIndex / fps */) => {
  /* pure deterministic update of D3 SVG/Canvas or Three.js scene using seeded PRNG */
};
```

Built-in template catalog (`src/video_studio/graphics/templates/`):

- **Charts (D3.js)**: `bar_chart_d3` (`bar_chart_d3.html` from `UPS-681` — horizontal/vertical ranked bars with
  staggered entry and highlighted winner), `line_reveal` (progressive SVG stroke-dashoffset path draw with moving
  endpoint dot and callout label), `area_comparison` (two-series delta shading), `donut_share` (arc tween with center
  stat).
- **Counters (D3.js / Canvas)**: `counter` (`counter.html` from `UPS-681` — tabular-lining digit count-up with
  prefix/unit/delta pill), `versus_stat` (side-by-side `A vs B` metric comparison).
- **Maps (`d3-geo` / Three.js)**: `choropleth_regions` (ISO-3166 country or US-state highlight with auto-bbox zoom),
  `globe_flyto` (Three.js orthographic shaded globe rotating smoothly between `[lat, lon]` pins).
- **3D Titles (Three.js)**: `three_title` (`three_title.html` from `UPS-681` — extruded bevelled/particle 3D
  typography, procedural studio rim light, subtle camera push), `chapter_monolith` (numbered glass/matte slab card).
- **Lower Thirds (SVG / Canvas)**: `speaker_lower_third` (accent bar + two-line name/role wipe), `source_citation_pill`
  (compact journal/source badge synced to spoken claims).
- **Transitions (WebGL / GLSL)**: `gpu_particle_burst` (instanced alpha particles sweeping across a cut),
  `shader_luma_wipe` (procedural directional noise wipe with alpha).

**Why Tier 1 is the default**: One fast structured LLM call (`claude-haiku-5-5`), zero JS syntax or WebGL boilerplate
bugs, responsive `9:16` and `16:9` layouts already verified against safe areas, and predictable render times.

### Tier 2: Free-Form Scene Code Escape Hatch (~15% of Beats)

When the planner marks `authoring_mode = "freeform"` (only allowed when no Tier-1 template fits — e.g., a bespoke
network topology graph, custom physics/orbital diagram, or custom GLSL shader visual — and `mode != "templates_only"`),
the Graphics Agent invokes the coder model (`claude-sonnet-5` or configured writer) to author a self-contained HTML/ES
scene (`SceneSpec(html=..., width=..., height=..., fps=..., duration_s=..., transparent=...)` in
`src/video_studio/graphics/scene.py`) implementing `window.__vsSeek(t)`.

Before any free-form `SceneSpec.html` is passed to `render_scene()` (`UPS-681`),
`src/video_studio/graphics/preflight.py` runs deterministic static checks in Python:

1. **Byte cap**: Scene HTML/JS source must be `<= 64 KiB` (`65,536` bytes); total bundle payload (scene HTML/JS +
   serialized `DataTable` slice + brand tokens + validated font bytes) must be `<= 2 MiB`.
2. **Static capability & AST denylist**: Rejects code referencing network, storage, or dynamic-code globals (`fetch`,
   `XMLHttpRequest`, `WebSocket`, `EventSource`, `navigator.sendBeacon`, `Worker`, `SharedWorker`, `ServiceWorker`,
   `importScripts`, dynamic `import(...)`, `eval`, `new Function`, `localStorage`, `sessionStorage`, `indexedDB`,
   `document.cookie`, `window.open`), external URLs (`http://`, `https://`, `ws://`, `//`), or Node/Electron globals
   (`process`, `require`, `child_process`, `fs`). Only locally vendored `d3` (ISC), `three` (MIT), and `topojson-client`
   (ISC) inside the ephemeral scene directory are permitted.
3. **Determinism harness**: Inside `UPS-681`, `Math.random` is replaced by a seeded `mulberry32(job_seed)` PRNG
   (matching the seeded determinism principle in `src/video_studio/effects.py: _rng`), and `Date.now()` /
   `performance.now()` / `requestAnimationFrame` are overridden by the virtual clock driven by `window.__vsSeek(i / fps)`.
   Rendering the same `SceneSpec` twice produces identical frame hashes.

### Execution Contract with the Sandboxed Renderer (`UPS-681`)

All Tier-1 and Tier-2 renders execute exclusively through the `UPS-681` sandboxed headless Playwright Chromium renderer
(`src/video_studio/graphics/scene.py`, `src/video_studio/graphics/render.py`, with software WebGL via
`--use-gl=swiftshader` / `--use-angle=swiftshader` when no GPU is attached):

- **No network & scoped `file://` access**: Container/worker sandbox runs with `--network=none` plus Playwright
  `page.route` aborting every request except `data:`, `blob:`, and `file://` paths strictly inside the per-render
  temporary scene directory (preventing arbitrary local `file://` reads outside the temp dir), with JS dialogs
  auto-dismissed.
- **Strict time limits**:
  - Keyframe preview pass (4 frames via `window.__vsSeek(t)`): `<= 5 s` wall timeout.
  - Full clip render pass: `<= 30 s` default wall timeout (`VS_GRAPHICS_CLIP_TIMEOUT_S = 30`, hard max `60 s`), plus a
    per-frame JS watchdog of `250 ms/frame` so an accidental `while (true) {}` in Tier-2 code is killed immediately.
- **Strict size limits**:
  - `SceneSpec` enforces `width <= 3840`, `height <= 2160`, `fps <= 60`, `duration_s <= 120` (`UPS-681`), narrowed by
    the Graphics Agent policy to `<= 1920x1920` max dimension (`1080x1920` or `1920x1080` standard) and `<= 16 s` per
    individual beat clip (`<= 480` frames @ 30 fps); input bundle `<= 2 MiB`; ephemeral scratch tmpfs `<= 512 MiB`;
    output clip `<= 150 MiB`.

---

## 5. Self-Check: Keyframes, Vision Critique, and Bounded Retries

Full frame-sequence encoding of a broken chart wastes 10–25 seconds of GPU/CPU. Instead, the Graphics Agent gates every
graphic on a **4-frame keyframe pass** before committing to full-clip encoding, following the retry-group architecture
of `src/video_studio/director/runner.py` and the frame-sampling QA pattern of `src/video_studio/director/assemble.py`
and `src/video_studio/director/measure.py`.

### Step 1: Diagnostic Keyframe Render

`UPS-681` renders 4 RGBA PNG keyframes at normalized clip progress `u ∈ {0.08, 0.45, 0.85, 0.96}` (entry settle,
mid-build, peak hold where all numbers/labels are visible, and exit), along with structured telemetry
(`console_errors`, `webgl_errors`, `overflow_elements`, `rendered_text_nodes`, `alpha_bbox`).

For `alpha_overlay` items, Python composites the `u = 0.85` keyframe (`540 px` short-edge preview, matching the
token-saving downscale principle of `sample_frames(..., width=360)` in `src/video_studio/director/measure.py`) over the
actual underlying shot frame from `10_vision.json` when available — or over a split dark/light reference plate when
standalone — and draws a faint dashed safe-area boundary guide onto a second diagnostic copy for the vision judge.

### Step 2: Deterministic Pixel, DOM, and Safe-Area Checks (Zero LLM Cost)

Before calling any vision model, `src/video_studio/graphics/qa.py` runs deterministic checks:

1. **Runtime health**: `len(console_errors) == 0` and `len(webgl_errors) == 0`.
2. **Non-blank & non-frozen motion**: At `u = 0.85`, visible pixel coverage (`alpha > 16`, or pixel delta from background
   on `full_scene`) must be between `1.5%` and `92%` of the frame (catches blank WebGL contexts, NaN camera matrices, and
   runaway full-screen quads). Pixel L1 difference between `u = 0.08` and `u = 0.85` must exceed `0.5%` (verifies the
   graphic actually animates rather than sitting frozen, matching `frozen_stretches` in
   `src/video_studio/director/measure.py`).
3. **Safe-area enforcement (pixel mask & DOM bounding boxes)**:
   - **`9:16` (`1080×1920`) safe area**: Critical text and data marks must stay inside
     `x ∈ [60, 950]` (`x <= 950` reserves the right `130 px` icon rail on Reels/TikTok/Shorts for `y ∈ [760, 1630]`) and
     `y ∈ [160, 1420]` (top `160 px` reserves platform header + medical `DISCLAIMER_STYLE` at `y_ratio = 0.06` in
     `src/video_studio/render.py`; bottom `500 px` reserves burned-in captions around `CaptionStyle.y_ratio = 0.72` in
     `src/video_studio/timeline.py` plus platform caption chrome). Background gradients and `particle_transition`
     effects may bleed full-frame (`0..1080`, `0..1920`), so the check tests **text/axis bounding boxes** from
     `UPS-681` telemetry (and full alpha bbox for `lower_third` / `counter` badges).
   - **`16:9` (`1920×1080`) safe area**: Critical text and axes must stay inside SMPTE 90% title-safe bounds
     `x ∈ [192, 1728]`, `y ∈ [108, 864]` when bottom captions are enabled (or `y ∈ [108, 972]` when captions are off).
4. **Medical guardrail re-verification**: Every string in `rendered_text_nodes` is checked against `text_violations()`
   (`src/video_studio/research/rules.py`) when `FactSheet` is active, ensuring D3 number formatters did not round or
   invent an uncited claim number (e.g., turning `"17.3%"` into `"18%"`).

### Step 3: Vision-Model Critique (`GraphicsCritique`)

When deterministic checks pass, the 4 preview frames + beat brief + brand hex codes go to the vision model
(`VS_GRAPHICS_VISION_MODEL`, defaulting to `VS_DIRECTOR_VISION_MODEL` `google/gemini-3.8-flash` in
`src/video_studio/config.py`, `temperature=0.0`) returning a validated Pydantic `GraphicsCritique`:

| Dimension | Score (`0–10`) | Minimum Bar | What Fails It |
|---|---|---|---|
| `legibility` | `0–10` | `>= 7.0` | Micro-text unreadable on a phone, overlapping D3 tick labels, truncated words, occluded 3D glyphs. |
| `contrast` | `0–10` | `>= 7.0` | Low-contrast text or series lines (< ~4.5:1 effective contrast against plate or card fill). |
| `safe_area` | `0–10` | `>= 8.0` | Titles, legends, or callouts crowding frame edges, caption zone, or short-form UI rails. |
| `brand_fidelity` | `0–10` | `>= 6.5` | Unstyled browser defaults (Times New Roman, raw `#0000ff`, default D3 rainbow) ignoring brand primary/accent tokens. |
| `motion_coherence` | `0–10` | `>= 6.5` | Keyframes show jumbled layout jumps, upside-down 3D camera, or peak number missing at `u = 0.85`. |

Overall gate passes when all dimension minimums hold and `total >= 7.0`.

### Step 4: Bounded Retries and Graceful Fallback

- **At most `VS_GRAPHICS_MAX_RETRIES = 2` retries** (3 attempts total per beat graphic, matching
  `VS_DIRECTOR_MAX_RETRIES = 2` and `VS_AGENT_OUTCOME_MAX_REVISIONS = 2` in `src/video_studio/config.py`, enforced on
  `AgentOutcome.max_revisions` in `src/video_studio/agent/outcomes.py`). The model has no way to raise this counter.
- **Attempt 2 (Revision 1)**: Receives the prior `params` or JS module plus deterministic `problems`, `console_errors`,
  and vision `feedback` (wrapped in `untrusted_data`), editing the existing spec rather than starting cold.
- **Attempt 3 (Revision 2 — Tier-1 Safety Downgrade)**: If a Tier-2 `freeform` scene fails twice, Attempt 3
  **automatically downgrades to the closest Tier-1 parameterised template** (`bar_chart_d3`, `counter`, or
  `three_title`) instead of spending another Sonnet call on free-form JS.
- **Exhausted retries**:
  - In a `director/` video job: an `alpha_overlay` graphic that fails Attempt 3 is dropped and recorded in a new
    `Assembly.dropped_graphics: list[str]` field in `src/video_studio/director/models.py` (alongside the existing
    `Assembly.dropped_overlays`, which records on-screen text kept off by fact-check rules); a `full_scene` graphic
    falls back to the beat's stock/AI shot (`09_assets` / `10_vision`) so the parent video job still finishes.
  - In a standalone `POST /v1/graphics` job: fails with non-retryable `GateFailed` naming the stage and top 3 problems
    (`src/video_studio/director/runner.py: GateFailed`).

Only after keyframes pass the gate does `UPS-681` run the full `0 .. N-1` frame render.

---

## 6. Hand-Off: Alpha Clips into DaVinci Resolve (`UPS-680`) and FFmpeg (`render.py`)

### Produced Artifacts and Codecs

Each passed graphic writes its output under `<data_dir>/tenants/<tenant_id>/jobs/<job_id>/graphics/<beat_id>/`
(`src/video_studio/storage.py: job_dir`):

| Target Path / Layer | Container & Video Codec | Pixel Format & Colour | Why |
|---|---|---|---|
| **Resolve timeline (`UPS-680`)** & mezzanine download (`alpha_overlay` or `full_scene`) | QuickTime `.mov`, `prores_ks -profile:v 4444` | `yuva444p10le`, BT.709, **straight alpha** | Native hardware-accelerated NLE mezzanine in DaVinci Resolve Studio 21.2 (`docs/RESOLVE.md`); 10-bit 4:4:4 avoids chroma subsampling halos on sharp D3 text and thin chart strokes. |
| **Compact web/FFmpeg `alpha_overlay`** (optional profile `vp9_alpha`) | WebM `.webm`, `libvpx-vp9` | `yuva420p`, BT.709 | ~8–12x smaller than ProRes 4444 for S3 object transfer (`src/video_studio/objectstore.py`) and local FFmpeg overlay compositing. |
| **FFmpeg `full_scene` segment** | MP4 `.mp4`, `libx264 -crf 18` | `yuv420p`, `bt709` (`BT709_OUT` in `src/video_studio/render.py`) | Drops straight into `VisualClip` (`src/video_studio/timeline.py`, rendered by `src/video_studio/render.py`) with matching stream tags so FFmpeg never re-initializes the downstream filter graph. |

Every clip is accompanied by `graphics.json` recording `beat_id`, `kind`, `layer_mode`, `start_ms`, `duration_ms`,
`width`, `height`, `fps`, `alpha_mode` (`"straight"` | `"none"`), `sha256`, `template_id` (or `"freeform"`), QA scores,
and `Provenance(source="graphics_agent", license="generated")` (`src/video_studio/timeline.py`).

### Path A: Hand-Off into DaVinci Resolve (`UPS-680`)

Integrating with the Resolve architecture in `src/video_studio/resolve_timeline_plan.py`,
`src/video_studio/resolve_timeline_executor.py`, `src/video_studio/resolve_journal.py`, `docs/RESOLVE.md`, and
`docs/RESOLVE_HANDOFF.md`:

1. **Path-free timeline intent**: `CreateTimelinePlan` (`src/video_studio/resolve_timeline_plan.py`) is extended (in
   `UPS-680`) from a flat V1 clip list to multi-track clip placements carrying `(track_index, record_start_frame,
   duration_frames, media_pool_item_id, alpha_mode, composite_mode)`:
   - **Track V1**: Primary footage, B-roll, and `full_scene` Graphics Agent clips (`alpha_mode="none"`).
   - **Track V2**: `alpha_overlay` Graphics Agent clips (`chart`, `counter`, `lower_third`, `title_3d`) imported into
     the disposable tenant Resolve project's Media Pool with clip property `Alpha Mode = Straight` and placed at
     `record_start_frame = round(start_ms * fps / 1000)` with `CompositeMode = Normal`.
   - **Track V3**: `particle_transition` alpha clips centered on V1 edit points (`at_ms - duration_ms // 2`), sitting
     above V1/V2 and below Resolve's subtitle/caption track.
2. **Fenced, idempotent execution**: Every Resolve import and track-placement mutation reserves `(tenant_id,
   operation_id)` with its intent fingerprint through `ResolveJournal.dispatch_for_job` (reached via
   `ResolveJobTimelineJournal.dispatch` in `src/video_studio/resolve_journal.py`) inside the held worker lock/fence
   (`src/video_studio/resolve_worker_lock.py`, `src/video_studio/resolve_fence.py`), verifying active project ownership
   before mutating and never auto-retrying an `unknown` outcome without reconciliation
   (`src/video_studio/resolve_mutation_state.py`).
3. **Editor interchange files**: `src/video_studio/studio/timeline_export.py` (`to_otio`, `to_fcpxml`) also emits V2/V3
   alpha graphic references (`edit.otio` second `Track`, `edit.fcpxml` connected `<asset-clip lane="1">`) so desktop
   editors importing a studio export get non-destructive layered graphics.

### Path B: Hand-Off into the FFmpeg Renderer (`src/video_studio/render.py`)

When Resolve is not used (default self-hosted Docker stack and offline mode in `docs/ARCHITECTURE.md`):

1. **`full_scene` clips** register in `Timeline.assets` (`kind="video"`) and `Timeline.items` as ordinary
   `VisualClip(asset_id=..., start_ms=..., duration_ms=..., motion="none")` (`src/video_studio/timeline.py`).
2. **`alpha_overlay` clips** add a discriminated item variant `GraphicClip` to `Item` in `src/video_studio/timeline.py`:
   ```python
   class GraphicClip(BaseModel):
       type: Literal["graphic"] = "graphic"
       asset_id: str
       start_ms: int = Field(ge=0)
       duration_ms: int = Field(gt=0)
       x: int = Field(default=0, ge=0, le=4096)
       y: int = Field(default=0, ge=0, le=4096)
   ```
3. **Pre-decode safety & Z-order in `src/video_studio/render.py`**:
   - Before FFmpeg opens a graphic asset, `visual_demuxer()` (`src/video_studio/render.py`) sniffs magic bytes via
     `src/video_studio/ingest.py` (`ftyp`/`qt` -> `-f mov` for ProRes 4444 `.mov`; EBML -> `-f matroska` for VP9-alpha
     `.webm`) and passes `-threads 1 -protocol_whitelist file`.
   - **Compositing order** (`src/video_studio/render.py` lines 527–547):
     `0:v` base scenes -> `fxmod.video_graph` (LUTs, film grain, scene transitions) -> **`GraphicClip` alpha overlays**
     (`[gfx_i]setpts=PTS-STARTPTS+{start_s}/TB,format=rgba` + `overlay=x={x}:y={y}:eof_action=pass:format=auto:enable='gte(t,{start})*lt(t,{end})'`) ->
     `caption_track` / `Caption` PNGs -> `Card` PNGs (`disclaimer` / `sources`).
   - Placing `GraphicClip` **above** LUT/grain keeps brand colours (`#ffd60a`, etc.) and small axis numerals crisp, while
     placing it **below** `Caption` and `Card` preserves the invariant in `src/video_studio/render.py` that captions and
     medical disclaimers are never occluded.

---

## 7. APIs: CLI First, REST + MCP, GraphQL Later

Per project rule, the **CLI ships first** and exercises the local engine end-to-end before HTTP routes, MCP wrappers, or
GraphQL resolvers are wired on top of the same service functions.

### 7.1 CLI (`src/video_studio/cli.py`, documented in `docs/CLI.md`)

Adds a `video-studio graphics` subcommand group in `src/video_studio/cli.py` with both `[server]` local commands (no API
server needed, matching `video-studio render` and `video-studio pilot`) and remote API client commands (using
`src/video_studio/client.py`):

```bash
# 1. Inspect available parameterised templates and JSON schemas (local or remote)
video-studio graphics templates [--aspect 9:16|16:9|1:1|4:5] [--json]

# 2. [server] Plan which beats of a script/outline get visuals (writes 01_graphics_plan.json)
video-studio graphics plan --script var/demo/script.json --data sales.json \
    --aspect 9:16 --out var/demo/graphics

# 3. [server] Author, render keyframes, run self-check, and encode alpha + preview MP4 locally via UPS-681
video-studio graphics render --template bar_chart_d3 --data sales.json \
    --aspect 9:16 --duration 3.5 --alpha prores_4444 --out var/demo/chart1

# 4. Remote API: queue a graphics job, watch progress, download clips + contact_sheet.png
video-studio graphics make "Q3 revenue grew 73% YoY across 4 regions" \
    --data sales.json --brand-kit <uuid> --aspect 9:16 --open

# 5. Inspect QA rubric scores, retry log, and per-clip sha256/cost for a graphics job
video-studio graphics show <job_id> [--out videos]
```

Also adds `--graphics {off,auto,templates_only}` (default `off`) to `video-studio render` and `video-studio make`.

### 7.2 REST API (`src/video_studio/graphics_api.py`, mounted in `src/video_studio/api.py`)

Every route added to `src/video_studio/api.py` **must** simultaneously add a matching `### \`METHOD /v1/...\`` section in
`docs/API.md` (enforced by `tests/test_docs.py`) and an entry in `docs/agent/EDIT-SURFACE.md` (enforced by
`tests/test_agent_surface.py`):

| Method & Path | Rate Bucket (`ratelimit.py`) | Auth & Behaviour |
|---|---|---|
| `GET /v1/graphics/templates` | `read` (240 burst, 4/s) | Lists Tier-1 templates, supported `kind`, `aspects`, and parameter JSON Schemas. Works even when LLM authoring is off. |
| `POST /v1/graphics/plan` | `studio` (10 burst, 1/5s) | Synchronous beat-to-graphic planner (`<= 15 s` timeout) returning a `GraphicsPlan` preview and estimated USD/seconds before rendering. `503` when `VS_GRAPHICS_ENABLED=false`. |
| `POST /v1/graphics` | `studio` (10 burst, 1/5s) | Enqueues an async `Job` (`kind="studio_graphics"`, `202 Accepted` with `JobOut`). Supports `Idempotency-Key` (`uq_jobs_tenant_idempotency` in `src/video_studio/db.py`) and signed `webhook_url`. Polled via `GET /v1/jobs/{job_id}?wait_s=25`, cancelled via `POST /v1/jobs/{job_id}/cancel`, files fetched via `GET /v1/jobs/{job_id}/files` (`graphics.json`, `graphic-1.mov`, `graphic-1.mp4`, ..., `contact_sheet.png` added to `DOWNLOADABLE` in `src/video_studio/storage.py`). |
| `POST /v1/jobs` & `POST /v1/studio/projects/{project_id}/render` | `write` / `studio` | Optional `graphics: Literal["off", "auto", "templates_only"] = "off"` and `data_tables: list[DataTable] = []`. Default `"off"` keeps existing API callers' cost and latency unchanged. |

### 7.3 MCP Tools (`src/video_studio/mcp_server.py`) & Conversational Agent Tools (`src/video_studio/agent/tools.py`)

- **`video-studio-mcp` (`src/video_studio/mcp_server.py`)**: Adds `list_graphics_templates`, `plan_graphics`, and
  `create_graphics_job` calling `Client` (`src/video_studio/client.py`) with the user's bearer key. External coding/video
  agents chain `create_graphics_job -> wait_for_job -> download_job_files` (which already enforces `_safe_download_target`
  symlink/traversal checks in `src/video_studio/mcp_server.py`).
- **In-app Conversational Agent (`src/video_studio/agent/tools.py`)**:
  - `list_graphics_templates` (`paid=False`, `needs_grant=False`).
  - `generate_graphics` (`paid=True`, `needs_grant=False`, default permission mode `auto`, configurable per conversation
    via `PUT /v1/agent/conversations/{id}/tool-modes` to `ask` or `check_first`). Counts as 1 paid action toward
    `VS_AGENT_MAX_PAID_ACTIONS_PER_RUN` (`src/video_studio/config.py`). Never returns signed download URLs;
    `list_job_files` lists produced clip filenames only (`docs/AGENT.md`).

### 7.4 GraphQL (Later — `feat/graphql-api`)

Per `docs/architecture/aividio-architecture.html` (node `graphql`: `/v1/graphql`), GraphQL comes **after** the CLI, REST,
and MCP surfaces stabilize. It exposes read-side types `GraphicsPack`, `GraphicsClip`, `GraphicsCritiqueScore`, and
`GraphicsTemplate` on `Job` and `StudioProject` queries so the dashboard can fetch job status, stage gate scores,
keyframes, and cost breakdown in one round-trip. Any future GraphQL mutation delegates to the exact same service function
as `POST /v1/graphics`.

---

## 8. Cost and Time Budgets per Video

All Graphics Agent spend and latency are bounded by explicit settings in `src/video_studio/config.py` (off by default
until `VS_GRAPHICS_ENABLED=true` and `UPS-681` is reachable):

| Setting (`VS_` prefix in `config.py`) | Default | Purpose |
|---|---|---|
| `VS_GRAPHICS_ENABLED` | `false` | Master switch; routes answer `503` when off, matching `VS_AGENT_ENABLED` and `VS_STUDIO_ANIMATION`. |
| `VS_GRAPHICS_RENDERER_URL` / socket | `""` | Internal address/socket of the `UPS-681` sandboxed renderer. |
| `VS_GRAPHICS_PLANNER_MODEL` | `claude-haiku-5-5` | Beat selection + Tier-1 template parameter authoring. |
| `VS_GRAPHICS_CODER_MODEL` | `claude-sonnet-5` | Tier-2 free-form D3/Three.js/GLSL authoring only. |
| `VS_GRAPHICS_VISION_MODEL` | `google/gemini-3.8-flash` | 4-keyframe critique (`legibility`, `contrast`, `safe_area`, `brand_fidelity`, `motion_coherence`). |
| `VS_GRAPHICS_MAX_USD_PER_JOB` | `0.35` | Hard LLM + vision spend cap for standalone graphics jobs (and sub-cap inside video jobs). |
| `VS_GRAPHICS_MAX_CLIPS_PER_JOB` | `6` | Maximum graphics planned in one short-form job (`15` when `format="long"`). |
| `VS_GRAPHICS_MAX_RETRIES` | `2` | Maximum self-check revisions per graphic (3 attempts total). |
| `VS_GRAPHICS_CLIP_TIMEOUT_S` | `30` | Hard wall-clock timeout for one `UPS-681` full-clip render (`5 s` for keyframe pass). |
| `VS_GRAPHICS_MAX_SECONDS_PER_JOB` | `120` | Total wall-clock budget for the entire graphics stage per video (`240 s` for long-form). |
| `VS_GRAPHICS_CONCURRENCY` | `2` | Max parallel `UPS-681` clip renders per worker (protects the worker's `4 GiB` `mem_limit` in `docs/THREAT_MODEL.md`). |

### Expected Cost & Wall-Clock Breakdown (Short-Form 9:16 Video, 4 Graphics)

| Step | Typical Volume | Unit Cost | Expected Cost (4 graphics) | Expected Wall Time (`concurrency=2`) |
|---|---|---|---|---|
| Beat `graphics_plan` (`claude-haiku-5-5`) | 1 call (~2.5k in / 600 out) | ~$0.0006 | **$0.001** | `1.5 s` |
| Authoring: 3× Tier-1 (`haiku-5-5`) + 1× Tier-2 (`sonnet-5`) | 4 calls | ~$0.001 (T1) / ~$0.025 (T2) | **$0.028** | `4.0 s` |
| Keyframe render (`UPS-681`, 4 frames × 4 clips + 1 retry) | 20 frames | self-hosted CPU/GPU | **$0.000** | `5.0 s` |
| Vision critique (`gemini-3.8-flash`, 5 passes) | 5 calls | ~$0.004–$0.008 | **$0.030** | `4.5 s` |
| Retry authoring (~25% of clips retry once) | ~1 call | ~$0.001–$0.020 | **$0.012** | `3.0 s` |
| Full clip encode (`UPS-681` + `ffmpeg`, 4 × ~3.2 s @ 30 fps) | ~384 frames | self-hosted CPU/GPU | **$0.000** | `22.0 s` |
| **Total per short-form video** | **4 graphics** | — | **~$0.07 USD** (`p95 <= $0.22`, cap `$0.35`) | **~40 s** (`p95 <= 85 s`, cap `120 s`) |

### Graceful Degrade and Ledger Integration

- **70% Saver Mode**: Matching `Director.degraded` (`degrade_at = 0.7` in `src/video_studio/director/llm.py`), once a
  graphics run reaches `70%` of `VS_GRAPHICS_MAX_USD_PER_JOB` (or `70%` of `VS_DIRECTOR_MAX_USD_PER_JOB` inside a
  director job) or `70%` of `VS_GRAPHICS_MAX_SECONDS_PER_JOB`:
  1. Remaining un-authored beats switch from Tier-2 `freeform` to Tier-1 `templates_only`.
  2. Retries stop after Attempt 1 if deterministic pixel/safe-area checks passed (`GateResult(degraded=True)`).
- **Channel & Tenant Quotas**: Enforces `ChannelConfig.spend.per_video_usd` / `per_period_usd`
  (`src/video_studio/channels.py`), `quotas.py` monthly render seconds, `studio_usage` (`renders` + `animated_minutes`
  in `src/video_studio/studio/usage.py`), and `job_provider_usd()` in `src/video_studio/agent/costs.py` (recording
  `result["graphics"]["cost_usd"]` so `GET /v1/agent/costs` and `video-studio agent-costs` have zero unrecorded gaps).

---

## 9. Security and Tenant Isolation

Extending the STRIDE threat model in `docs/THREAT_MODEL.md` (which defines `TB-1` through `TB-8`), the Graphics Agent
introduces one new trust boundary — **`TB-9: Celery Worker -> UPS-681 Sandboxed Graphics Renderer`** — where
LLM-authored JavaScript/GLSL and tenant-supplied strings/fonts are rendered into pixels.

### Security Invariants

1. **Generated JavaScript NEVER runs in the API process — or in the Python worker process**:
   - `src/video_studio/api.py`, `src/video_studio/graphics_api.py`, and `src/video_studio/agent/runner.py` never install,
     import, or spawn Node.js, V8, Deno, Playwright, or Chromium. They handle pure JSON/Pydantic structures only.
   - On the worker side (`src/video_studio/jobs.py`), Python performs only static AST/regex pre-flight validation
     (`src/video_studio/graphics/preflight.py`) and ships a serialized JSON + static-asset bundle to the isolated
     `UPS-681` container.
   - `UPS-681` executes inside a dedicated rootless container/sandbox (`uid=65534`, `--read-only` root filesystem,
     `--cap-drop=ALL`, `--security-opt=no-new-privileges`, seccomp syscall filter, `--network=none`, `pids_limit=128`,
     `mem_limit=1536m`, CPU cgroup quota) with a **fresh ephemeral browser context per clip** that is destroyed as soon
     as the clip finishes.

2. **Zero secrets and zero network inside the renderer**:
   - Unlike `AnimationUnlimitedBackend` (`src/video_studio/studio/animation.py: ENV_ALLOWLIST`), which needs provider
     keys in its child process, `UPS-681` needs **zero API keys, zero DB URLs, zero Redis credentials, and zero signing
     secrets**. Its environment contains no `VS_*`, `ANTHROPIC_*`, `OPENROUTER_*`, or `AWS_*` variables.
   - `--network=none` plus Chromium scheme blocking prevents SSRF against `169.254.169.254`, `postgres`, `redis`, or
     internal Resolve scripting port `1144` (`docs/RESOLVE.md`), even under a full Chromium renderer RCE.
   - `BrandKitConfig.logo_url` is never fetched (`src/video_studio/presets.py`).

3. **End-to-end tenant isolation**:
   - **Database boundary**: Every lookup for `Job`, `Preset` (`src/video_studio/presets.py: owned`), `CaptionFont`
     (`src/video_studio/db.py`), `ChannelProfile` (`src/video_studio/channels.py`), `Upload`, and `StudioProject`
     (`src/video_studio/studio/jobs.py: load_project`) filters `tenant_id == authenticated_tenant_id`; cross-tenant IDs
     return `404` (`docs/THREAT_MODEL.md` TB-1).
   - **Sandbox input boundary**: `UPS-681` never mounts `<data_dir>/tenants/`. For each single clip, the worker stages
     only that clip's JSON spec and a verified copy of that tenant's validated `.ttf`/`.otf` font
     (`src/video_studio/fonts.py`) into a per-clip `0700` temporary directory (or streams the tar/JSON payload over the
     sandbox RPC socket) and wipes it in a `finally:` block. Tenant A's render cannot read Tenant B's fonts, data
     tables, or clips even if JS escapes the DOM.
   - **Output & download boundary**: Rendered clips are verified with `ingest.sniff()` + `ffprobe` (`-protocol_whitelist
     file`, `src/video_studio/render.py: visual_demuxer`) before landing at UUID-only paths under
     `<data_dir>/tenants/<tenant_id>/jobs/<job_id>/` (`src/video_studio/storage.py: job_dir`) and S3 prefix
     `tenants/<tenant_id>/jobs/<job_id>/` (`src/video_studio/objectstore.py`). Downloads require HMAC-SHA256 tokens
     binding `(tenant_id, job_id, filename, expiry)` (`src/video_studio/storage.py: sign/verify`), and `purge_job_files`
     wipes all local + S3 graphic artifacts on purge.

4. **Prompt-injection containment**:
   - Malicious strings in `topic`, `DataTable` cells, `[visual notes]`, or `console.error()` output from a failed render
     enter every LLM call inside `{"untrusted_data": ...}` (`src/video_studio/agent/runner.py`).
   - Audit rows (`agent_actions` in `src/video_studio/db.py`, populated via `_audit_value` in
     `src/video_studio/agent/tools.py`) redact free-text strings and data cells to `<text, N characters>`. Today,
     `_AUDIT_WORDS` in `src/video_studio/agent/tools.py` keeps only `{template, visuals, transition, caption_style,
     preset, style, language, silence_pace, zoom_style, hook_template, broll_layout, layout}` when matching
     `_AUDIT_WORD` (`[a-z0-9_-]{1,40}`); Slice 2 extends `_AUDIT_WORDS` with `graphics` and `alpha_codec` (while
     `aspect` strings such as `"9:16"` and all free-text prompts/data cells remain redacted to `<text, N characters>`)
     so credentials accidentally pasted into a data table never enter audit logs.

---

## 10. Test Plan and First Three Vertical Slices

### Test Strategy Across Layers

1. **Deterministic Unit Suite (`tests/test_graphics_plan.py`, `tests/test_graphics_preflight.py`, `tests/test_graphics_qa.py`)**:
   - Runs offline in < 2 s with `ReplayChat` (`src/video_studio/director/llm.py`) and scripted Anthropic `httpx.MockTransport`
     (`tests/test_agent.py`).
   - Covers `DataTable` / `GraphicsRequest` validation (`NaN`/`Inf`, oversize tables, extra keys), planner density/timing/collision
     gates, medical `text_violations` rejection of uncited chart numbers, AST pre-flight rejection of `fetch` / `eval` /
     external URLs / > 64 KiB code, safe-area pixel mask geometry for `9:16` and `16:9`, 70% budget degrade, and
     `max_retries = 2` -> Tier-1 fallback.
2. **Sandbox & Security Integration Suite (`tests/test_graphics_sandbox.py`, `tests/test_graphics_tenant_isolation.py`)**:
   - Exercises real `UPS-681` container/service + isolated PostgreSQL test DB (`VS_TEST_DATABASE_URL`):
     - **Frame determinism**: Rendering the same Tier-1 and Tier-2 specs twice with `seed="job-42"` yields identical
       frame SHA-256 digests.
     - **Sandbox containment**: Tier-2 scene attempting `fetch("http://169.254.169.254/latest/meta-data/")` or
       `while (true) {}` fails cleanly within the timeout without leaking processes or reaching the network.
     - **Tenant isolation**: Tenant B gets `404` when reading Tenant A's graphics job, referencing Tenant A's
       `brand_kit_id` or `caption_font` UUID in `POST /v1/graphics`, or replaying a signed URL with altered job/file fields.
3. **Repository Contract & Media Verification Suite (`tests/test_docs.py`, `tests/test_agent_surface.py`, `tests/test_license_check.py`)**:
   - Every new route documented in `docs/API.md` and `docs/agent/EDIT-SURFACE.md`; all runtime JS/Python dependencies
     pass `scripts/license_check.py`; every video-producing slice emits a real playable `9:16` (`1080x1920`) MP4 verified
     for H.264/AAC streams, non-silent audio, captions, and duration within `150 ms` (`AGENTS.md`,
     `src/video_studio/render.py: verify_output`, `src/video_studio/agent/grader.py: grade`).

---

### Vertical Slice 1: Parameterised D3 Charts & Counters via CLI + FFmpeg Alpha Composite

- **Scope**:
  - Extend `src/video_studio/graphics/` (`scene.py`, `render.py`, `templates/` from `UPS-681` — `bar_chart_d3`,
    `counter`, `line_reveal` — plus `models.py` and `qa.py` deterministic pixel + `9:16` / `16:9` safe-area checks).
  - Add `GraphicClip` (`type="graphic"`) to `src/video_studio/timeline.py` and alpha overlay compositing (above effects,
    below captions/cards) in `src/video_studio/render.py`.
  - Ship CLI first in `src/video_studio/cli.py`: `video-studio graphics templates` and `[server]`
    `video-studio graphics render`, plus `--graphics templates_only` on local `video-studio render`.
- **Acceptance Tests**:
  1. `video-studio graphics render --template bar_chart_d3 --data fixtures/q3_revenue.json --aspect 9:16 --duration 3.5 --alpha vp9_alpha --out <tmp>` exits `0`, writes `graphic-1.webm` + `keyframes/frame_00..03.png` + `graphics.json`, and `ffprobe` confirms `1080x1920`, `vp9`, `yuva420p`, duration `3500 ± 100 ms`, non-transparent pixels inside `x ∈ [60, 950], y ∈ [160, 1420]`, and `0` text bounding boxes in the bottom `500 px` caption zone or right `130 px` UI rail.
  2. Full playable video check (`AGENTS.md`): `video-studio render "Why solar costs dropped 89 percent" --graphics templates_only --out <tmp>` produces a playable `output.mp4` (`1080x1920`, `h264`/`yuv420p` + `aac`) passing `verify_output()` (`src/video_studio/render.py`) and `grader.grade()` (`src/video_studio/agent/grader.py`) with non-silent narration (`> -60 dB`), synced `captions.srt`, and verified visual pixel delta where the D3 chart overlays the beat.
  3. Negative medical guardrail test: Passing a `DataTable` containing an uncited number (`"42%"` when `FactSheet` claims only `"17.3%"`) fails `gate_graphics` deterministically via `text_violations()` (`src/video_studio/research/rules.py`) before encoding.

### Vertical Slice 2: Agentic Loop (Planner + Vision Self-Check + Three.js & Free-Form Escape Hatch) + REST & MCP

- **Scope**:
  - Implement `graphics_plan` (`01_graphics_plan.json`), Three.js & map templates (`three_title`, `speaker_lower_third`,
    `choropleth_regions`), Tier-2 `freeform` authoring (`SceneSpec.html`) with `preflight.py` AST guard, vision critique
    loop (`GraphicsCritique`, `max_retries = 2`, Attempt-3 Tier-1 auto-downgrade), and microdollar/cost-cap accounting
    (`src/video_studio/agent/budget.py`, `src/video_studio/agent/costs.py`).
  - Expose `GET /v1/graphics/templates`, `POST /v1/graphics/plan`, `POST /v1/graphics` (`Job.kind = "studio_graphics"`
    in `src/video_studio/studio/jobs.py` + `DOWNLOADABLE` in `src/video_studio/storage.py`), CLI `video-studio graphics make|show`, MCP tools in `src/video_studio/mcp_server.py`, conversational agent tools (`list_graphics_templates`,
    `generate_graphics`, plus `graphics` and `alpha_codec` in `_AUDIT_WORDS`) in `src/video_studio/agent/tools.py`, and
    route entries in `docs/API.md` + `docs/agent/EDIT-SURFACE.md`.
- **Acceptance Tests**:
  1. Self-check repair test: Given a scripted reply whose Attempt 1 produces an overflowing axis title (`safe_area` check
     fails) or low-contrast `#222222` on `#171a22` (`contrast < 7.0`), the agent records Attempt 1 failure, feeds the
     structured critique inside `untrusted_data` to Attempt 2, passes QA on Attempt 2 with brand colour `#ffd60a`, and
     renders the final `1080x1920` and `1920x1080` clips.
  2. Escape-hatch resilience & security test: Tier-2 scene containing `fetch("https://evil.example")` is rejected in
     Python by `preflight.py` without invoking `UPS-681`; Tier-2 scene containing `while(true){}` is killed by
     `UPS-681` within timeout on Attempts 1–2 and automatically downgraded to Tier-1 `bar_chart_d3` on Attempt 3,
     succeeding within `VS_GRAPHICS_MAX_USD_PER_JOB`.
  3. Multi-tenant & surface parity test: Tenant A creates a `brand_kit` (`#ff5500` / `#00e5ff`) and queues
     `POST /v1/graphics` (`202`); Tenant B receives `404` on `GET /v1/jobs/{id}`, `GET /v1/jobs/{id}/files`, and when
     passing Tenant A's `brand_kit_id`; `tests/test_docs.py` and `tests/test_agent_surface.py` pass with zero
     undocumented routes.

### Vertical Slice 3: Director Pipeline Integration + ProRes 4444 Alpha Hand-Off into DaVinci Resolve (`UPS-680`)

- **Scope**:
  - Wire `graphics_plan` (post-`verify`) and `graphics_render` + `graphics_qa` (post-`timing`, driven by word-aligned
    `words.json` cues) into `src/video_studio/director/runner.py` and `src/video_studio/director/assemble.py` behind
    `graphics="auto"`.
  - Add Apple ProRes 4444 (`prores_ks -profile:v 4444 -pix_fmt yuva444p10le`) `.mov` alpha output, V2/V3 connected-clip
    lane export in `src/video_studio/studio/timeline_export.py` (`edit.otio`, `edit.fcpxml`), and multi-track alpha
    placement (`Track V2` overlays, `Track V3` `particle_transition`) in `src/video_studio/resolve_timeline_plan.py` and
    `src/video_studio/resolve_timeline_executor.py` (`UPS-680`).
- **Acceptance Tests**:
  1. End-to-end Director integration test: Running `VS_PIPELINE=director` on a multi-beat quantitative topic with
     `graphics="auto"` produces a playable `1080x1920` `output.mp4`, `captions.srt`, `timeline.json`, and
     `director/summary.json` where data beats carry word-synced D3/Three.js graphics, total job spend stays `<= $1.00`
     (`VS_DIRECTOR_MAX_USD_PER_JOB`), graphics stage wall time stays `<= 90 s`, and `GET /v1/agent/costs` includes the
     graphics cost in `provider.recorded_usd`.
  2. ProRes 4444 alpha verification test: `ffprobe` on produced `graphic-1.mov` confirms `codec_name == "prores"`,
     `pix_fmt == "yuva444p10le"`, `color_primaries == "bt709"`, exact frame count `round(duration_ms * fps / 1000)`, and
     extracted alpha-plane histogram proves both `alpha == 0` background transparency and `alpha == 1023` (10-bit opaque)
     foreground glyphs.
  3. Resolve hand-off & fencing test (`UPS-680`): `CreateTimelinePlan` + `TimelineExecutor` under
     `ResolveJournal.dispatch_for_job` (via `ResolveJobTimelineJournal.dispatch` in
     `src/video_studio/resolve_journal.py`) places V1 base clips and V2/V3 `Straight`-alpha `.mov` clips at
     frame-accurate record offsets in an isolated disposable Resolve test project (and mock MCP suite), rejects
     duplicate `(tenant_id, operation_id)` dispatch, and exports valid `edit.otio` / `edit.fcpxml` containing the V2/V3
     graphic lanes.
