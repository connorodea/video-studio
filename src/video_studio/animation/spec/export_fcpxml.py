"""FCPXML 1.10 export: the spec's edit as a project for Final Cut Pro, DaVinci Resolve and Premiere.

The spine holds one asset-clip per card and beat (a gap where a card image does not exist yet). Each beat's
voice is a connected clip on lane -1 and the music bed one on lane -2 of the first spine item. Every time is
a whole number of frames written as N/Ds, as FCPXML requires. Camera moves and layer recipes are written into
each clip's <note> (FCPXML has no field for them); the NLE's own keyframes are not generated.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from math import gcd
from pathlib import Path

from .. import media
from . import timing
from .export_otio import _frames, _url, target
from .models import Production

VERSION = "1.10"
KNOWN = {23.976: (1001, 24000), 29.97: (1001, 30000), 59.94: (1001, 60000)}
NAMES = {(1920, 1080): "FFVideoFormat1080p", (3840, 2160): "FFVideoFormat3840x2160p", (1280, 720): "FFVideoFormat720p"}


def frame_duration(fps: float) -> tuple[int, int]:
    for k, v in KNOWN.items():
        if abs(fps - k) < 0.01:
            return v
    if abs(fps - round(fps)) > 1e-6:
        raise ValueError(f"fps {fps} is not a whole number or a standard NTSC rate")
    return 1, int(round(fps))


def t(frames: int, fd: tuple[int, int]) -> str:
    if frames == 0:
        return "0s"
    n, d = frames * fd[0], fd[1]
    g = gcd(n, d)
    return f"{n // g}/{d // g}s" if d // g != 1 else f"{n // g}s"


def build(spec: Production, work: Path | None = None, music: str | None = None) -> ET.ElementTree:
    tg = target(spec)
    fps = float(tg.fps)
    fd = frame_duration(fps)
    segs = timing.segments(spec, work)
    spans = _frames(segs, fps)
    total = sum(d for _, d in spans)
    root = ET.Element("fcpxml", version=VERSION)
    res = ET.SubElement(root, "resources")
    fmt_attrs = {
        "id": "r1",
        "frameDuration": t(1, fd),
        "width": str(tg.width),
        "height": str(tg.height),
        "colorSpace": "1-1-1 (Rec. 709)",
    }
    name = NAMES.get((tg.width, tg.height))
    if name and fd[0] == 1:
        fmt_attrs["name"] = f"{name}{int(fps)}"
    ET.SubElement(res, "format", **fmt_attrs)
    n_assets = [1]

    def asset(label: str, path: str, audio_s: float | None) -> str:
        n_assets[0] += 1
        rid = f"r{n_assets[0]}"
        a = {"id": rid, "name": label, "start": "0s", "format": "r1"}
        if audio_s is None:  # a still image
            a.update(duration="0s", hasVideo="1", videoSources="1")
        else:
            a.update(
                duration=t(round(audio_s * fps), fd),
                hasAudio="1",
                audioSources="1",
                audioChannels="2",
                audioRate="48000",
            )
            del a["format"]
        el = ET.SubElement(res, "asset", **a)
        ET.SubElement(el, "media-rep", kind="original-media", src=_url(path))
        return rid

    lib = ET.SubElement(root, "library")
    ev = ET.SubElement(lib, "event", name=spec.project.title[:80])
    pr = ET.SubElement(ev, "project", name=spec.project.title[:80])
    seq = ET.SubElement(
        pr,
        "sequence",
        format="r1",
        duration=t(total, fd),
        tcStart="0s",
        tcFormat="NDF",
        audioLayout="stereo",
        audioRate="48k",
    )
    spine = ET.SubElement(seq, "spine")
    first: ET.Element | None = None
    pending: list[tuple[str, str, int]] = []  # connected audio to add under `first`
    for s, (start, dur) in zip(segs, spans):
        img = s["image"]
        if s["kind"] != "beat" and work:
            cand = work / "cards" / ("intro.png" if s["kind"] == "intro" else f"chapter_{s.get('chapter', 0):02}.png")
            img = str(cand) if cand.exists() else None
        if img and Path(img).expanduser().exists():
            el = ET.SubElement(
                spine,
                "asset-clip",
                ref=asset(s["name"], img, None),
                offset=t(start, fd),
                name=s["name"],
                duration=t(dur, fd),
                start="0s",
                format="r1",
            )
        else:
            el = ET.SubElement(spine, "gap", name=s["name"], offset=t(start, fd), duration=t(dur, fd), start="0s")
        note = ET.SubElement(el, "note")
        note.text = (
            f"camera={s['camera']} layers={s['layers'] or '-'} | {s['narration']}" if s["kind"] == "beat" else s["name"]
        )
        if first is None:
            first = el
        if s["kind"] != "beat":
            ET.SubElement(el, "chapter-marker", start="0s", duration=t(1, fd), value=s["name"])
        elif s["voice"] and Path(s["voice"]).exists():
            ref = asset(f"vo {s['name']}", s["voice"], media.duration(Path(s["voice"])))
            ET.SubElement(
                el,
                "asset-clip",
                ref=ref,
                lane="-1",
                offset="0s",
                name=f"vo {s['name']}",
                duration=t(min(dur, round(media.duration(Path(s["voice"])) * fps)), fd),
                start="0s",
            )
    bed = music or spec.music.asset
    if first is not None and bed and Path(bed).expanduser().exists():
        secs = media.duration(Path(bed).expanduser())
        ref = asset(Path(bed).name, str(bed), secs)
        child = ET.Element(
            "asset-clip",
            ref=ref,
            lane="-2",
            offset="0s",
            name=Path(bed).name,
            duration=t(min(total, round(secs * fps)), fd),
            start="0s",
        )
        anchor = [i for i, c in enumerate(first) if c.tag in ("marker", "chapter-marker")]
        first.insert(anchor[0] if anchor else len(first), child)
    return ET.ElementTree(root)


def export(spec: Production, out: Path, work: Path | None = None, music: str | None = None) -> Path:
    tree = build(spec, work, music)
    ET.indent(tree, space="  ")
    out.parent.mkdir(parents=True, exist_ok=True)
    body = ET.tostring(tree.getroot(), encoding="unicode")
    out.write_text('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>\n\n' + body + "\n")
    return out
