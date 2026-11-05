# au-openai RESULT

**Status: DONE. OpenAI provider merged; one paid test video made.**

## Models
| Role | Model | Why |
|---|---|---|
| Director (chat, tools, vision) | `gpt-6-luna` | In `models.list()`. Live probe: tool call + image input worked. It rejects tools unless `reasoning_effort="none"` on chat completions, so the code sends that (`AU_DIRECTOR_REASONING` overrides; `off` omits). |
| Images | `gpt-image-2`, 1536x1024, quality `medium` | Stable, documented name and price. Newer `gpt-image-2.5/2.6-flare/sunburst` exist but their price and behaviour are unknown to me. `images.edit` with key art as reference. |

## Code
- PR: https://github.com/connorodea/AnimationUnlimited/pull/5
- Merge SHA: `6c96f7e3151f540d22aeacd25c83994caedf4a97` (merged by me, local gate green, no Actions)
- Tests: **124 passed** (`.venv/bin/python -m pytest -q`, 159 s), SDK mocked, no network. 11 new in `tests/test_providers.py`.
- `AU_PROVIDER=openai|openrouter`; default openai when `OPENAI_API_KEY` set. New module `animationunlimited/providers.py`; director/batch/cli call it. OpenRouter path unchanged.

## Test video
- Command: `au make "why the quietest moments change you the most" --minutes 2 --max-images 8 --backend preview`
- Video: `/Volumes/ToshibaODEA/lanes/au-openai/testrun/why-the-quietest-moments-change-you-the-most/the-moment-you-notice-quiet-changes-you-most.mp4`
- Duration: 154.2 s (2:34)
- Images generated: **4** (key_art + 3 beats) of the 8 cap
- Contact sheet: `/Volumes/ToshibaODEA/lanes/au-openai/contact_sheet.jpg` (16 frames, one per 10 s). Style is consistent across beats (dark painterly, same figure).
- Estimated spend: about **$0.16 images** (4 x $0.041) + reference-image input + director tokens. **Total unverified**, likely under $0.30. Check the OpenAI usage dashboard for the real number.

## Unverified / notes
1. **Image price $0.041 (medium, 1536x1024) is from third-party tables, not OpenAI's page.** `au make` prints "unverified".
2. **Key issue:** `~/.zshrc` defines `OPENAI_API_KEY` three times. Sourcing it gives the key ending `[redacted]`, which returns 401. The working key is line 571 (ends `[redacted]`). I used that for the test. Fix the zshrc order or the plain `au make` will 401.
3. The director made only **3 beats of ~125 words** for a "2 minute" request, not ~12 short beats. Audio ran 2.6 min and each image holds ~50 s. This is director prompt behaviour (beat length), not the provider. Worth a prompt fix.
4. Only the preview backend was run (no OpenToonz), as asked.
