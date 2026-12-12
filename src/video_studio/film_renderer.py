"""Offline, deterministic code-drawn film renderer (PIL + NumPy + ffmpeg + procedural SFX).

Renders no-voiceover, text-on-screen animated films directly from a scene list, active style bible,
and chosen animation style from the 23-style catalog:
  - Style-specific background textures, palettes, and post-processing hints
  - Letterbox bars, floor line, practical glow lights, parallax skyline
  - Smoothly animated geometric protagonist (squash/stretch, expressive eyebrows, noodle limbs) + shadow silhouette
  - Game-feel overlays (DAY counter HUD, pop-up numbers, impact flashes & speed lines)
  - Fading top-center narrator lines and accent-colored dialogue text
  - Letter-by-letter typewriter closing title card with wavy accent underline
  - Procedural offline YouTube-safe SFX soundtrack muxed as AAC audio
  - Single full-res reference test frame (`render_reference_frame`) for the cinematic shot gate
  - Side-by-side N-style comparison video (`render_style_comparison`)
  - 3 thumbnails at 1280x720 (`render_thumbnails`) with text strictly <= 3 words
"""

from __future__ import annotations

import hashlib
import math
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from video_studio.film import FilmScene, FilmState, FilmThumbnailConcept, default_test_scenes
from video_studio.film_sfx import build_film_soundtrack
from video_studio.film_styles import AnimationStyle, engine_binding, get_style
from video_studio.render import FONT_PATH, RenderError, _ffmpeg, _threads
from video_studio.style_bible import StyleBibleConfig


def _hex_rgb(code: str, fallback: tuple[int, int, int] = (20, 24, 34)) -> tuple[int, int, int]:
    raw = code.strip().lstrip("#")
    if len(raw) == 3:
        raw = "".join(c * 2 for c in raw)
    if len(raw) != 6:
        return fallback
    try:
        return (int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16))
    except ValueError:
        return fallback


