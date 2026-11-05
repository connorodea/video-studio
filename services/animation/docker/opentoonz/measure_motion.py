"""Prove from RENDERED frames that the layers of a beat move differently.

For every layer of every beat it takes the pixels where that layer is the visible one, finds how they moved between an
early and a late tcomposer frame (ECC affine alignment on the masked pixels), and prints that next to the motion the
plan asked for. Also writes a contact sheet.

  python3 measure_motion.py JOB_DIR SHEET.jpg [REPORT.json]

JOB_DIR holds what `au render` left behind: toonz/au_*.toonzscript, toonz/render/f.NNNN.png, images/*_layers/.
"""

import json
import re
import sys
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from video_studio.animation import animate  # noqa: E402
from video_studio.animation import motion as mo  # noqa: E402

W, H, STEP = mo.W, mo.H, mo.STEP


def load_plan(job: Path) -> list[dict]:
    js = next((job / "toonz").glob("au_*.toonzscript")).read_text()
    return json.loads(re.search(r"var plan = (\[.*\]);\nvar sprites", js).group(1))


def gray(path: Path) -> np.ndarray:
    return cv2.cvtColor(cv2.imread(str(path), cv2.IMREAD_COLOR), cv2.COLOR_BGR2GRAY)


def visible_region(masks: list[np.ndarray], i: int) -> np.ndarray:
    """Pixels where layer i is solid and no layer in front of it has any coverage (eroded, so edges are not measured)."""
    solid = masks[i] > 250
    for m in masks[i + 1 :]:
        solid &= cv2.dilate((m > 4).astype(np.uint8), np.ones((15, 15), np.uint8)) == 0
    return cv2.erode(solid.astype(np.uint8), np.ones((15, 15), np.uint8)).astype(bool)


def pose_matrix(q, anchor):
    sc, dx, dy, bs, rot, g = q  # plan poses are y-up
    a = None if anchor is None else (anchor[0] + W / 2, H / 2 - anchor[1])
    return animate.forward((sc, dx, -dy, bs, rot, g), a)


def measure(a: np.ndarray, b: np.ndarray, region: np.ndarray, patches: int = 24, h: int = 48):
    """(dx, dy, scale) of `region` between gray frames a and b, at the region's centroid; None if too small or untextured.
    Block matching: patches (2h px square) that lie wholly inside the region are searched for in frame b (normalised
    cross-correlation, +-340 px). dx, dy are the patches' median move; scale comes from regressing move on position."""
    if region.sum() < 4000:
        return None
    inner = cv2.distanceTransform(region.astype(np.uint8), cv2.DIST_L2, 3) > h
    inner[:h], inner[-h:], inner[:, :h], inner[:, -h:] = False, False, False, False  # a patch must lie inside the frame
    ys, xs = np.nonzero(inner)
    if len(xs) < patches:
        return None
    rng = np.random.default_rng(5)
    pick = rng.choice(len(xs), size=patches, replace=False)
    pos, mv = [], []
    for x, y in zip(xs[pick], ys[pick]):
        t = a[y - h : y + h, x - h : x + h]
        if t.std() < 4:
            continue  # flat patch: nothing to match
        x0, y0 = max(0, x - h - 340), max(0, y - h - 340)
        x1, y1 = min(W, x + h + 340), min(H, y + h + 340)
        res = cv2.matchTemplate(b[y0:y1, x0:x1], t, cv2.TM_CCOEFF_NORMED)
        _, score, _, loc = cv2.minMaxLoc(res)
        if score > 0.7:
            pos.append((x, y))
            mv.append((x0 + loc[0] - (x - h), y0 + loc[1] - (y - h)))
    if len(mv) < 5:
        return None
    pos, mv = np.array(pos, float), np.array(mv, float)
    cx, cy = np.nonzero(region)[1].mean(), np.nonzero(region)[0].mean()
    keep = np.ones(len(pos), bool)
    for _ in range(4):  # least squares move = a*x + b*y + c per axis, dropping patches that disagree (wrong matches)
        A = np.c_[pos, np.ones(len(pos))]
        fx = np.linalg.lstsq(A[keep], mv[keep, 0], rcond=None)[0]
        fy = np.linalg.lstsq(A[keep], mv[keep, 1], rcond=None)[0]
        res = np.hypot(A @ fx - mv[:, 0], A @ fy - mv[:, 1])
        new = res < max(3.0, 2.5 * np.median(res[keep]))
        if new.sum() < 5 or (new == keep).all():
            break
        keep = new
    dx, dy = fx @ [cx, cy, 1], fy @ [cx, cy, 1]
    return (float(dx), float(dy), float(1 + (fx[0] + fy[1]) / 2))


