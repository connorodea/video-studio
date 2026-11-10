# License audit (VS-01-001 / VS-01-002)

Checked 2026-10-21 from primary sources: GitHub license API (`gh api repos/<r>/license`),
Hugging Face model API (`cardData.license`), PyPI metadata, and `ffmpeg -version` inside our image.
This is an engineering review, not legal advice. Items marked **Counsel** need a lawyer before a
commercial launch.

> Correction: an earlier draft of this file said Whisper weights were CC-BY-NC-4.0. That was wrong.
> openai/whisper (code and weights) is MIT, and Systran/faster-whisper-small is MIT.

## Policy

1. Copyleft (GPL) components run **only as separate programs** (subprocess or separate container),
   never imported into `video_studio`. Our code stays under our own license.
2. Every media asset carries provenance (source, license, URL, author) in the timeline.
3. Non-commercial or source-available-with-restrictions code is reference-only: no copying.

## Upstream code (pinned for reference)

| Project | License | Pinned commit | Use |
|---|---|---|---|
| harry0703/MoneyPrinterTurbo | MIT (re-checked 2026-10-26) | `6992380c5e82` | Two files adapted (see below); MIT notice in `THIRD_PARTY_NOTICES.md`. Their bundled songs and fonts are **not** used. |
| jongan69/ClipCaptionAI | MIT | `43d24a2c5fe0` | Reference only. |
| SYSTRAN/faster-whisper | MIT | `9e472ae9de8b` | Candidate for word-level caption timing (VS-03-004). |
| openai/whisper | MIT (code + weights) | `86098128c0b4` | Weights usable commercially. |
| thewh1teagle/kokoro-onnx | MIT | `3596b2676428` | TTS candidate; **pulls GPL-3 phonemizer** (see below). |
| hexgrad/kokoro | Apache-2.0 | `dfb907a02bba` | Reference. |
| rhasspy/piper | MIT, **archived** | `73c04d81d559` | Not used (unmaintained). |
| OHF-Voice/piper1-gpl | GPL-3.0 | `619f513580c0` | Not used in-process; would need process isolation. |
| jamiepine/voicebox (fork connorodea/voicebox) | MIT (GitHub license API, both repos, 2026-10-27) | `8af7efe62fab` | Bring-your-own TTS over its REST API only (docs/VOICEBOX.md). **No code vendored**; each tenant runs their own server. |
| remotion-dev/remotion | Remotion License (company license required above a size) | `1ca84d5657ac` | **Not adopted.** |
| IgorShadurin/app.yumcut.com | PolyForm Noncommercial 1.0.0 | `7423bb9f09b6` | **Do not reuse.** UX reference only. |

### Adapted code

| Our file | Upstream file (MoneyPrinterTurbo `6992380c5e82`) | License | Obligation |
|---|---|---|---|
| `src/video_studio/script_text.py` | `app/utils/utils.py::split_string_by_punctuations`, `app/models/const.py::PUNCTUATIONS` | MIT | Keep the header and the notice in `THIRD_PARTY_NOTICES.md` |
| `src/video_studio/providers/pixabay.py` | `app/services/material.py::search_videos_pixabay` | MIT | Same |

Not taken from MoneyPrinterTurbo: `resource/songs/*.mp3` (no license; README says they come from YouTube videos),
`resource/fonts/MicrosoftYaHei*`, `STHeiti*` (proprietary), `BeVietnamPro*`, `Charm*`, `UTM Kabel KT` (no license
file shipped). Feature map: `docs/integrations/MONEYPRINTERTURBO.md`.

## Model weights

| Model | License | HF revision |
|---|---|---|
| hexgrad/Kokoro-82M | Apache-2.0 | `f3ff3571791e` |
| onnx-community/Kokoro-82M-v1.0-ONNX | Apache-2.0 | `1939ad2a8e41` |
| Systran/faster-whisper-small | MIT | `536b0662742c` |
| Systran/faster-whisper-base (multilingual; speech recognition for uploads and voiceovers) | MIT | `ebe41f70d5b6` |

## Runtime binaries and libraries in use

