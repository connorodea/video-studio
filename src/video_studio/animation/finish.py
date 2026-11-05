"""Post-process the silent video with assets from the library: a LUT, a film-grain overlay, transition clips.

Runs between `render` and `mux`. A format's "assets" block says what to look for, by tag:

  "assets": {"lut": ["cinematic"], "overlay": ["grain"], "overlay_opacity": 0.18, "overlay_mode": "screen",
             "transition": ["film-burn"], "transition_opacity": 0.8, "music": ["bed", "ambient"]}

Every choice is made with `assets.pick`, seeded by the format name so a channel keeps one look, and is
written to work/finish.json. Library overlays carry no alpha channel, so they are blended (screen by
default, which only ever adds light), not composited. With no matching transition clip the picture keeps
the cross-dissolve the renderer already made.
"""

from __future__ import annotations

import json
from pathlib import Path

from . import assets, media
from . import motion as mo

TRAN_MIN_GAP = 2.0  # seconds a beat must last for a transition clip to be centred on its start
TRAN_MAX_COUNT = 200


def _esc(p: Path) -> str:
    return str(p).replace("\\", "/").replace(":", r"\:").replace("'", r"\'")


def _resolve(category: str, override: str | None, tags, seed: str, lib: dict, **kw) -> Path | None:
    if override:
        p = Path(override)
        if p.exists():
            return p
        e = assets.find(override, lib)
        if e and e["category"] == category and assets.usable(e):
            return assets.path_of(e, Path(lib["root"]))
        raise RuntimeError(f"--{category} '{override}' is neither a file nor a usable library {category}")
    e = assets.pick(category, tags, seed=seed, lib=lib, **kw) if tags else None
    return assets.path_of(e, Path(lib["root"])) if e else None


def choose(fmt: dict, lut: str | None = None, overlay: str | None = None, lib: dict | None = None) -> dict:
    """Pick the assets for this format; returns {"lut": Path|None, "overlay": ..., "transitions": [Path], ...}."""
    spec = fmt.get("assets") or {}
    lib = lib or assets.load()
    seed = fmt.get("name", "")
    tr_tags = spec.get("transition") or []
    tr = (
        [
            e
            for e in lib["items"]
            if e["category"] == "transition"
            and assets.usable(e)
            and e["ext"] in assets.VIDEO_EXT
            and (not tr_tags or set(tr_tags) & set(e["tags"]))
        ]
        if tr_tags
        else []
    )
    tr.sort(key=lambda e: (e["name"], e["id"]))
    return {
        "lut": _resolve("lut", lut, spec.get("lut"), seed, lib),
        "overlay": _resolve("overlay", overlay, spec.get("overlay"), seed, lib, kind="video"),
        "overlay_opacity": float(spec.get("overlay_opacity", 0.2)),
        "overlay_mode": spec.get("overlay_mode", "screen"),
        "transitions": [assets.path_of(e, Path(lib["root"])) for e in tr],
        "transition_opacity": float(spec.get("transition_opacity", 0.8)),
    }


def music_for(fmt: dict, given: str | None, lib: dict | None = None) -> str | None:
    """The music bed: `given` if the user passed one, else the library's pick for the format's tags."""
    if given:
        return given
    tags = (fmt.get("assets") or {}).get("music")
    if not tags:
        return None
    lib = lib or assets.load()
    e = assets.pick("music", tags, seed=fmt.get("name", ""), lib=lib)
    return str(assets.path_of(e, Path(lib["root"]))) if e else None


def boundaries(segs: list[dict]) -> list[float]:
    """Times where one picture beat hands over to the next and the new beat lasts long enough for a clip."""
    out = []
    for prev, s in zip(segs, segs[1:]):
        if prev["kind"] == "beat" and s["kind"] == "beat" and s["seconds"] >= TRAN_MIN_GAP:
            out.append(s["start"])
    return out[:TRAN_MAX_COUNT]


def _enc(extra: list[str]) -> list[str]:
    return ["-c:v", "libx264", "-preset", "veryfast", "-crf", "12", "-pix_fmt", "yuv420p", "-r", str(mo.FPS), *extra]


