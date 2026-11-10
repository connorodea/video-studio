"""Thumbnail generation with 3 A/B variants per video in 1280x720 and 1080x1920.

Combines high-contrast title typography (Rec. 601 luminance guardrails, safe-zone
layout, dark stroke + rounded scrim box) with background plates from either:
1. The existing AI image provider (Replicate or fal, via ``MediaProvider``) using
   three distinct camera framings and a strict no-text negative prompt, or
2. The three strongest visual frames from the video (scored by sharpness, luminance
   contrast, and colourfulness, skipping captions/cards).
"""

from __future__ import annotations

import io
import json
import logging
import os
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageOps, ImageStat

from video_studio.render import RenderError, _ffmpeg, _hex_rgba, _load_font, _wrap
from video_studio.timeline import CaptionStyle, Timeline

if TYPE_CHECKING:
    from video_studio.config import Settings
    from video_studio.providers.base import MediaProvider

log = logging.getLogger(__name__)

LANDSCAPE_SIZE: tuple[int, int] = (1280, 720)
VERTICAL_SIZE: tuple[int, int] = (1080, 1920)
VARIANT_COUNT: int = 3

THUMBNAIL_FILES: tuple[str, ...] = (
    "thumbnail-1.jpg",
    "thumbnail-2.jpg",
    "thumbnail-3.jpg",
    "thumbnail-1-vertical.jpg",
    "thumbnail-2-vertical.jpg",
    "thumbnail-3-vertical.jpg",
)

THUMBNAIL_LABELS: dict[str, str] = {
    "thumbnail-1.jpg": "Thumbnail 1 (1280x720)",
    "thumbnail-2.jpg": "Thumbnail 2 (1280x720)",
    "thumbnail-3.jpg": "Thumbnail 3 (1280x720)",
    "thumbnail-1-vertical.jpg": "Vertical thumbnail 1 (1080x1920)",
    "thumbnail-2-vertical.jpg": "Vertical thumbnail 2 (1080x1920)",
    "thumbnail-3-vertical.jpg": "Vertical thumbnail 3 (1080x1920)",
}

# Margin on each side where YouTube Shorts, TikTok and Reels draw their own chrome
# (search bar at top, like/share rail on right, handle and caption at bottom).
SAFE_ZONE: dict[str, float] = {"left": 0.14, "top": 0.12, "right": 0.14, "bottom": 0.25}

# Minimum Rec. 601 relative luminance (0..1) for title text over a dark scrim.
MIN_TEXT_LUMINANCE: float = 0.45

# High-contrast warm cream used when a palette or style colour is too dark.
FALLBACK_TEXT: str = "#f0ece4"

# Scrim opacity (0..100) applied over variant backgrounds before drawing text.
SCRIM_PERCENT: int = 45

STYLE_PREFIX: str = "Cinematic, photographic, atmospheric background plate for a long-form video thumbnail."

NEGATIVE_SUFFIX: str = (
    "Absolutely no text, no words, no letters, no numbers, no captions, "
    "no watermarks, no logos, no signatures. "
    "Leave the left third visually calm and uncluttered so a title can be composited over it."
)

# Subtle framing variations so each variant explores a distinct composition while
# staying faithful to the script's thumbnail concept and channel style.
FRAMINGS: tuple[str, ...] = (
    "Wide establishing framing.",
    "Tighter, more intimate framing.",
    "Low-angle framing with strong depth.",
    "High-angle framing.",
    "Off-centre framing with negative space.",
    "Silhouetted framing against light.",
    "Close, textural framing.",
    "Distant framing, subject small in the frame.",
    "Symmetrical, centred framing.",
)

# Per-variant visual treatments (crop anchor, zoom factor, vertical text anchor,
# accent colour fallback, and box colour) so variants 1..3 are always A/B distinct.
_VARIANT_PRESETS: tuple[dict[str, Any], ...] = (
    {
        "centering": (0.50, 0.50),
        "zoom": 1.00,
        "y_anchor": 0.36,
        "contrast": 1.08,
        "text_fallback": "#f0ece4",
        "box_color": "#000000B8",
    },
    {
        "centering": (0.32, 0.42),
        "zoom": 1.10,
        "y_anchor": 0.50,
        "contrast": 1.14,
        "text_fallback": "#ffe066",
        "box_color": "#0b132bCC",
    },
    {
        "centering": (0.68, 0.58),
        "zoom": 1.18,
        "y_anchor": 0.62,
        "contrast": 1.18,
        "text_fallback": "#ffffff",
        "box_color": "#14141eCC",
    },
)


