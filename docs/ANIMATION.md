# Layered animation: from an AI reference image to an OpenToonz scene

Ruling (Connor, 2026-11-05): *"make sure we can create proper animation videos. Use the AI images as inspiration,
then use the animation software to create the animation from reference."*

Before this change the OpenToonz backend scaled and shifted **one flat still per beat**. That is a slideshow with
a camera move. This change builds a layered scene inside OpenToonz from each reference image.

## What "animation" means here (honest version)

| It is | It is not |
|---|---|
| **2.5D cut-out animation**: the reference image is split into layers, each layer is a separate Raster level in its own xsheet column, and each layer gets its own motion | Frame-by-frame redrawing of the picture |
| **Parallax**: far layers move less than near layers when the camera moves | New poses, lip sync, walking, or any change of shape inside a layer |
| **Procedural secondary motion**: breathing scale, a slow sway, cloud drift, light flicker, drifting particles, film grain | A model that understands the scene. Layers come from a matte and a depth map, so they can be wrong |
| Hand-tunable: the saved `.tnz` opens in OpenToonz and every layer is a column you can move, retime or repaint | Finished art. Cut-out edges and in-painted backgrounds are good enough for slow, dark, contemplative footage |

Limits you should expect: a figure cut out of a painterly image has a soft edge; the in-painted plate behind the
figure is a blur of nearby colour, so large parallax would show it; depth bands are slices of a monocular depth
estimate, not true geometry. Motion amplitudes are therefore small by design.

## Pipeline

```
reference image (AI, 1 per beat)
   │  layers.split()           local models only, no network, no paid API
   ▼
RGBA layers + masks + depth order  (images/<stem>_layers/, layers.json)
   │  animate.plan()           deterministic, seeded
   ▼
per-layer poses per drawing:  (scale, dx, dy, rotation°, glow level)
   │  render.toonz_script()
   ▼
.toonzscript  →  OpenToonz builds every drawing with ImageBuilder + Transform
                 layer k = Raster level k = xsheet column k  (stack order = depth)
                 overlay (particles + film grain) = the top column
   │  s.save()  →  video.tnz        (open it in OpenToonz to hand-tune)
   ▼
tcomposer renders the composite → PNG frames → ffmpeg → silent.mp4
```

The Pillow `preview` backend uses the same `layers.split()` output and the same `animate.plan()` poses, so a
preview run matches the OpenToonz run (to resampling differences).

### 1. Layers (`animationunlimited/layers.py`)

| Stage | Tool (local, free) | Output |
|---|---|---|
| Figure matte | `rembg` + U²-Net (ONNX, Apache-2.0) | soft alpha of the lone figure, cleaned with OpenCV morphology |
| Depth | Depth-Anything-V2-Small (ONNX via `onnxruntime`, Apache-2.0) | depth 0 (far) … 1 (near) per pixel |
| Depth bands | quantiles of the depth map outside the figure | 3 band masks: `far`, `mid`, `near` |
| Clean plate | OpenCV `inpaint` (Telea) | the image with the figure removed, so a moving figure does not reveal a hole |
| Fill under near layers | OpenCV `inpaint` | the far layer is opaque everywhere, so layers above it can move without exposing the canvas |

Result: 3 to 5 layers, back to front, each a full-frame 1920×1080 RGBA PNG plus an 8-bit mask, and `layers.json`
(name, file, mask, depth, order, feet anchor, mean luminance). With no figure found there are 3 depth layers.
Both models are injected through function arguments, so tests run on synthetic images with no model download.

### 2. Motion plan (`animationunlimited/animate.py`)

The camera move the director picked (`zoom_in`, `pan_left`, …) stays as the **camera track**. Each layer follows it
with its own weight, then adds its own secondary motion.

| Motion | Rule | Bounds |
|---|---|---|
| Parallax | layer pan = camera pan × (0.35 + 0.9·depth); layer zoom = 1 + (camera zoom − 1) × (0.5 + 0.9·depth) | pan is clamped so a layer never leaves its own overscan |
| Breathing | figure scale `1 + a·sin(2πft+φ)` | a ≤ 1.5 % |
| Sway | figure rotation `r·sin(2πft+φ)` about the **feet** | r ≤ 1° |
| Cloud drift | far layer slow sinusoidal `dx` | ≤ 14 px |
| Light flicker | glow overlay on the brightest layer, level from smooth noise | 4 quantised levels |
| Particles | existing dust / stars / fireflies sprites | as before |
| Grain | optional: 16 mm film grain from `/Volumes/ToshibaODEA/AnimationUnlimited-assets` | only when the file exists |

Everything is a closed-form function of the drawing index and a seed (`<job>:<beat>:<layer>`), so two runs give
identical frames. The director may name a **motion recipe** per beat (`calm`, `breathe`, `drift`, `still_life`);
recipes only scale the amplitudes above, never exceed the bounds.

### 3. OpenToonz scene (`render.toonz_script`)

* One `Raster` level per layer per beat, one **column** per layer (column 0 = farthest), the overlay on the highest
  column. Stack order in the xsheet = depth order.
* Every drawing is built in OpenToonz with `ImageBuilder` + `Transform` from the layer PNG: scale/translate for the
  parallax, `translate(-feet) · rotate · translate(feet)` for the sway.
* Known fixes kept: level names never end in a digit (`beat_01_lv`, layer suffix `_far`…), and `lv.path = png`
  after `lv.save(png)`, otherwise `tcomposer` renders blank frames.
* The scene stays a normal OpenToonz scene: open `toonz/video.tnz`, change any column, re-render.

### 4. Cost

OpenToonz builds one drawing per layer per 2 frames, so cost rises with layer count. Measured numbers are in
`docs/lanes/au-animate/RESULT.md`.

### 5. Not done (on purpose)

Frame-by-frame redrawing, lip sync, character rigging, per-limb animation, any generative video model.

## Measured (2026-11-05, arm64 container, 2 CPUs, 3 GB, no network)

Two synthetic scene images (`docker/opentoonz/make_layered_job.py`), 13.6 s of video, rendered by OpenToonz in
`animationunlimited-render:0.2`. `docker/opentoonz/measure_motion.py` compares rendered frames with the plan
(block matching on each layer's visible pixels). Move in px between an early and a late frame, measured vs planned:

| Beat | Layer | Measured dx,dy | Planned dx,dy |
|---|---|---|---|
| 1 pan_right | far | 109.0, 0.0 | 108.6, 0.0 |
| 1 | mid | 127.0, 0.0 | 126.9, 0.0 |
| 1 | near | 238.8, 0.0 | 239.2, 0.0 |
| 2 zoom_in | far | -3.1, -9.1 | -3.3, -9.3 |
| 2 | figure | 18.0, -5.4 | 17.8, -5.5 |
| 2 | mid | -11.7, -4.4 | -11.7, -4.5 |
| 2 | near | -1.3, 32.1 | -1.4, 32.5 |

The beat 1 figure could not be measured (colour-key method failed); it is visibly moving in `proof_sheet.jpg`.
Cost: 36 s of render time per video second here (scene build 234 s, tcomposer 153 s for 326 frames). Peak memory
about 1.7 GB with drawings built in chunks of 72; unchunked it rose past 2.9 GB for 10 s of video.
