"""The style catalog (UPS-696): the AI video models, the video types and the reference clips that the gallery and the
agent both read. Shared by every tenant, so it holds no tenant data.

- MODELS: each model or engine, with `wired` = True only when a call path exists in this repo today (the AI-video
  providers in providers/ or the effects pack for FilmFusion). Server settings such as keys still decide whether a
  wired model actually runs on a given server.
- TYPES: plain-word video types derived from the built-in templates (video_studio.templates). A type made from a
  template that does not exist is dropped, never invented.
- Reference clips: committed in assets/catalog-references.json. Empty by default; a clip is only listed once a real
  file or URL and its cost are added. No sample is ever faked.
"""

import hashlib
import json
import re
import shutil
import statistics
import subprocess
import tempfile
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from PIL import Image, ImageDraw
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from video_studio.scenes import SceneError, detect_scenes
from video_studio.templates import TEMPLATES, Look, Template

REFERENCES_PATH = Path(__file__).parent / "assets" / "catalog-references.json"


class Model(BaseModel, frozen=True):
    id: str
    name: str
    vendor: str
    kind: Literal["ai-video", "engine"]
    wired: bool
    strengths: str


MODELS: tuple[Model, ...] = (
    Model(
        id="wan-video/wan-2.2-i2v-fast",
        name="Wan 2.2 Fast",
        vendor="Wan, via Replicate",
        kind="ai-video",
        wired=True,
        strengths="Brings a still picture to life as a short clip (the default). About 5 cents a clip at 480p.",
    ),
    Model(
        id="fal-ai/ltx-video",
        name="LTX-Video",
        vendor="Lightricks, via fal.ai",
        kind="ai-video",
        wired=True,
        strengths="Makes a short clip from a written description alone.",
    ),
    Model(
        id="filmfusion",
        name="FilmFusion",
        vendor="Video Studio",
        kind="engine",
        wired=True,
        strengths=(
            "Film look for any style: color grade, film grain, film-burn cuts, sound effects and a music bed. "
            "Needs the effects pack on the server."
        ),
    ),
    Model(
        id="animationunlimited",
        name="AnimationUnlimited",
        vendor="Private generator (not bundled)",
        kind="engine",
        wired=False,
        strengths=(
            "Animated long videos made from one topic. Not set up on this server: it needs a private "
            "generator and its keys."
        ),
    ),
)
MODEL_IDS = frozenset(m.id for m in MODELS)


class VideoType(BaseModel, frozen=True):
    id: str = Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
    name: str = Field(min_length=1, max_length=64)
    description: str = Field(min_length=1, max_length=200)
    templates: tuple[str, ...] = Field(min_length=1, description="Template ids; the first is the default")

    @property
    def default_template(self) -> str:
        return self.templates[0]


# (id, plain name, plain description, template ids). Derived from TEMPLATES, never invented.
TYPE_SPECS: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    ("shorts", "Short clip", "Phone-first clips: a few big words at a time, quick cuts.", ("karaoke", "bold")),
    ("explainer", "Explainer", "Calm narration with clear captions, for how-tos and lessons.", ("calm", "minimal")),
    ("faceless", "Voice-over with clips", "No face on camera: a narrator reads over clips.", ("bold", "calm")),
    ("documentary", "Documentary", "Quiet, film-look storytelling with warm grain.", ("vintage-film", "minimal")),
    ("product", "Product or ad", "A trailer-style promo with a bold look and a music bed.", ("cinematic", "bold")),
    ("retro", "Retro home video", "Tape noise, glitch cuts and nostalgic colors.", ("vhs", "vintage-film")),
)


def derive_types(specs, templates) -> tuple[VideoType, ...]:
    """Keep each spec whose templates all exist; a spec that names a missing template is dropped."""
    kept = []
    for type_id, name, description, template_ids in specs:
        if template_ids and all(t in templates for t in template_ids):
            kept.append(VideoType(id=type_id, name=name, description=description, templates=tuple(template_ids)))
    return tuple(kept)


TYPES: tuple[VideoType, ...] = derive_types(TYPE_SPECS, TEMPLATES)
TYPE_IDS = frozenset(t.id for t in TYPES)


class Reference(BaseModel, frozen=True):
    """A real example clip. Needs a file or a https URL, and the model and type it was made with."""

    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=80)
    model: str
    type: str
    prompt: str = Field(min_length=1, max_length=1000)
    cost_usd: float = Field(ge=0, le=50)
    created_at: datetime
    file: str | None = Field(default=None, min_length=1, max_length=500)
    url: str | None = Field(default=None, min_length=1, max_length=2048, pattern=r"^https://\S+$")

    @field_validator("model")
    @classmethod
    def _known_model(cls, v: str) -> str:
        if v not in MODEL_IDS:
            raise ValueError(f"unknown model {v!r}")
        return v

    @field_validator("type")
    @classmethod
    def _known_type(cls, v: str) -> str:
        if v not in TYPE_IDS:
            raise ValueError(f"unknown video type {v!r}")
        return v

    @model_validator(mode="after")
    def _has_media(self) -> "Reference":
        if self.file is None and self.url is None:
            raise ValueError("a reference clip needs a file or a url")
        return self


def load_references(path: Path = REFERENCES_PATH) -> tuple[Reference, ...]:
    """The reference clips on disk; a missing file means none. A bad entry is a ValueError, never skipped silently."""
    if not path.is_file():
        return ()
    data = json.loads(path.read_text(encoding="utf-8"))
    rows = data.get("references")
    if not isinstance(rows, list):
        raise ValueError("catalog references file must hold a 'references' list")
    return tuple(Reference.model_validate(row) for row in rows)


def list_models() -> list[dict]:
    return [m.model_dump() for m in MODELS]


def _type(type_id: str) -> VideoType:
    for video_type in TYPES:
        if video_type.id == type_id:
            return video_type
    raise KeyError(f"No style called {type_id!r}. Run `video-studio styles` to see the list.")


def _summary(video_type: VideoType) -> dict:
    return {
        "id": video_type.id,
        "name": video_type.name,
        "description": video_type.description,
        "templates": list(video_type.templates),
        "default_template": video_type.default_template,
    }


def list_types() -> list[dict]:
    return [_summary(t) for t in TYPES]