| Component | License | How we use it | Obligation |
|---|---|---|---|
| FFmpeg 7.1.5 (Debian, `--enable-gpl --enable-libx264`) | GPL-2.0+ build | Separate process | If the image is **distributed** to customers (self-hosted sales), provide FFmpeg/x264 source or a written offer. **Counsel** for the distribution model. |
| eSpeak NG 1.52 | GPL-3.0 | Separate process | Same as FFmpeg. Output audio is not covered by the GPL. |
| phonemizer 3.4 (dep of kokoro-onnx) | GPL-3.0 | Only inside `services/kokoro_tts` (own uv project, separate process); a test asserts the main process never imports it | Sidecar is GPL-3.0-or-later; distribute its source with it. |
| espeakng-loader | MIT | — | — |
| DejaVu Sans Bold (bundled font) | Bitstream Vera license + public-domain changes | Embedded in renders | License file shipped at `src/video_studio/assets/fonts/DejaVu-LICENSE.txt`. |
| cryptography | Apache-2.0 OR BSD-3-Clause (PyPI metadata) | Imported: seals tenant secrets (Voicebox token) | Keep the license files in distributions. |
| Python deps (FastAPI, SQLAlchemy, psycopg, Celery, Pillow, httpx, Alembic) | MIT / BSD / LGPL-3 (psycopg) / HPND (Pillow) | Imported | psycopg is LGPL-3: dynamic use is fine; do not modify-and-ship without source. |
| PySceneDetect 0.7.3 (`scenedetect==0.7.3`, pinned in `pyproject.toml`; UPS-680, checked 2026-11-10 from installed metadata and upstream `LICENSE` at tag v0.7.3) | BSD-3-Clause | Imported lazily in `video_studio.scenes` (scene cuts for `video-studio scenes`, `clips --video`, `repurpose --snap-scenes`) | Keep the BSD-3 notice (`THIRD_PARTY_NOTICES.md`) in any distribution. No copyleft. |
| opencv-python 5.0.0.93 (transitive dependency of PySceneDetect, pinned in `uv.lock`; checked 2026-11-10) | Apache-2.0 for OpenCV, plus bundled **LGPL-2.1** FFmpeg and other LGPL/MIT libraries (`LICENSE-3RD-PARTY.txt` in the wheel) | Imported in-process by PySceneDetect | Keep the Apache-2.0 and LGPL notices. The bundled FFmpeg is LGPL-2.1 (not the GPL build above): dynamic use is fine, but if the image is distributed, the same **Counsel** source-offer question applies. Engineering note: PyAV (`av`, BSD-3, bundled with the `asr` extra) also ships FFmpeg dylibs; with both loaded, macOS prints duplicate Objective-C class warnings. Harmless so far, but watch for crashes. |

## Media sources

| Source | License | Notes |
|---|---|---|
| Procedural backgrounds | Original generated work | Default offline mode. |
| Pexels | Pexels License (free commercial use, no attribution required) | We still store author + URL. Pexels forbids reselling unmodified clips and implying endorsement. |
| Pixabay (`VS_MEDIA_PROVIDER=pixabay`, opt-in) | Pixabay Content License (free commercial use, no attribution required) | We store author + page URL. The license forbids selling unaltered copies and implying endorsement; footage of identifiable people, brands or artworks can carry third-party rights. |
| Replicate: FLUX.1 [schnell] images (`black-forest-labs/flux-schnell`, default) | Apache-2.0 weights; outputs owned by the requester under Replicate's terms | AI images (`VS_MEDIA_PROVIDER=replicate`). Provenance `replicate:<model>`. Audited 2026-10-26; no new Python dependency (plain httpx). |
| Replicate: Wan 2.2 image-to-video (`wan-video/wan-2.2-i2v-fast`, default) | Apache-2.0 weights; outputs owned by the requester under Replicate's terms | First-scene clips animated from a FLUX still. Changing `VS_REPLICATE_*_MODEL` needs a new row here: check the model's license page first. |
| fal.ai: FLUX.1 [schnell] images, LTX-Video clips | Apache-2.0 / OpenRAIL-M | Optional backup to Replicate. |
| FilmFusion 2024 effects library | Owner attestation (`attested-by-owner-2026-10-24`) | Connor attests commercial licenses; recorded in `docs/licenses/FILMFUSION_2024_ASSETS.md`, per-asset provenance in `src/video_studio/assets/effects-manifest.json`. Purchase records are not in the repo. |

## Open items

- **Counsel:** distribution model for self-hosted customers (GPL source-offer duties for FFmpeg/x264/eSpeak NG).
- Automated gate: fail the build if a new dependency has a GPL/AGPL/non-commercial license and is
  imported in-process (planned: `scripts/license_check.py`).
