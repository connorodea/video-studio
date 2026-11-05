You are working in the repo ~/Developer/AnimationUnlimited (GitHub: connorodea/AnimationUnlimited, private).
Read docs/HANDOFF.md and all of docs/reference/*.md first. Then do HANDOFF "Next" steps 1-6, in order:
1. formats/short_reflection.json (from v1_visual.md + audio.md video A + script_structure.md short format) and
   formats/long_listicle.json (from v2_visual.md + audio.md video B + long format, N chapters as a parameter).
   Make these two the presets; keep contemplative_ink.json only as the thumbnail style or remove it. Default --format = short_reflection.
   Put each format's director system-prompt text (script_structure.md section 6) into the format and use it in director.py.
2. Phrase captions: split each beat into 3-9 word phrases timed by word share; style and position per format.
3. Intro quote card (director must supply a REAL quote with real attribution, or the card is skipped) and chapter cards for long_listicle (black, white all-caps serif, "N. TITLE", ~7.5 s, dip to black). Long format: director plans chapters, then beats per chapter; YouTube description gets chapter timestamps.
4. Particle overlay (dust / stars / fireflies per format) in BOTH render backends (preview: Pillow; opentoonz: ImageBuilder adds small sprite images per frame). Long format camera motion = still.
5. Music bed: --music FILE plus mixing per audio.md (bed level under voice, sidechain ducking, voice target LUFS via loudnorm).
6. Batch mode: `au batch topics.txt` (one topic per line, continues past failures, writes a run log) and `au ideas --format X -n 10` (director LLM proposes novel topics, avoids titles already in out/).
Rules:
- Work on branch feat/repeatable-formats off main. Commit after EVERY green step with author "Connor O'Dea <102129457+connorodea@users.noreply.github.com>" and push immediately. Before any gh command: unset GITHUB_TOKEN.
- TDD: add pytest tests per step; run `.venv/bin/python -m pytest -q` (install with `uv pip install --python .venv/bin/python -e . pytest`). Never call paid APIs (OpenRouter/OpenAI) in tests or otherwise — mock them.
- Never copy third-party video/audio/frames into the repo.
- When steps 1-6 are green: update README.md and docs/HANDOFF.md (mark done, keep steps 7-8 as next), open a PR to main, and merge it yourself if tests pass (gh pr merge --merge). Never force-push, never delete branches.
- LAST step: write /Volumes/ToshibaODEA/lanes/animationunlimited/RESULT.md: per step done/not done, test count, PR URL, merge SHA, anything unverified.