def transition_track(clips: list[Path], times: list[float], total: float, work: Path) -> Path | None:
    """One 1080p video, black except for a clip centred on each boundary time, ready to be screen-blended."""
    work.mkdir(parents=True, exist_ok=True)
    parts, t, i = [], 0.0, 0
    scale = f"scale={mo.W}:{mo.H}:force_original_aspect_ratio=increase,crop={mo.W}:{mo.H},setsar=1"
    for k, at in enumerate(times):
        clip = clips[k % len(clips)]
        d = min(media.duration(clip), 2.5)
        start = max(at - d / 2, t)
        if start + d > total:
            break
        if start > t:
            gap = work / f"gap_{i:03}.mp4"
            media.run(
                [
                    "ffmpeg",
                    "-y",
                    "-loglevel",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    f"color=c=black:s={mo.W}x{mo.H}:r={mo.FPS}",
                    "-t",
                    f"{start - t:.3f}",
                    *_enc([str(gap)]),
                ]
            )
            parts.append(gap)
        seg = work / f"tran_{i:03}.mp4"
        media.run(
            [
                "ffmpeg",
                "-y",
                "-loglevel",
                "error",
                "-i",
                str(clip),
                "-t",
                f"{d:.3f}",
                "-an",
                "-vf",
                f"fps={mo.FPS},{scale}",
                *_enc([str(seg)]),
            ]
        )
        parts.append(seg)
        t, i = start + d, i + 1
    if not parts:
        return None
    if total > t:
        tail = work / "gap_tail.mp4"
        media.run(
            [
                "ffmpeg",
                "-y",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                f"color=c=black:s={mo.W}x{mo.H}:r={mo.FPS}",
                "-t",
                f"{total - t:.3f}",
                *_enc([str(tail)]),
            ]
        )
        parts.append(tail)
    lst = work / "track.txt"
    lst.write_text("".join(f"file '{p.resolve()}'\n" for p in parts))
    track = work / "track.mp4"
    media.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(track)]
    )
    return track


def grade(silent: Path, out: Path, ch: dict, track: Path | None) -> Path:
    """One ffmpeg pass: LUT, then the grain overlay, then the transition track."""
    dur = media.duration(silent)
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", str(silent)]
    nxt, chain, g = 1, "[0:v]", []
    if ch.get("lut"):
        g.append(f"{chain}lut3d=file='{_esc(ch['lut'])}':interp=tetrahedral[g0]")
        chain = "[g0]"
    layers = []
    if ch.get("overlay"):
        cmd += ["-stream_loop", "-1", "-i", str(ch["overlay"])]
        layers.append((nxt, ch["overlay_mode"], ch["overlay_opacity"]))
        nxt += 1
    if track:
        cmd += ["-i", str(track)]
        layers.append((nxt, "screen", ch["transition_opacity"]))
    for n, (idx, mode, op) in enumerate(layers):
        g.append(
            f"[{idx}:v]fps={mo.FPS},scale={mo.W}:{mo.H}:force_original_aspect_ratio=increase,"
            f"crop={mo.W}:{mo.H},setsar=1,format=gbrp[l{n}]"
        )
        g.append(f"{chain}format=gbrp[b{n}]")
        g.append(f"[b{n}][l{n}]blend=all_mode={mode}:all_opacity={op:.3f}:shortest=1[m{n}]")
        chain = f"[m{n}]"
    g.append(f"{chain}format=yuv420p[v]")
    media.run(cmd + ["-filter_complex", ";".join(g), "-map", "[v]", "-an", "-t", f"{dur:.3f}", *_enc([str(out)])])
    return out


def apply(
    silent: Path,
    segs: list[dict],
    fmt: dict,
    work: Path,
    lut: str | None = None,
    overlay: str | None = None,
    lib: dict | None = None,
    log=print,
) -> Path:
    """Return the finished silent video (or `silent` itself when the format and library offer nothing)."""
    ch = choose(fmt, lut, overlay, lib)
    times = boundaries(segs) if ch["transitions"] else []
    track = None
    if times:
        track = transition_track(ch["transitions"], times, media.duration(silent), work / "finish")
    if not (ch["lut"] or ch["overlay"] or track):
        log("      finish: no matching assets in the library; picture left as rendered")
        return silent
    out = grade(silent, work / "silent_finished.mp4", ch, track)
    (work / "finish.json").write_text(
        json.dumps(
            {
                "lut": str(ch["lut"]) if ch["lut"] else None,
                "overlay": str(ch["overlay"]) if ch["overlay"] else None,
                "overlay_mode": ch["overlay_mode"],
                "overlay_opacity": ch["overlay_opacity"],
                "transition_clips": len(ch["transitions"]) if track else 0,
                "transition_points": len(times) if track else 0,
            },
            indent=2,
        )
    )
    log(
        f"      finish: lut={ch['lut'].name if ch['lut'] else '-'} overlay={ch['overlay'].name if ch['overlay'] else '-'} "
        f"transitions={len(times) if track else 0}"
    )
    return out