def _newest_first(refs) -> list[dict]:
    rows = sorted(refs, key=lambda r: r.created_at, reverse=True)
    return [r.model_dump(mode="json") for r in rows]


def type_detail(type_id: str, references) -> dict:
    """One type: its templates, its own reference clips, and "more like this".

    More like this = clips of other types made with the same models as this type's clips, so a user sees
    what else a model can do. Clips already listed are not repeated.
    """
    video_type = _type(type_id)
    refs = list(references)
    own = [r for r in refs if r.type == type_id]
    own_ids = {r.id for r in own}
    models = {r.model for r in own}
    more = [r for r in refs if r.id not in own_ids and r.model in models]
    return {
        **_summary(video_type),
        "templates": [{"id": tid, "name": TEMPLATES[tid].name} for tid in video_type.templates],
        "references": _newest_first(own),
        "more_like_this": _newest_first(more),
    }


def make_like(
    type_id: str | None = None,
    topic: str | None = None,
    *,
    from_ref: str | Path | dict | None = None,
    out_dir: str | Path | None = None,
) -> dict:
    """A ready-to-send prompt in plain words for a new video of this type or matched to a reference video.

    When `from_ref` is given (a local video file, an https:// URL, or an extracted spec dict), the prompt and look
    follow the reference's extracted format (length, pacing, shot length, hook style, caption style, structure)
    while writing a fresh script and new visuals from scratch. When `out_dir` is also given, renders the new 9:16
    MP4 into `out_dir` with our own script, images and voice.
    """
    about = topic.strip() if topic and topic.strip() else "your subject"
    if from_ref is None:
        if not type_id:
            raise ReferenceSpecError("Choose a style id or pass --from with a video file or link, then try again.")
        video_type = _type(type_id)
        template = TEMPLATES[video_type.default_template]
        prompt = (
            f"Make a video in the {video_type.name} style about {about}. {video_type.description} "
            f"Use the {template.name} look. Keep the captions short and plain."
        )
        out: dict = {"type": video_type.id, "template": template.id, "prompt": prompt}
        if out_dir is not None:
            spec = _default_spec_for_type(video_type.id, template.id)
            out.update(make_video_from_spec(spec, topic=about, out_dir=out_dir))
        return out

    spec = _coerce_spec(from_ref) if isinstance(from_ref, dict) else extract_format_spec(from_ref)
    resolved_type_id = type_id or spec.get("type") or "shorts"
    video_type = _type(resolved_type_id)
    tpl_id = spec.get("template") if spec.get("template") in TEMPLATES else video_type.default_template
    template = TEMPLATES[tpl_id]
    dur_s = round(float(spec["duration_s"]))
    pace = spec["pacing"]["pace"]
    wpm = int(spec["pacing"]["wpm"])
    scenes_n = int(spec["structure"]["scene_count"])
    avg_shot = float(spec["shot_length"]["avg_s"])
    wpc = int(spec["caption_style"]["words_per_caption"])
    hook_guidance = spec["hook_style"]["guidance"]
    prompt = (
        f"Make a video in the {video_type.name} style about {about}. "
        f"Aim for about {dur_s} seconds with a {pace} pace ({wpm} words a minute) across {scenes_n} scenes "
        f"(about {avg_shot:g} seconds per shot). {hook_guidance} "
        f"Use the {template.name} look with {wpc} words per caption. "
        "Write a fresh script and new visuals from scratch without copying any words, footage or audio."
    )
    result: dict = {
        "type": video_type.id,
        "template": template.id,
        "prompt": prompt,
        "spec": spec,
    }
    if out_dir is not None:
        result.update(make_video_from_spec(spec, topic=about, out_dir=out_dir, template_id=template.id))
    return result


# ---------------------------------------------------------------- reference video reverse-engineering


class ReferenceSpecError(ValueError):
    """Plain-English single-sentence error when a reference video or link cannot be analysed."""


STRICTNESS_IQR_RATIO = 0.25
HOOK_WINDOW_S = 30.0
AGE_BUCKETS: tuple[tuple[str, float, float], ...] = (
    ("0-3d", 0.0, 3.0),
    ("3-7d", 3.0, 7.0),
    ("7-30d", 7.0, 30.0),
    ("30-90d", 30.0, 90.0),
    ("90d+", 90.0, float("inf")),
)
MIN_BUCKET_N = 3
_YT_ID_RE = re.compile(r"(?:v=|youtu\.be/|shorts/)([A-Za-z0-9_-]{11})")


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def hhmmss(seconds: float) -> str:
    s = max(0, int(round(float(seconds))))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{sec:02d}"


def extract_video_id(url: str) -> str:
    m = _YT_ID_RE.search(url or "")
    if not m:
        raise ReferenceSpecError(
            "Could not find a video ID in that link: pass a full video link or a local MP4 file and try again."
        )
    return m.group(1)


