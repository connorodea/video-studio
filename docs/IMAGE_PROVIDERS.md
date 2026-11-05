# Image providers

Checked 2026-11-05. Code: `animationunlimited/images.py`.

## Setting

| Env | Values | Default |
|---|---|---|
| `AU_IMAGE_PROVIDER` | `replicate` `fal` `runware` `openai` | `replicate` |
| `AU_IMAGE_REFERENCE` | `none` `redux` (Replicate only) | `none` |

Fallback order: **replicate -> fal -> runware**. The chosen provider goes first, the others follow in that
order. A provider is skipped when its key is missing, and dropped for the rest of the run when a call fails
with HTTP 401/402/403 (or 429 after 4 tries). Other errors (bad prompt, 5xx) raise: they are not quota problems.
`openai` is opt-in only: it is never a fallback and never falls back to anything.

Keys: `REPLICATE_API_TOKEN`, `FAL_KEY`, `RUNWARE_API_KEY` (not set on this Mac yet).

## Prices (FLUX.1 schnell)

| Provider | Model | Price | Per image as called | Status | Source |
|---|---|---|---|---|---|
| Replicate | `black-forest-labs/flux-schnell` | $3 per thousand output images | **$0.003** | verified | https://replicate.com/black-forest-labs/flux-schnell (page's billing data: "or around 333 images for $1") |
| fal | `fal-ai/flux/schnell` | $0.003 per megapixel, rounded up to a whole megapixel | **$0.003** at 1280x720 | verified | pricing API `https://api.fal.ai/v1/models/pricing?endpoint_id=fal-ai/flux/schnell` (unit_price 0.003, megapixels) and https://fal.ai/models/fal-ai/flux/schnell |
| Runware | `runware:100@1` (FLUX.1 [schnell]) | "~$0.0018 per megapixel" | ~$0.0019 at 1344x768 | **unverified** | https://runware.ai/models/bfl-flux-1-schnell |
| OpenAI | `gpt-image-2` | $0.005 / $0.041 / $0.165 (low / medium / high) | $0.041 | **unverified** (third-party tables) | none from OpenAI |

Why Runware is unverified: the model page says "~$0.0018 per megapixel" but its own examples show
$0.0006 for "text-to-image 720p" (0.92 MP), which is about a third of that. The real charge is only known from a billed
call (`includeCost`), and there is no key to make one. The code uses the higher number.

Related models (not used by default):

| Model | Price | Source |
|---|---|---|
| Replicate `black-forest-labs/flux-redux-schnell` | $3 per thousand (verified) | https://replicate.com/black-forest-labs/flux-redux-schnell |
| Replicate `black-forest-labs/flux-redux-dev` | $0.025 per image (verified) | https://replicate.com/black-forest-labs/flux-redux-dev |
| fal `fal-ai/flux/schnell/redux` | $0.025 per megapixel (verified, pricing API) | |
| fal `fal-ai/flux-general` (IP-Adapter) | $0.075 per megapixel (verified, pricing API) | |
| fal `fal-ai/flux-pro/v1/redux` | $0.05 per megapixel (verified, pricing API) | |

## Size

| Provider | Request | Note |
|---|---|---|
| Replicate | `aspect_ratio 16:9`, `megapixels 1`, `output_format png` | measured output size: see "Live check" below |
| fal | 1280x720 | fal bills whole megapixels. 1344x768 is 1.03 MP and would bill 2 MP ($0.006), so fal gets the exact 16:9 size just under 1 MP |
| Runware | 1344x768 | both sides are multiples of 64, as Runware requires |

Every result is re-saved as PNG with Pillow, so WEBP/JPEG answers are fine.

## Style reference support

| Provider | Reference supported? | What the code does |
|---|---|---|
| Replicate | Only via FLUX Redux, which takes an **image and no prompt** | Off by default: each beat would be a variation of the key art, not a new scene. `AU_IMAGE_REFERENCE=redux` turns it on. |
| fal | `flux/schnell/redux` is also image-only; IP-Adapter needs `flux-general` (dev model, 25x the price) | No reference |
| Runware | Image-to-image `seedImage` exists but pins the composition; not tested (no key) | No reference |
| OpenAI | `images.edit` with the key art | Unchanged |

When no reference is passed, the director appends the format's `style_bible` to every image prompt, and the
storyboard records what happened: `image_generation: {"replicate/none": 31}` (`none` = no reference;
`replicate/redux` = Redux used).

## Live check (2026-11-05, Replicate, real key)

2 images, about $0.006 total (flux-schnell $0.003 + flux-redux-schnell $0.003; the account was not
charged more than that by this lane). Both came back 1344x768 PNG. Files and `proof.jpg` (side by side) are in
`/Volumes/ToshibaODEA/lanes/au-flux/`.

Finding: the Redux image is a **variation of the key art** (same cliff, same figure, same sky). The prompt
"a lone figure on a dark staircase" could not be passed, because the model has no prompt input. That is why
Redux is opt-in (`AU_IMAGE_REFERENCE=redux`) and the default path adds the style bible to the prompt instead.

## Not verified

- Runware price (see above) and the Runware request itself: no `RUNWARE_API_KEY`, so it is tested with mocked HTTP only.
- fal request: tested with mocked HTTP only (FAL_KEY exists; no live call was made, to keep the spend to the 2 images asked for).
- Replicate's exact billing for the 2 test calls was not read back from the account.
