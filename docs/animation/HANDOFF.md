# Handoff — 2026-11-05 (updated after feat/remote-opentoonz)

## Done
- Pipeline on main: director LLM (script + tool calls to image gen) -> OpenToonz `.toonzscript`
  (ImageBuilder/Transform builds every frame) -> tcomposer -> mux voice/music/captions -> thumbnail + youtube.json.
- `--backend preview` (Pillow + ffmpeg) works without OpenToonz.
- Reference analysis in `docs/reference/` (v1_visual, v2_visual, audio, script_structure).
- **Next steps 1-6 from the previous handoff are DONE** (branch `feat/repeatable-formats`, merged to main):
  1. `formats/short_reflection.json` (v1, default) and `formats/long_listicle.json` (v2, N chapters via `--chapters`);
     `contemplative_ink` removed. Each format carries the director system-prompt text from script_structure section 6.
  2. Phrase captions (3-9 / 3-7 words, timed by word share), drawn with Pillow and overlaid from a PNG sequence
     (the local ffmpeg has no libass, so the old `subtitles=` burn-in could never have worked).
  3. Intro quote card (real, attributed, <=25-word quote or skipped), chapter cards with dip to black, director flow
     `plan_chapters` -> `submit_chapter` (0 = hook, 1..N, N+1 = conclusion), chapter timestamps in the description.
  4. Particles (dust / fireflies) in both backends from one closed-form motion; a node test checks JS == Python.
     Long format camera is `none`.
  5. `--music FILE`: bed at `bed_db` under the voice, sidechain duck, fade-out, two-pass linear loudnorm to the format's LUFS.
  6. `au batch topics.txt` (JSONL run log, continues past failures, skips finished topics) and `au ideas`.
- 76 offline tests; none touches a paid API.

## Key format facts (measured)
- v1: 10 min, ~140 wpm, quote card 0-10 s, 14 images, median hold 42.5 s, no hard cuts.
- v2: 2h23m, ~133 wpm, 16 chapters, median hold 11 s, ALL-CAPS serif captions, logo top-right.
- Both: painterly AI images, one lone figure, phrase-by-phrase centered captions, slow motion + particles.
- Raw reference material (NOT in repo, third-party): /private/tmp/claude-501/ytref/.

## Next (in order)
7. DONE in a Linux arm64 Docker image (`docker/opentoonz/`, `docs/OPENTOONZ_SERVER.md`): OpenToonz backend verified end to end
   incl. particle sprites; fixed level names (hang) and `lv.path` (blank render). Still untested: the macOS app.
7b. Branch `feat/remote-opentoonz`: `--backend remote` (ssh + rsync + `docker run` on HetznerVS). Nothing has been run on the host;
   `docs/HETZNER_DRYRUN.md` lists the ordered commands. BLOCKER for long videos: PNG frames need ~90 MB per video second
   (estimate); chunk render -> encode -> delete before using it for more than ~3 minutes.
8. One paid end-to-end test: `au make "<topic>" --minutes 2 --max-images 8 --backend preview` (~$0.70).
9. Known gaps found while building (not in the old list): v2 typewriter reveal on the quote card; v2 top-right logo
   watermark; real crossfades between images (formats name a `transition_seconds`, only the start/end fade exists);
   exact pause control (one TTS call per sentence + measured silence; today one call per beat + `sentence_pause_s`);
   a long (2 h) director run keeps one growing conversation and has never been tried; its budget is ~650 images (~$50).

10. DONE (feat/production-spec): JSON production spec + templates + `au spec` + OTIO/FCPXML export; see `docs/PRODUCTION_SPEC.md`.
