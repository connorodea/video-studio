# Production spec

One JSON file describes one video. **JSON + JSON Schema (2020-12) is the master.** XML is export only
(OpenTimelineIO `.otio`, FCPXML 1.10). The schema is `schemas/production.schema.json`, generated from the
Pydantic models in `animationunlimited/spec/models.py` (`au spec schema --write`; a test fails if the file is stale).
`"spec_version": "1.0"` is the contract.

## What is in it

| Section | Holds |
|---|---|
| `project` | title, description, tags, topic, language, `thumbnail` (text + colours) |
| `format` | name, structure (`single` / `chapters`), pacing, `chapter_plan`, director brief |
| `style` | image style bible, allowed camera moves, transition length |
| `voice` | provider (`auto`/`openai`/`say`), voice, instructions, pause, LUFS / true peak / LRA |
| `music` | `mood` tags or an `asset`, `level_db`, `ducking`, `fade_out_s` |
| `assets` | LUT, overlay, transition: library **tags**, never file paths |
| `intro_card` | a **real** quote with a named author, or `null` (no card). Invented or unattributed quotes fail validation |
| `chapters`, `beats` | chapter titles; each beat has narration, `image` (prompt or path, reference policy `key_art`/`none`), `camera`, `layers` recipe, `seconds` (number, or `"auto"` = length of the voice) |
| `captions`, `particles` | caption style, particle kind |
| `render` | `targets`: aspect `16:9`/`9:16`, width, height, fps, codec; `backend` |
| `finisher` | `ffmpeg` or `resolve` |
| `seed`, `provenance` | seed for library picks; models and versions used, image counts, where the file came from |

Beat `seconds` is a minimum hold: a number longer than the voice pads the voice with silence.

## Templates

`templates/*.template.json` (shipped: `animationunlimited/spec/templates/`; also searched: `$AU_TEMPLATES`, `./templates`).
A file may carry `extends` (template name or path), `variables`, and `{{name}}` placeholders. The chain is
**format preset → template → episode**. Objects merge key by key; lists, numbers and `null` in the child replace the parent.
A string that is exactly `{{n}}` takes the variable's declared type (`integer`, `number`, `boolean`, `string`).
Missing, unknown or mistyped variables are all reported in one error. `formats.load()` is now a thin layer over the
templates (the old `formats/*.json` presets became `short_reflection` and `long_listicle`; a legacy format JSON still loads).

```
au spec templates
au spec new --template short_reflection_vertical --var topic="Why you replay old arguments" --var minutes=1.5 -o ep.json
au spec validate examples/short_reflection.episode.json          # resolves extends, then checks the schema
au spec validate ep.json --partial                               # unfinished spec or template: each section only
au spec render examples/short_reflection.episode.json --backend preview --max-images 4
au spec export examples/short_reflection.episode.json --otio --fcpxml [--work out/<slug>]
au spec migrate out/<slug>/storyboard.json -o spec.json          # old storyboards load too
au spec resolve ep.json [--fcpxml]                               # import into a running DaVinci Resolve Studio
```

Write an episode as a short file that extends a template (`examples/short_reflection.episode.json`,
`examples/long_listicle.episode.json`), or flatten one with `au spec new`.

## How it connects to the pipeline

- `au make` still writes `storyboard.json`, and now also `production.json` (the same run as a validated spec,
  with `provenance`). `au render <dir>` still reads the storyboard.
- The director's `submit_storyboard` tool takes the JSON Schema of `DirectorSubmission` (generated from the model);
  a submission that fails the model is sent back as a rejection.
- `au spec render` writes `production.json` + `storyboard.json`, generates images that have a prompt but no file
  (`--max-images` is a hard cap; `--no-generate` skips), then runs `cli.produce`.
- The renderer draws **16:9 1920x1080 at 24 fps only**. Other targets are valid in the spec and export fine,
  but `au spec render` refuses them with a message.

## Exports

Both use `timing.segments`: intro card (real quote only), numbered chapter cards, beats. Voice length is measured
from `<work>/audio/vo_NN.wav` when a render exists; otherwise it is estimated from the word count (the command says which).

- **OTIO**: V1 picture (one clip per card/beat), A1 voiceover, A2 music. Camera move, layer recipe and narration ride in
  each clip's `metadata["au"]`. Missing media becomes a `MissingReference`.
- **FCPXML 1.10**: spine of `asset-clip`s (`gap` where a card image does not exist yet), voice on lane -1, music on lane -2,
  `chapter-marker`s, frame-aligned `N/Ds` times, NTSC rates. Camera and recipe go into each clip's `<note>`; no NLE keyframes.
  The output was validated against Apple's `FCPXMLv1_10.dtd`. Set `AU_FCPXML_DTD=/path/to/FCPXMLv1_10.dtd` and the test suite checks it too.

Not generated: keyframed camera moves in the NLE, captions, particles, LUT/overlay grading (Resolve's `--finisher resolve` still does the grade).