def luminance(hex_color: str) -> float:
    """Perceived brightness in [0.0, 1.0] for ``#rgb`` or ``#rrggbb``.

    Uses the standard Rec. 601 luma weights ``0.299 R + 0.587 G + 0.114 B``.
    Invalid strings return ``0.0`` so the caller treats them as too dark.
    """
    if not isinstance(hex_color, str):
        return 0.0
    raw = hex_color.strip().lstrip("#")
    if len(raw) == 3:
        raw = "".join(ch * 2 for ch in raw)
    if len(raw) not in (6, 8):
        return 0.0
    try:
        r = int(raw[0:2], 16) / 255.0
        g = int(raw[2:4], 16) / 255.0
        b = int(raw[4:6], 16) / 255.0
    except ValueError:
        return 0.0
    return 0.299 * r + 0.587 * g + 0.114 * b


def text_color(palette: Sequence[str] | None) -> str:
    """Pick a readable title colour from ``palette`` or fall back to warm cream."""
    candidates = [c for c in (palette or ()) if isinstance(c, str) and c.strip()]
    if candidates:
        best = max(candidates, key=luminance)
        if luminance(best) >= MIN_TEXT_LUMINANCE:
            return best
    return FALLBACK_TEXT


def build_prompt(
    script: Mapping[str, Any],
    channel: Mapping[str, Any] | None = None,
    *,
    max_chars: int = 1400,
) -> str:
    """Assemble a no-text background prompt from ``script`` and ``channel``."""
    channel = channel or {}

    concept = str(script.get("thumbnail_concept") or "").strip()
    if not concept:
        for scene in script.get("scenes") or ():
            if isinstance(scene, Mapping):
                note = str(scene.get("visual_notes") or "").strip()
                if note:
                    concept = note
                    break
    if not concept:
        for note in script.get("notes") or ():
            if isinstance(note, str) and note.strip():
                concept = note.strip()
                break
    if not concept:
        for term in script.get("search_terms") or ():
            if isinstance(term, str) and term.strip():
                concept = term.strip()
                break
    if not concept:
        concept = "Atmospheric cinematic scene"

    visual_style = str(channel.get("visual_style") or "").strip()
    niche = str(channel.get("niche") or "").strip()
    palette = [str(c).strip() for c in (channel.get("palette_hex") or ()) if str(c).strip()]

    parts: list[str] = [STYLE_PREFIX]
    if niche:
        parts.append(f"Channel theme: {niche}.")
    parts.append(f"Scene: {concept.rstrip('.')}.")
    if visual_style:
        parts.append(f"Visual style: {visual_style.rstrip('.')}.")
    if palette:
        parts.append(f"Colour palette: {', '.join(palette[:5])}.")
    parts.append(NEGATIVE_SUFFIX)

    prompt = " ".join(parts)
    if len(prompt) <= max_chars:
        return prompt
    budget = max(0, max_chars - len(NEGATIVE_SUFFIX) - 1)
    head = prompt[:budget].rsplit(" ", 1)[0].rstrip(" ,;:")
    return f"{head} {NEGATIVE_SUFFIX}"[:max_chars]


def safe_box(width: int, height: int) -> tuple[int, int, int, int]:
    return (
        round(width * SAFE_ZONE["left"]),
        round(height * SAFE_ZONE["top"]),
        round(width * (1 - SAFE_ZONE["right"])),
        round(height * (1 - SAFE_ZONE["bottom"])),
    )


def _frame_time_ms(tl: Timeline) -> int:
    """A moment of the video with no caption or card on screen (burned-in text would clash with the title)."""
    covered = sorted((i.start_ms, i.start_ms + i.duration_ms) for i in [*tl.captions(), *tl.cards()])
    t = 0
    for start, end in covered:
        if start > t + 100:
            break
        t = max(t, end + 1)
    return t + 50 if t + 100 < tl.duration_ms else tl.duration_ms // 2


def _grab(video: Path, at_ms: int, timeout_s: float = 60) -> Image.Image:
    for t in (at_ms, 0):
        proc = subprocess.run(
            [_ffmpeg(), "-hide_banner", "-loglevel", "error", "-ss", f"{t / 1000:.3f}", "-i", str(video),
             "-frames:v", "1", "-f", "image2pipe", "-c:v", "png", "-"],
            capture_output=True,
            timeout=timeout_s,
        )  # fmt: skip
        if proc.returncode == 0 and proc.stdout:
            return Image.open(io.BytesIO(proc.stdout)).convert("RGB")
    raise RenderError(f"could not read a cover frame from {video.name}")


