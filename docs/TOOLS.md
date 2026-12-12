# Media Tools

Single-purpose media processing tools registered in `video_studio.tools.registry` under the shared `Tool` contract (`src/video_studio/tools/base.py`).

## Enhancement (`video_studio.tools.enhance`)

| Tool | Category | Input | Default backend | Model & license | What it does |
|---|---|---|---|---|---|
| `video-upscale` | `video` | `video/*` | Hosted (Replicate / fal.ai); optional local `realesrgan-ncnn-vulkan` | Real-ESRGAN (BSD-3-Clause) | Upscales a video 2x or 4x with Real-ESRGAN while preserving its frame rate and audio track. |
| `frame-interpolate` | `video` | `video/*` | Hosted (Replicate / fal.ai); local CPU via FFmpeg `minterpolate` | RIFE / Practical-RIFE (MIT) | Smoothly multiplies frame rate (2x/4x), hits a target FPS, or stretches clips into slow motion with optional `atempo` audio sync. |
| `depth-map` | `image` | `image/*,video/*` | Hosted (Replicate / fal.ai); optional local `torch` + `transformers` | Depth Anything V2 Small ONLY (Apache-2.0) or MiDaS (MIT) | Estimates per-pixel monocular depth for images or videos and renders grayscale or colormapped (`inferno`, `viridis`, `plasma`, `magma`, `turbo`) outputs with optional near/far inversion. Non-commercial Base/Large checkpoints are refused. |
| `pose-map` | `image` | `image/*,video/*` | Local CPU (`mediapipe`); hosted fallback (Replicate / fal.ai) | MediaPipe Pose (Apache-2.0) | Detects 33 body pose landmarks on images or videos, exporting structured keypoints JSON and an optional skeleton overlay on the source or a black canvas. |
| `noise-remove` | `audio` | `audio/*,video/*` | Local CPU (FFmpeg `arnndn` / `afftdn` via `studio.audio_fx`, or local DeepFilterNet); optional hosted DeepFilterNet | RNNoise (BSD-3-Clause), DeepFilterNet (MIT OR Apache-2.0), FFmpeg `afftdn` | Removes background noise from standalone audio or a video's audio track (copying the video stream unchanged) with optional speech EQ and two-pass EBU R128 loudness normalization. |
