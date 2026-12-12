# No-Voiceover Animated Film Workflow

Video Studio supports a repeatable, approval-gated production pipeline for code-drawn animated films that
tell stories without voiceover narration — using visual staging, short on-screen text, procedural sound
effects, and strict visual consistency.

Every capability is available across the HTTP API, the `video-studio` CLI, and the `video-studio-mcp`
server, and every resource is tenant-scoped.

---

## 1. Define and Activate a Style Bible

A **style bible** is a per-tenant, versioned ruleset stored in the `presets` table (`kind="style_bible"`).
It captures nine production rule groups:

| Section | What it governs |
|---|---|
| `format` | Output canvas (`width`, `height`, `fps`), target duration range, top/bottom letterbox bars, voiceover off, code-drawn mode |
| `look` | Stage backdrop, five-color palette, diegetic lighting, camera perspective, line treatment, avoid list |
| `character_design` | Protagonist and secondary silhouette proportions, primary/accent colors, expression cues |
| `text_rules` | Font choice, narrator word cap (default 8 words), placement, fade/cut/typewriter transition, dialogue accent color |
| `pacing` | Calm shot length window, fast montage beat duration, continuous per-frame motion, squash-and-stretch |
| `camera_rules` | Default locked framing, slow push-ins on emotional beats, hard cuts to prop close-ups |
| `sound_rules` | Procedural offline SFX only, YouTube-safe guarantee, allowed cue list |
| `title_card` | Closing title duration, typewriter reveal, wavy accent underline, closing lines, fade out |
| `game_feel` | Top-left HUD counter (`DAY`), pop-up stat counters, persistent unlocked props, impact speed lines/flash, parallax scroll |

Every edit bumps `version` and records the prior specification in `revisions`, so you can inspect any
earlier version with `--version N` or `?version=N`. Activating a bible with `style-bible use` makes it
the tenant's active ruleset: both the **film workflow** and the **director pipeline** automatically load
and follow it when planning and rendering.

```bash
video-studio style-bible create "Night Desk" --style pixel_art --activate
video-studio style-bible edit "Night Desk" --set text_rules.narrator_max_words=6 --set format.letterbox_px=48
video-studio style-bible show "Night Desk" --version 1 --json
video-studio style-bible list
video-studio style-bible use "Night Desk"
```

---

## 2. Explore and Compare the 23 Built-In Styles

The built-in catalog ships 23 visual styles — `pixel_art`, `paper_cutout`, `ink_wash`,
`rubber_hose_1930s`, `clay_3d`, `stained_glass`, `woodcut`, `chalkboard`, `comic_panels`,
`shadow_puppets`, `blueprint`, `newspaper_collage`, `watercolour`, `retro_anime`, `neon_line_art`,
`isometric`, `low_poly`, `memphis`, `line_art`, `flat_design`, `felt`, `origami`, and `glassmorphism`.

Each style maps through a declarative configuration table (`ENGINE_MAPPING_TABLE` in
`src/video_studio/film_styles.py`) to a motion engine (`pixel` for pixel art; `filmstyles` for tactile,
chalk, blueprint, and editorial styles) and renders offline via the code-drawn film renderer when an
optional external motion engine is not installed.

Render the same 10-second test sequence side by side across multiple styles before locking your channel look:

```bash
video-studio film styles --json
video-studio film style-test pixel_art paper_cutout ink_wash chalkboard neon_line_art --duration 10 --wait
```

Once you pick a winning look, adapt your style bible around it:

```bash
video-studio style-bible edit "Night Desk" --style ink_wash
```

---

## 3. Generate Ideas, Plan Scenes, and Gate Approvals

All model calls route through the configured OpenRouter/director provider (defaulting to Haiku 5.5 for
text and the configured director vision model for reading screenshots).

1. **Generate 10 original ideas from a channel screenshot** (each 2–3 lines, written for no-voiceover
   storytelling; any idea drawn from real events is flagged `true_story=true` and
   `fact_check_required=true`):

   ```bash
   video-studio film ideas --reference popular-thumbnails.png --topic "discipline and habits" --wait --json
   ```

2. **Plan the scene list (pauses in `awaiting_approval`)**:

   ```bash
   video-studio film plan "A quiet runner builds a 30-day streak while outrunning doubt." --style ink_wash --wait
   ```

3. **Review, revise, or approve** — rendering is blocked (`409 Conflict`) until the scene plan is approved:

   ```bash
   video-studio film show <FILM_ID>
   video-studio film revise <FILM_ID> "Make the closing montage faster and add a lantern close-up" --wait
   video-studio film approve <FILM_ID>
   ```

---

## 4. Cinematic Reference-Frame Gate

Following the cinematic shot workflow, full shot and film renders enforce a **reference-frame gate** by
default:

1. Request a render (or an explicit shot preview). If no approved full-resolution reference frame matches
   the current scene + style digest, Video Studio renders one full-resolution PNG test frame (or reuses a
   matching rendered preview frame if one is already present) and stops in `awaiting_frame_approval`.
2. Inspect the stored frame (`GET /v1/films/shots/{gate_id}/frame`), then approve or reject it.
3. Once approved, run the full render. To bypass the gate for fast iteration, pass `--skip-frame-gate`.

```bash
# Preview and approve a reference frame gate
video-studio film render <FILM_ID> --wait
video-studio film shot approve <GATE_ID>
video-studio film render <FILM_ID> --wait

# Or bypass the reference-frame gate explicitly
video-studio film render <FILM_ID> --skip-frame-gate --wait
```

---

## 5. Iterate in Plain English, Export, Thumbnails, and Titles

```bash
# Plain-English fix loop (updates scenes, bumps revision, re-renders)
video-studio film fix <FILM_ID> "Shorten the intro beat to 2 seconds and brighten the lamp glow" --wait

# Export final mastered MP4 + manifest
video-studio film export <FILM_ID> --quality high --wait

# Generate 3 thumbnails at 1280x720 (text capped at <= 3 words) and 5 title options
video-studio film thumbnails <FILM_ID> --wait
video-studio film titles <FILM_ID> --wait
```

---

## 6. Offline, Deterministic Procedural Sound Effects

Film renders synthesize sound effects directly in code (`src/video_studio/film_sfx.py`) using six
deterministic cues — `whoosh`, `pop`, `hit`, `typewriter`, `ui_click`, and `riser`. Because every
waveform is mathematically generated offline with fixed seeds, audio output is bit-deterministic,
requires no external sample packs, and carries `procedural-original` YouTube-safe provenance.