def cover_frame(job_dir: Path, tl: Timeline) -> tuple[Image.Image, str]:
    """The background: the first scene's own visual (no captions on it), or a caption-free frame of the output."""
    first = tl.visuals()[0] if tl.visuals() else None
    asset = tl.asset(first.asset_id) if first else None
    if asset is not None and asset.path != "output.mp4" and (job_dir / asset.path).is_file():
        path = job_dir / asset.path
        if asset.kind == "image":
            with Image.open(path) as img:
                return img.convert("RGB"), asset.id
        return _grab(path, 500), asset.id
    at = _frame_time_ms(tl)
    return _grab(job_dir / "output.mp4", at), f"output.mp4@{at}ms"


def score_frame(img: Image.Image) -> float:
    """Score a candidate frame by sharpness/edge energy, luminance contrast, and colourfulness."""
    small = img.convert("RGB").resize((160, 90), Image.Resampling.BILINEAR)
    gray = small.convert("L")
    luma_stat = ImageStat.Stat(gray)
    mean_luma = luma_stat.mean[0] / 255.0
    contrast = luma_stat.stddev[0] / 128.0
    edges = ImageStat.Stat(gray.filter(ImageFilter.FIND_EDGES)).mean[0] / 255.0
    rgb_std = sum(ImageStat.Stat(small).stddev[:3]) / (3 * 128.0)
    penalty = 0.2 if (mean_luma < 0.08 or mean_luma > 0.94) else 1.0
    return round((contrast * 0.45 + edges * 0.35 + rgb_std * 0.20) * penalty, 6)


