# Media Tools

Single-purpose media processing tools registered in `src/video_studio/tools/registry.py`.

## Segmentation & Background Removal (`tools/segment.py`)

| Tool | Category | License | Description |
|---|---|---|---|
| `bg-remove-image` | image | MIT OR Apache-2.0 | Remove the background from a still image using BiRefNet (MIT) on fal/Replicate or optional local `rembg` (MIT, U2-Net Apache-2.0 / BiRefNet MIT); outputs transparent PNG/WebP, solid composite, and optional grayscale alpha mask. |
| `bg-remove-product` | image | MIT OR Apache-2.0 | Isolate a product shot with tight foreground cropping, configurable margin/square canvas, optional drop or contact shadow, and white, transparent, or custom solid background. |
| `bg-remove-video` | video | MIT OR Apache-2.0 | Remove video backgrounds via per-frame matting with motion-adaptive bidirectional temporal alpha smoothing; exports ProRes 4444 (`.mov`) or VP9 WebM with alpha, or composites onto a solid color or background image while preserving audio. |
| `video-mask` | video | Apache-2.0 | Track and segment objects across video frames from click points and/or bounding-box prompts using Meta SAM 2 (Apache-2.0) on fal/Replicate or optional local `sam2`; outputs a mask video and per-frame tracking JSON (`masks.json`). |
| `text-behind-subject` | video | MIT OR Apache-2.0 | Render styled text and/or an overlay graphic layer sandwiched between the original background and the segmented foreground subject for both images and videos. |
