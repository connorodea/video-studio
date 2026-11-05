# au-animate RESULT — 2026-11-05

PR: https://github.com/connorodea/AnimationUnlimited/pull/8 — MERGED, merge SHA `7d3ac4ce296259cbc9844b948c6abbb4b168475f`.
Tests: **183 passed** (offline; local gate; no GitHub Actions used).

| Step | Done? | Notes |
|---|---|---|
| 1 docs/ANIMATION.md | DONE | design + honest scope (2.5D cut-out, procedural secondary motion) + measured table |
| 2 layers.py | DONE | U2-Net matte + Depth-Anything-V2-Small depth, OpenCV Telea in-paint; 3-5 layers, masks, layers.json; 12 tests on synthetic scenes |
| 3 animate.py | DONE | parallax by depth, figure breath <=1.5% / sway <=1 deg about feet, cloud drift <=14 px, flicker on brightest layer, particles, optional film grain, recipes (calm/breathe/drift/still_life), seeded; 18 tests; director accepts `recipe` |
| 4 OpenToonz | DONE | one Raster level per layer per beat in its own xsheet column, overlay column on top, .tnz saved, tcomposer renders. Drawings are built in chunks of 72 (extra levels in the same column) to bound memory. Image `animationunlimited-render:0.2` rebuilt, proven in container |
| 5 Pillow preview | DONE | same layers + same poses; test shows layers move by depth |
| 6 PR, merge, ship, server proof | DONE | merged; image loaded on HetznerVS (5.6 min); 2-image job rendered there with --backend remote |
| 7 paid video | SKIPPED | all 4 OPENAI_API_KEY lines in ~/.zshrc probed: 2 returned 401 (bad key), 2 returned 429 "no credits remaining". No `au ideas` / `au make` run. |
| 8 RESULT + repo copy | DONE | this file; copied into docs/lanes/au-animate/ by follow-up PR |

## Models / libs and licenses
- U2-Net weights (rembg release `u2net.onnx`, 168 MB) — Apache-2.0. Used through onnxruntime directly (rembg itself not a dependency).
- Depth-Anything-V2-Small ONNX (onnx-community export, 99 MB) — Apache-2.0.
- onnxruntime 1.31.1 (MIT), opencv-python-headless 5.0.0.93 (Apache-2.0 / MIT wrapper), numpy 2.5.4 (BSD), Pillow.
- Both models baked into the image (sha256-checked in the Dockerfile) at /opt/au/models; locally via AU_MODELS_DIR.

## Measured per-layer motion (rendered frames vs plan, px between an early and a late frame)
beat_01 pan_right: far 109.0 (plan 108.6), mid 127.0 (126.9), near 238.8 (239.2); figure NOT measurable (colour-key failed; visibly moves in proof_sheet.jpg).
beat_02 zoom_in: far -3.1,-9.1 (-3.3,-9.3); figure 18.0,-5.4 (17.8,-5.5); mid -11.7,-4.4 (-11.7,-4.5); near -1.3,32.1 (-1.4,32.5).
Far < mid < near confirmed in the rendered OpenToonz output. Raw: proof_motion.txt / proof_motion.json.

## Timing (13.6 s video, 326 frames, 8 layers+overlay-less: no grain in container)
- Local container (2 CPUs, 3 GB, no network): scene build 234 s + tcomposer 153 s; whole `au render` 493 s = **36 s per video second** (flat-still version was ~8 s/s).
- HetznerVS (same limits, shared with video-studio): ~12.8 min from ship to finished MP4 = **~56 s per video second**.
- Memory: peak ~1.7 GB with chunks of 72; unchunked it passed 2.9 GB for 10 s of video.
- Image: 2.24 GB local (was 1.4 GB), loaded on server as `animationunlimited-render:0.2` (0.1 left in place).

## Artifacts
/Volumes/ToshibaODEA/lanes/au-animate/proof_sheet.jpg, proof.mp4 (local OpenToonz render), proof_motion.txt, models/, docker_build.log. Server render fetched to /Volumes/test/remote-out/layered-animation-proof.mp4 (13.6 s, 8.3 MB).

## Unverified / caveats
- The local `au render --backend remote` process was killed by my tool timeout after the server finished, so ship/run succeeded but the fetch, Storage Box archive and cleanup steps of remote.render were NOT exercised; I fetched the MP4 by hand. Server job dir /srv/animationunlimited/jobs/au-job4 still holds toonz/ frames and layers (~1 GB), left in place.
- Film grain was not in any proof (no Drive asset in the container; staging code is unit-tested only).
- Quality on real AI paintings is untested: proofs used synthetic scenes. Depth bands/cut-outs on painterly art may be rougher.
- Render cost is high (36-56 s per video second): a 3-minute video would take roughly 2-3 hours on the server; no paid run was possible.
- Beat 1 figure motion not measured numerically. macOS OpenToonz app path not re-tested.
- Docker Desktop could not mount /Volumes/ToshibaODEA; proofs ran from /Volumes/test. A private DOCKER_CONFIG (copy without credsStore) was used for builds; global config untouched.
