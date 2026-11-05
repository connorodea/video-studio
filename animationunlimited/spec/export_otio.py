"""OpenTimelineIO export: the spec's edit as a .otio file for Resolve, Premiere, Final Cut and others.

V1 holds one clip per card and beat, A1 the voiceover (one clip per beat), A2 the music bed. Frame
positions come from `timing.segments`, rounded so every clip starts where the one before it ends.
Media that does not exist yet (a render has not run) becomes a MissingReference with the same name, so the
timeline still opens and relinks. Spec data an NLE has no field for (camera move, layer recipe,
narration) rides in each clip's `metadata["au"]`.
"""
from __future__ import annotations

from pathlib import Path

import opentimelineio as otio

from . import timing
from .models import Production

RT, TR = otio.opentime.RationalTime, otio.opentime.TimeRange


def target(spec: Production):
    return spec.render.targets[0]


def _url(p: str | Path) -> str:
    return Path(p).expanduser().resolve().as_uri()


def _frames(segs: list[dict], fps: float) -> list[tuple[int, int]]:
    """(start, duration) in frames; cumulative rounding keeps the picture and the voice from drifting."""
    out = []
    for s in segs:
        a, b = round(s["start"] * fps), round((s["start"] + s["seconds"]) * fps)
        out.append((a, max(1, b - a)))
    return out


def _ref(path: str | None, name: str, dur: int, fps: float, exists: bool = True):
    rng = TR(RT(0, fps), RT(dur, fps))
    if path and Path(path).expanduser().exists() and exists:
        return otio.schema.ExternalReference(target_url=_url(path), available_range=rng)
    return otio.schema.MissingReference(name=name, available_range=rng)


def build(spec: Production, work: Path | None = None, music: str | None = None) -> otio.schema.Timeline:
    fps = float(target(spec).fps)
    segs = timing.segments(spec, work)
    spans = _frames(segs, fps)
    tl = otio.schema.Timeline(name=spec.project.title, global_start_time=RT(0, fps))
    tl.metadata["au"] = {"spec_version": spec.spec_version, "format": spec.format.name, "seed": spec.seed,
                         "render_target": target(spec).model_dump(), "finisher": spec.finisher,
                         "voice": spec.voice.model_dump(), "tags": spec.project.tags,
                         "description": spec.project.description,
                         "voice_measured": all(s["measured"] for s in segs)}
    v1 = otio.schema.Track(name="V1 picture", kind=otio.schema.TrackKind.Video)
    a1 = otio.schema.Track(name="A1 voiceover", kind=otio.schema.TrackKind.Audio)
    card_img = {"intro": "intro.png"}
    for s, (start, dur) in zip(segs, spans):
        rng = TR(RT(0, fps), RT(dur, fps))
        img = s["image"]
        if s["kind"] != "beat" and work:
            f = card_img.get(s["kind"], f"chapter_{s.get('chapter', 0):02}.png")
            img = str(work / "cards" / f)
        clip = otio.schema.Clip(name=s["name"], media_reference=_ref(img, s["name"], dur, fps), source_range=rng)
        info = {"kind": s["kind"], "start_s": round(s["start"], 3), "seconds": round(s["seconds"], 3)}
        if s["kind"] == "beat":
            info.update(camera=s["camera"], layers=s["layers"], chapter=s["chapter"], narration=s["narration"])
        clip.metadata["au"] = info
        if s["kind"] in ("intro", "chapter"):
            clip.markers.append(otio.schema.Marker(name=s["name"], marked_range=TR(RT(0, fps), RT(1, fps)),
                                                   color=otio.schema.MarkerColor.GREEN))
        v1.append(clip)
        if s["kind"] == "beat":
            vo = otio.schema.Clip(name=f"vo {s['name']}", media_reference=_ref(s["voice"], f"vo {s['name']}", dur, fps),
                                  source_range=rng)
            vo.metadata["au"] = {"measured": s["measured"], "voiced_s": round(s["voiced"], 3)}
            a1.append(vo)
        else:
            a1.append(otio.schema.Gap(source_range=rng))
    tl.tracks.append(v1)
    tl.tracks.append(a1)
    bed = music or spec.music.asset
    if bed or spec.music.mood:
        total = sum(d for _, d in spans)
        a2 = otio.schema.Track(name="A2 music", kind=otio.schema.TrackKind.Audio)
        name = Path(bed).name if bed else "music: " + ", ".join(spec.music.mood)
        m = otio.schema.Clip(name=name, media_reference=_ref(bed, name, total, fps),
                             source_range=TR(RT(0, fps), RT(total, fps)))
        m.metadata["au"] = {"level_db": spec.music.level_db, "mood": spec.music.mood,
                            "ducking": spec.music.ducking.model_dump() if spec.music.ducking else None,
                            "fade_out_s": spec.music.fade_out_s}
        a2.append(m)
        tl.tracks.append(a2)
    return tl


def export(spec: Production, out: Path, work: Path | None = None, music: str | None = None) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    otio.adapters.write_to_file(build(spec, work, music), str(out))
    return out
