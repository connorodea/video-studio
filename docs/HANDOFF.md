# Handoff — 2026-11-04

## Done
- Pipeline on main: director LLM (script + tool calls to image gen) → OpenToonz `.toonzscript`
  (ImageBuilder/Transform builds every frame) → tcomposer → mux voice/music/captions → thumbnail + youtube.json.
- `--backend preview` (Pillow + ffmpeg) works without OpenToonz. 5 unit tests pass.
- Reference analysis: `docs/reference/v1_visual.md` (Sehnend, BgvtpB-5KIQ).
- Haiku agents writing: `v2_visual.md` (The Shadow Work, E6lPJIAWIZ0), `audio.md`, `script_structure.md`.
- Raw reference material (NOT in repo, third-party): /private/tmp/claude-501/ytref/
  (v1.webm, v2.webm, *_frames.pdf contact sheets, frames/, vtt transcripts, audio.wav).

## Key format facts (measured)
- v1: 10 min, ~140 wpm, quote card 0–10 s, 14 images, median hold 42.5 s, no hard cuts.
- v2: 2h23m, ~133 wpm, 16 chapters, median hold 11 s, ALL-CAPS serif captions, logo top-right.
- Both: painterly AI images, one lone figure, phrase-by-phrase centered captions, slow motion + particles.
- The ink look in `formats/contemplative_ink.json` matches only v1's THUMBNAIL — replace it.

## Next (in order)
1. Read the 4 reference docs; write presets `formats/short_reflection.json` (v1) and
   `formats/long_listicle.json` (v2, chapters) from their generator-parameter JSON blocks.
2. Phrase captions: split each beat into 3–9 word phrases, time them by word share
   (or Whisper word timestamps), render like the reference (position ~55% height).
3. Intro quote card (real, attributed quotes only — never fabricated) + chapter cards (v2).
4. Particle overlay (dust/stars/fireflies) in both backends.
5. Music bed per audio.md (generated or royalty-free), ducked.
6. Batch mode: `au batch topics.txt` + topic generator from script_structure.md ideas → continuous runs.
7. Install OpenToonz (official GitHub release; brew cask disabled) and verify the OpenToonz backend end to end.
8. One paid end-to-end test: `au make "<topic>" --minutes 2 --max-images 8 --backend preview` (~$0.70).
