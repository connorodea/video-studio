"""Split one reference image into 3-5 RGBA layers, back to front, with local free models only.

  figure matte   U2-Net (the rembg weights, Apache-2.0) run through onnxruntime
  depth          Depth-Anything-V2-Small (Apache-2.0) run through onnxruntime
  clean plate    OpenCV Telea in-painting, so a moving layer never exposes a hole

Both models are plain function arguments (`matte_fn`, `depth_fn`: RGB uint8 array -> float32 0..1 map), so the
tests run on synthetic images with no model download. Put the .onnx files in `models_dir()`.
"""

from __future__ import annotations

import json
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from . import motion as mo
from .env import get as env_get

W, H = mo.W, mo.H
MODEL_FILES = {"depth": "depth_anything_v2_small.onnx", "matte": "u2net.onnx"}
BAND_NAMES = {2: ["far", "near"], 3: ["far", "mid", "near"], 4: ["far", "midfar", "midnear", "near"]}
MIN_FIGURE, MAX_FIGURE = 0.004, 0.6  # matte area, as a fraction of the frame, that counts as "a figure"
REVEAL = 80  # px of the back layer behind a nearer band that are in-painted (the most a layer can uncover)
BLEED = 7  # px a band's alpha extends under the nearer band, so moving layers show no seam


def models_dir() -> Path:
    return Path(env_get("AU_MODELS_DIR", Path.home() / ".cache" / "animationunlimited" / "models"))


# --- local models ------------------------------------------------------------------
_sessions: dict[str, object] = {}


def _session(kind: str):
    if kind not in _sessions:
        import onnxruntime as ort

        path = models_dir() / MODEL_FILES[kind]
        if not path.exists():
            raise RuntimeError(f"{path} not found. Download it (see docs/ANIMATION.md) or set AU_MODELS_DIR.")
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = int(env_get("AU_ORT_THREADS", "2"))
        _sessions[kind] = ort.InferenceSession(str(path), opts, providers=["CPUExecutionProvider"])
    return _sessions[kind]


_MEAN, _STD = np.array([0.485, 0.456, 0.406], np.float32), np.array([0.229, 0.224, 0.225], np.float32)


def _onnx_map(kind: str, rgb: np.ndarray, size: tuple[int, int]) -> np.ndarray:
    """Run an ImageNet-normalised ONNX model on rgb resized to size=(w, h); returns its first output as 2-D."""
    x = cv2.resize(rgb, size, interpolation=cv2.INTER_AREA).astype(np.float32) / 255
    x = ((x - _MEAN) / _STD).transpose(2, 0, 1)[None]
    s = _session(kind)
    out = s.run(None, {s.get_inputs()[0].name: x})[0]
    return np.squeeze(out).astype(np.float32)


def _norm(a: np.ndarray) -> np.ndarray:
    lo, hi = float(a.min()), float(a.max())
    return (a - lo) / (hi - lo) if hi - lo > 1e-6 else np.zeros_like(a)


def model_matte(rgb: np.ndarray) -> np.ndarray:
    """Salient-subject probability 0..1 at the size of rgb (U2-Net)."""
    return cv2.resize(
        _norm(_onnx_map("matte", rgb, (320, 320))), (rgb.shape[1], rgb.shape[0]), interpolation=cv2.INTER_CUBIC
    ).clip(0, 1)


def model_depth(rgb: np.ndarray) -> np.ndarray:
    """Relative depth 0 (far) .. 1 (near) at the size of rgb (Depth-Anything-V2-Small)."""
    h, w = rgb.shape[:2]
    tw = 518
    th = max(14, round(tw * h / w / 14) * 14)
    return cv2.resize(_norm(_onnx_map("depth", rgb, (tw, th))), (w, h), interpolation=cv2.INTER_CUBIC).clip(0, 1)


