# AnimationUnlimited

Topic in → finished faceless YouTube video out. An AI **director** (one LLM) writes the
script, designs the look, calls an AI **image generator** for key art and one image per
story beat, and picks a camera move per beat. **OpenToonz** then builds every animated
frame from those images and renders the scene. Voiceover, music, captions, thumbnail and
upload metadata are produced at the end.

```
au make "The Moment You Stop Rehearsing Conversations That Never Happened"   # short_reflection (default)
au make "Signs You Have Outgrown Needing Everyone's Approval - Epictetus" --format long_listicle --chapters 12
au make "..." --minutes 2 --max-images 8 --backend preview   # cheap test, no OpenToonz
au make "..." --music bed.wav                                # music bed, ducked under the voice
au render out/<slug>                                         # re-voice / re-render a storyboard
au ideas --format short_reflection -n 10 > topics.txt        # the director proposes novel topics
au batch topics.txt --backend preview                        # one video per line, keeps going past failures
```

## Pipeline

| Step | What | Code |
|---|---|---|
| 1 | Director LLM writes the script from the format's brief, generates `key_art`, checks it visually, generates one image per beat, submits a storyboard (title, description, tags, thumbnail text, optional real `quote`). Chapter formats first `plan_chapters`, then `submit_chapter` for the hook, chapters 1..N and the conclusion | `director.py` |
| 2 | Timeline: intro quote card (only for a real, attributed quote) + numbered chapter cards + narrated beats; voiceover per beat (OpenAI TTS if `OPENAI_API_KEY`, else macOS `say`), silence under cards | `timeline.py`, `cards.py`, `media.py` |
| 3 | Animation: OpenToonz builds every frame (`ImageBuilder` + `Transform`, particle sprites per drawing) and `tcomposer` renders it; or the Pillow preview | `render.py`, `particles.py` |
| 4 | Mux: phrase captions (PNG overlay), dip through black at chapter cards, music bed with sidechain ducking, two-pass loudnorm, thumbnail, `youtube.json` (with chapter timestamps) | `render.py`, `captions.py` |

The `.tnz` scene stays editable in OpenToonz, so any beat can be hand-tuned.

## Production spec

One JSON file (`schemas/production.schema.json`) describes a whole video; templates with `extends` and `{{variables}}`
build it, `au spec render` runs it, `au spec export` writes OTIO / FCPXML 1.10. See `docs/PRODUCTION_SPEC.md`.

## Formats

A format preset (a spec template, `animationunlimited/spec/templates/*.template.json`) holds everything that makes one video type
repeatable: length and pacing, the director's system-prompt text, image style bible, camera moves,
caption style, intro/chapter cards, particles, voice, music mix and thumbnail. Numbers come from
the measurements in `docs/reference/`. `--format PATH` loads your own JSON.

| | `short_reflection` (default) | `long_listicle` |
|---|---|---|
| Length | ~10 min, ~1,400 words, 138 wpm | ~2 h, hook + N chapters x ~1,300 words + conclusion (`--chapters N`, default 12) |
| Image | one every ~12 s, dark painterly, one figure | one every ~11 s, dusk matte painting, lone figure |
| Camera | slow zoom / pan / drift | none (still) |
| Captions | 3-9 word phrases, sentence case, bold sans, 55% height, fade | 3-7 word phrases, ALL CAPS serif, 50% height, hard cut |
| Cards | black quote card, 10 s | quote card 9 s + black `N. TITLE` chapter cards 7.5 s, dip to black |
| Particles | sparse white dust | golden fireflies on about half the images |
| Voice / mix | `ash`, -16 LUFS, bed -17 dB | `onyx`, -20 LUFS, bed -18 dB |

`--minutes` rescales a format (for the long one every part shrinks by the same factor). The intro
quote card appears only when the director supplies a real quote with a real author (25 words or
fewer); otherwise it is skipped. Nothing is ever made up for the card.

Batch: `au batch topics.txt` takes one topic per line (`#` comments allowed), skips topics whose
`youtube.json` exists (`--force` remakes), and appends one JSON line per topic to
`out/batch_<time>.jsonl`. It exits 1 if any topic failed. `au ideas` asks the director for new
topics and avoids every title already under `out/` and the format's own examples.

## Setup

```
uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python -e . pytest
export REPLICATE_API_TOKEN=...       # images (FLUX schnell, default)
export OPENAI_API_KEY=...            # director + voice (images only if AU_IMAGE_PROVIDER=openai) (project proj_g5Rl9ogUI9VziduOr2slLeDg)
export OPENROUTER_API_KEY=...        # only if AU_PROVIDER=openrouter
```

`AU_PROVIDER=openai|openrouter` picks the director's chat provider (default: `openai` when
`OPENAI_API_KEY` is set, else `openrouter`). Director models (override with env): `AU_DIRECTOR_MODEL`
(OpenAI default `gpt-6-luna`, called with `reasoning_effort=none` because it rejects tools otherwise;
`AU_DIRECTOR_REASONING` overrides, `off` omits it); OpenRouter default `google/gemini-3.8-flash`.

**Images:** `AU_IMAGE_PROVIDER=replicate|fal|runware|openai`, default `replicate` (FLUX schnell, 1344x768 PNG,
$0.003 per image, `REPLICATE_API_TOKEN`). If a key is missing or a call fails with an auth/quota error the run falls
back replicate -> fal (`FAL_KEY`) -> runware (`RUNWARE_API_KEY`). `openai` (`AU_IMAGE_MODEL`, `AU_IMAGE_QUALITY`,
about $0.041 per image) is opt-in only and never a fallback. Prices, sources and reference support:
`docs/IMAGE_PROVIDERS.md`. FLUX gets no style reference by default (the style bible is added to each prompt and the
storyboard records `image_generation: {"replicate/none": N}`); `AU_IMAGE_REFERENCE=redux` uses Replicate's image-only Redux.
`AU_TTS_MODEL` (default `gpt-4o-mini-tts`). `--max-images` is a hard cost cap.

OpenToonz: install the macOS app to `/Applications/OpenToonz.app` (or set `OPENTOONZ_APP`
and `OPENTOONZ_STUFF`). The Homebrew cask is disabled; use the official release page.
On a Linux server use the Docker image and `--backend remote`: see `docs/OPENTOONZ_SERVER.md`
(build, local proof) and `docs/HETZNER_DRYRUN.md` (the exact commands to ship it to HetznerVS).

## Tests

```
uv pip install --python .venv/bin/python -e . pytest
.venv/bin/python -m pytest -q
```

No test calls a paid API (`tests/conftest.py` makes OpenRouter/OpenAI calls fail the test). Image
generation, the director and TTS are faked; ffmpeg, Pillow and node (for the OpenToonz JS check) are real.

## Status

- Presets, director, phrase captions, quote and chapter cards, particles, music bed, batch and ideas: implemented and unit-tested offline.
- Preview backend: runs end to end offline (fake voice and images).
- OpenToonz backend: run end to end in the arm64 Docker image (OpenToonz 1.8.0, Xvfb) on a 2-beat test with dust particles and captions; two real script-API bugs found and fixed (`docs/OPENTOONZ_SERVER.md`). Not yet run with real painterly images, on the macOS app, or on a server.
- `--backend remote`: tested with ssh/rsync mocked only; **not yet run against HetznerVS**. Long videos need chunked frame rendering first (disk).
- Not yet done: the v2 typewriter reveal on the quote card, the v2 logo watermark, crossfades between images (the formats list a transition length; today only the opening and closing fades exist), real runs with paid APIs.