def silhouette(ca: np.ndarray, cb: np.ndarray, region: np.ndarray):
    """(dx, dy, scale) of a flat-coloured figure: colour-key the figure's mean colour in both colour frames and compare
    the centroids and widths of the keyed pixels. For figures whose cloth has no texture to match."""
    col = ca[region].mean(0)

    def key(c):
        m = np.abs(c.astype(np.float32) - col).sum(-1) < 70
        ys, xs = np.nonzero(m)
        return (xs.mean(), ys.mean(), np.ptp(xs) + 1) if len(xs) > 500 else None

    ka, kb = key(ca), key(cb)
    return None if ka is None or kb is None else (float(kb[0] - ka[0]), float(kb[1] - ka[1]), float(kb[2] / ka[2]))


def expected(pa, pb, anchor, c):
    ma, mb = pose_matrix(pa, anchor), pose_matrix(pb, anchor)
    cc = np.array([c[0] - W / 2, c[1] - H / 2, 1.0])
    d = (mb @ np.linalg.inv(ma) @ cc) - cc
    s = np.sqrt(abs(np.linalg.det((mb @ np.linalg.inv(ma))[:2, :2])))
    return float(d[0]), float(d[1]), float(s)


def main(job: Path, sheet: Path, report: Path | None):
    plan = [p for p in load_plan(job) if "layers" in p]
    frames = sorted((job / "toonz" / "render").glob("f*.png"))
    row0, rows, out, thumbs = 0, [], [], []
    for p in plan:
        n = len(p["layers"][0]["poses"])
        i0, i1 = 2, n - 3  # drawings well inside the beat
        fa, fb = frames[row0 + i0 * STEP], frames[row0 + i1 * STEP]
        ga, gb = gray(fa), gray(fb)
        ca, cb = cv2.imread(str(fa)), cv2.imread(str(fb))
        # a layer's mask sits next to its picture: L0_far.png -> M0_far.png (paths are the container's /work)
        local = [Path(str(l["src"]).replace("/work", str(job))) for l in p["layers"]]
        masks = [np.asarray(Image.open(f.with_name("M" + f.name[1:])).convert("L")) for f in local]
        for i, l in enumerate(p["layers"]):
            reg = visible_region(masks, i)
            kind = l["name"].split("_")[2]
            m = silhouette(ca, cb, reg) if kind == "figure" else measure(ga, gb, reg)
            ys, xs = np.nonzero(reg)
            e = expected(l["poses"][i0], l["poses"][i1], l["anchor"], (xs.mean(), ys.mean())) if len(xs) else None
            rows.append(
                {
                    "beat": p["name"],
                    "layer": kind,
                    "pixels": int(reg.sum()),
                    "measured_dx_dy_scale": None if m is None else [round(v, 2) for v in m],
                    "planned_dx_dy_scale": None if e is None else [round(v, 2) for v in e],
                }
            )
        row0 += n * STEP
        pts = [frames[row0 - n * STEP + int(f * (n * STEP - 1))] for f in (0, 0.5, 1.0)]
        thumbs.append((p["name"], pts, [l["src"] for l in p["layers"]]))
    for r in rows:
        print(
            f"{r['beat']} {r['layer']:7} px={r['pixels']:7}  measured {r['measured_dx_dy_scale']}  planned {r['planned_dx_dy_scale']}"
        )
    if report:
        report.write_text(json.dumps(rows, indent=2))
    # contact sheet: per beat, the layer PNGs (on magenta) and frames at 0 %, 50 %, 100 %
    tw, th = 320, 180
    cols = max(len(t[2]) for t in thumbs) + 3
    img = Image.new("RGB", (cols * tw, len(thumbs) * (th + 18)), (24, 24, 24))
    d = ImageDraw.Draw(img)
    for r, (name, pts, srcs) in enumerate(thumbs):
        y = r * (th + 18)
        d.text(
            (4, y + 2), f"{name}: layers back-to-front, then rendered frames at 0 %, 50 %, 100 %", fill=(230, 230, 230)
        )
        for c, s in enumerate(srcs):
            im = Image.open(str(s).replace("/work", str(job))).convert("RGBA").resize((tw, th))
            bg = Image.new("RGBA", im.size, (255, 0, 255, 255))
            bg.alpha_composite(im)
            img.paste(bg.convert("RGB"), (c * tw, y + 18))
        for c, f in enumerate(pts):
            img.paste(Image.open(f).convert("RGB").resize((tw, th)), ((len(srcs) + c) * tw, y + 18))
    img.save(sheet, quality=88)
    print(f"contact sheet: {sheet}")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]) if len(sys.argv) > 3 else None)