def _blend(a: tuple[int, int, int], b: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    t = max(0.0, min(1.0, t))
    return (
        int(a[0] + (b[0] - a[0]) * t),
        int(a[1] + (b[1] - a[1]) * t),
        int(a[2] + (b[2] - a[2]) * t),
    )


def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    try:
        return ImageFont.truetype(str(FONT_PATH), max(12, size))
    except OSError:
        return ImageFont.load_default()


def _resolve_palette(
    style: AnimationStyle, bible: StyleBibleConfig
) -> tuple[
    tuple[int, int, int], tuple[int, int, int], tuple[int, int, int], tuple[int, int, int], tuple[int, int, int]
]:
    # Style palette drives look; if style bible explicitly matches the style or customizes colors, blend cleanly.
    bg = _hex_rgb(style.palette[0])
    surface = _hex_rgb(style.palette[1])
    primary = _hex_rgb(style.palette[2])
    accent = _hex_rgb(style.palette[3])
    ink = _hex_rgb(style.palette[4])
    if bible.style_id is None and len(bible.look.palette) >= 5:
        bg = _hex_rgb(bible.look.palette[0], bg)
        surface = _hex_rgb(bible.look.palette[1], surface)
        primary = _hex_rgb(bible.character_design.primary_color, primary)
        accent = _hex_rgb(bible.character_design.accent_color, accent)
        ink = _hex_rgb(bible.text_rules.narrator_color, ink)
    return bg, surface, primary, accent, ink


def _make_background(width: int, height: int, style: AnimationStyle, bible: StyleBibleConfig) -> Image.Image:
    """Pre-render a deterministic style-specific backdrop once per video for fast frame drawing."""
    bg, surface, primary, accent, ink = _resolve_palette(style, bible)
    img = Image.new("RGB", (width, height), bg)
    draw = ImageDraw.Draw(img)
    pattern = style.render_hints.get("background_pattern", "minimal_floor")

    # Subtle vertical gradient across stage
    arr = np.zeros((height, width, 3), dtype=np.uint8)
    y_grad = np.linspace(0.0, 1.0, height, dtype=np.float32)[:, None]
    for ch in range(3):
        arr[:, :, ch] = np.clip(bg[ch] * (1.0 - 0.35 * y_grad) + surface[ch] * (0.35 * y_grad), 0, 255).astype(np.uint8)

    # Deterministic texture grain if hinted
    grain = float(
        style.render_hints.get("paper_grain")
        or style.render_hints.get("film_grain")
        or style.render_hints.get("chalk_dust")
        or 0.0
    )
    if grain > 0:
        seed = int.from_bytes(hashlib.sha256(f"bg:{style.id}:{width}x{height}".encode()).digest()[:8], "big")
        rng = np.random.default_rng(seed)
        noise = rng.normal(0.0, grain * 42.0, size=(height, width, 1))
        arr = np.clip(arr.astype(np.float32) + noise, 0, 255).astype(np.uint8)

    # Radial diegetic lamp glow near center-left
    yy, xx = np.ogrid[:height, :width]
    gx, gy = width * 0.5, height * 0.48
    dist = np.sqrt(((xx - gx) / (width * 0.42)) ** 2 + ((yy - gy) / (height * 0.45)) ** 2)
    glow = np.clip(1.0 - dist, 0.0, 1.0) ** 2.2
    glow_color = _blend(surface, accent, 0.35)
    for ch in range(3):
        arr[:, :, ch] = np.clip(arr[:, :, ch].astype(np.float32) + glow * glow_color[ch] * 0.28, 0, 255).astype(
            np.uint8
        )

    img = Image.fromarray(arr, mode="RGB")
    draw = ImageDraw.Draw(img)

    if pattern == "blueprint_grid":
        step = max(24, int(style.render_hints.get("grid_spacing_px", 48)))
        grid_col = _blend(bg, primary, 0.22)
        for x in range(0, width, step):
            draw.line([(x, 0), (x, height)], fill=grid_col, width=1)
        for y in range(0, height, step):
            draw.line([(0, y), (width, y)], fill=grid_col, width=1)
    elif pattern == "isometric_grid":
        grid_col = _blend(bg, primary, 0.16)
        step = max(48, width // 22)
        for x in range(-height, width + height, step):
            draw.line([(x, 0), (x + height, height)], fill=grid_col, width=1)
            draw.line([(x, height), (x + height, 0)], fill=grid_col, width=1)
    elif pattern == "woodcut_hatch":
        hatch_col = _blend(bg, ink, 0.12)
        for x in range(-height, width + height, 14):
            draw.line([(x, 0), (x + height // 2, height)], fill=hatch_col, width=1)
    elif pattern == "stained_mosaic":
        lead = _hex_rgb("#07080d")
        step = max(80, width // 10)
        for x in range(0, width, step):
            draw.line([(x, 0), (x + 28, height)], fill=lead, width=4)
        for y in range(0, height, step):
            draw.line([(0, y), (width, y + 18)], fill=lead, width=4)
    elif pattern == "comic_halftone":
        dot_col = _blend(bg, primary, 0.18)
        step = max(20, width // 60)
        for y in range(step // 2, height, step):
            for x in range(step // 2, width, step):
                draw.ellipse([x - 2, y - 2, x + 2, y + 2], fill=dot_col)
    elif pattern == "memphis_pattern":
        for i in range(14):
            cx = int(((i * 197 + 83) % 1000) / 1000 * width)
            cy = int(((i * 311 + 47) % 1000) / 1000 * height)
            r = max(8, width // 90)
            col = accent if i % 2 == 0 else primary
            if i % 3 == 0:
                draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=col, width=3)
            else:
                draw.polygon([(cx, cy - r), (cx + r, cy + r), (cx - r, cy + r)], outline=col)
    elif pattern == "aurora_blobs":
        for cx_f, cy_f, rad_f, col in (
            (0.25, 0.35, 0.18, primary),
            (0.75, 0.62, 0.22, accent),
        ):
            r = int(min(width, height) * rad_f)
            cx, cy = int(width * cx_f), int(height * cy_f)
            draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=_blend(bg, col, 0.25))

    return img


def _draw_character(
    draw: ImageDraw.ImageDraw,
    *,
    cx: float,
    floor_y: float,
    scale: float,
    t: float,
    fill: tuple[int, int, int],
    outline: tuple[int, int, int],
    eye_color: tuple[int, int, int],
    running: bool,
    shadow: bool = False,
    stroke_px: int = 3,
) -> None:
    """Draw a minimal expressive figure (round head, noodle limbs, expressive brows, squash & stretch)."""
    bob = math.sin(t * (10.0 if running else 3.4)) * (10.0 if running else 4.0) * scale
    squash = 1.0 + 0.05 * math.sin(t * (10.0 if running else 3.4))
    height_mult = 1.24 if shadow else 1.0
    head_r = 40.0 * scale * height_mult
    body_h = 84.0 * scale * height_mult * squash
    leg_len = 74.0 * scale * height_mult

    hip_y = floor_y - leg_len + bob
    shoulder_y = hip_y - body_h
    head_cy = shoulder_y - head_r * 0.72

    stride = math.sin(t * 11.0) * 32.0 * scale if running else math.sin(t * 2.0) * 5.0 * scale
    arm_swing = math.cos(t * 11.0) * 28.0 * scale if running else math.sin(t * 2.5) * 10.0 * scale
    limb_w = max(3, int(7 * scale))
    limb_col = outline if shadow else fill

    # Legs (noodle limbs)
    draw.line([(cx - 10 * scale, hip_y), (cx - 14 * scale - stride, floor_y)], fill=limb_col, width=limb_w)
    draw.line([(cx + 10 * scale, hip_y), (cx + 14 * scale + stride, floor_y)], fill=limb_col, width=limb_w)

    # Torso
    torso_w = 24.0 * scale * height_mult / squash
    draw.rounded_rectangle(
        [cx - torso_w, shoulder_y, cx + torso_w, hip_y + 6 * scale],
        radius=max(4, int(14 * scale)),
        fill=fill,
        outline=outline,
        width=max(2, stroke_px),
    )

    # Arms
    draw.line(
        [(cx - torso_w, shoulder_y + 16 * scale), (cx - torso_w - 28 * scale, shoulder_y + 52 * scale + arm_swing)],
        fill=limb_col,
        width=limb_w,
    )
    draw.line(
        [(cx + torso_w, shoulder_y + 16 * scale), (cx + torso_w + 28 * scale, shoulder_y + 52 * scale - arm_swing)],
        fill=limb_col,
        width=limb_w,
    )

    # Big round head (no neck)
    draw.ellipse(
        [cx - head_r, head_cy - head_r, cx + head_r, head_cy + head_r],
        fill=fill,
        outline=outline,
        width=max(2, stroke_px + (2 if shadow else 0)),
    )

    # Eyes + expressive eyebrows + mouth
    eye_dx = 13.0 * scale * height_mult
    eye_y = head_cy - 3.0 * scale
    if shadow:
        # Narrow glowing slit eyes
        draw.line(
            [(cx - eye_dx - 7 * scale, eye_y), (cx - eye_dx + 7 * scale, eye_y + 3 * scale)],
            fill=eye_color,
            width=max(2, int(4 * scale)),
        )
        draw.line(
            [(cx + eye_dx - 7 * scale, eye_y + 3 * scale), (cx + eye_dx + 7 * scale, eye_y)],
            fill=eye_color,
            width=max(2, int(4 * scale)),
        )
    else:
        er = max(2.5, 4.2 * scale)
        draw.ellipse([cx - eye_dx - er, eye_y - er, cx - eye_dx + er, eye_y + er], fill=eye_color)
        draw.ellipse([cx + eye_dx - er, eye_y - er, cx + eye_dx + er, eye_y + er], fill=eye_color)
        brow_tilt = 4.0 * scale * math.sin(t * 1.7)
        draw.line(
            [
                (cx - eye_dx - 9 * scale, eye_y - 12 * scale - brow_tilt),
                (cx - eye_dx + 8 * scale, eye_y - 11 * scale + brow_tilt),
            ],
            fill=eye_color,
            width=max(2, int(3 * scale)),
        )
        draw.line(
            [
                (cx + eye_dx - 8 * scale, eye_y - 11 * scale + brow_tilt),
                (cx + eye_dx + 9 * scale, eye_y - 12 * scale - brow_tilt),
            ],
            fill=eye_color,
            width=max(2, int(3 * scale)),
        )
        draw.line(
            [(cx - 9 * scale, head_cy + 16 * scale), (cx + 9 * scale, head_cy + 15 * scale)],
            fill=eye_color,
            width=max(2, int(3 * scale)),
        )


def draw_scene_frame(
    backdrop: Image.Image,
    scene: FilmScene,
    *,
    local_t: float,
    global_t: float,
    style: AnimationStyle,
    bible: StyleBibleConfig,
    label: str = "",
) -> Image.Image:
    """Render one full frame for `scene` at time `local_t` (within the scene)."""
    width, height = backdrop.size
    bg, surface, primary, accent, ink = _resolve_palette(style, bible)
    frame = backdrop.copy()
    draw = ImageDraw.Draw(frame)
    frac = max(0.0, min(1.0, local_t / max(scene.duration_s, 0.01)))
    letterbox = int(round(bible.format.letterbox_px * (height / 1080.0)))
    floor_y = height - letterbox - int(height * 0.17)
    scale = min(width / 1920.0, height / 1080.0)
    stroke_px = max(2, int(style.render_hints.get("stroke_px", 3)))

    if scene.kind == "title_card":
        # Title card: letter-by-letter typewriter reveal + wavy accent underline + closing lines + fade to black
        title_word = (scene.narrator_text or "UNTITLED").strip().upper()
        reveal_frac = min(1.0, frac / 0.42) if frac < 0.42 else 1.0
        n_chars = max(1, int(round(len(title_word) * reveal_frac)))
        shown = title_word[:n_chars]
        title_font = _font(int(108 * scale))
        bbox = draw.textbbox((0, 0), shown, font=title_font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        tx = (width - tw) // 2
        ty = int(height * 0.37)
        draw.text((tx, ty), shown, fill=ink, font=title_font)

        # Wavy accent underline
        if n_chars >= 2:
            pts = []
            uy = ty + th + int(18 * scale)
            steps = 24
            for i in range(steps + 1):
                px = tx + (tw * i / steps)
                py = uy + math.sin(i * 0.9 + global_t * 4.0) * 6.0 * scale
                pts.append((px, py))
            draw.line(pts, fill=accent, width=max(3, int(6 * scale)))

        if frac > 0.48 and scene.dialogue_text:
            sub_font = _font(int(36 * scale))
            sb = draw.textbbox((0, 0), scene.dialogue_text, font=sub_font)
            draw.text(
                ((width - (sb[2] - sb[0])) // 2, ty + th + int(56 * scale)),
                scene.dialogue_text,
                fill=accent,
                font=sub_font,
            )
        if frac > 0.62:
            line2 = "Drawn in code. No voiceover."
            sub_font = _font(int(26 * scale))
            sb2 = draw.textbbox((0, 0), line2, font=sub_font)
            draw.text(((width - (sb2[2] - sb2[0])) // 2, ty + th + int(108 * scale)), line2, fill=ink, font=sub_font)

        # End fade to black
        if frac > 0.80 and bible.title_card.end_fade == "black":
            fade_t = (frac - 0.80) / 0.20
            arr = (np.asarray(frame, dtype=np.float32) * max(0.0, 1.0 - fade_t)).astype(np.uint8)
            frame = Image.fromarray(arr, mode="RGB")
            draw = ImageDraw.Draw(frame)
    else:
        # Parallax city skyline on running / montage shots
        running = scene.kind == "montage" or "scroll" in scene.camera.lower()
        if bible.game_feel.parallax_scroll and running:
            scroll = (global_t * 210.0 * scale) % (width * 0.5)
            bldg_col = _blend(bg, surface, 0.72)
            for i in range(-1, 14):
                bx = int(i * 180 * scale - scroll)
                bh = int((110 + (i * 53) % 160) * scale)
                bw = int(125 * scale)
                draw.rectangle(
                    [bx, floor_y - bh, bx + bw, floor_y], fill=bldg_col, outline=_blend(surface, ink, 0.2), width=2
                )

        # Thin floor line
        floor_col = _blend(surface, ink, 0.35)
        draw.line(
            [(int(width * 0.06), floor_y), (int(width * 0.94), floor_y)], fill=floor_col, width=max(2, int(3 * scale))
        )

        # Practical lamp post / diegetic light source
        lamp_x = int(width * 0.22)
        lamp_top = int(height * 0.28)
        draw.line([(lamp_x, floor_y), (lamp_x, lamp_top)], fill=floor_col, width=max(2, int(5 * scale)))
        draw.line(
            [(lamp_x, lamp_top), (lamp_x + int(42 * scale), lamp_top)], fill=floor_col, width=max(2, int(4 * scale))
        )
        bulb_r = max(6, int(13 * scale))
        draw.ellipse(
            [
                lamp_x + int(42 * scale) - bulb_r,
                lamp_top - bulb_r,
                lamp_x + int(42 * scale) + bulb_r,
                lamp_top + bulb_r,
            ],
            fill=accent,
        )

        # Speed lines + impact flash
        if scene.impact_flash and bible.game_feel.impact_flash_and_speed_lines:
            for k in range(16):
                angle = (k / 16.0) * 2.0 * math.pi + frac * 0.4
                r1 = min(width, height) * 0.28
                r2 = min(width, height) * 0.62
                draw.line(
                    [
                        (width * 0.5 + math.cos(angle) * r1, height * 0.5 + math.sin(angle) * r1),
                        (width * 0.5 + math.cos(angle) * r2, height * 0.5 + math.sin(angle) * r2),
                    ],
                    fill=_blend(accent, ink, 0.5),
                    width=max(2, int(3 * scale)),
                )

        if scene.kind == "closeup":
            # Tight close-up on prop / object
            prop_r = int(95 * scale * (1.0 + 0.08 * frac))
            px, py = width // 2, int(height * 0.54)
            draw.ellipse(
                [px - prop_r - 24, py - prop_r - 24, px + prop_r + 24, py + prop_r + 24],
                outline=accent,
                width=max(2, int(4 * scale)),
            )
            draw.rounded_rectangle(
                [px - prop_r, py - prop_r, px + prop_r, py + prop_r],
                radius=max(10, int(24 * scale)),
                fill=primary,
                outline=ink,
                width=max(3, stroke_px),
            )
            prop_txt = (scene.prop_label or "OBJECT").upper()
            pf = _font(int(34 * scale))
            pb = draw.textbbox((0, 0), prop_txt, font=pf)
            draw.text((px - (pb[2] - pb[0]) // 2, py - (pb[3] - pb[1]) // 2), prop_txt, fill=bg, font=pf)
        else:
            # Protagonist + optional inner shadow silhouette
            char_x = width * (0.38 + (0.06 * frac if running else 0.015 * math.sin(global_t)))
            _draw_character(
                draw,
                cx=char_x,
                floor_y=floor_y,
                scale=scale * (1.0 + 0.05 * frac if "push" in scene.camera.lower() else 1.0),
                t=global_t,
                fill=primary,
                outline=_blend(primary, ink, 0.45),
                eye_color=bg,
                running=running,
                shadow=False,
                stroke_px=stroke_px,
            )
            if scene.has_shadow:
                shadow_x = width * 0.66
                _draw_character(
                    draw,
                    cx=shadow_x,
                    floor_y=floor_y,
                    scale=scale * (1.02 + 0.06 * math.sin(global_t * 1.5)),
                    t=global_t + 0.6,
                    fill=(8, 8, 12),
                    outline=accent,
                    eye_color=accent,
                    running=False,
                    shadow=True,
                    stroke_px=stroke_px,
                )

            # Persistent prop badge
            if scene.prop_label and bible.game_feel.persistent_prop_unlock:
                pr = int(20 * scale)
                px = int(char_x + 76 * scale)
                py = int(floor_y - 125 * scale)
                draw.ellipse([px - pr, py - pr, px + pr, py + pr], fill=accent, outline=ink, width=2)

        # Game-feel DAY HUD top-left
        if scene.hud_day is not None and bible.game_feel.hud_counter:
            hud_text = f"{bible.game_feel.hud_counter} {scene.hud_day}"
            hf = _font(int(30 * scale))
            hx = int(52 * scale)
            hy = letterbox + int(24 * scale)
            hb = draw.textbbox((hx, hy), hud_text, font=hf)
            draw.rounded_rectangle(
                [hb[0] - 12, hb[1] - 6, hb[2] + 12, hb[3] + 8],
                radius=8,
                fill=_blend(bg, surface, 0.85),
                outline=accent,
                width=2,
            )
            draw.text((hx, hy), hud_text, fill=ink, font=hf)

        # Pop counter
        if scene.hud_pop and bible.game_feel.pop_counters:
            pop_y = int(height * 0.34 - 24 * scale * math.sin(min(1.0, frac * 2.5) * math.pi / 2))
            pf = _font(int(44 * scale))
            pb = draw.textbbox((0, 0), scene.hud_pop, font=pf)
            draw.text((int(width * 0.56) - (pb[2] - pb[0]) // 2, pop_y), scene.hud_pop, fill=accent, font=pf)

        # Narrator line (top-center, fades in/out)
        if scene.narrator_text:
            fade = min(1.0, frac / 0.15, max(0.0, (1.0 - frac) / 0.15)) if scene.duration_s >= 1.2 else 1.0
            nf = _font(int(36 * scale))
            nb = draw.textbbox((0, 0), scene.narrator_text, font=nf)
            nx = (width - (nb[2] - nb[0])) // 2
            ny = letterbox + int(30 * scale)
            text_col = _blend(bg, _hex_rgb(bible.text_rules.narrator_color, ink), max(0.25, fade))
            draw.text((nx, ny), scene.narrator_text, fill=text_col, font=nf)

        # Shadow / secondary dialogue line (accent color beside shadow)
        if scene.dialogue_text:
            df = _font(int(32 * scale))
            dx = int(width * 0.72)
            dy = int(height * 0.42)
            draw.text((dx, dy), scene.dialogue_text, fill=_hex_rgb(bible.text_rules.dialogue_color, accent), font=df)

    # Style-specific pixelation post-pass (for pixel_art!)
    pixel_scale = int(style.render_hints.get("pixel_scale", 0))
    if pixel_scale >= 2:
        small = frame.resize((max(1, width // pixel_scale), max(1, height // pixel_scale)), Image.Resampling.NEAREST)
        frame = small.resize((width, height), Image.Resampling.NEAREST)
        draw = ImageDraw.Draw(frame)

    # Letterbox bars top and bottom
    if letterbox > 0:
        draw.rectangle([0, 0, width, letterbox], fill=(0, 0, 0))
        draw.rectangle([0, height - letterbox, width, height], fill=(0, 0, 0))

    # Optional comparison label badge
    if label:
        lf = _font(max(16, int(28 * scale)))
        lb = draw.textbbox((0, 0), label, font=lf)
        lw, lh = lb[2] - lb[0], lb[3] - lb[1]
        bx, by = int(20 * scale), height - max(letterbox, lh + 16) - int(10 * scale)
        draw.rounded_rectangle(
            [bx - 8, by - 4, bx + lw + 10, by + lh + 6], radius=6, fill=(0, 0, 0), outline=accent, width=2
        )
        draw.text((bx, by), label, fill=(255, 255, 255), font=lf)

    return frame


def render_reference_frame(
    scenes: Sequence[FilmScene],
    *,
    style_id: str,
    style_bible: dict[str, Any] | None,
    out_png: Path,
    scene_index: int = 0,
) -> dict[str, Any]:
    """Render one full-resolution PNG test frame for the cinematic reference-frame gate."""
    style = get_style(style_id)
    bible = StyleBibleConfig.model_validate(style_bible or {})
    width, height = bible.format.width, bible.format.height
    idx = min(max(scene_index, 0), max(0, len(scenes) - 1))
    scene = scenes[idx] if scenes else default_test_scenes(10.0)[0]
    backdrop = _make_background(width, height, style, bible)
    frame = draw_scene_frame(
        backdrop,
        scene,
        local_t=scene.duration_s * 0.45,
        global_t=scene.duration_s * 0.45,
        style=style,
        bible=bible,
    )
    out_png.parent.mkdir(parents=True, exist_ok=True)
    frame.save(out_png, format="PNG")
    return {
        "path": str(out_png),
        "width": width,
        "height": height,
        "style_id": style.id,
        "scene_id": scene.id,
    }


def render_film(
    scenes: Sequence[FilmScene],
    *,
    style_id: str,
    style_bible: dict[str, Any] | None,
    out_mp4: Path,
    work_dir: Path,
    label: str = "",
    canvas_override: tuple[int, int] | None = None,
    on_progress: Callable[[float, str], None] | None = None,
) -> dict[str, Any]:
    """Render a full playable H.264/AAC MP4 film from a fixed scene list + procedural offline SFX."""
    if not scenes:
        raise RenderError("cannot render a film with zero scenes")
    style = get_style(style_id)
    binding = engine_binding(style.id)
    bible = StyleBibleConfig.model_validate(style_bible or {})
    if canvas_override is not None:
        width, height = canvas_override
    else:
        width, height = bible.format.width, bible.format.height
    fps = bible.format.fps
    work_dir.mkdir(parents=True, exist_ok=True)
    out_mp4.parent.mkdir(parents=True, exist_ok=True)

    # 1. Procedural offline SFX soundtrack
    sfx_wav = work_dir / "sfx.wav"
    sfx_info = build_film_soundtrack([s.model_dump(mode="json") for s in scenes], sfx_wav)

    # 2. Pre-render style backdrop and compute per-frame schedule
    backdrop = _make_background(width, height, style, bible)
    frame_step = max(1, int(style.render_hints.get("frame_step", 1)))
    total_duration_s = sum(s.duration_s for s in scenes)
    total_frames = max(1, int(round(total_duration_s * fps)))

    # Map each frame index to (scene, local_t, global_t)
    boundaries: list[tuple[float, float, FilmScene]] = []
    cursor = 0.0
    for sc in scenes:
        boundaries.append((cursor, cursor + sc.duration_s, sc))
        cursor += sc.duration_s

    cmd = [
        _ffmpeg(),
        "-y",
        "-f",
        "rawvideo",
        "-vcodec",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-s",
        f"{width}x{height}",
        "-r",
        str(fps),
        "-i",
        "pipe:0",
        "-i",
        str(sfx_wav),
        *_threads(),
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        "128k",
        "-movflags",
        "+faststart",
        "-shortest",
        str(out_mp4),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    assert proc.stdin is not None
    cached_bytes: bytes | None = None
    sc_idx = 0
    try:
        for f_idx in range(total_frames):
            global_t = f_idx / fps
            while sc_idx + 1 < len(boundaries) and global_t >= boundaries[sc_idx][1]:
                sc_idx += 1
            start_s, _, scene = boundaries[sc_idx]
            local_t = max(0.0, global_t - start_s)
            if cached_bytes is None or f_idx % frame_step == 0:
                img = draw_scene_frame(
                    backdrop,
                    scene,
                    local_t=local_t,
                    global_t=global_t,
                    style=style,
                    bible=bible,
                    label=label,
                )
                cached_bytes = img.tobytes()
            proc.stdin.write(cached_bytes)
            if on_progress and f_idx % max(1, fps) == 0:
                on_progress(min(0.95, f_idx / total_frames), f"rendering frame {f_idx}/{total_frames}")
    finally:
        proc.stdin.close()
    stderr = proc.stderr.read().decode(errors="replace") if proc.stderr else ""
    rc = proc.wait(timeout=300)
    if rc != 0 or not out_mp4.is_file():
        raise RenderError(f"film ffmpeg render failed (rc={rc}): {stderr[-1200:]}")

    # Also save a preview frame from the first scene so subsequent gates can reuse it!
    preview_png = out_mp4.parent / "preview.png"
    first_scene = scenes[0]
    preview_img = draw_scene_frame(
        backdrop,
        first_scene,
        local_t=first_scene.duration_s * 0.45,
        global_t=first_scene.duration_s * 0.45,
        style=style,
        bible=bible,
        label=label,
    )
    preview_img.save(preview_png, format="PNG")

    if on_progress:
        on_progress(1.0, "rendered")

    return {
        "output": str(out_mp4),
        "preview_png": str(preview_png),
        "width": width,
        "height": height,
        "fps": fps,
        "frames": total_frames,
        "duration_ms": int(round(total_duration_s * 1000)),
        "size_bytes": out_mp4.stat().st_size,
        "style_id": style.id,
        "motion_engine": binding.engine,
        "sfx": sfx_info,
        "scenes": len(scenes),
    }


def render_style_comparison(
    style_ids: Sequence[str],
    *,
    duration_s: float = 10.0,
    out_mp4: Path,
    work_dir: Path,
    style_bible: dict[str, Any] | None = None,
    title: str = "STYLE TEST",
    on_progress: Callable[[float, str], None] | None = None,
) -> dict[str, Any]:
    """Render the same `duration_s` test scene in N styles and composite them side-by-side."""
    if not style_ids:
        raise RenderError("at least one style is required for style-test")
    styles = [get_style(s) for s in style_ids]
    scenes = default_test_scenes(duration_s=duration_s, title=title)
    bible = StyleBibleConfig.model_validate(style_bible or {})
    fps = bible.format.fps
    out_w, out_h = bible.format.width, bible.format.height

    n = len(styles)
    cols = n if n <= 3 else (2 if n == 4 else 3)
    rows = math.ceil(n / cols)
    tile_w = (out_w // cols) // 2 * 2
    tile_h = (out_h // rows) // 2 * 2
    grid_w, grid_h = tile_w * cols, tile_h * rows

    work_dir.mkdir(parents=True, exist_ok=True)
    out_mp4.parent.mkdir(parents=True, exist_ok=True)

    # Render individual clips first (also downloadable if needed)
    per_style: list[dict[str, Any]] = []
    tile_bible_dict = bible.model_dump(mode="json")

    for i, st in enumerate(styles, start=1):
        clip_path = out_mp4.parent / f"style-{i}.mp4"
        info = render_film(
            scenes,
            style_id=st.id,
            style_bible=tile_bible_dict,
            out_mp4=clip_path,
            work_dir=work_dir / f"style_{i}",
            label=st.name,
            canvas_override=(tile_w, tile_h),
        )
        per_style.append({"index": i, "style_id": st.id, "name": st.name, "file": clip_path.name, **info})
        if on_progress:
            on_progress(round(0.75 * i / n, 3), f"rendered {st.name}")

    # Composite side-by-side grid directly with ffmpeg xstack/hstack (super fast!)
    if n == 1:
        Path(out_mp4.parent / "style-1.mp4").replace(out_mp4)
        per_style[0]["file"] = out_mp4.name
    else:
        inputs: list[str] = []
        for item in per_style:
            inputs.extend(["-i", str(out_mp4.parent / item["file"])])
        if rows == 1:
            fc = "".join(f"[{i}:v]" for i in range(n)) + f"hstack=inputs={n}[v]"
        else:
            layout = "|".join(f"{(i % cols) * tile_w}_{(i // cols) * tile_h}" for i in range(n))
            fc = "".join(f"[{i}:v]" for i in range(n)) + f"xstack=inputs={n}:layout={layout}:fill=black[v]"
        cmd = [
            _ffmpeg(),
            "-y",
            *inputs,
            "-filter_complex",
            fc,
            "-map",
            "[v]",
            "-map",
            "0:a?",
            *_threads(),
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-movflags",
            "+faststart",
            str(out_mp4),
        ]
        proc = subprocess.run(cmd, capture_output=True, timeout=300)
        if proc.returncode != 0:
            raise RenderError(f"style-test composite failed: {proc.stderr.decode(errors='replace')[-1000:]}")

    if on_progress:
        on_progress(1.0, "style comparison ready")

    return {
        "output": str(out_mp4),
        "width": grid_w if n > 1 else tile_w,
        "height": grid_h if n > 1 else tile_h,
        "fps": fps,
        "duration_ms": int(round(duration_s * 1000)),
        "size_bytes": out_mp4.stat().st_size,
        "styles": [s.id for s in styles],
        "clips": per_style,
    }


def render_thumbnails(
    film: FilmState,
    concepts: Sequence[FilmThumbnailConcept],
    out_dir: Path,
) -> list[dict[str, Any]]:
    """Render 3 distinct 1280x720 thumbnails matching the film's style and characters (text <= 3 words)."""
    width, height = 1280, 720
    style = get_style(film.style_id)
    bible = StyleBibleConfig.model_validate(film.style_bible)
    thumb_bible = bible.model_copy(
        update={"format": bible.format.model_copy(update={"width": width, "height": height, "letterbox_px": 0})}
    )
    bg, surface, primary, accent, ink = _resolve_palette(style, thumb_bible)
    backdrop = _make_background(width, height, style, thumb_bible)
    out_dir.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = []

    for idx, concept in enumerate(concepts[:3], start=1):
        # Strictly enforce <= 3 words even if called directly.
        words = concept.text.strip().split()[:3]
        text = " ".join(words).upper()
        img = backdrop.copy()
        draw = ImageDraw.Draw(img)
        floor_y = int(height * 0.84)
        draw.line([(60, floor_y), (width - 60, floor_y)], fill=_blend(surface, ink, 0.4), width=3)

        # Distinct composition per thumbnail
        if idx == 1:
            _draw_character(
                draw,
                cx=width * 0.28,
                floor_y=floor_y,
                scale=0.95,
                t=0.4,
                fill=primary,
                outline=ink,
                eye_color=bg,
                running=False,
            )
            _draw_character(
                draw,
                cx=width * 0.78,
                floor_y=floor_y,
                scale=1.05,
                t=1.2,
                fill=(10, 10, 14),
                outline=accent,
                eye_color=accent,
                running=False,
                shadow=True,
            )
        elif idx == 2:
            _draw_character(
                draw,
                cx=width * 0.25,
                floor_y=floor_y,
                scale=1.0,
                t=2.1,
                fill=primary,
                outline=ink,
                eye_color=bg,
                running=True,
            )
            for k in range(12):
                angle = (k / 12.0) * math.pi * 2.0
                draw.line(
                    [
                        (width * 0.72 + math.cos(angle) * 90, height * 0.45 + math.sin(angle) * 90),
                        (width * 0.72 + math.cos(angle) * 260, height * 0.45 + math.sin(angle) * 260),
                    ],
                    fill=accent,
                    width=3,
                )
        else:
            _draw_character(
                draw,
                cx=width * 0.74,
                floor_y=floor_y,
                scale=1.05,
                t=0.9,
                fill=primary,
                outline=ink,
                eye_color=bg,
                running=False,
            )
            draw.ellipse([120, 180, 380, 440], fill=_blend(bg, accent, 0.35), outline=accent, width=5)

        # Bold <= 3 word headline with crisp shadow plate
        tf = _font(96)
        tb = draw.textbbox((0, 0), text, font=tf)
        tw, th = tb[2] - tb[0], tb[3] - tb[1]
        tx = (width - tw) // 2 if idx != 3 else 110
        ty = 90 if idx != 2 else 260
        draw.rounded_rectangle(
            [tx - 24, ty - 16, tx + tw + 24, ty + th + 20], radius=16, fill=(8, 10, 16), outline=accent, width=4
        )
        draw.text((tx, ty), text, fill=(255, 255, 255), font=tf)

        out_path = out_dir / f"thumbnail-{idx}.png"
        img.save(out_path, format="PNG")
        results.append(
            {
                "index": idx,
                "file": out_path.name,
                "path": str(out_path),
                "width": width,
                "height": height,
                "text": text,
                "word_count": len(words),
                "visual": concept.visual,
            }
        )
    return results