# --- layer building ----------------------------------------------------------------
def _load(src: Path) -> np.ndarray:
    im = Image.open(src).convert("RGB")
    s = max(W / im.width, H / im.height)
    if (im.width, im.height) != (W, H):
        im = im.resize((round(im.width * s), round(im.height * s)), Image.LANCZOS)
        l, t = (im.width - W) // 2, (im.height - H) // 2
        im = im.crop((l, t, l + W, t + H))
    return np.asarray(im)


def _figure(matte: np.ndarray) -> np.ndarray | None:
    """Binary figure mask (uint8 0/1) from a soft matte: cleaned, main bodies only. None when there is no figure."""
    b = (matte > 0.5).astype(np.uint8)
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))
    b = cv2.morphologyEx(cv2.morphologyEx(b, cv2.MORPH_OPEN, k), cv2.MORPH_CLOSE, k)
    n, lab, stats, _ = cv2.connectedComponentsWithStats(b, connectivity=8)
    if n < 2:
        return None
    areas = stats[1:, cv2.CC_STAT_AREA]
    keep = [i + 1 for i, a in enumerate(areas) if a >= 0.25 * areas.max()]
    b = np.isin(lab, keep).astype(np.uint8)
    frac = b.mean()
    return b if MIN_FIGURE <= frac <= MAX_FIGURE else None


def _soft(binary: np.ndarray, sigma: float = 1.6) -> np.ndarray:
    """0..255 uint8 soft alpha with a short feathered edge."""
    inner = cv2.erode(binary, np.ones((3, 3), np.uint8))
    return (cv2.GaussianBlur(inner.astype(np.float32), (0, 0), sigma) * 255).clip(0, 255).astype(np.uint8)


