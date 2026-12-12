# Media Tools

Single-purpose media operations sharing the `video_studio.tools.base.Tool` contract.

## Image Tools (`video_studio.tools.image_basic`)

- `social-resize` — Resize an image to Instagram, TikTok, YouTube, X, LinkedIn, or Pinterest presets (or custom dimensions) using `fit` letterboxing, `fill` center-crop, or saliency/center `smart-crop` (pure CPU, Pillow/NumPy).
- `checkerboard` — Generate a checkerboard pattern image with configurable canvas dimensions, square pitch, and two alternating colors including alpha transparency (pure CPU, Pillow/NumPy).
- `color-extract` — Extract a deterministic k-means dominant color palette with hex codes, RGB values, and pixel percentages, plus a labeled palette swatch PNG (pure CPU, Pillow/NumPy).
- `coordinate-find` — Locate pixel and normalized percent coordinates (with bounding boxes and match scores) of a target RGB color or template patch inside an image, returning JSON and an optional annotated PNG (pure CPU, Pillow/NumPy).
- `speech-bubble` — Draw a speech or thought bubble with an angled tail pointing at `(x, y)` and auto-wrapped text rendered with the bundled DejaVu Sans Bold font on an input image or transparent canvas (pure CPU, Pillow/NumPy).
- `image-board` — Compose multiple input images into a grid moodboard with configurable columns, tile dimensions, gutters, padding, rounded corners, optional header title, and per-tile captions (pure CPU, Pillow/NumPy).
