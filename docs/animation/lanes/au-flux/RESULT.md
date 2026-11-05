# au-flux RESULT (2026-11-05)

**Done. FLUX schnell on Replicate is the default image provider. PR #13 merged, merge SHA 55ee7478d04bdc6aa689bebf6e917719e9c5a2b3.**

## Verified prices (full table + sources: docs/IMAGE_PROVIDERS.md)
| Provider | Price | Status | Source |
|---|---|---|---|
| Replicate flux-schnell | $3 per 1000 images = $0.003 | verified | https://replicate.com/black-forest-labs/flux-schnell |
| fal fal-ai/flux/schnell | $0.003 per megapixel, billed in whole MP; we send 1280x720 (<1 MP) = $0.003 | verified | api.fal.ai/v1/models/pricing + https://fal.ai/models/fal-ai/flux/schnell |
| Runware runware:100@1 | "~$0.0018 per megapixel" (~$0.0019 at 1344x768) | **unverified** (page examples show $0.0006 for 720p; real cost needs a billed call, no key) | https://runware.ai/models/bfl-flux-1-schnell |
| OpenAI gpt-image-2 | $0.041 medium | unverified (third-party tables) | none |

## Setting
- `AU_IMAGE_PROVIDER=replicate|fal|runware|openai`, default `replicate`.
- Fallback: replicate -> fal -> runware (chosen provider first, rest in that order) on missing key or HTTP 401/402/403 (429 after 4 tries). Other errors raise. A dead provider is skipped for the rest of the run. openai is never a fallback.
- Output 16:9 PNG: Replicate/Runware 1344x768; fal 1280x720 (1344x768 would bill 2 MP). WEBP/JPEG converted to PNG.
- `au make` prints the cost from the table (e.g. 8 images -> "≈$0.02; replicate"; "unverified" shown only for Runware/OpenAI).

## Reference support
| Provider | Reference? |
|---|---|
| Replicate | Only FLUX Redux: image in, NO prompt. Output is a variation of the key art. Opt-in: `AU_IMAGE_REFERENCE=redux` |
| fal | Redux is also image-only; IP-Adapter needs flux-general at $0.075/MP (25x). Not used. |
| Runware | seedImage img2img exists, untested (no key). Not used. |
Default = no reference: style_bible appended to every prompt; storyboard gets `image_generation: {"replicate/none": N}` ("none" = no reference).

## Live test (real Replicate key, key never printed)
2 images, about $0.006 (schnell $0.003 + redux-schnell $0.003). Both 1344x768 PNG. Files: key_art.png, ref_guided.png, proof.jpg in this folder. Redux ignored my new scene ("staircase") and returned the same cliff/figure: that is why it is opt-in. Billing not read back from the account.

## Tests
Full suite on the rebased head: 232 passed, 1 skipped, 1 failed (test_resolve plan_edit test, from the resolve lane, relied on the old default image path); fixed with `AU_IMAGE_PROVIDER=openai` in that test, re-ran test_resolve: 23 passed. Not re-run as one full pass after that one-line fix. 27 new tests in tests/test_images.py (HTTP mocked). Test bug found and fixed on the way: an infinite poll loop in my own test (8 GB) — killed.

## Not verified
fal and Runware requests: mocked HTTP only. Runware price.

## FilmFusion
No branch `feat/unify-animationunlimited` exists in /Users/connorodea/Developer/FilmFusion (local) or on connorodea/video-studio (GitHub API: 404) at 2026-11-05 ~13:50.

## Other
README Setup/providers text updated. Local `.venv` in the worktree (gitignored). Worktree: /Volumes/ToshibaODEA/worktrees/AnimationUnlimited/feat-flux-images.
