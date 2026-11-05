# au-spec RESULT (2026-11-05)

**PR #15 merged. Merge SHA `2cb7ea46940efaa463dcdd5b6b8f2bb876152d8d`** (head `d8a5087`, based on origin/main `b6341e1`, no rebase conflicts).

## Schema
`schemas/production.schema.json` (2020-12, `spec_version` "1.0"), generated from `animationunlimited/spec/models.py` (Pydantic v2, `extra="forbid"`); a test fails when the file is stale.
Sections: `project` (title, description, tags, topic, thumbnail text+colours), `format` (+`chapter_plan`), `style` (bible, motions), `voice`
(provider, voice, instructions, pause, LUFS/TP/LRA), `music` (mood or asset, level, ducking), `assets` (LUT/overlay/transition by tag),
`intro_card` (real attributed quote or null; validated with `cards.valid_quote`), `chapters`, `beats` (narration, image prompt|path + reference
policy, camera, layer recipe, seconds|"auto"), `captions`, `particles`, `render.targets` (16:9/9:16, size, fps, codec) + backend,
`finisher`, `seed`, `provenance` (models/versions, image counts, source). Cross-field checks: camera in style.motions, unique ids, chapter numbering.

## Templates
`animationunlimited/spec/templates/`: `short_reflection`, `long_listicle` (converted from formats/*.json, byte-equal when loaded back through `formats.load`;
originals kept as `tests/fixtures/formats/`), `short_reflection_vertical` (extends + variables, 9:16). `extends` chain format→template→episode,
`{{vars}}` with types, all variable errors reported together, cycle detection. Examples: `examples/short_reflection.episode.json` (3 beats),
`examples/long_listicle.episode.json` (2 chapters, real Epictetus quote, Enchiridion 5).
Commands: `au spec new|validate|render|export|schema|migrate|resolve|templates`.

## Director / migration
`submit_storyboard` parameters = inlined JSON Schema of `DirectorSubmission`; submission re-validated with the model; `au make` writes `production.json`
beside `storyboard.json`. `storyboard_to_spec` migrates old storyboards (tested: no `format`, unlisted motion, bad quote dropped, chapters).

## Exports proven
- OTIO: V1/A1/A2, metadata, markers, round-trip read, frame sums, measured vs estimated timings, MissingReference.
- FCPXML 1.10: **validated against Apple's `FCPXMLv1_10.dtd`** (fetched from a public mirror, CommandPost repo; not committed) for 3 examples incl. gap+chapter-markers, voice lane -1, music lane -2.
  Test runs the DTD check when `AU_FCPXML_DTD` is set; structural tests always run (contiguity, frame alignment, refs, NTSC 1001/24000).

## Tests
Full suite: 264 passed, 2 skipped (DTD test, one pre-existing skip). 32 new in `tests/test_spec.py`. No paid APIs.

## Unverified
- Not opened in Resolve, Premiere or Final Cut (only the DTD and OTIO read-back). `au spec resolve` (ImportTimelineFromFile) tested with a fake session only.
- OTIO files not opened in an NLE; image/audio relinking in an NLE untested.
- `au spec render` ran only with the preview backend + fake voice/images; never with real paid APIs or OpenToonz.
- 9:16 and non-24 fps: spec + exports handle them; the renderer does not (`au spec render` refuses).
- FCPXML has no camera keyframes (zoom/pan are in clip notes only); captions/particles/LUT not exported.
- Director structured-output schema untested against live OpenAI/OpenRouter tool calling (inlined, no $ref, but never sent).
- au-resolve lane: nothing of theirs was touched; if it edits `director.py` the conflict zone is `BEAT`/`_submit_tool`/`assemble`/`finish`.