def quantize_color(rgb: tuple[int, int, int], step: int = 32) -> tuple[int, int, int]:
    return (int(rgb[0] // step) * step, int(rgb[1] // step) * step, int(rgb[2] // step) * step)


def dominant_palette(frames: Sequence[Path], k: int = 5) -> list[dict]:
    """Dominant RGB colors across sampled frames by quantization."""
    bucket: Counter[tuple[int, int, int]] = Counter()
    for fp in frames:
        try:
            with Image.open(fp) as im:
                im_rgb = im.convert("RGB").resize((64, 36))
                pixels = im_rgb.get_flattened_data() if hasattr(im_rgb, "get_flattened_data") else im_rgb.getdata()
                for px in pixels:
                    bucket[quantize_color(px)] += 1
        except Exception:  # noqa: S112 - unreadable sample frame is skipped
            continue
    total = sum(bucket.values()) or 1
    return [
        {
            "rgb": list(rgb),
            "hex": "#{:02x}{:02x}{:02x}".format(*rgb),
            "share": round(count / total, 4),
        }
        for rgb, count in bucket.most_common(k)
    ]


def compute_cadence(transcript: Sequence[dict]) -> dict:
    """Pause distribution between consecutive transcript segments (timing only, never text)."""
    gaps: list[float] = []
    for a, b in zip(transcript, transcript[1:], strict=False):
        try:
            a_end = float(a.get("start", 0)) + float(a.get("duration", 0))
            gap = max(0.0, float(b.get("start", 0)) - a_end)
            gaps.append(gap)
        except (TypeError, ValueError):
            continue
    if not gaps:
        return {"median_gap_s": 0.0, "p90_gap_s": 0.0, "p99_gap_s": 0.0, "long_pauses": 0}
    gaps_sorted = sorted(gaps)

    def _pct(q: float) -> float:
        return gaps_sorted[min(int(q * len(gaps_sorted)), len(gaps_sorted) - 1)]

    return {
        "median_gap_s": round(statistics.median(gaps), 3),
        "p90_gap_s": round(_pct(0.9), 3),
        "p99_gap_s": round(_pct(0.99), 3),
        "long_pauses": sum(1 for g in gaps if g >= 1.5),
    }


def detect_chapter_beats(transcript: Sequence[dict], scene_times: Sequence[float], min_gap: float = 2.0) -> list[dict]:
    """Structural chapter timestamps where a transcript pause >= `min_gap` lands near a scene cut."""
    beats: list[dict] = []
    pauses: list[float] = []
    for a, b in zip(transcript, transcript[1:], strict=False):
        try:
            a_end = float(a.get("start", 0)) + float(a.get("duration", 0))
            b_start = float(b.get("start", 0))
        except (TypeError, ValueError):
            continue
        if b_start - a_end >= min_gap:
            pauses.append(b_start)
    for ts in pauses:
        near_cut = any(abs(ts - float(s)) < 3.0 for s in scene_times)
        beats.append({"timestamp": round(ts, 2), "hhmmss": hhmmss(ts), "near_scene_cut": near_cut})
    return beats


def extract_frame(video: str | Path, t: float, out_path: Path, width: int = 320) -> Path:
    """Extract a single frame at `t` seconds for palette or storyboard inspection."""
    exe = shutil.which("ffmpeg") or "ffmpeg"
    cmd = [
        exe,
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        f"{max(0.0, float(t)):.3f}",
        "-i",
        str(video),
        "-frames:v",
        "1",
        "-vf",
        f"scale={int(width)}:-2",
        "-y",
        str(out_path),
    ]
    subprocess.run(cmd, check=True, capture_output=True, timeout=60)
    return out_path


def build_frame_timeline(
    video: str | Path,
    duration: float,
    every_seconds: float,
    scene_threshold: float,
    frames_dir: Path,
) -> tuple[list[dict], set[float]]:
    """Sample uniform frames + scene changes (via video_studio.scenes.detect_scenes)."""
    scenes = detect_scenes(video, threshold=scene_threshold)
    scene_set = {round(start, 2) for start, _ in scenes[1:]}
    step = max(float(every_seconds), 0.5)
    uniform = [i * step for i in range(int(duration // step) + 1)]
    if uniform and uniform[-1] < duration - 0.5:
        uniform.append(max(0.0, duration - 0.1))
    merged = sorted({round(t, 2) for t in uniform if 0.0 <= t <= duration} | scene_set)
    deduped: list[float] = []
    for t in merged:
        if deduped and abs(t - deduped[-1]) < 1.0:
            if t in scene_set and deduped[-1] not in scene_set:
                deduped[-1] = t
            continue
        deduped.append(t)
    frames_dir = Path(frames_dir)
    frames_dir.mkdir(parents=True, exist_ok=True)
    frames: list[dict] = []
    for i, t in enumerate(deduped):
        out = frames_dir / f"frame_{i:04d}_{int(t * 100):06d}.jpg"
        try:
            extract_frame(video, t, out, width=320)
        except Exception:  # noqa: S112
            continue
        if out.is_file() and out.stat().st_size > 0:
            frames.append(
                {
                    "timestamp": t,
                    "hhmmss": hhmmss(t),
                    "image_path": out,
                    "is_scene_change": round(t, 2) in scene_set,
                }
            )
    return frames, scene_set


def build_storyboard_pdf(spec: dict, frames: Sequence[dict], out_pdf: Path) -> Path:
    """Render a storyboard PDF contact sheet from a format spec and sampled frames using Pillow."""
    page_w, page_h = 800, 1040
    cover = Image.new("RGB", (page_w, page_h), (250, 250, 248))
    draw = ImageDraw.Draw(cover)
    draw.text((48, 48), "Reference Format Storyboard", fill=(20, 20, 20))
    summary_lines = [
        f"Duration: {spec.get('duration_hhmmss', '00:00:00')} ({spec.get('duration_s', 0)}s)",
        f"Matched style: {spec.get('type', 'shorts')} / {spec.get('template', 'bold')}",
        f"Scenes: {spec.get('shot_length', {}).get('scene_count', 1)} "
        f"(avg {spec.get('shot_length', {}).get('avg_s', 0)}s per shot)",
        f"Pace: {spec.get('pacing', {}).get('pace', 'medium')} ({spec.get('pacing', {}).get('wpm', 160)} wpm)",
        f"Hook style: {spec.get('hook_style', {}).get('kind', 'bold-claim')}",
        f"Captions: {spec.get('caption_style', {}).get('description', '')}",
    ]
    y = 100
    for line in summary_lines:
        draw.text((48, y), line, fill=(45, 45, 45))
        y += 28
    # Draw palette swatches
    x = 48
    for swatch in spec.get("visual_palette", [])[:5]:
        rgb = tuple(int(c) for c in swatch.get("rgb", [128, 128, 128])[:3])
        draw.rectangle([x, y + 12, x + 60, y + 52], fill=rgb, outline=(40, 40, 40))
        draw.text((x, y + 58), str(swatch.get("hex", "")), fill=(60, 60, 60))
        x += 80
    y += 100
    for f in list(frames)[:4]:
        if y + 160 > page_h - 40:
            break
        fp = f.get("image_path")
        if fp and Path(fp).is_file():
            try:
                with Image.open(fp) as thumb:
                    thumb_rgb = thumb.convert("RGB")
                    thumb_rgb.thumbnail((180, 140))
                    cover.paste(thumb_rgb, (48, y))
            except Exception:  # noqa: S110
                pass
        tag = " [SCENE CUT]" if f.get("is_scene_change") else ""
        label = f"{f.get('hhmmss', '00:00:00')} (t={f.get('timestamp', 0):.2f}s){tag}"
        draw.text((250, y + 10), label, fill=(20, 20, 20))
        y += 160
    out_pdf = Path(out_pdf)
    out_pdf.parent.mkdir(parents=True, exist_ok=True)
    cover.save(out_pdf, "PDF", resolution=100.0)
    return out_pdf


def _probe_video_geometry(src: Path) -> tuple[int, int, float]:
    """Return (width, height, fps) from ffprobe, or sensible defaults if unavailable."""
    exe = shutil.which("ffprobe") or "ffprobe"
    proc = subprocess.run(
        [
            exe,
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-of",
            "json",
            "-show_entries",
            "stream=width,height,avg_frame_rate,r_frame_rate",
            str(src),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if proc.returncode != 0:
        return 1080, 1920, 30.0
    try:
        streams = json.loads(proc.stdout or "{}").get("streams") or []
        s = streams[0] if streams else {}
        w = int(s.get("width") or 1080)
        h = int(s.get("height") or 1920)
        fps = 30.0
        for key in ("avg_frame_rate", "r_frame_rate"):
            num, _, den = str(s.get(key, "0/1")).partition("/")
            try:
                val = float(num) / float(den or 1)
                if 1.0 <= val <= 240.0:
                    fps = round(val, 2)
                    break
            except (ValueError, ZeroDivisionError):
                continue
        return w, h, fps
    except Exception:
        return 1080, 1920, 30.0


def _aspect_label(width: int, height: int) -> str:
    if height > width:
        return "9:16"
    if width == height:
        return "1:1"
    return "16:9"


def _default_download_reference(url: str, dst_dir: Path) -> Path:
    """Download a reference video URL into `dst_dir` with yt-dlp, or raise ReferenceSpecError."""
    yt_dlp = shutil.which("yt-dlp")
    if not yt_dlp:
        raise ReferenceSpecError(
            "Could not download that video link: save the video as an MP4 file on your computer "
            "and pass that file to --from, then try again."
        )
    out_template = str(dst_dir / "%(id)s.%(ext)s")
    proc = subprocess.run(
        [
            yt_dlp,
            "-f",
            "bv*[height<=720]+ba/b[height<=720]/b",
            "--merge-output-format",
            "mp4",
            "-o",
            out_template,
            "--no-warnings",
            "--quiet",
            url,
        ],
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    files = sorted(dst_dir.glob("*.mp4"))
    if proc.returncode != 0 or not files:
        raise ReferenceSpecError(
            "Could not download that video link: save the video as an MP4 file on your computer "
            "and pass that file to --from, then try again."
        )
    return files[0]


def _classify_hook(transcript: Sequence[dict] | None, opening_shot_s: float, pace: str, hook_window_s: float) -> dict:
    """Classify the reference's opening hook style without copying any reference words."""
    has_question = False
    hook_words = 0
    if transcript:
        for seg in transcript:
            try:
                start = float(seg.get("start", 0))
            except (TypeError, ValueError):
                continue
            if 0.0 <= start <= hook_window_s:
                text = str(seg.get("text", ""))
                hook_words += len(text.split())
                if "?" in text:
                    has_question = True
    if has_question:
        kind = "question"
        script_style = "listicle"
        guidance = "Open with a clear question in the first few seconds."
    elif opening_shot_s <= 2.5 or pace == "fast":
        kind = "bold-claim"
        script_style = "listicle"
        guidance = "Open with a bold claim and a quick first cut."
    elif pace == "slow":
        kind = "story"
        script_style = "story"
        guidance = "Open with a calm story hook that sets the scene."
    else:
        kind = "how-to"
        script_style = "how-to"
        guidance = "Open by stating what the viewer will learn right away."
    return {
        "kind": kind,
        "script_style": script_style,
        "opening_shot_s": round(opening_shot_s, 2),
        "window_s": [0.0, round(hook_window_s, 2)],
        "hook_words": hook_words,
        "guidance": guidance,
    }


def _match_type_and_template(duration_s: float, pace: str, avg_shot_s: float) -> tuple[str, str, int]:
    """Map extracted format traits to (catalog_type_id, template_id, words_per_caption)."""
    if duration_s <= 60.0 and (pace == "fast" or avg_shot_s <= 2.5):
        type_id, tpl_id, wpc = "shorts", "karaoke", 2
    elif duration_s <= 60.0:
        type_id, tpl_id, wpc = "shorts", "bold", 4
    elif pace == "slow" and avg_shot_s >= 8.0:
        type_id, tpl_id, wpc = "documentary", "vintage-film", 4
    elif pace == "slow":
        type_id, tpl_id, wpc = "explainer", "calm", 5
    elif pace == "medium":
        type_id, tpl_id, wpc = "explainer", "calm", 5
    else:
        type_id, tpl_id, wpc = "faceless", "bold", 4
    if type_id not in TYPE_IDS:
        type_id = TYPES[0].id
    if tpl_id not in TEMPLATES:
        tpl_id = _type(type_id).default_template
    return type_id, tpl_id, wpc


def derive_style_brief(
    *,
    duration_s: float,
    scene_count: int,
    avg_shot_s: float,
    pace: str,
    wpm: int,
    hook_style: dict,
    caption_style: dict,
    palette: Sequence[dict],
) -> dict:
    """Plain-English style brief consumed by script and visual planning (contains zero reference words)."""
    visual = (
        "slow visuals with long holds"
        if avg_shot_s > 10.0
        else "steady medium cuts"
        if avg_shot_s > 3.5
        else "quick cuts with lively motion"
    )
    tone = "calm, reflective" if pace == "slow" else "clear, steady" if pace == "medium" else "energetic, punchy"
    return {
        "narration_pace": pace,
        "narration_wpm_target": int(wpm),
        "visual_style": visual,
        "avg_scene_length_target_s": round(avg_shot_s, 2),
        "scene_count_target": int(scene_count),
        "tone_hint": tone,
        "duration_target_s": max(1, round(duration_s)),
        "open_with_hook": hook_style["guidance"],
        "caption_hint": caption_style["description"],
        "structure_hint": "Voice-over narration over fresh visuals timed to each scene.",
        "palette_hex": [p["hex"] for p in palette if isinstance(p, dict) and "hex" in p],
    }


def extract_format_spec(
    source: str | Path,
    *,
    transcript: Sequence[dict] | None = None,
    scene_threshold: float = 0.25,
    sample_frames: int = 6,
    downloader: Callable[[str, Path], Path] | None = None,
) -> dict:
    """Extract a reference video's format (length, pacing, shot length, hook style, caption style, structure).

    Accepts a local video file or an https:// URL. Never copies the reference's words, footage or audio:
    temporary sampled frames and downloaded files are deleted before returning.
    """
    raw_source = str(source).strip()
    if not raw_source:
        raise ReferenceSpecError(
            "Could not read that reference video: pass a local MP4 or MOV file or an https:// link and try again."
        )
    is_url = "://" in raw_source
    video_id: str | None = None
    source_url: str | None = None
    tmp_ctx = tempfile.TemporaryDirectory(prefix="vs-ref-")
    try:
        tmp_dir = Path(tmp_ctx.name)
        if is_url:
            if not raw_source.startswith(("https://", "http://")):
                raise ReferenceSpecError(
                    "Could not read that link: pass a local MP4 or MOV file or an https:// video link and try again."
                )
            source_url = raw_source
            if _YT_ID_RE.search(raw_source):
                video_id = extract_video_id(raw_source)
            dl = downloader or _default_download_reference
            try:
                video_path = Path(dl(raw_source, tmp_dir))
            except ReferenceSpecError:
                raise
            except Exception as exc:
                raise ReferenceSpecError(
                    "Could not download that video link: save the video as an MP4 file on your computer "
                    "and pass that file to --from, then try again."
                ) from exc
        else:
            video_path = Path(raw_source).expanduser()

        try:
            scenes = detect_scenes(video_path, threshold=scene_threshold)
        except SceneError as exc:
            raise ReferenceSpecError(str(exc)) from None

        duration_s = round(scenes[-1][1], 2)
        width, height, fps = _probe_video_geometry(video_path)
        aspect = _aspect_label(width, height)
        scene_lengths = [round(end - start, 2) for start, end in scenes]
        scene_count = len(scenes)
        scene_cuts = max(scene_count - 1, 0)
        cut_times = [round(start, 2) for start, _ in scenes[1:]]
        avg_shot_s = round(duration_s / max(scene_count, 1), 2)
        min_shot_s = round(min(scene_lengths), 2) if scene_lengths else duration_s
        max_shot_s = round(max(scene_lengths), 2) if scene_lengths else duration_s
        minutes = max(duration_s / 60.0, 0.001)
        cuts_per_minute = round(scene_cuts / minutes, 2)

        # Sample frames into tmp_dir for palette extraction only; tmp_dir is wiped on exit.
        palette_dir = tmp_dir / "palette"
        palette_dir.mkdir(exist_ok=True)
        palette_frames: list[Path] = []
        n_samples = max(1, min(int(sample_frames), 24))
        step = duration_s / (n_samples + 1)
        for i in range(n_samples):
            t = step * (i + 1)
            fp = palette_dir / f"p{i:03d}.jpg"
            try:
                extract_frame(video_path, t, fp, width=160)
                if fp.is_file() and fp.stat().st_size > 0:
                    palette_frames.append(fp)
            except Exception:  # noqa: S110
                pass
        palette = dominant_palette(palette_frames)
    finally:
        tmp_ctx.cleanup()

    # Pacing & cadence (never storing transcript text)
    total_words = sum(len(str(seg.get("text", "")).split()) for seg in (transcript or ()))
    if total_words > 0:
        raw_wpm = total_words / minutes
        wpm = max(130, min(200, round(raw_wpm)))
        cadence = compute_cadence(transcript or ())
        chapter_beats = detect_chapter_beats(transcript or (), cut_times)
    else:
        wpm = 170 if avg_shot_s <= 2.5 else 165 if avg_shot_s <= 5.0 else 155 if avg_shot_s <= 10.0 else 145
        cadence = {"median_gap_s": 0.0, "p90_gap_s": 0.0, "p99_gap_s": 0.0, "long_pauses": 0}
        chapter_beats = [{"timestamp": t, "hhmmss": hhmmss(t), "near_scene_cut": True} for t in cut_times]

    if avg_shot_s <= 3.0 or wpm >= 168:
        pace = "fast"
    elif avg_shot_s >= 8.0 or wpm <= 148:
        pace = "slow"
    else:
        pace = "medium"

    length_kind = "short" if duration_s <= 60.0 else "medium" if duration_s <= 240.0 else "long"
    opening_shot_s = scene_lengths[0] if scene_lengths else duration_s
    hook_window_s = min(3.0 if duration_s <= 60.0 else 15.0, round(duration_s * 0.25, 2))
    tail_cap = 3.0 if duration_s <= 60.0 else 30.0
    close_start_s = round(max(hook_window_s, duration_s - min(tail_cap, duration_s * 0.25)), 2)

    hook_style = _classify_hook(transcript, opening_shot_s, pace, hook_window_s)
    type_id, template_id, words_per_caption = _match_type_and_template(duration_s, pace, avg_shot_s)
    tpl = TEMPLATES[template_id]
    caption_style = {
        "template": template_id,
        "name": tpl.name,
        "words_per_caption": words_per_caption,
        "position": "center" if tpl.caption_style.y_ratio < 0.6 else "lower-third",
        "font_size": tpl.caption_style.font_size,
        "text_color": tpl.caption_style.text_color,
        "has_box": tpl.caption_style.box_color is not None,
        "description": f"{words_per_caption} words at a time in the {tpl.name} look",
    }
    structure = {
        "scene_count": scene_count,
        "scene_cuts": scene_cuts,
        "avg_scene_length_s": avg_shot_s,
        "cuts_per_minute": cuts_per_minute,
        "scenes": [
            {"index": i, "start_s": round(s, 2), "end_s": round(e, 2), "duration_s": round(e - s, 2)}
            for i, (s, e) in enumerate(scenes)
        ],
        "sections": [
            {"role": "hook", "start_s": 0.0, "end_s": hook_window_s},
            {"role": "body", "start_s": hook_window_s, "end_s": close_start_s},
            {"role": "close", "start_s": close_start_s, "end_s": duration_s},
        ],
        "chapter_beats": chapter_beats,
    }
    spec: dict = {
        "length": {
            "duration_s": duration_s,
            "duration_hhmmss": hhmmss(duration_s),
            "kind": length_kind,
            "width": width,
            "height": height,
            "aspect": aspect,
            "fps": fps,
        },
        "duration_s": duration_s,
        "duration_hhmmss": hhmmss(duration_s),
        "pacing": {
            "pace": pace,
            "wpm": wpm,
            "total_words": total_words,
            "cuts_per_minute": cuts_per_minute,
            "cadence": cadence,
        },
        "shot_length": {
            "avg_s": avg_shot_s,
            "min_s": min_shot_s,
            "max_s": max_shot_s,
            "scene_count": scene_count,
            "scene_cuts": scene_cuts,
        },
        "hook_style": hook_style,
        "caption_style": caption_style,
        "structure": structure,
        "visual_palette": palette,
        "type": type_id,
        "template": template_id,
        "derived_style_brief": derive_style_brief(
            duration_s=duration_s,
            scene_count=scene_count,
            avg_shot_s=avg_shot_s,
            pace=pace,
            wpm=wpm,
            hook_style=hook_style,
            caption_style=caption_style,
            palette=palette,
        ),
    }
    if video_id is not None:
        spec["video_id"] = video_id
    if source_url is not None:
        spec["source_url"] = source_url
    return spec


def _default_spec_for_type(type_id: str, template_id: str) -> dict:
    tpl = TEMPLATES[template_id]
    pace = "fast" if tpl.tts_words_per_minute >= 168 else "slow" if tpl.tts_words_per_minute <= 150 else "medium"
    hook = _classify_hook(None, 3.0, pace, 3.0)
    cap = {
        "template": template_id,
        "name": tpl.name,
        "words_per_caption": tpl.words_per_caption,
        "position": "center" if tpl.caption_style.y_ratio < 0.6 else "lower-third",
        "font_size": tpl.caption_style.font_size,
        "text_color": tpl.caption_style.text_color,
        "has_box": tpl.caption_style.box_color is not None,
        "description": f"{tpl.words_per_caption} words at a time in the {tpl.name} look",
    }
    return {
        "length": {
            "duration_s": 18.0,
            "duration_hhmmss": "00:00:18",
            "kind": "short",
            "width": 1080,
            "height": 1920,
            "aspect": "9:16",
            "fps": 30.0,
        },
        "duration_s": 18.0,
        "duration_hhmmss": "00:00:18",
        "pacing": {
            "pace": pace,
            "wpm": tpl.tts_words_per_minute,
            "total_words": 0,
            "cuts_per_minute": 10.0,
            "cadence": compute_cadence(()),
        },
        "shot_length": {"avg_s": 3.0, "min_s": 3.0, "max_s": 3.0, "scene_count": 6, "scene_cuts": 5},
        "hook_style": hook,
        "caption_style": cap,
        "structure": {
            "scene_count": 6,
            "scene_cuts": 5,
            "avg_scene_length_s": 3.0,
            "cuts_per_minute": 10.0,
            "scenes": [],
            "sections": [
                {"role": "hook", "start_s": 0.0, "end_s": 3.0},
                {"role": "body", "start_s": 3.0, "end_s": 15.0},
                {"role": "close", "start_s": 15.0, "end_s": 18.0},
            ],
            "chapter_beats": [],
        },
        "visual_palette": [],
        "type": type_id,
        "template": template_id,
        "derived_style_brief": derive_style_brief(
            duration_s=18.0,
            scene_count=6,
            avg_shot_s=3.0,
            pace=pace,
            wpm=tpl.tts_words_per_minute,
            hook_style=hook,
            caption_style=cap,
            palette=(),
        ),
    }


def _coerce_spec(raw: dict) -> dict:
    """Validate and fill defaults on a caller-supplied spec dict so make_like always has the required keys."""
    if not isinstance(raw, dict):
        raise ReferenceSpecError("Could not read that format spec: pass a valid spec object and try again.")
    try:
        dur = float(raw.get("duration_s") or (raw.get("length") or {}).get("duration_s") or 18.0)
    except (TypeError, ValueError) as exc:
        raise ReferenceSpecError("Could not read that format spec: duration_s must be a number, so try again.") from exc
    if dur <= 0:
        raise ReferenceSpecError("Could not read that format spec: duration_s must be positive, so try again.")
    type_id = str(raw.get("type") or "shorts")
    if type_id not in TYPE_IDS:
        type_id = "shorts"
    tpl_id = str(raw.get("template") or _type(type_id).default_template)
    if tpl_id not in TEMPLATES:
        tpl_id = _type(type_id).default_template
    base = _default_spec_for_type(type_id, tpl_id)
    merged = {**base, **raw}
    merged["duration_s"] = round(dur, 2)
    merged["duration_hhmmss"] = hhmmss(dur)
    merged["pacing"] = {**base["pacing"], **(raw.get("pacing") if isinstance(raw.get("pacing"), dict) else {})}
    merged["shot_length"] = {
        **base["shot_length"],
        **(raw.get("shot_length") if isinstance(raw.get("shot_length"), dict) else {}),
    }
    merged["hook_style"] = {
        **base["hook_style"],
        **(raw.get("hook_style") if isinstance(raw.get("hook_style"), dict) else {}),
    }
    merged["caption_style"] = {
        **base["caption_style"],
        **(raw.get("caption_style") if isinstance(raw.get("caption_style"), dict) else {}),
    }
    merged["structure"] = {
        **base["structure"],
        **(raw.get("structure") if isinstance(raw.get("structure"), dict) else {}),
    }
    return merged


def template_for_spec(spec: dict, template_id: str | None = None) -> Template:
    """Build a validated Template adjusted to the reference spec's caption density and narration WPM."""
    tpl_id = template_id or spec.get("template") or "bold"
    base = TEMPLATES.get(tpl_id) or TEMPLATES["bold"]
    wpc = max(2, min(6, int((spec.get("caption_style") or {}).get("words_per_caption", base.words_per_caption))))
    wpm = max(130, min(200, int((spec.get("pacing") or {}).get("wpm", base.tts_words_per_minute))))
    return base.model_copy(update={"words_per_caption": wpc, "tts_words_per_minute": wpm})


def make_video_from_spec(
    spec: dict,
    topic: str | None = None,
    out_dir: str | Path = "videos/make-like",
    *,
    template_id: str | None = None,
) -> dict:
    """Create a NEW 9:16 MP4 video from an extracted reference spec using our own script, visuals and voice."""
    from video_studio.config import Settings
    from video_studio.pipeline import Providers, _write_json, run_pipeline
    from video_studio.providers.offline import DeterministicScriptProvider, EspeakTTS, ProceduralMediaProvider

    spec = _coerce_spec(spec)
    subject = topic.strip() if topic and topic.strip() else "how small habits shape every day"
    job_dir = Path(out_dir)
    job_dir.mkdir(parents=True, exist_ok=True)
    template = template_for_spec(spec, template_id=template_id)
    script_style = spec["hook_style"].get("script_style")
    if script_style not in ("listicle", "story", "how-to", "news", "motivational"):
        script_style = "listicle"

    script_provider = DeterministicScriptProvider()
    script = script_provider.generate(subject, style=script_style)
    raw_scene_count = int(spec["structure"].get("scene_count") or len(script.sentences))
    target_scenes = max(1, min(len(script.sentences), raw_scene_count))
    # Group sentences across `target_scenes` scenes to mirror the reference's scene structure.
    n_sent = len(script.sentences)
    scenes_map = [min(target_scenes - 1, (i * target_scenes) // n_sent) for i in range(n_sent)]
    script = replace(script, scenes=scenes_map)
    _write_json(
        job_dir / "script.json",
        {
            "title": script.title,
            "sentences": script.sentences,
            "search_terms": script.search_terms,
            "scenes": script.scenes,
            "pauses_ms": script.pauses_ms,
            "lead_ms": script.lead_ms,
            "notes": script.notes,
            "provider": script_provider.name,
        },
    )
    settings = Settings(
        data_dir=job_dir,
        script_provider="deterministic",
        media_provider="procedural",
        tts_provider="espeak",
        research="off",
    )
    providers = Providers(
        script=script_provider,
        media=ProceduralMediaProvider(),
        tts=EspeakTTS(words_per_minute=template.tts_words_per_minute),
    )
    summary = run_pipeline(
        subject,
        job_dir,
        providers,
        settings,
        template=template,
        look=Look(effects=False),
    )
    return {"video_path": str(job_dir / "output.mp4"), "summary": summary}


# ---------------------------------------------------------------- cohort spec & benchmarks


def transcript_segments(record: dict) -> list[dict]:
    """The timestamped segments of one video record, tolerating a JSON-string payload."""
    raw = (record or {}).get("transcript")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            return []
    if not isinstance(raw, list):
        return []
    return [s for s in raw if isinstance(s, dict) and "text" in s]


def word_count(segments: Sequence[dict]) -> int:
    return sum(len(str(s.get("text", "")).split()) for s in segments)


def title_separator(title: str) -> str | None:
    """The niche's title-punctuation convention, if the title uses one."""
    for sep in ("—", "–", "|", ":", "-"):
        if f" {sep} " in (title or ""):
            return sep
    return None


def video_metrics(record: dict) -> dict | None:
    """Flatten one transcript record into numeric per-video metrics (never copying transcript words)."""
    if not isinstance(record, dict) or record.get("status") not in (None, "success"):
        return None
    try:
        duration = float(record.get("duration_seconds") or record.get("duration_s") or 0)
    except (TypeError, ValueError):
        return None
    segments = transcript_segments(record)
    words = word_count(segments)
    if duration <= 0 or words == 0:
        return None
    title = str(record.get("title") or "").strip()
    hook_words = 0
    for seg in segments:
        try:
            at = float(seg.get("start", 0))
        except (TypeError, ValueError):
            continue
        if 0.0 <= at <= HOOK_WINDOW_S:
            hook_words += len(str(seg.get("text", "")).split())
    return {
        "video_id": record.get("video_id"),
        "title": title,
        "duration_s": round(duration, 1),
        "words": words,
        "wpm": round(words / (duration / 60.0), 1),
        "segments": len(segments),
        "hook_words": hook_words,
        "title_chars": len(title),
        "title_separator": title_separator(title),
        "views": record.get("view_count"),
        "published_at": record.get("published_at"),
        "auto_captions": bool(record.get("is_auto_generated")),
    }


def distribution(values: Sequence[float]) -> dict:
    """Median, quartiles, n, and whether the cohort holds this parameter tightly."""
    clean = sorted(float(v) for v in values if isinstance(v, int | float) and not isinstance(v, bool))
    if not clean:
        return {"median": None, "p25": None, "p75": None, "n": 0, "strictness": None}
    n = len(clean)
    median = statistics.median(clean)
    p25 = clean[min(int(0.25 * n), n - 1)]
    p75 = clean[min(int(0.75 * n), n - 1)]
    iqr_ratio = (p75 - p25) / median if median else 0.0
    return {
        "median": round(median, 1),
        "p25": round(p25, 1),
        "p75": round(p75, 1),
        "n": n,
        "strictness": "strict" if iqr_ratio <= STRICTNESS_IQR_RATIO else "loose",
    }


def dominant_separator(metrics: Sequence[dict]) -> dict:
    seps = [m["title_separator"] for m in metrics if m.get("title_separator")]
    if not seps:
        return {"separator": None, "share": 0.0}
    top = max(set(seps), key=seps.count)
    return {"separator": top, "share": round(seps.count(top) / len(metrics), 2)}


def build_cohort(metrics: Sequence[dict], *, channel: dict | None = None, now: datetime | None = None) -> dict:
    """Assemble a niche cohort spec from per-video metrics."""
    now = now or datetime.now(UTC)
    channel = channel or {}
    rows = list(metrics)
    return {
        "built_at": now.isoformat(timespec="seconds"),
        "channel_id": channel.get("channel_id"),
        "channel_name": channel.get("channel_name"),
        "cohort_size": len(rows),
        "wpm": distribution([m["wpm"] for m in rows]),
        "duration_s": distribution([m["duration_s"] for m in rows]),
        "words": distribution([m["words"] for m in rows]),
        "hook_words": distribution([m["hook_words"] for m in rows]),
        "title_chars": distribution([m["title_chars"] for m in rows]),
        "title_convention": dominant_separator(rows),
        "auto_caption_share": round(sum(1 for m in rows if m.get("auto_captions")) / len(rows), 2) if rows else 0.0,
        "videos": sorted(rows, key=lambda m: -(m.get("views") or 0)),
    }


def cohort_prompt_block(cohort: dict | None) -> str:
    """Plain-English guidance from a cohort spec; only strict parameters are stated as targets."""
    if not cohort or not cohort.get("cohort_size"):
        return ""
    lines = [f"# Niche norms measured across {cohort['cohort_size']} videos in this category", ""]
    labels = {
        "wpm": "narration pace (words per minute)",
        "duration_s": "video length (seconds)",
        "words": "total narration words",
        "hook_words": "words in the first 30 seconds",
        "title_chars": "title length (characters)",
    }
    for key, label in labels.items():
        dist = cohort.get(key) or {}
        if not dist.get("median"):
            continue
        if dist.get("strictness") == "strict":
            lines.append(
                f"- {label}: aim for {dist['median']:g} (the niche holds this tightly: {dist['p25']:g}-{dist['p75']:g})"
            )
        else:
            lines.append(
                f"- {label}: anywhere in {dist['p25']:g}-{dist['p75']:g} is normal here; this is not a tight constraint"
            )
    convention = cohort.get("title_convention") or {}
    if convention.get("separator") and convention.get("share", 0) >= 0.5:
        lines.append(
            f'- titles in this niche usually read "<hook> {convention["separator"]} <subject>" '
            f"({convention['share']:.0%} of the cohort)"
        )
    return "\n".join(lines) + "\n"


def age_bucket(age_days: float) -> str:
    val = max(0.0, float(age_days))
    for label, lo, hi in AGE_BUCKETS:
        if lo <= val < hi:
            return label
    return AGE_BUCKETS[-1][0]


def cohort_baseline(videos: Sequence[dict]) -> dict[str, dict]:
    """Per-bucket views/day baseline for the niche."""
    grouped: dict[str, list[float]] = {label: [] for label, _, _ in AGE_BUCKETS}
    for video in videos:
        try:
            grouped[age_bucket(float(video["age_days"]))].append(float(video["views_per_day"]))
        except (KeyError, TypeError, ValueError):
            continue
    out: dict[str, dict] = {}
    for label, rates in grouped.items():
        if not rates:
            continue
        ordered = sorted(rates)
        p75 = ordered[min(int(0.75 * len(ordered)), len(ordered) - 1)]
        out[label] = {
            "median": round(statistics.median(ordered), 1),
            "p75": round(p75, 1),
            "n": len(ordered),
            "reliable": len(ordered) >= MIN_BUCKET_N,
        }
    return out


def percentile_rank(value: float, population: Sequence[float]) -> float:
    if not population:
        return 0.0
    below = sum(1 for v in population if v < value)
    at_or_below = sum(1 for v in population if v <= value)
    return round(100.0 * (below + at_or_below) / (2 * len(population)), 1)


def compare_benchmarks(ours: Sequence[dict], cohort: Sequence[dict]) -> list[dict]:
    """Age-matched comparison of our videos against a reference cohort."""
    by_bucket: dict[str, list[float]] = {}
    for video in cohort:
        try:
            by_bucket.setdefault(age_bucket(float(video["age_days"])), []).append(float(video["views_per_day"]))
        except (KeyError, TypeError, ValueError):
            continue
    rows: list[dict] = []
    for video in ours:
        bucket = age_bucket(float(video["age_days"]))
        population = by_bucket.get(bucket, [])
        median = statistics.median(population) if population else 0.0
        vpd = float(video["views_per_day"])
        rows.append(
            {
                "video_id": video.get("video_id"),
                "title": video.get("title", ""),
                "age_days": video["age_days"],
                "age_bucket": bucket,
                "views_per_day": vpd,
                "cohort_median": round(median, 1),
                "vs_cohort": round(vpd / median, 2) if median else None,
                "percentile": percentile_rank(vpd, population),
                "cohort_n": len(population),
            }
        )
    rows.sort(key=lambda r: -r["views_per_day"])
    return rows


def summarize_benchmarks(
    rows: Sequence[dict],
    baseline: dict,
    *,
    slug: str = "",
    cohort_size: int = 0,
    now: datetime | None = None,
    errors: list[str] | None = None,
) -> dict:
    now = now or datetime.now(UTC)
    ratios = [r["vs_cohort"] for r in rows if r.get("vs_cohort") is not None]
    percentiles = [r["percentile"] for r in rows if r.get("cohort_n")]
    return {
        "at": now.isoformat(timespec="seconds"),
        "slug": slug,
        "our_videos": len(rows),
        "cohort_size": cohort_size,
        "median_vs_cohort": round(statistics.median(ratios), 2) if ratios else None,
        "median_percentile": round(statistics.median(percentiles), 1) if percentiles else None,
        "baseline": baseline,
        "videos": list(rows),
        "errors": errors or [],
    }


def benchmark_trend(rows: Sequence[dict]) -> dict:
    usable = [r for r in rows if isinstance(r, dict)]
    if len(usable) < 2:
        return {}
    previous, latest = usable[-2], usable[-1]

    def _delta(key: str) -> float | None:
        a, b = previous.get(key), latest.get(key)
        if isinstance(a, int | float) and isinstance(b, int | float):
            return round(float(b) - float(a), 2)
        return None

    return {
        "since": previous.get("at"),
        "median_vs_cohort_delta": _delta("median_vs_cohort"),
        "median_percentile_delta": _delta("median_percentile"),
        "cohort_size_delta": _delta("cohort_size"),
    }


__all__ = [
    "AGE_BUCKETS",
    "MODELS",
    "TYPES",
    "Model",
    "Reference",
    "ReferenceSpecError",
    "VideoType",
    "age_bucket",
    "benchmark_trend",
    "build_cohort",
    "build_frame_timeline",
    "build_storyboard_pdf",
    "cohort_baseline",
    "cohort_prompt_block",
    "compare_benchmarks",
    "compute_cadence",
    "derive_style_brief",
    "derive_types",
    "detect_chapter_beats",
    "distribution",
    "dominant_palette",
    "dominant_separator",
    "extract_format_spec",
    "extract_frame",
    "extract_video_id",
    "hhmmss",
    "list_models",
    "list_types",
    "load_references",
    "make_like",
    "make_video_from_spec",
    "percentile_rank",
    "quantize_color",
    "summarize_benchmarks",
    "template_for_spec",
    "title_separator",
    "transcript_segments",
    "type_detail",
    "video_metrics",
    "word_count",
]
