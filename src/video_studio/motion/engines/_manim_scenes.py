"""Static Manim Community scenes for the 6 parameterized templates in ``video_studio.motion.engines.manim``.

This module is executed inside the headless ``manim`` subprocess and reads validated JSON parameters from the file
named in ``VS_MANIM_SPEC_PATH``. Caller-supplied code is never executed.
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
from typing import Any

from manim import (
    DOWN,
    LEFT,
    ORIGIN,
    RIGHT,
    UP,
    ApplyMatrix,
    Arrow,
    Axes,
    Create,
    CurvedArrow,
    Dot,
    FadeIn,
    FadeOut,
    GrowFromEdge,
    Line,
    MathTex,
    NumberLine,
    NumberPlane,
    Rectangle,
    RoundedRectangle,
    Scene,
    SurroundingRectangle,
    Text,
    VGroup,
    Write,
    config,
)

from video_studio.motion.engines.manim import (
    DEFAULT_ACCENT,
    DEFAULT_AXES,
    DEFAULT_BG,
    DEFAULT_HIGHLIGHT,
    DEFAULT_TEXT,
    parse_safe_expression,
)

BAR_PALETTE = [
    "#58C4DD",
    "#83C167",
    "#FACC15",
    "#FC6255",
    "#A78BFA",
    "#F472B6",
    "#34D399",
    "#FB923C",
    "#38BDF8",
    "#E879F9",
    "#4ADE80",
    "#F87171",
]


def _load_params() -> dict[str, Any]:
    spec_path = os.environ.get("VS_MANIM_SPEC_PATH")
    if not spec_path:
        raise RuntimeError("VS_MANIM_SPEC_PATH is not set")
    data = json.loads(Path(spec_path).read_text(encoding="utf-8"))
    return dict(data.get("params") or {})


def _fit_width(mobject: Any, max_fraction: float = 0.88) -> Any:
    limit = config.frame_width * max_fraction
    if mobject.width > limit and mobject.width > 0:
        mobject.scale(limit / mobject.width)
    return mobject


def _fit_box(mobject: Any, w_frac: float = 0.88, h_frac: float = 0.78) -> Any:
    w_lim = config.frame_width * w_frac
    h_lim = config.frame_height * h_frac
    scale = 1.0
    if mobject.width > w_lim and mobject.width > 0:
        scale = min(scale, w_lim / mobject.width)
    if mobject.height > h_lim and mobject.height > 0:
        scale = min(scale, h_lim / mobject.height)
    if scale < 1.0:
        mobject.scale(scale)
    return mobject


def _header(title: str, color: str = DEFAULT_TEXT) -> Text | None:
    if not title:
        return None
    label = Text(title, font_size=40, color=color, weight="BOLD")
    _fit_width(label, 0.86)
    label.to_edge(UP, buff=0.45)
    return label


def _format_num(val: float) -> str:
    if abs(val - round(val)) < 1e-6:
        return str(int(round(val)))
    return f"{val:.2f}".rstrip("0").rstrip(".")


def _unicode_math(expr: str) -> str:
    """Fallback math formatting when LaTeX is not installed on the host."""
    text = expr
    replacements = (
        ("\\sqrt", "√"),
        ("\\pi", "π"),
        ("\\theta", "θ"),
        ("\\alpha", "α"),
        ("\\beta", "β"),
        ("\\gamma", "γ"),
        ("\\Delta", "Δ"),
        ("\\sum", "Σ"),
        ("\\int", "∫"),
        ("\\infty", "∞"),
        ("\\cdot", "·"),
        ("\\times", "×"),
        ("\\pm", "±"),
        ("\\neq", "≠"),
        ("\\leq", "≤"),
        ("\\geq", "≥"),
        ("\\approx", "≈"),
        ("\\rightarrow", "→"),
        ("\\Rightarrow", "⇒"),
    )
    for src, dst in replacements:
        text = text.replace(src, dst)
    return text.replace("{", "").replace("}", "")


class TitleCardScene(Scene):
    def construct(self) -> None:
        p = _load_params()
        self.camera.background_color = p.get("background_color", DEFAULT_BG)
        accent = p.get("accent_color", DEFAULT_ACCENT)
        text_color = p.get("text_color", DEFAULT_TEXT)
        duration = float(p.get("duration_s", 4.0))

        elements = VGroup()
        kicker_str = (p.get("kicker") or "").strip()
        if kicker_str:
            kicker = Text(kicker_str.upper(), font_size=24, color=accent, weight="BOLD")
            _fit_width(kicker, 0.82)
            elements.add(kicker)

        title = Text(p["title"], font_size=56, color=text_color, weight="BOLD")
        _fit_width(title, 0.86)
        elements.add(title)

        rule_width = min(title.width * 0.72, config.frame_width * 0.65)
        rule = Line(LEFT * (rule_width / 2), RIGHT * (rule_width / 2), color=accent, stroke_width=6)
        elements.add(rule)

        subtitle_str = (p.get("subtitle") or "").strip()
        if subtitle_str:
            subtitle = Text(subtitle_str, font_size=30, color="#CBD5E1")
            _fit_width(subtitle, 0.84)
            elements.add(subtitle)

        elements.arrange(DOWN, buff=0.35, center=True)
        _fit_box(elements, 0.88, 0.78)
        elements.move_to(ORIGIN)

        intro_t = min(1.4, duration * 0.45)
        outro_t = min(0.6, duration * 0.18)
        hold_t = max(0.2, duration - intro_t - outro_t)

        anims = []
        if kicker_str:
            anims.append(FadeIn(elements[0], shift=DOWN * 0.2, run_time=intro_t * 0.45))
        title_idx = 1 if kicker_str else 0
        self.play(Write(elements[title_idx], run_time=intro_t * 0.65), *anims)
        self.play(Create(rule, run_time=intro_t * 0.35))
        if subtitle_str:
            self.play(FadeIn(elements[-1], shift=UP * 0.2, run_time=min(0.6, hold_t * 0.4)))
            hold_t = max(0.2, hold_t - min(0.6, hold_t * 0.4))
        self.wait(hold_t)
        self.play(FadeOut(elements, run_time=outro_t))


class EquationRevealScene(Scene):
    def construct(self) -> None:
        p = _load_params()
        self.camera.background_color = p.get("background_color", DEFAULT_BG)
        accent = p.get("accent_color", DEFAULT_ACCENT)
        highlight = p.get("highlight_color", DEFAULT_HIGHLIGHT)
        text_color = p.get("text_color", DEFAULT_TEXT)
        has_latex = bool(p.get("has_latex", False))
        step_dur = float(p.get("step_duration_s", 1.2))
        hold_s = float(p.get("hold_s", 1.0))
        hi_idx = p.get("highlight_index")

        header = _header(p.get("title", ""), color=accent)
        if header is not None:
            self.play(FadeIn(header, shift=DOWN * 0.2, run_time=0.5))

        step_mobs: list[Any] = []
        for idx, raw_step in enumerate(p["steps"]):
            color = highlight if hi_idx == idx else text_color
            if has_latex:
                mob = MathTex(raw_step, color=color)
            else:
                mob = Text(_unicode_math(raw_step), font_size=44, color=color)
            _fit_width(mob, 0.84)
            step_mobs.append(mob)

        stack = VGroup(*step_mobs).arrange(DOWN, buff=0.45, center=True)
        _fit_box(stack, 0.86, 0.68 if header is not None else 0.80)
        if header is not None:
            stack.next_to(header, DOWN, buff=0.55)
        else:
            stack.move_to(ORIGIN)

        for idx, mob in enumerate(step_mobs):
            if idx == 0:
                self.play(Write(mob, run_time=step_dur))
            else:
                self.play(FadeIn(mob, shift=UP * 0.25, run_time=step_dur * 0.85))
            if hi_idx == idx:
                box = SurroundingRectangle(mob, color=highlight, buff=0.18, corner_radius=0.12)
                self.play(Create(box, run_time=0.45))

        self.wait(hold_s)


class GraphPlotScene(Scene):
    def construct(self) -> None:
        p = _load_params()
        self.camera.background_color = p.get("background_color", DEFAULT_BG)
        line_color = p.get("line_color", DEFAULT_ACCENT)
        axes_color = p.get("axes_color", DEFAULT_AXES)
        duration = float(p.get("duration_s", 5.0))

        parsed = parse_safe_expression(p["expression"], verify_sympy=False)
        xr = list(p.get("x_range", [-5, 5, 1]))
        yr = list(p.get("y_range", [-3, 3, 1]))
        if len(xr) == 2:
            xr.append((xr[1] - xr[0]) / 5.0)
        if len(yr) == 2:
            yr.append((yr[1] - yr[0]) / 5.0)

        header = _header(p.get("title") or f"y = {parsed.raw}", color=DEFAULT_TEXT)
        if header is not None:
            self.play(FadeIn(header, shift=DOWN * 0.15, run_time=0.45))

        x_len = config.frame_width * 0.78
        y_len = config.frame_height * (0.52 if config.pixel_width < config.pixel_height else 0.62)

        axes = Axes(
            x_range=xr,
            y_range=yr,
            x_length=x_len,
            y_length=y_len,
            tips=True,
            axis_config={"color": axes_color, "include_numbers": False, "stroke_width": 2.5},
        )
        axes.move_to(DOWN * 0.35 if header is not None else ORIGIN)

        labels = VGroup()
        x_lbl = (p.get("x_label") or "x").strip()
        y_lbl = (p.get("y_label") or "y").strip()
        if x_lbl:
            xl = Text(x_lbl, font_size=24, color=axes_color)
            xl.next_to(axes.x_axis.get_right(), DOWN + LEFT * 0.2, buff=0.18)
            labels.add(xl)
        if y_lbl:
            yl = Text(y_lbl, font_size=24, color=axes_color)
            yl.next_to(axes.y_axis.get_top(), RIGHT, buff=0.18)
            labels.add(yl)

        # Add clean min/max tick labels using Text (no LaTeX required).
        for xv in (xr[0], xr[1]):
            t = Text(_format_num(xv), font_size=18, color=axes_color)
            t.next_to(axes.c2p(xv, 0 if yr[0] <= 0 <= yr[1] else yr[0]), DOWN, buff=0.14)
            labels.add(t)
        for yv in (yr[0], yr[1]):
            t = Text(_format_num(yv), font_size=18, color=axes_color)
            t.next_to(axes.c2p(0 if xr[0] <= 0 <= xr[1] else xr[0], yv), LEFT, buff=0.14)
            labels.add(t)

        y_min, y_max = float(yr[0]), float(yr[1])

        def safe_f(x: float) -> float:
            try:
                val = parsed.evaluate(x)
            except (ValueError, ZeroDivisionError, OverflowError):
                return float("nan")
            if not math.isfinite(val):
                return float("nan")
            return max(y_min, min(y_max, val))

        # Sample points into continuous segments (skipping NaNs / domain holes).
        n_samples = 240
        dx = (xr[1] - xr[0]) / n_samples
        segments: list[list[float]] = []
        current: list[float] = []
        for i in range(n_samples + 1):
            xv = xr[0] + i * dx
            yv = safe_f(xv)
            if math.isfinite(yv):
                current.append(xv)
            else:
                if len(current) >= 2:
                    segments.append(current)
                current = []
        if len(current) >= 2:
            segments.append(current)

        curves = VGroup()
        for seg in segments:
            curve = axes.plot(safe_f, x_range=[seg[0], seg[-1], dx], color=line_color, stroke_width=4.5)
            curves.add(curve)

        axes_t = min(1.0, duration * 0.25)
        draw_t = min(2.4, duration * 0.5)
        hold_t = max(0.3, duration - axes_t - draw_t - 0.45)

        self.play(Create(axes, run_time=axes_t), FadeIn(labels, run_time=axes_t * 0.8))
        if len(curves) > 0:
            self.play(Create(curves, run_time=draw_t))
            if p.get("show_area") and segments:
                area = axes.get_area(
                    curves[0], x_range=[segments[0][0], segments[0][-1]], color=line_color, opacity=0.25
                )
                self.play(FadeIn(area, run_time=0.45))
        self.wait(hold_t)


class NumberLineScene(Scene):
    def construct(self) -> None:
        p = _load_params()
        self.camera.background_color = p.get("background_color", DEFAULT_BG)
        accent = p.get("accent_color", DEFAULT_ACCENT)
        duration = float(p.get("duration_s", 5.0))

        lo = float(p.get("min_value", -5))
        hi = float(p.get("max_value", 5))
        step = float(p.get("step", 1))

        header = _header(p.get("title", ""), color=DEFAULT_TEXT)
        if header is not None:
            self.play(FadeIn(header, shift=DOWN * 0.15, run_time=0.4))

        line_len = config.frame_width * 0.82
        nline = NumberLine(
            x_range=[lo, hi, step],
            length=line_len,
            color=DEFAULT_AXES,
            include_numbers=False,
            include_tip=True,
            stroke_width=3.5,
        )
        nline.move_to(ORIGIN)

        tick_labels = VGroup()
        tick_count = int(math.floor((hi - lo) / step + 1e-9)) + 1
        stride = max(1, tick_count // 10)
        for idx in range(0, tick_count, stride):
            val = lo + idx * step
            lbl = Text(_format_num(val), font_size=18, color=DEFAULT_AXES)
            lbl.next_to(nline.n2p(val), DOWN, buff=0.22)
            tick_labels.add(lbl)

        self.play(Create(nline, run_time=0.8), FadeIn(tick_labels, run_time=0.6))

        hr = p.get("highlight_range")
        if hr:
            seg = Line(nline.n2p(float(hr[0])), nline.n2p(float(hr[1])), color=accent, stroke_width=10)
            self.play(Create(seg, run_time=0.6))

        points = p.get("points") or []
        for pt in points:
            val = float(pt["value"])
            col = pt.get("color", DEFAULT_HIGHLIGHT)
            dot = Dot(nline.n2p(val), color=col, radius=0.11)
            lbl_text = pt.get("label") or _format_num(val)
            lbl = Text(lbl_text, font_size=22, color=col, weight="BOLD")
            lbl.next_to(dot, UP, buff=0.2)
            self.play(FadeIn(dot, scale=1.4, run_time=0.35), FadeIn(lbl, shift=UP * 0.1, run_time=0.35))

        jumps = p.get("jumps") or []
        for jmp in jumps:
            start = nline.n2p(float(jmp["from"]))
            end = nline.n2p(float(jmp["to"]))
            col = jmp.get("color", accent)
            arc = CurvedArrow(start + UP * 0.15, end + UP * 0.15, angle=-math.pi / 3, color=col, stroke_width=4)
            anims = [Create(arc, run_time=0.65)]
            if jmp.get("label"):
                j_lbl = Text(jmp["label"], font_size=22, color=col, weight="BOLD")
                j_lbl.next_to(arc, UP, buff=0.12)
                anims.append(FadeIn(j_lbl, run_time=0.4))
            self.play(*anims)

        elapsed = 0.8 + (0.6 if hr else 0.0) + 0.35 * len(points) + 0.65 * len(jumps)
        self.wait(max(0.4, duration - elapsed))


class BarRaceScene(Scene):
    def construct(self) -> None:
        p = _load_params()
        self.camera.background_color = p.get("background_color", DEFAULT_BG)
        unit = p.get("unit", "")
        top_n = int(p.get("top_n", 6))
        frame_dur = float(p.get("frame_duration_s", 1.2))
        frames = p["frames"]

        header = _header(p.get("title", ""), color=DEFAULT_TEXT)
        if header is not None:
            self.play(FadeIn(header, shift=DOWN * 0.15, run_time=0.35))

        # Assign deterministic colors per unique bar name across all frames.
        name_colors: dict[str, str] = {}
        for frame in frames:
            for bar in frame["bars"]:
                name = bar["name"]
                if bar.get("color"):
                    name_colors[name] = bar["color"]
                elif name not in name_colors:
                    name_colors[name] = BAR_PALETTE[len(name_colors) % len(BAR_PALETTE)]

        chart_width = config.frame_width * 0.52
        left_x = -config.frame_width * 0.22
        top_y = config.frame_height * 0.24
        row_step = min(0.85, (config.frame_height * 0.56) / max(top_n, 1))
        bar_height = row_step * 0.62

        prev_group: VGroup | None = None
        for fidx, frame in enumerate(frames):
            ranked = sorted(frame["bars"], key=lambda b: (-float(b["value"]), b["name"]))[:top_n]
            max_val = max((float(b["value"]) for b in ranked), default=1.0) or 1.0

            frame_badge = Text(frame["label"], font_size=36, color=DEFAULT_HIGHLIGHT, weight="BOLD")
            frame_badge.to_corner(DOWN + RIGHT, buff=0.45)

            group = VGroup(frame_badge)
            for ridx, bar in enumerate(ranked):
                val = float(bar["value"])
                frac = max(0.03, val / max_val)
                width = chart_width * frac
                y_pos = top_y - ridx * row_step
                color = name_colors[bar["name"]]

                rect = RoundedRectangle(
                    corner_radius=0.06,
                    width=width,
                    height=bar_height,
                    fill_color=color,
                    fill_opacity=0.92,
                    stroke_width=0,
                )
                rect.move_to([left_x + width / 2, y_pos, 0])

                name_txt = Text(bar["name"], font_size=20, color=DEFAULT_TEXT)
                if name_txt.width > config.frame_width * 0.16:
                    name_txt.scale((config.frame_width * 0.16) / name_txt.width)
                name_txt.next_to(rect, LEFT, buff=0.14)

                val_txt = Text(f"{_format_num(val)}{unit}", font_size=20, color=DEFAULT_TEXT, weight="BOLD")
                val_txt.next_to(rect, RIGHT, buff=0.12)

                group.add(rect, name_txt, val_txt)

            if prev_group is None:
                self.play(
                    *[GrowFromEdge(m, LEFT) if isinstance(m, RoundedRectangle) else FadeIn(m) for m in group],
                    run_time=min(0.8, frame_dur * 0.65),
                )
            else:
                self.play(
                    FadeOut(prev_group, run_time=min(0.25, frame_dur * 0.2)),
                    FadeIn(group, run_time=min(0.45, frame_dur * 0.4)),
                )
            prev_group = group
            hold = max(0.2, frame_dur * (0.35 if fidx == 0 else 0.5))
            self.wait(hold)


class VectorTransformScene(Scene):
    def construct(self) -> None:
        p = _load_params()
        self.camera.background_color = p.get("background_color", DEFAULT_BG)
        matrix = [[float(v) for v in row] for row in p["matrix"]]
        show_basis = bool(p.get("show_basis", True))
        show_det = bool(p.get("show_determinant", True))
        duration = float(p.get("duration_s", 5.0))

        header = _header(p.get("title") or "Linear Transformation", color=DEFAULT_TEXT)

        plane = NumberPlane(
            x_range=[-6, 6, 1],
            y_range=[-6, 6, 1],
            background_line_style={"stroke_color": "#334155", "stroke_width": 1.5, "stroke_opacity": 0.7},
            axis_config={"stroke_color": DEFAULT_AXES, "stroke_width": 2.5},
        )
        grid_group = VGroup(plane)

        if show_basis:
            i_hat = Arrow(ORIGIN, RIGHT, buff=0, color="#83C167", stroke_width=5)
            j_hat = Arrow(ORIGIN, UP, buff=0, color="#FC6255", stroke_width=5)
            grid_group.add(i_hat, j_hat)

        vectors = p.get("vectors")
        if vectors is None:
            vectors = [{"coords": [1, 1], "label": "v", "color": DEFAULT_HIGHLIGHT}]

        for vec in vectors:
            vx, vy = float(vec["coords"][0]), float(vec["coords"][1])
            col = vec.get("color", DEFAULT_HIGHLIGHT)
            arr = Arrow(ORIGIN, RIGHT * vx + UP * vy, buff=0, color=col, stroke_width=5.5)
            grid_group.add(arr)

        if header is not None:
            self.add(header)

        badge_lines = [
            f"A = [[{_format_num(matrix[0][0])}, {_format_num(matrix[0][1])}], "
            f"[{_format_num(matrix[1][0])}, {_format_num(matrix[1][1])}]]"
        ]
        if show_det:
            det = matrix[0][0] * matrix[1][1] - matrix[0][1] * matrix[1][0]
            badge_lines.append(f"det(A) = {_format_num(det)}")
        badge_text = Text("   |   ".join(badge_lines), font_size=22, color=DEFAULT_TEXT)
        _fit_width(badge_text, 0.86)
        badge_bg = Rectangle(
            width=badge_text.width + 0.36,
            height=badge_text.height + 0.24,
            fill_color="#1E293B",
            fill_opacity=0.9,
            stroke_color=DEFAULT_ACCENT,
            stroke_width=2,
        )
        badge = VGroup(badge_bg, badge_text)
        badge.to_edge(DOWN, buff=0.4)

        intro_t = min(0.8, duration * 0.2)
        warp_t = min(2.4, duration * 0.5)
        hold_t = max(0.4, duration - intro_t - warp_t)

        self.play(Create(plane, run_time=intro_t), FadeIn(badge, run_time=intro_t))
        if len(grid_group) > 1:
            self.play(*[Create(m, run_time=0.45) for m in grid_group[1:]])
        self.play(ApplyMatrix(matrix, grid_group), run_time=warp_t)
        self.wait(hold_t)