def _inpaint(rgb: np.ndarray, hole: np.ndarray) -> np.ndarray:
    """rgb with the `hole` pixels (bool) filled from their surroundings. Runs at half size: the hole is a smear anyway."""
    if not hole.any():
        return rgb
    if hole.mean() > 0.97:
        return rgb
    h, w = hole.shape
    small = cv2.resize(rgb, (w // 2, h // 2), interpolation=cv2.INTER_AREA)
    mask = cv2.resize(hole.astype(np.uint8) * 255, (w // 2, h // 2), interpolation=cv2.INTER_NEAREST)
    filled = cv2.inpaint(small, mask, 6, cv2.INPAINT_TELEA)
    up = cv2.resize(filled, (w, h), interpolation=cv2.INTER_CUBIC)
    out = rgb.copy()
    out[hole] = up[hole]
    return out


def _bands(depth: np.ndarray, valid: np.ndarray, n: int) -> np.ndarray:
    """Band label 0 (far) .. n-1 (near) for every pixel, from depth quantiles over `valid`. A plateau of equal depth
    (a flat sky is often exactly 0) stays whole in one band instead of emptying its neighbour. A (nearly) flat depth
    map says nothing, so the picture is cut into horizontal bands instead (top = far, as in a landscape)."""
    h, w = depth.shape
    vals = depth[valid] if valid.any() else depth.ravel()
    d = depth
    if float(np.ptp(vals)) < 0.03:
        d = np.tile(np.linspace(0, 1, h, dtype=np.float32)[:, None], (1, w))
        vals = d[valid] if valid.any() else d.ravel()
    cuts, rest = [], vals
    for left in range(n, 1, -1):
        if rest.size == 0:
            break
        q = float(np.quantile(rest, 1 / left))
        cuts.append(q)
        rest = rest[rest > q]
    lab = np.digitize(d, cuts, right=True).astype(np.uint8)  # ties go to the lower (farther) band
    return cv2.medianBlur(lab, 15)  # no salt-and-pepper bands from depth noise


def _luma(rgb: np.ndarray, alpha: np.ndarray) -> float:
    y = (rgb @ np.array([0.299, 0.587, 0.114], np.float32)) / 255
    w = alpha.astype(np.float32) / 255
    return float((y * w).sum() / max(1.0, w.sum()))


def split(src: Path, out_dir: Path, *, bands: int = 3, depth_fn=None, matte_fn=None) -> list[dict]:
    """Write the layers of `src` to out_dir (L<order>_<name>.png, M<order>_<name>.png, layers.json) and return the
    manifest, back to front. Each entry: name, kind, order, depth, file, mask, luma, and `anchor` (the feet) for the figure."""
    bands = min(max(bands, 3), 4)
    depth_fn, matte_fn = depth_fn or model_depth, matte_fn or model_matte
    out_dir.mkdir(parents=True, exist_ok=True)
    rgb = _load(src)
    depth = np.asarray(depth_fn(rgb), np.float32)
    fig = _figure(np.asarray(matte_fn(rgb), np.float32))
    hole_fig = cv2.dilate(fig, np.ones((13, 13), np.uint8)).astype(bool) if fig is not None else np.zeros((H, W), bool)
    plate = _inpaint(rgb, hole_fig)  # the picture with the figure removed
    lab = _bands(depth, ~hole_fig, bands)
    present = [i for i in range(bands) if ((lab == i) & ~hole_fig).any()]
    if len(present) < 2:  # depth gave one band only: cut by height instead
        lab = _bands(np.zeros((H, W), np.float32), ~hole_fig, bands)
        present = [i for i in range(bands) if ((lab == i) & ~hole_fig).any()]
    names = BAND_NAMES.get(len(present), BAND_NAMES[bands][: len(present)])

    items, prev = [], 0.0  # (depth, kind, rgb, alpha, anchor): bands in order, then the figure slotted in by its depth
    for rank, i in enumerate(present):
        band = ((lab == i) & ~hole_fig).astype(np.uint8)
        prev = max(prev, float(depth[band.astype(bool)].mean()))  # band depth never goes down the stack
        if (
            rank == 0
        ):  # the back layer is opaque everywhere; nearer content next to it is in-painted so its edges can be revealed
            near = cv2.distanceTransform((1 - band).astype(np.uint8), cv2.DIST_L2, 3)
            img, alpha = _inpaint(plate, (near <= REVEAL) & (band == 0)), np.full((H, W), 255, np.uint8)
        else:  # a band's alpha reaches BLEED px under the band in front of it
            grown = cv2.dilate(band, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * BLEED + 1,) * 2))
            alpha, img = _soft(np.minimum(grown, ((lab >= i) | (band > 0)).astype(np.uint8))), plate
        items.append((prev, names[rank], img, alpha, None))
    if fig is not None:
        ys, xs = np.nonzero(fig)
        foot = ys >= ys.max() - max(2, int(0.03 * (ys.max() - ys.min())))
        fd = float(np.median(depth[fig.astype(bool)]))
        at = sum(1 for it in items if it[0] <= fd)  # behind every band that is no nearer than the figure
        items.insert(max(at, 1), (fd, "figure", rgb, _soft(fig), [round(float(xs[foot].mean()), 1), float(ys.max())]))

    manifest = []
    for order, (d, kind, img, alpha, anchor) in enumerate(items):
        stem = f"{order}_{kind}"
        f, m = out_dir / f"L{stem}.png", out_dir / f"M{stem}.png"
        Image.fromarray(np.dstack([img, alpha]), "RGBA").save(f)
        Image.fromarray(alpha, "L").save(m)
        e = {
            "name": stem,
            "kind": kind,
            "order": order,
            "depth": round(d, 4),
            "file": str(f),
            "mask": str(m),
            "luma": round(_luma(img, alpha), 4),
        }
        if anchor:
            e["anchor"] = anchor
        manifest.append(e)
    (out_dir / "layers.json").write_text(json.dumps(manifest, indent=2))
    return manifest


def load(out_dir: Path) -> list[dict]:
    """The manifest of a split, with file paths re-based on out_dir (the folder may have moved machines)."""
    ls = json.loads((out_dir / "layers.json").read_text())
    for e in ls:
        e["file"], e["mask"] = str(out_dir / Path(e["file"]).name), str(out_dir / Path(e["mask"]).name)
    return ls
