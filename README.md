# AnimationUnlimited

Topic in → finished faceless YouTube video out. An AI **director** (one LLM) writes the
script, designs the look, calls an AI **image generator** for key art and one image per
story beat, and picks a camera move per beat. **OpenToonz** then builds every animated
frame from those images and renders the scene. Voiceover, music, captions, thumbnail and
upload metadata are produced at the end.

```
au make "the moment you know it's already done"            # full run, OpenToonz render
au make "..." --minutes 2 --max-images 8 --backend preview  # cheap test, no OpenToonz
au render out/<slug>                                        # re-voice / re-render a storyboard
```

## Pipeline

| Step | What | Code |
|---|---|---|
| 1 | Director LLM writes script, splits it into beats, generates `key_art`, checks it visually, generates `beat_NN` images that reference the key art, submits a storyboard | `director.py` |
| 2 | Voiceover per beat (OpenAI TTS if `OPENAI_API_KEY`, else macOS `say`) | `media.py` |
| 3 | OpenToonz builds the animation: a generated `.toonzscript` uses `ImageBuilder` + `Transform` to draw each frame from the AI image, stores frames as a Raster level per beat, lays them on the xsheet, saves `video.tnz`; `tcomposer` renders it | `render.py` |
| 4 | Mux voice + optional music (ducked) + captions, write `thumbnail.png` and `youtube.json` | `render.py`, `media.py` |

The `.tnz` scene stays editable in OpenToonz, so any beat can be hand-tuned.

## Formats

A format preset (`animationunlimited/formats/*.json`) fixes length, pacing, script voice,
image style bible, motions, captions, voice and thumbnail. Reference analyses that the
presets are built from live in `docs/reference/`.

## Setup

```
uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python -e . pytest
export OPENROUTER_API_KEY=...        # director + images
export OPENAI_API_KEY=...            # optional: natural TTS
```

Models (override with env): `AU_DIRECTOR_MODEL` (default `google/gemini-3.8-flash`),
`AU_IMAGE_MODEL` (default `google/gemini-3.1-flash-image`, about $0.08 per image),
`AU_TTS_MODEL` (default `gpt-4o-mini-tts`). `--max-images` is a hard cost cap.

OpenToonz: install the macOS app to `/Applications/OpenToonz.app` (or set `OPENTOONZ_APP`
and `OPENTOONZ_STUFF`). The Homebrew cask is disabled; use the official release page.

## Status

- Director, image generation, TTS, preview renderer, mux, thumbnail: implemented; unit tests pass.
- OpenToonz backend: script generated from the documented script API; **not yet run against
  a real OpenToonz install** (not installed on the dev machine yet).
