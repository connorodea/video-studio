"""The edit decision list: a typed, JSON-serialisable description of the Resolve timeline.

Built from a storyboard and the voiced segments, adjustable by the director (see planedit.py),
executed by executor.py. Times are seconds; the executor converts to frames at `fps`.

Tracks:  V1 = the rendered picture, one timeline item per beat/card (so each beat can be graded or trimmed)
         V2 = transition and texture overlays (pack clips, screen-blended)
         V3 = Fusion title templates
         A1 = voiceover, A2 = music bed (pre-leveled by the finisher)
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

TRANSITION_STYLES = ("cut", "overlay")  # Resolve's own dissolves are not scriptable, so only these two
BLEND_MODES = ("screen", "add", "normal")


class EdlError(ValueError):
    pass


@dataclass
class Clip:
    kind: str  # beat | intro | chapter
    name: str
    source: str
    src_in: float
    src_out: float
    rec_in: float
    chapter: int | None = None
    motion: str | None = None

    @property
    def seconds(self) -> float:
        return self.src_out - self.src_in


@dataclass
class Overlay:
    source: str
    rec_in: float
    seconds: float
    opacity: float = 0.8
    mode: str = "screen"
    role: str = "transition"  # transition | texture
    asset_id: str | None = None


@dataclass
class Title:
    template: str | None  # path to a .setting/.drfx, or None for Resolve's built-in Text+
    text: str
    rec_in: float
    seconds: float
    role: str = "opening"  # opening | chapter
    asset_id: str | None = None


@dataclass
class AudioItem:
    role: str  # voice | music
    source: str
    rec_in: float
    src_in: float
    src_out: float
    track: int = 1


@dataclass
class Marker:
    seconds: float
    name: str
    color: str = "Blue"


@dataclass
class Look:
    lut: str | None = None  # absolute path to a .cube
    lut_id: str | None = None
    tags: list[str] = field(default_factory=list)


@dataclass
class RenderSpec:
    codec: str = "h264"  # h264 | h265
    quality: str = "youtube_1080p"
    audio: bool = False  # picture only: ffmpeg masters the audio and burns the captions
    out_dir: str = ""
    basename: str = "resolve_picture"


@dataclass
class Edl:
    name: str
    width: int = 1920
    height: int = 1080
    fps: int = 24
    clips: list[Clip] = field(default_factory=list)
    overlays: list[Overlay] = field(default_factory=list)
    titles: list[Title] = field(default_factory=list)
    audio: list[AudioItem] = field(default_factory=list)
    markers: list[Marker] = field(default_factory=list)
    look: Look = field(default_factory=Look)
    render: RenderSpec = field(default_factory=RenderSpec)
    decisions: dict = field(default_factory=dict)  # what plan_edit chose and why, kept for the record

    @property
    def seconds(self) -> float:
        return max((c.rec_in + c.seconds for c in self.clips), default=0.0)

    def frames(self, seconds: float) -> int:
        return round(seconds * self.fps)

    def validate(self) -> Edl:
        if not self.clips:
            raise EdlError("EDL has no clips")
        t = 0.0
        for i, c in enumerate(self.clips):
            if c.seconds <= 0:
                raise EdlError(f"clip {i} '{c.name}' has no length")
            if abs(c.rec_in - t) > 1 / self.fps:
                raise EdlError(f"clip {i} '{c.name}' starts at {c.rec_in:.3f}s but the previous clip ends at {t:.3f}s")
            t = c.rec_in + c.seconds
        for o in self.overlays:
            if o.mode not in BLEND_MODES:
                raise EdlError(f"overlay blend '{o.mode}' not in {BLEND_MODES}")
            if not 0 < o.opacity <= 1 or o.seconds <= 0:
                raise EdlError(f"overlay {Path(o.source).name}: opacity must be in (0,1] and length positive")
        for x in (*self.overlays, *self.titles):
            if x.rec_in < 0 or x.rec_in + x.seconds > t + 1 / self.fps:
                raise EdlError(f"{type(x).__name__.lower()} at {x.rec_in:.2f}s runs outside the {t:.2f}s timeline")
        if self.render.codec not in ("h264", "h265"):
            raise EdlError("render.codec must be h264 or h265")
        return self

    # --- json ---------------------------------------------------------------
    def to_dict(self) -> dict:
        return asdict(self)

    def save(self, path: Path) -> Path:
        path.write_text(json.dumps(self.to_dict(), indent=1))
        return path

    @classmethod
    def from_dict(cls, d: dict) -> Edl:
        d = dict(d)
        parts = {"clips": Clip, "overlays": Overlay, "titles": Title, "audio": AudioItem, "markers": Marker}
        for k, kind in parts.items():
            d[k] = [kind(**x) for x in d.get(k, [])]
        d["look"] = Look(**d.get("look", {}))
        d["render"] = RenderSpec(**d.get("render", {}))
        return cls(**d)

    @classmethod
    def load(cls, path: Path) -> Edl:
        return cls.from_dict(json.loads(Path(path).read_text()))


def build(
    sb: dict,
    segs: list[dict],
    plan: dict,
    *,
    silent: str,
    voice: str | None,
    music: str | None,
    music_seconds: float | None,
    out_dir: Path,
    fps: int = 24,
    name: str | None = None,
) -> Edl:
    """Storyboard + voiced segments (each with `start` and `seconds`) + a resolved plan -> EDL.

    `plan` is the output of planedit.resolve(): {"look", "transition", "texture", "title", "render"}, each
    holding concrete asset paths already chosen from the library by tag.
    """
    e = Edl(name=name or sb.get("title", "video"), fps=fps)
    for i, s in enumerate(segs):
        label = {"beat": f"beat {i + 1:03}", "intro": "quote card", "chapter": f"chapter {s.get('chapter')} card"}[
            s["kind"]
        ]
        e.clips.append(
            Clip(
                s["kind"],
                label,
                silent,
                s["start"],
                s["start"] + s["seconds"],
                s["start"],
                s.get("chapter"),
                s.get("motion"),
            )
        )
    total = e.seconds

    lk = plan.get("look") or {}
    e.look = Look(lk.get("path"), lk.get("id"), list(lk.get("tags", [])))

    tr = plan.get("transition") or {}
    if tr.get("style") == "overlay" and tr.get("clips"):
        e.overlays += _transition_overlays(e.clips, tr, total)

    tx = plan.get("texture")
    if tx and tx.get("path"):
        e.overlays.append(
            Overlay(
                tx["path"],
                0.0,
                total,
                float(tx.get("opacity", 0.12)),
                tx.get("mode", "screen"),
                "texture",
                tx.get("id"),
            )
        )

    ti = plan.get("title") or {}
    if ti.get("enabled", True) and sb.get("title"):
        secs = min(float(ti.get("seconds", 4.0)), total)
        start = next((c.rec_in + c.seconds for c in e.clips if c.kind == "intro"), 0.0)
        if start + secs <= total:
            e.titles.append(Title(ti.get("path"), sb["title"], start, secs, "opening", ti.get("id")))

    if voice:
        e.audio.append(AudioItem("voice", voice, 0.0, 0.0, total, 1))
    if music and music_seconds:
        t = 0.0
        while t < total - 1e-6:
            take = min(music_seconds, total - t)
            e.audio.append(AudioItem("music", music, t, 0.0, take, 2))
            t += take

    for c in e.clips:
        if c.kind == "chapter":
            e.markers.append(Marker(c.rec_in, c.name, "Yellow"))
    e.markers.append(Marker(0.0, "start", "Green"))
    e.markers.append(Marker(max(total - 1 / fps, 0.0), "end", "Red"))

    r = plan.get("render") or {}
    e.render = RenderSpec(
        r.get("codec", "h264"),
        r.get("quality", "youtube_1080p"),
        bool(r.get("audio", False)),
        str(out_dir),
        r.get("basename", "resolve_picture"),
    )
    e.decisions = plan.get("decisions", {})
    return e.validate()


def _transition_overlays(clips: list[Clip], tr: dict, total: float) -> list[Overlay]:
    """Centre a pack transition clip on a boundary: every chapter card edge, or every beat cut >= min_gap apart."""
    avail = tr["clips"]
    every = tr.get("every", "chapter")
    gap = float(tr.get("min_gap", 12.0))
    out, last = [], -1e9
    for i in range(1, len(clips)):
        b = clips[i]
        if every == "chapter" and b.kind != "chapter":
            continue
        if b.rec_in - last < gap:
            continue
        src = avail[len(out) % len(avail)]
        d = min(float(src.get("duration") or 1.0), 2.0)
        start = max(0.0, min(b.rec_in - d / 2, total - d))
        out.append(
            Overlay(
                src["path"],
                start,
                d,
                float(tr.get("opacity", 0.8)),
                tr.get("mode", "screen"),
                "transition",
                src.get("id"),
            )
        )
        last = b.rec_in
    return out
