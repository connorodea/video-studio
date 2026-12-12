"""Motion engine `filmstyles`: 12 deterministic HTML/Canvas/JS film-style templates.

Adapts MIT-licensed visual techniques from lemomo-ai/lemo-opuscar (Copyright (c) 2026 Lemomo / LemoLab)
into self-contained templates rendered through the sandboxed headless-Chromium renderer in
`video_studio.graphics.render` using its deterministic virtual clock.

No caller-supplied code is ever executed: specs select a built-in template and supply validated data.
"""

from __future__ import annotations

import math
import re
import shutil
from pathlib import Path
from typing import Any

from video_studio.motion.base import MotionResult, MotionSpecError
from video_studio.motion.engines.filmstyles_templates import (
    STYLE_NAMES,
    STYLES,
    build_html,
    resolve_palette,
)

DEFAULT_WIDTH = 1080
DEFAULT_HEIGHT = 1920
DEFAULT_FPS = 30
MAX_TITLE_CHARS = 200
MAX_LINES = 12
MAX_LINE_CHARS = 240
MIN_DIM = 160
MAX_WIDTH = 3840
MAX_HEIGHT = 2160
MAX_FPS = 60
MAX_DURATION_S = 120.0

_HEX_COLOR = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
_ALLOWED_KEYS = frozenset({"template", "title", "lines", "palette", "duration_s", "width", "height", "fps"})
_ALLOWED_PALETTE_KEYS = frozenset({"bg", "surface", "fg", "accent", "accent2", "muted", "paper", "ink"})


def _template_schema(style_id: str) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["template", "title", "lines", "duration_s"],
        "properties": {
            "template": {"type": "string", "const": style_id},
            "title": {"type": "string", "minLength": 1, "maxLength": MAX_TITLE_CHARS},
            "lines": {
                "type": "array",
                "maxItems": MAX_LINES,
                "items": {"type": "string", "minLength": 1, "maxLength": MAX_LINE_CHARS},
            },
            "palette": {
                "oneOf": [
                    {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            k: {"type": "string", "pattern": r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$"}
                            for k in sorted(_ALLOWED_PALETTE_KEYS)
                        },
                    },
                    {
                        "type": "array",
                        "minItems": 2,
                        "maxItems": 6,
                        "items": {"type": "string", "pattern": r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$"},
                    },
                ],
                "default": dict(STYLES[style_id]["palette"]),
            },
            "duration_s": {"type": "number", "exclusiveMinimum": 0, "maximum": MAX_DURATION_S},
            "width": {"type": "integer", "minimum": MIN_DIM, "maximum": MAX_WIDTH, "default": DEFAULT_WIDTH},
            "height": {"type": "integer", "minimum": MIN_DIM, "maximum": MAX_HEIGHT, "default": DEFAULT_HEIGHT},
            "fps": {"type": "integer", "minimum": 1, "maximum": MAX_FPS, "default": DEFAULT_FPS},
        },
    }


