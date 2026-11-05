# AnimationUnlimited — feat/repeatable-formats — RESULT

Date: 2026-11-04. Branch `feat/repeatable-formats`, merged to main with `gh pr merge --merge`.

| | |
|---|---|
| PR | https://github.com/connorodea/AnimationUnlimited/pull/1 (MERGED) |
| Merge SHA | `68f4955c1543cd213b331944ed2bc3a12ea66c93` |
| Branch head at merge | `7e0d538749dff538b514ff92e4ccc8cf5a3d9e10` |
| Tests | **76 passed** (`.venv/bin/python -m pytest -q`, 82 s, run at the branch head just before merge) |
| GitHub checks | none exist (Actions off); mergeStateStatus CLEAN |

## Steps

| # | Step | Status | Commit |
|---|---|---|---|
| 1 | `short_reflection.json` (default) + `long_listicle.json` (N via `--chapters`); `contemplative_ink` removed; director brief (script_structure §6) lives in each format and is used by `director.py` | DONE | b1ed935 |
| 2 | Phrase captions (3-9 / 3-7 words, word-share timing, per-format style/position) | DONE | debeaf7 |
| 3 | Intro quote card (real attributed quote or skipped), chapter cards + dip to black, director plans chapters then beats per chapter, chapter timestamps in description | DONE | 39dc29e |
| 4 | Particle overlay (dust / fireflies) in preview (Pillow) and OpenToonz (ImageBuilder sprites); long camera = none | DONE (OpenToonz side unrun, see below) | 22708a7 |
| 5 | `--music FILE` + bed level, sidechain ducking, voice target LUFS (two-pass loudnorm) | DONE | 7729362 |
| 6 | `au batch topics.txt` (run log, continues past failures) + `au ideas --format X -n 10` | DONE | 7cb937d |
| docs | README + docs/HANDOFF.md updated; steps 7-8 kept as next | DONE | 7e0d538 |

All commits authored "Connor O'Dea <102129457+connorodea@users.noreply.github.com>"; no force-push; no branch deleted.

## Tests added (by file)
formats (11), captions (10), cards/timeline/dips/director-flow/offline `produce` end to end (19), particles (11 incl. node JS-vs-Python parity), audio (9, measured LUFS / bed gap / ducking / fade-out), batch+ideas (11), original core (5).
No test calls a paid API: `tests/conftest.py` makes `openrouter.post` and `urlopen` raise; director, image gen and TTS are faked.

## Unverified / not done
- **OpenToonz backend not run** (OpenToonz not installed). The script, including particle sprites (`new Image().load`, `ImageBuilder.add(sprite, Transform)`), follows the documented API but is untested in the real app. The JS particle formula IS checked against Python via node.
- **No paid or networked run**: real director output, real image model, OpenAI TTS never exercised. The long-format director flow (one growing conversation, ~650 images, ~$50) has never been tried.
- Local ffmpeg has no libass/`subtitles`: the old caption path could never have worked; captions are now Pillow PNG overlays (verified by pixel checks on a muxed video).
- Not implemented (listed in HANDOFF): v2 typewriter quote reveal, v2 logo watermark, crossfades between images, per-sentence TTS pause control. Intro quote card for v2 is a static card on a near-black olive background.
- Loudness is verified on synthetic tones (±1.5-2 LU), not on a real voice; ducking threshold needs tuning by ear (audio.md says so).
- Long-format thumbnail colours are my assumption (v2 thumbnail was never provided).
- Handoff steps still open: 7 (install OpenToonz, verify backend), 8 (one paid end-to-end test, ~$0.70).