def strong_frames(job_dir: Path, tl: Timeline, count: int = VARIANT_COUNT) -> list[tuple[Image.Image, str]]:
    """Select the ``count`` strongest frames from the job's scene visuals or rendered video."""
    candidates: list[tuple[float, int, Image.Image, str]] = []
    seen_assets: set[str] = set()

    for clip in tl.visuals():
        asset = tl.asset(clip.asset_id)
        if asset is None or asset.id in seen_assets or asset.path == "output.mp4":
            continue
        path = job_dir / asset.path
        if not path.is_file():
            continue
        seen_assets.add(asset.id)
        try:
            if asset.kind == "image":
                with Image.open(path) as im:
                    frame = im.convert("RGB")
            else:
                mid_ms = max(100, min(clip.duration_ms // 2, 1500))
                frame = _grab(path, mid_ms)
        except (OSError, RenderError):
            continue
        candidates.append((score_frame(frame), len(candidates), frame, asset.id))

    output_mp4 = job_dir / "output.mp4"
    if len(candidates) < count and output_mp4.is_file():
        sample_times = [_frame_time_ms(tl)]
        for frac in (0.2, 0.5, 0.8):
            t_ms = round(tl.duration_ms * frac)
            if all(abs(t_ms - existing) > 150 for existing in sample_times):
                sample_times.append(t_ms)
        for at_ms in sample_times:
            try:
                frame = _grab(output_mp4, at_ms)
            except RenderError:
                if not candidates:
                    raise
                continue
            label = f"output.mp4@{at_ms}ms"
            candidates.append((score_frame(frame), len(candidates), frame, label))
            if len(candidates) >= count + 2:
                break

    if not candidates:
        frame, label = cover_frame(job_dir, tl)
        candidates.append((score_frame(frame), 0, frame, label))

    ranked = sorted(candidates, key=lambda item: (-item[0], item[1]))
    picked = [(frame, label) for _score, _idx, frame, label in ranked[:count]]
    while len(picked) < count:
        base_img, base_label = picked[len(picked) % len(picked)]
        picked.append((base_img.copy(), base_label))
    return picked


def _prepare_variant_plate(background: Image.Image, width: int, height: int, preset: dict[str, Any]) -> Image.Image:
    """Crop, zoom, and subtly scrim a background plate for an A/B thumbnail variant."""
    rgb = background.convert("RGB")
    zoom = float(preset.get("zoom", 1.0))
    cx, cy = preset.get("centering", (0.5, 0.5))
    if zoom > 1.0:
        src_w, src_h = rgb.size
        crop_w, crop_h = max(1, round(src_w / zoom)), max(1, round(src_h / zoom))
        left = min(max(0, round((src_w - crop_w) * cx)), src_w - crop_w)
        top = min(max(0, round((src_h - crop_h) * cy)), src_h - crop_h)
        rgb = rgb.crop((left, top, left + crop_w, top + crop_h))
    fitted = ImageOps.fit(rgb, (width, height), Image.Resampling.LANCZOS, centering=(cx, cy))
    contrast = float(preset.get("contrast", 1.0))
    if contrast != 1.0:
        fitted = ImageEnhance.Contrast(fitted).enhance(contrast)
    return fitted


def render_cover(
    background: Image.Image, title: str, style: CaptionStyle, width: int, height: int, out: Path, font_path=None
) -> dict:
    """Draw the title on the frame inside the safe zone and save a JPEG. Returns where the text went."""
    frame = ImageOps.fit(background.convert("RGB"), (width, height), Image.Resampling.LANCZOS)
    return _draw_title_plate(
        frame,
        title,
        style,
        width,
        height,
        out,
        font_path=font_path,
        y_anchor=0.36,
        fill_color=text_color([style.text_color]),
        box_color=style.box_color or "#000000A0",
    )


def render_thumbnail(
    background: Image.Image,
    title: str,
    style: CaptionStyle,
    width: int,
    height: int,
    out: Path,
    font_path=None,
    *,
    variant: int = 1,
    palette: Sequence[str] | None = None,
) -> dict:
    """Render a high-contrast thumbnail variant at ``(width, height)`` inside the safe zone."""
    preset = _VARIANT_PRESETS[(max(1, variant) - 1) % len(_VARIANT_PRESETS)]
    plate = _prepare_variant_plate(background, width, height, preset)
    candidates = [
        *(palette or ()),
        style.text_color if variant == 1 else preset["text_fallback"],
        preset["text_fallback"],
    ]
    chosen_fill = text_color(candidates)
    chosen_box = style.box_color or preset["box_color"]
    return _draw_title_plate(
        plate,
        title,
        style,
        width,
        height,
        out,
        font_path=font_path,
        y_anchor=float(preset["y_anchor"]),
        fill_color=chosen_fill,
        box_color=chosen_box,
    )


def _draw_title_plate(
    frame: Image.Image,
    title: str,
    style: CaptionStyle,
    width: int,
    height: int,
    out: Path,
    *,
    font_path=None,
    y_anchor: float = 0.36,
    fill_color: str | None = None,
    box_color: str | None = None,
) -> dict:
    left, top, right, bottom = safe_box(width, height)
    max_w, max_h = right - left, bottom - top
    probe = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    scale_ref = min(width, height)
    size = min(round(style.font_size * 1.5 * scale_ref / 1080), 150)
    size = max(size, 44)
    while True:
        font = _load_font(font_path, size)
        stroke = max(2, round(max(style.stroke_width, 4) * size / max(style.font_size, 1)))
        lines = _wrap(title, font, max_w - 2 * stroke, probe)
        line_h = round(size * 1.18)
        text_w = max(probe.textlength(line, font=font) for line in lines) + 2 * stroke
        pad = size // 3
        box_w, box_h = text_w + 2 * pad, line_h * len(lines) + 2 * pad
        if (box_w <= max_w and box_h <= max_h * 0.6 and len(lines) <= 5) or size <= 28:
            break
        size -= 4
    box_w, box_h = min(box_w, max_w), min(box_h, max_h)
    x0 = left + (max_w - box_w) / 2
    y0 = min(max(round(height * y_anchor - box_h / 2), top), bottom - box_h)
    resolved_fill = (
        fill_color if (fill_color and luminance(fill_color) >= MIN_TEXT_LUMINANCE) else text_color([style.text_color])
    )
    resolved_stroke = style.stroke_color if luminance(style.stroke_color) < 0.25 else "#000000"
    resolved_box = box_color or style.box_color or "#000000A0"

    layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    draw.rounded_rectangle([x0, y0, x0 + box_w, y0 + box_h], radius=pad, fill=_hex_rgba(resolved_box))
    for i, line in enumerate(lines):
        lw = draw.textlength(line, font=font)
        draw.text(
            (x0 + (box_w - lw) / 2, y0 + pad + i * line_h),
            line,
            font=font,
            fill=_hex_rgba(resolved_fill),
            stroke_width=stroke,
            stroke_fill=_hex_rgba(resolved_stroke),
        )
    composed = Image.alpha_composite(frame.convert("RGBA"), layer).convert("RGB")
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    composed.save(tmp, format="JPEG", quality=90)
    os.replace(tmp, out)
    return {
        "width": width,
        "height": height,
        "text_box": [round(x0), round(y0), round(x0 + box_w), round(y0 + box_h)],
        "safe_zone": list(safe_box(width, height)),
        "font": Path(getattr(font, "path", "") or "").name,
        "font_size": size,
        "text_color": resolved_fill,
        "lines": lines,
    }


def ai_thumbnail_provider(settings: Settings) -> MediaProvider | None:
    """Return the existing Replicate or fal image provider when AI visuals are enabled, else None."""
    if getattr(settings, "media_provider", "procedural") not in ("replicate", "fal"):
        return None
    from video_studio.providers.budget import CostBudget

    if settings.replicate_api_token and settings.replicate_image_model:
        from video_studio.providers.replicate import ReplicateClient, ReplicateImageProvider

        r_client = ReplicateClient(
            settings.replicate_api_token,
            timeout_s=settings.replicate_timeout_s,
            status_file=settings.data_dir / "replicate-status.json",
        )
        r_budget = CostBudget(settings.replicate_max_usd_per_job)
        return ReplicateImageProvider(
            r_client, r_budget, settings.replicate_image_model, settings.replicate_image_price_usd
        )
    if settings.fal_api_key and settings.fal_image_model:
        from video_studio.providers.fal import FalClient, FalImageProvider

        f_client = FalClient(settings.fal_api_key)
        f_budget = CostBudget(settings.fal_max_usd_per_job)
        return FalImageProvider(f_client, f_budget, settings.fal_image_model)
    return None


def _script_payload(job_dir: Path, title: str) -> dict[str, Any]:
    script_path = job_dir / "script.json"
    if script_path.is_file():
        try:
            raw = json.loads(script_path.read_text())
            if isinstance(raw, dict):
                return {"title": title, **raw}
        except (ValueError, OSError):
            pass
    return {"title": title}


def write_thumbnails(
    job_dir: Path,
    tl: Timeline,
    *,
    title: str,
    settings: Settings,
    media: MediaProvider | None = None,
    channel: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Render 3 A/B thumbnail variants in both 1280x720 and 1080x1920 and save them in ``job_dir``."""
    from video_studio.effects import font_path
    from video_studio.providers.base import ProviderError

    provider = media if media is not None else ai_thumbnail_provider(settings)
    fpath = font_path(tl.effects, settings.effects_dir)
    palette = list((channel or {}).get("palette_hex") or ())

    ai_plates: dict[int, tuple[Image.Image, str]] = {}
    if provider is not None:
        base_prompt = build_prompt(_script_payload(job_dir, title), channel)
        work_dir = job_dir / "media" / "thumbnails"
        for idx in range(VARIANT_COUNT):
            framing = FRAMINGS[idx % len(FRAMINGS)]
            prompt = f"{base_prompt} {framing}"
            try:
                asset = provider.fetch(prompt, idx, work_dir, LANDSCAPE_SIZE[0], LANDSCAPE_SIZE[1])
                with Image.open(asset.path) as img:
                    ai_plates[idx] = (img.convert("RGB"), asset.provenance.source)
            except (ProviderError, OSError, ValueError) as exc:
                log.warning("thumbnails: variant %d AI image failed (%s); falling back to video frame", idx + 1, exc)

    frame_plates: list[tuple[Image.Image, str]] = []
    if len(ai_plates) < VARIANT_COUNT:
        frame_plates = strong_frames(job_dir, tl, count=VARIANT_COUNT)

    variants: list[dict[str, Any]] = []
    for idx in range(VARIANT_COUNT):
        variant_num = idx + 1
        if idx in ai_plates:
            bg, frame_ref = ai_plates[idx]
            source = "ai"
        else:
            bg, frame_ref = frame_plates[idx]
            source = "frame"

        land_name = f"thumbnail-{variant_num}.jpg"
        vert_name = f"thumbnail-{variant_num}-vertical.jpg"
        land_info = render_thumbnail(
            bg,
            title,
            tl.caption_style,
            LANDSCAPE_SIZE[0],
            LANDSCAPE_SIZE[1],
            job_dir / land_name,
            fpath,
            variant=variant_num,
            palette=palette,
        )
        vert_info = render_thumbnail(
            bg,
            title,
            tl.caption_style,
            VERTICAL_SIZE[0],
            VERTICAL_SIZE[1],
            job_dir / vert_name,
            fpath,
            variant=variant_num,
            palette=palette,
        )
        variants.append(
            {
                "variant": variant_num,
                "source": source,
                "frame": frame_ref,
                "landscape": {"file": land_name, **land_info},
                "vertical": {"file": vert_name, **vert_info},
            }
        )
    return variants