class Engine:
    """Declarative film-style motion engine powered by sandboxed headless Chromium."""

    name: str = "filmstyles"
    summary: str = (
        "Twelve deterministic HTML/canvas film-style motion templates rendered in sandboxed headless Chromium"
    )
    license: str = "MIT"

    def available(self) -> tuple[bool, str]:
        if shutil.which("ffmpeg") is None:
            return False, "ffmpeg is not on PATH"
        if shutil.which("ffprobe") is None:
            return False, "ffprobe is not on PATH"
        from video_studio.graphics.render import browser_status

        ok, reason = browser_status()
        if not ok:
            return False, f"Chromium renderer unavailable: {reason}"
        return True, ""

    def templates(self) -> list[dict[str, Any]]:
        return [
            {
                "id": style_id,
                "summary": str(STYLES[style_id]["summary"]),
                "params": _template_schema(style_id),
            }
            for style_id in STYLE_NAMES
        ]

    def validate(self, spec: dict[str, Any]) -> None:
        if not isinstance(spec, dict):
            raise MotionSpecError([{"path": "", "message": "spec must be a JSON object"}])

        errors: list[dict[str, str]] = []

        for key in sorted(spec):
            if key not in _ALLOWED_KEYS:
                errors.append({"path": f"/{key}", "message": "unknown field"})

        template = spec.get("template")
        if not isinstance(template, str) or template not in STYLES:
            errors.append(
                {
                    "path": "/template",
                    "message": f"must be one of: {', '.join(STYLE_NAMES)}",
                }
            )

        title = spec.get("title")
        if not isinstance(title, str) or not title.strip():
            errors.append({"path": "/title", "message": "must be a non-empty string"})
        elif len(title) > MAX_TITLE_CHARS:
            errors.append({"path": "/title", "message": f"exceeds {MAX_TITLE_CHARS} characters"})

        lines = spec.get("lines")
        if not isinstance(lines, list):
            errors.append({"path": "/lines", "message": "must be a list of strings"})
        else:
            if len(lines) > MAX_LINES:
                errors.append({"path": "/lines", "message": f"at most {MAX_LINES} lines allowed"})
            for idx, item in enumerate(lines):
                if not isinstance(item, str) or not item.strip():
                    errors.append({"path": f"/lines/{idx}", "message": "must be a non-empty string"})
                elif len(item) > MAX_LINE_CHARS:
                    errors.append({"path": f"/lines/{idx}", "message": f"exceeds {MAX_LINE_CHARS} characters"})

        duration_s = spec.get("duration_s")
        if (
            isinstance(duration_s, bool)
            or not isinstance(duration_s, (int, float))
            or not math.isfinite(float(duration_s))
            or not (0 < float(duration_s) <= MAX_DURATION_S)
        ):
            errors.append({"path": "/duration_s", "message": f"must be a finite number in (0, {MAX_DURATION_S:g}]"})

        palette = spec.get("palette")
        if palette is not None:
            if isinstance(palette, dict):
                for pkey, pval in sorted(palette.items()):
                    if pkey not in _ALLOWED_PALETTE_KEYS:
                        errors.append(
                            {
                                "path": f"/palette/{pkey}",
                                "message": f"unknown palette key; allowed: {', '.join(sorted(_ALLOWED_PALETTE_KEYS))}",
                            }
                        )
                    elif not isinstance(pval, str) or not _HEX_COLOR.match(pval):
                        errors.append({"path": f"/palette/{pkey}", "message": "must be a #RGB or #RRGGBB hex color"})
            elif isinstance(palette, list):
                if not (2 <= len(palette) <= 6):
                    errors.append({"path": "/palette", "message": "palette list must have 2 to 6 hex colors"})
                for idx, pval in enumerate(palette):
                    if not isinstance(pval, str) or not _HEX_COLOR.match(pval):
                        errors.append({"path": f"/palette/{idx}", "message": "must be a #RGB or #RRGGBB hex color"})
            else:
                errors.append({"path": "/palette", "message": "must be a color map object or a list of 2-6 hex colors"})

        for field, lo, hi in (("width", MIN_DIM, MAX_WIDTH), ("height", MIN_DIM, MAX_HEIGHT)):
            if field in spec:
                val = spec[field]
                if isinstance(val, bool) or not isinstance(val, int) or not (lo <= val <= hi):
                    errors.append({"path": f"/{field}", "message": f"must be an integer in [{lo}, {hi}]"})
                elif val % 2 != 0:
                    errors.append({"path": f"/{field}", "message": "must be an even integer for yuv420p output"})

        if "fps" in spec:
            fps = spec["fps"]
            if isinstance(fps, bool) or not isinstance(fps, int) or not (1 <= fps <= MAX_FPS):
                errors.append({"path": "/fps", "message": f"must be an integer in [1, {MAX_FPS}]"})

        if errors:
            raise MotionSpecError(errors)

    def render(self, spec: dict[str, Any], out: Path) -> MotionResult:
        self.validate(spec)
        ok, reason = self.available()
        if not ok:
            raise RuntimeError(reason)

        from video_studio.graphics.render import render_scene
        from video_studio.graphics.scene import SceneSpec

        style_id = str(spec["template"])
        title = str(spec["title"]).strip()
        lines = [str(line).strip() for line in spec["lines"]]
        duration_s = float(spec["duration_s"])
        width = int(spec.get("width", DEFAULT_WIDTH))
        height = int(spec.get("height", DEFAULT_HEIGHT))
        fps = int(spec.get("fps", DEFAULT_FPS))
        palette = resolve_palette(style_id, spec.get("palette"))

        html = build_html(
            style_id=style_id,
            title=title,
            lines=lines,
            palette=palette,
            duration_s=duration_s,
            width=width,
            height=height,
        )
        scene = SceneSpec(html=html, width=width, height=height, fps=fps, duration_s=duration_s)
        rendered = render_scene(scene, Path(out))
        return MotionResult(
            path=rendered.path,
            duration_s=duration_s,
            width=rendered.width,
            height=rendered.height,
            fps=float(rendered.fps),
            meta={
                "engine": self.name,
                "template": style_id,
                "frames": rendered.frames,
                "palette": palette,
            },
        )
