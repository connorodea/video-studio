"""Manim Community motion engine: 3Blue1Brown-style parameterized mathematical explainers.

Upstream: ManimCommunity/manim (MIT License) + SymPy (BSD-3-Clause).

Security model:
- Caller-supplied code is NEVER executed. No ``eval()``, ``exec()``, ``sympy.sympify()``, or ``parse_expr()``.
- Callers choose one of 6 built-in parameterized templates and supply declarative JSON data.
- ``graph_plot`` expressions ``y = f(x)`` are parsed through a strict Python AST allowlist (constants, ``x``,
  ``pi``/``e``/``tau``, ``+ - * / ^ **``, and whitelisted math functions only), with AST node/depth/exponent caps.
- ``equation_reveal`` LaTeX strings are checked against a denylist of dangerous TeX primitives and rendered in a
  hardened subprocess with shell-escape disabled.
"""

from __future__ import annotations

import ast
import importlib
import importlib.util
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from video_studio.motion.base import MotionResult, MotionSpecError

RESOLUTIONS: dict[str, tuple[int, int]] = {
    "1080x1920": (1080, 1920),
    "1920x1080": (1920, 1080),
}
DEFAULT_RESOLUTION = "1080x1920"
DEFAULT_FPS = 30
DEFAULT_BG = "#0F172A"
DEFAULT_ACCENT = "#58C4DD"
DEFAULT_HIGHLIGHT = "#FACC15"
DEFAULT_TEXT = "#F8FAFC"
DEFAULT_AXES = "#94A3B8"
DEFAULT_RENDER_TIMEOUT_S = 300.0

_HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")

# Safe expression parser constants
MAX_EXPR_LENGTH = 200
MAX_AST_NODES = 64
MAX_AST_DEPTH = 16
MAX_CONST_EXPONENT = 20.0
MAX_RUNTIME_EXPONENT = 100.0
MAX_CONST_ABS = 1e9

ALLOWED_VARS: frozenset[str] = frozenset({"x"})
ALLOWED_CONSTANTS: dict[str, float] = {
    "pi": math.pi,
    "e": math.e,
    "tau": math.tau,
}
ALLOWED_FUNCS: dict[str, tuple[int, int]] = {
    # name -> (min_args, max_args)
    "sin": (1, 1),
    "cos": (1, 1),
    "tan": (1, 1),
    "asin": (1, 1),
    "acos": (1, 1),
    "atan": (1, 1),
    "sinh": (1, 1),
    "cosh": (1, 1),
    "tanh": (1, 1),
    "exp": (1, 1),
    "log": (1, 2),
    "ln": (1, 1),
    "log10": (1, 1),
    "log2": (1, 1),
    "sqrt": (1, 1),
    "abs": (1, 1),
    "cbrt": (1, 1),
    "floor": (1, 1),
    "ceil": (1, 1),
}

_EXPR_ALLOWED_CHARS_RE = re.compile(r"^[0-9A-Za-z_+\-*/^().,\s]+$")

_FORBIDDEN_TEX_RE = re.compile(
    r"\\(?:write|input|include|openin|openout|read|immediate|special|catcode|csname|"
    r"def|edef|gdef|xdef|let|futurelet|expandafter|usepackage|documentclass|RequirePackage|"
    r"directlua|shellescape|pdfshellescape|verbatiminput|lstinputlisting|newwrite|newread|"
    r"closein|closeout|loop|repeat|while|import|subimport|includegraphics|pdffiledump|file)(?![A-Za-z])"
    r"|\\\^\^",
    re.IGNORECASE,
)

TEMPLATE_TO_SCENE: dict[str, str] = {
    "equation_reveal": "EquationRevealScene",
    "graph_plot": "GraphPlotScene",
    "number_line": "NumberLineScene",
    "bar_race": "BarRaceScene",
    "vector_transform": "VectorTransformScene",
    "title_card": "TitleCardScene",
}

_COMMON_PARAMS_SCHEMA: dict[str, Any] = {
    "resolution": {
        "type": "string",
        "enum": list(RESOLUTIONS),
        "default": DEFAULT_RESOLUTION,
        "description": "Output video dimensions: 1080x1920 (9:16 vertical) or 1920x1080 (16:9 horizontal).",
    },
    "fps": {
        "type": "integer",
        "minimum": 24,
        "maximum": 60,
        "default": DEFAULT_FPS,
    },
    "background_color": {
        "type": "string",
        "pattern": "^#[0-9A-Fa-f]{6}$",
        "default": DEFAULT_BG,
    },
}


class SafeExpressionError(ValueError):
    """Raised when a mathematical expression fails whitelist validation."""


@dataclass(frozen=True)
class SafeExpression:
    """A validated mathematical expression ``f(x)`` safe to evaluate without ``eval()``."""

    raw: str
    normalized: str
    tree: ast.Expression

    def evaluate(self, x: float) -> float:
        """Evaluate ``f(x)`` directly from the validated AST using Python ``math``."""
        return _eval_ast_node(self.tree.body, float(x))

    def to_sympy(self) -> Any:
        """Build a ``sympy.Expr`` directly from the validated AST (never uses ``sympify``/``eval``)."""
        import sympy

        return _ast_to_sympy(self.tree.body, sympy)

    def to_latex(self) -> str:
        """Render a clean LaTeX string (via SymPy if installed, else normalized text)."""
        if importlib.util.find_spec("sympy") is not None:
            import sympy

            return str(sympy.latex(self.to_sympy()))
        return self.raw


def _check_ast_node(node: ast.AST, depth: int, counter: list[int]) -> None:
    counter[0] += 1
    if counter[0] > MAX_AST_NODES:
        raise SafeExpressionError(f"expression is too complex (max {MAX_AST_NODES} nodes)")
    if depth > MAX_AST_DEPTH:
        raise SafeExpressionError(f"expression nesting is too deep (max depth {MAX_AST_DEPTH})")

    if isinstance(node, ast.Expression):
        _check_ast_node(node.body, depth + 1, counter)
        return

    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
            raise SafeExpressionError("only finite numeric constants are allowed")
        if not math.isfinite(node.value) or abs(node.value) > MAX_CONST_ABS:
            raise SafeExpressionError(f"numeric constant out of bounds (max |v| <= {MAX_CONST_ABS:g})")
        return

    if isinstance(node, ast.Name):
        if not isinstance(node.ctx, ast.Load):
            raise SafeExpressionError("invalid identifier context")
        if node.id not in ALLOWED_VARS and node.id not in ALLOWED_CONSTANTS:
            raise SafeExpressionError(f"disallowed identifier {node.id!r}")
        return

    if isinstance(node, ast.UnaryOp):
        if not isinstance(node.op, (ast.UAdd, ast.USub)):
            raise SafeExpressionError(f"disallowed unary operator {type(node.op).__name__}")
        _check_ast_node(node.operand, depth + 1, counter)
        return

    if isinstance(node, ast.BinOp):
        if not isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Pow)):
            raise SafeExpressionError(f"disallowed binary operator {type(node.op).__name__}")
        if isinstance(node.op, ast.Pow):
            # Guard against huge constant powers such as 9**9**9.
            if isinstance(node.right, ast.Constant) and isinstance(node.right.value, (int, float)):
                if abs(node.right.value) > MAX_CONST_EXPONENT:
                    raise SafeExpressionError(f"exponent exceeds maximum allowed magnitude ({MAX_CONST_EXPONENT:g})")
            if isinstance(node.right, ast.BinOp) and isinstance(node.right.op, ast.Pow):
                raise SafeExpressionError("nested exponentiation towers are not allowed")
        _check_ast_node(node.left, depth + 1, counter)
        _check_ast_node(node.right, depth + 1, counter)
        return

    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name) or node.func.id not in ALLOWED_FUNCS:
            func_name = node.func.id if isinstance(node.func, ast.Name) else type(node.func).__name__
            raise SafeExpressionError(f"disallowed function call {func_name!r}")
        if node.keywords:
            raise SafeExpressionError("keyword arguments are not allowed in expressions")
        min_args, max_args = ALLOWED_FUNCS[node.func.id]
        if not (min_args <= len(node.args) <= max_args):
            raise SafeExpressionError(f"function {node.func.id!r} expects {min_args}..{max_args} argument(s)")
        for arg in node.args:
            _check_ast_node(arg, depth + 1, counter)
        return

    raise SafeExpressionError(f"disallowed expression syntax ({type(node).__name__})")


def _eval_math_func(name: str, args: list[float]) -> float:
    a = args[0]
    if name == "sin":
        return math.sin(a)
    if name == "cos":
        return math.cos(a)
    if name == "tan":
        return math.tan(a)
    if name == "asin":
        return math.asin(a)
    if name == "acos":
        return math.acos(a)
    if name == "atan":
        return math.atan(a)
    if name == "sinh":
        return math.sinh(a)
    if name == "cosh":
        return math.cosh(a)
    if name == "tanh":
        return math.tanh(a)
    if name == "exp":
        if a > 700:
            return float("inf")
        return math.exp(a)
    if name in ("log", "ln"):
        if len(args) == 2:
            return math.log(a, args[1])
        return math.log(a)
    if name == "log10":
        return math.log10(a)
    if name == "log2":
        return math.log2(a)
    if name == "sqrt":
        return math.sqrt(a)
    if name == "abs":
        return abs(a)
    if name == "cbrt":
        return math.cbrt(a)
    if name == "floor":
        return float(math.floor(a))
    if name == "ceil":
        return float(math.ceil(a))
    raise SafeExpressionError(f"unknown function {name!r}")


def _eval_ast_node(node: ast.AST, x: float) -> float:
    if isinstance(node, ast.Constant):
        return float(node.value)
    if isinstance(node, ast.Name):
        if node.id == "x":
            return x
        return ALLOWED_CONSTANTS[node.id]
    if isinstance(node, ast.UnaryOp):
        val = _eval_ast_node(node.operand, x)
        return val if isinstance(node.op, ast.UAdd) else -val
    if isinstance(node, ast.BinOp):
        left = _eval_ast_node(node.left, x)
        right = _eval_ast_node(node.right, x)
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            return left * right
        if isinstance(node.op, ast.Div):
            return left / right
        if isinstance(node.op, ast.Pow):
            if abs(right) > MAX_RUNTIME_EXPONENT:
                return float("nan")
            if left < 0 and not float(right).is_integer():
                return float("nan")
            return math.pow(left, right)
    if isinstance(node, ast.Call):
        assert isinstance(node.func, ast.Name)
        args = [_eval_ast_node(arg, x) for arg in node.args]
        return _eval_math_func(node.func.id, args)
    raise SafeExpressionError(f"cannot evaluate node {type(node).__name__}")


def _ast_to_sympy(node: ast.AST, sympy: Any) -> Any:
    if isinstance(node, ast.Constant):
        return sympy.Integer(node.value) if isinstance(node.value, int) else sympy.Float(node.value)
    if isinstance(node, ast.Name):
        if node.id == "x":
            return sympy.Symbol("x", real=True)
        if node.id == "pi":
            return sympy.pi
        if node.id == "e":
            return sympy.E
        if node.id == "tau":
            return 2 * sympy.pi
    if isinstance(node, ast.UnaryOp):
        val = _ast_to_sympy(node.operand, sympy)
        return val if isinstance(node.op, ast.UAdd) else -val
    if isinstance(node, ast.BinOp):
        left = _ast_to_sympy(node.left, sympy)
        right = _ast_to_sympy(node.right, sympy)
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            return left * right
        if isinstance(node.op, ast.Div):
            return left / right
        if isinstance(node.op, ast.Pow):
            return left**right
    if isinstance(node, ast.Call):
        assert isinstance(node.func, ast.Name)
        name = node.func.id
        args = [_ast_to_sympy(arg, sympy) for arg in node.args]
        mapping = {
            "sin": sympy.sin,
            "cos": sympy.cos,
            "tan": sympy.tan,
            "asin": sympy.asin,
            "acos": sympy.acos,
            "atan": sympy.atan,
            "sinh": sympy.sinh,
            "cosh": sympy.cosh,
            "tanh": sympy.tanh,
            "exp": sympy.exp,
            "log": sympy.log,
            "ln": sympy.log,
            "sqrt": sympy.sqrt,
            "abs": sympy.Abs,
            "cbrt": sympy.cbrt,
            "floor": sympy.floor,
            "ceil": sympy.ceiling,
        }
        if name == "log10":
            return sympy.log(args[0], 10)
        if name == "log2":
            return sympy.log(args[0], 2)
        return mapping[name](*args)
    raise SafeExpressionError(f"cannot convert node {type(node).__name__} to SymPy")


def parse_safe_expression(expr: str, *, verify_sympy: bool = True) -> SafeExpression:
    """Parse ``y = f(x)`` using a strict AST whitelist (no ``eval``, no ``sympify``, no code injection)."""
    if not isinstance(expr, str):
        raise SafeExpressionError("expression must be a string")
    raw = expr.strip()
    if not raw:
        raise SafeExpressionError("expression must not be empty")
    if len(raw) > MAX_EXPR_LENGTH:
        raise SafeExpressionError(f"expression exceeds {MAX_EXPR_LENGTH} characters")
    if "__" in raw:
        raise SafeExpressionError("dunder identifiers are not allowed")
    if not _EXPR_ALLOWED_CHARS_RE.match(raw):
        raise SafeExpressionError("expression contains disallowed characters")

    normalized = raw.replace("^", "**")
    try:
        tree = ast.parse(normalized, mode="eval")
    except SyntaxError as exc:
        raise SafeExpressionError(f"invalid mathematical syntax: {exc.msg}") from exc

    _check_ast_node(tree, depth=0, counter=[0])
    parsed = SafeExpression(raw=raw, normalized=normalized, tree=tree)
    # If SymPy is installed, verify symbolic construction too (using our AST builder, never eval/sympify).
    if verify_sympy and importlib.util.find_spec("sympy") is not None:
        parsed.to_sympy()
    return parsed


def validate_safe_latex(text: str, *, max_len: int = 240) -> str | None:
    """Return an error message if ``text`` contains unsafe TeX primitives or broken grouping, else None."""
    if not isinstance(text, str) or not text.strip():
        return "must be a non-empty string"
    if len(text) > max_len:
        return f"exceeds {max_len} characters"
    if any(ord(ch) < 32 and ch not in ("\n", "\t") for ch in text):
        return "contains control characters"
    if _FORBIDDEN_TEX_RE.search(text):
        return "contains disallowed TeX command"
    depth = 0
    escaped = False
    for ch in text:
        if escaped:
            escaped = False
            continue
        if ch == "\\":
            escaped = True
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth < 0:
                return "unbalanced closing brace '}'"
    if depth != 0:
        return "unbalanced opening brace '{'"
    return None


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _check_hex(value: Any, path: str, errors: list[dict[str, str]]) -> None:
    if not isinstance(value, str) or not _HEX_COLOR_RE.match(value):
        errors.append({"path": path, "message": "must be a #RRGGBB hex color"})


def _check_str(value: Any, path: str, errors: list[dict[str, str]], *, max_len: int, allow_empty: bool = False) -> None:
    if not isinstance(value, str):
        errors.append({"path": path, "message": "must be a string"})
        return
    if not allow_empty and not value.strip():
        errors.append({"path": path, "message": "must not be empty"})
    elif len(value) > max_len:
        errors.append({"path": path, "message": f"must be at most {max_len} characters"})


def _check_range(value: Any, path: str, errors: list[dict[str, str]], *, lo: float, hi: float) -> None:
    if not _is_number(value) or not (lo <= value <= hi):
        errors.append({"path": path, "message": f"must be a number between {lo:g} and {hi:g}"})


def _check_axis_range(value: Any, path: str, errors: list[dict[str, str]]) -> tuple[float, float, float] | None:
    if not isinstance(value, list) or len(value) not in (2, 3) or not all(_is_number(v) for v in value):
        errors.append({"path": path, "message": "must be [min, max] or [min, max, step] of finite numbers"})
        return None
    lo, hi = float(value[0]), float(value[1])
    if lo >= hi:
        errors.append({"path": path, "message": "min must be strictly less than max"})
        return None
    if hi - lo > 1000:
        errors.append({"path": path, "message": "axis span must be at most 1000"})
        return None
    step = float(value[2]) if len(value) == 3 else (hi - lo) / 5.0
    if step <= 0 or (hi - lo) / step > 50:
        errors.append({"path": path, "message": "step must be positive with at most 50 ticks"})
        return None
    return (lo, hi, step)


def _check_common_keys(params: dict[str, Any], allowed_keys: set[str], errors: list[dict[str, str]]) -> None:
    for key in sorted(params):
        if key not in allowed_keys:
            errors.append({"path": f"/params/{key}", "message": f"unknown parameter {key!r}"})
    if "resolution" in params:
        if params["resolution"] not in RESOLUTIONS:
            errors.append(
                {
                    "path": "/params/resolution",
                    "message": f"must be one of {', '.join(RESOLUTIONS)}",
                }
            )
    if "fps" in params:
        fps = params["fps"]
        if not _is_int(fps) or not (24 <= fps <= 60):
            errors.append({"path": "/params/fps", "message": "must be an integer between 24 and 60"})
    if "background_color" in params:
        _check_hex(params["background_color"], "/params/background_color", errors)


def _has_latex_toolchain() -> tuple[bool, list[str]]:
    missing: list[str] = []
    if not any(shutil.which(cmd) for cmd in ("latex", "pdflatex", "xelatex")):
        missing.append("latex/pdflatex/xelatex")
    if not shutil.which("dvisvgm"):
        missing.append("dvisvgm")
    return (len(missing) == 0, missing)


def _check_cairo_importable() -> bool:
    try:
        importlib.import_module("cairo")
    except Exception:
        return False
    return True


def _ffprobe_video(path: Path) -> dict[str, Any]:
    """Read width, height, duration_s, fps, codec and audio presence from a rendered MP4 via ffprobe."""
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return {}
    proc = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        return {}
    data = json.loads(proc.stdout)
    streams = data.get("streams") or []
    vstream = next((s for s in streams if s.get("codec_type") == "video"), None)
    astream = next((s for s in streams if s.get("codec_type") == "audio"), None)
    fmt = data.get("format") or {}
    fps = 0.0
    if vstream:
        rate = vstream.get("avg_frame_rate") or vstream.get("r_frame_rate") or "0/1"
        if "/" in rate:
            num, _, den = rate.partition("/")
            if float(den) > 0:
                fps = float(num) / float(den)
        else:
            fps = float(rate)
    duration_s = float(fmt.get("duration") or (vstream.get("duration") if vstream else 0.0) or 0.0)
    return {
        "width": int(vstream["width"]) if vstream and vstream.get("width") else 0,
        "height": int(vstream["height"]) if vstream and vstream.get("height") else 0,
        "duration_s": round(duration_s, 3),
        "fps": round(fps, 3),
        "codec": vstream.get("codec_name") if vstream else None,
        "pix_fmt": vstream.get("pix_fmt") if vstream else None,
        "has_audio": astream is not None,
        "size_bytes": path.stat().st_size if path.exists() else 0,
    }


def _templates_catalog() -> list[dict[str, Any]]:
    return [
        {
            "id": "equation_reveal",
            "summary": "Step-by-step animated equation derivation or reveal (3Blue1Brown style).",
            "params": {
                "type": "object",
                "additionalProperties": False,
                "required": ["steps"],
                "properties": {
                    **_COMMON_PARAMS_SCHEMA,
                    "title": {"type": "string", "maxLength": 120},
                    "steps": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 8,
                        "items": {"type": "string", "minLength": 1, "maxLength": 240},
                    },
                    "highlight_index": {"type": "integer", "minimum": 0},
                    "accent_color": {"type": "string", "pattern": "^#[0-9A-Fa-f]{6}$", "default": DEFAULT_ACCENT},
                    "highlight_color": {
                        "type": "string",
                        "pattern": "^#[0-9A-Fa-f]{6}$",
                        "default": DEFAULT_HIGHLIGHT,
                    },
                    "text_color": {"type": "string", "pattern": "^#[0-9A-Fa-f]{6}$", "default": DEFAULT_TEXT},
                    "step_duration_s": {"type": "number", "minimum": 0.4, "maximum": 5.0, "default": 1.2},
                    "hold_s": {"type": "number", "minimum": 0.2, "maximum": 10.0, "default": 1.0},
                },
            },
        },
        {
            "id": "graph_plot",
            "summary": "Animated 2D Cartesian plot of y = f(x) from a safe mathematical expression.",
            "params": {
                "type": "object",
                "additionalProperties": False,
                "required": ["expression"],
                "properties": {
                    **_COMMON_PARAMS_SCHEMA,
                    "expression": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": MAX_EXPR_LENGTH,
                        "description": "Safe math expression in x (e.g. 'sin(x) * exp(-0.2*x)', 'x^2 - 1').",
                    },
                    "x_range": {
                        "type": "array",
                        "minItems": 2,
                        "maxItems": 3,
                        "items": {"type": "number"},
                        "default": [-5, 5, 1],
                    },
                    "y_range": {
                        "type": "array",
                        "minItems": 2,
                        "maxItems": 3,
                        "items": {"type": "number"},
                        "default": [-3, 3, 1],
                    },
                    "title": {"type": "string", "maxLength": 120},
                    "x_label": {"type": "string", "maxLength": 40, "default": "x"},
                    "y_label": {"type": "string", "maxLength": 40, "default": "y"},
                    "show_area": {"type": "boolean", "default": False},
                    "line_color": {"type": "string", "pattern": "^#[0-9A-Fa-f]{6}$", "default": DEFAULT_ACCENT},
                    "axes_color": {"type": "string", "pattern": "^#[0-9A-Fa-f]{6}$", "default": DEFAULT_AXES},
                    "duration_s": {"type": "number", "minimum": 1.0, "maximum": 30.0, "default": 5.0},
                },
            },
        },
        {
            "id": "number_line",
            "summary": "Animated number line with highlighted points, jumps, and intervals.",
            "params": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    **_COMMON_PARAMS_SCHEMA,
                    "title": {"type": "string", "maxLength": 120},
                    "min_value": {"type": "number", "default": -5},
                    "max_value": {"type": "number", "default": 5},
                    "step": {"type": "number", "exclusiveMinimum": 0, "default": 1},
                    "points": {
                        "type": "array",
                        "maxItems": 12,
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["value"],
                            "properties": {
                                "value": {"type": "number"},
                                "label": {"type": "string", "maxLength": 30},
                                "color": {"type": "string", "pattern": "^#[0-9A-Fa-f]{6}$"},
                            },
                        },
                    },
                    "jumps": {
                        "type": "array",
                        "maxItems": 8,
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["from", "to"],
                            "properties": {
                                "from": {"type": "number"},
                                "to": {"type": "number"},
                                "label": {"type": "string", "maxLength": 30},
                                "color": {"type": "string", "pattern": "^#[0-9A-Fa-f]{6}$"},
                            },
                        },
                    },
                    "highlight_range": {
                        "type": "array",
                        "minItems": 2,
                        "maxItems": 2,
                        "items": {"type": "number"},
                    },
                    "accent_color": {"type": "string", "pattern": "^#[0-9A-Fa-f]{6}$", "default": DEFAULT_ACCENT},
                    "duration_s": {"type": "number", "minimum": 1.0, "maximum": 30.0, "default": 5.0},
                },
            },
        },
        {
            "id": "bar_race",
            "summary": "Animated racing horizontal bar chart across ordered frames.",
            "params": {
                "type": "object",
                "additionalProperties": False,
                "required": ["frames"],
                "properties": {
                    **_COMMON_PARAMS_SCHEMA,
                    "title": {"type": "string", "maxLength": 120},
                    "unit": {"type": "string", "maxLength": 24, "default": ""},
                    "frames": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 30,
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["label", "bars"],
                            "properties": {
                                "label": {"type": "string", "minLength": 1, "maxLength": 40},
                                "bars": {
                                    "type": "array",
                                    "minItems": 1,
                                    "maxItems": 12,
                                    "items": {
                                        "type": "object",
                                        "additionalProperties": False,
                                        "required": ["name", "value"],
                                        "properties": {
                                            "name": {"type": "string", "minLength": 1, "maxLength": 40},
                                            "value": {"type": "number", "minimum": 0},
                                            "color": {"type": "string", "pattern": "^#[0-9A-Fa-f]{6}$"},
                                        },
                                    },
                                },
                            },
                        },
                    },
                    "top_n": {"type": "integer", "minimum": 1, "maximum": 12, "default": 6},
                    "frame_duration_s": {"type": "number", "minimum": 0.3, "maximum": 5.0, "default": 1.2},
                },
            },
        },
        {
            "id": "vector_transform",
            "summary": "2D linear transformation visualizing a 2x2 matrix warping the plane and vectors.",
            "params": {
                "type": "object",
                "additionalProperties": False,
                "required": ["matrix"],
                "properties": {
                    **_COMMON_PARAMS_SCHEMA,
                    "title": {"type": "string", "maxLength": 120},
                    "matrix": {
                        "type": "array",
                        "minItems": 2,
                        "maxItems": 2,
                        "items": {
                            "type": "array",
                            "minItems": 2,
                            "maxItems": 2,
                            "items": {"type": "number", "minimum": -10, "maximum": 10},
                        },
                    },
                    "vectors": {
                        "type": "array",
                        "maxItems": 6,
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["coords"],
                            "properties": {
                                "coords": {
                                    "type": "array",
                                    "minItems": 2,
                                    "maxItems": 2,
                                    "items": {"type": "number", "minimum": -10, "maximum": 10},
                                },
                                "label": {"type": "string", "maxLength": 30},
                                "color": {"type": "string", "pattern": "^#[0-9A-Fa-f]{6}$"},
                            },
                        },
                    },
                    "show_basis": {"type": "boolean", "default": True},
                    "show_determinant": {"type": "boolean", "default": True},
                    "duration_s": {"type": "number", "minimum": 1.5, "maximum": 30.0, "default": 5.0},
                },
            },
        },
        {
            "id": "title_card",
            "summary": "3Blue1Brown-style animated title card with underline accent, subtitle, and kicker.",
            "params": {
                "type": "object",
                "additionalProperties": False,
                "required": ["title"],
                "properties": {
                    **_COMMON_PARAMS_SCHEMA,
                    "title": {"type": "string", "minLength": 1, "maxLength": 140},
                    "subtitle": {"type": "string", "maxLength": 240, "default": ""},
                    "kicker": {"type": "string", "maxLength": 60, "default": ""},
                    "accent_color": {"type": "string", "pattern": "^#[0-9A-Fa-f]{6}$", "default": DEFAULT_ACCENT},
                    "text_color": {"type": "string", "pattern": "^#[0-9A-Fa-f]{6}$", "default": DEFAULT_TEXT},
                    "duration_s": {"type": "number", "minimum": 1.0, "maximum": 20.0, "default": 4.0},
                },
            },
        },
    ]


class Engine:
    """Manim Community motion engine for 3Blue1Brown-style parameterized explainers."""

    name: str = "manim"
    summary: str = "3Blue1Brown-style mathematical & data explainer animations (Manim Community)"
    license: str = "MIT"

    def available(self) -> tuple[bool, str]:
        """Check manim + sympy import, pycairo, ffmpeg, and LaTeX toolchain."""
        problems: list[str] = []
        if importlib.util.find_spec("manim") is None or importlib.util.find_spec("sympy") is None:
            problems.append("manim/sympy Python extra missing — install with: uv sync --extra manim")
        if not _check_cairo_importable():
            problems.append(
                "cairo (pycairo/libcairo) unavailable — install system cairo "
                "(macOS: brew install cairo pango pkg-config; Debian/Ubuntu: apt-get install libcairo2-dev "
                "libpango1.0-dev pkg-config) then uv sync --extra manim"
            )
        if not shutil.which("ffmpeg"):
            problems.append(
                "ffmpeg not found on PATH — install with: brew install ffmpeg (macOS) or apt-get install ffmpeg"
            )
        has_latex, missing_tex = _has_latex_toolchain()
        if not has_latex:
            problems.append(
                f"LaTeX toolchain missing ({', '.join(missing_tex)}) — install with: "
                "brew install --cask basictex (macOS) or apt-get install texlive texlive-latex-extra dvisvgm (Linux)"
            )
        if problems:
            return (False, "; ".join(problems))
        return (True, "")

    def _core_runtime_ready(self) -> tuple[bool, str]:
        """Check minimum dependencies required to invoke headless Manim (manim, sympy, cairo, ffmpeg)."""
        problems: list[str] = []
        if importlib.util.find_spec("manim") is None or importlib.util.find_spec("sympy") is None:
            problems.append("install optional extra: uv sync --extra manim")
        if not _check_cairo_importable():
            problems.append("install cairo/pycairo (brew install cairo pango pkg-config && uv sync --extra manim)")
        if not shutil.which("ffmpeg"):
            problems.append("install ffmpeg")
        if problems:
            return (False, "; ".join(problems))
        return (True, "")

    def templates(self) -> list[dict[str, Any]]:
        return _templates_catalog()

    def _normalize_spec(self, spec: dict[str, Any]) -> tuple[str, dict[str, Any], list[dict[str, str]]]:
        errors: list[dict[str, str]] = []
        if not isinstance(spec, dict):
            return "", {}, [{"path": "/", "message": "spec must be a JSON object"}]

        allowed_top = {"template", "params", "resolution", "fps", "background_color"}
        for key in sorted(spec):
            if key not in allowed_top:
                errors.append({"path": f"/{key}", "message": f"unknown top-level field {key!r}"})

        template = spec.get("template")
        if not isinstance(template, str) or template not in TEMPLATE_TO_SCENE:
            known = ", ".join(TEMPLATE_TO_SCENE)
            errors.append({"path": "/template", "message": f"must be one of: {known}"})
            return "", {}, errors

        raw_params = spec.get("params", {})
        if not isinstance(raw_params, dict):
            errors.append({"path": "/params", "message": "must be a JSON object"})
            return template, {}, errors

        params = dict(raw_params)
        for shared_key in ("resolution", "fps", "background_color"):
            if shared_key in spec and shared_key not in params:
                params[shared_key] = spec[shared_key]
            elif shared_key in spec and shared_key in raw_params and spec[shared_key] != raw_params[shared_key]:
                errors.append(
                    {
                        "path": f"/{shared_key}",
                        "message": f"conflicts with /params/{shared_key}",
                    }
                )
        return template, params, errors

    def validate(self, spec: dict[str, Any]) -> None:
        template, params, errors = self._normalize_spec(spec)
        if not template:
            raise MotionSpecError(errors)

        common_keys = {"resolution", "fps", "background_color"}

        if template == "equation_reveal":
            allowed = common_keys | {
                "title",
                "steps",
                "highlight_index",
                "accent_color",
                "highlight_color",
                "text_color",
                "step_duration_s",
                "hold_s",
            }
            _check_common_keys(params, allowed, errors)
            if "title" in params:
                _check_str(params["title"], "/params/title", errors, max_len=120, allow_empty=True)
            steps = params.get("steps")
            if not isinstance(steps, list) or not (1 <= len(steps) <= 8):
                errors.append({"path": "/params/steps", "message": "must be a list of 1 to 8 equation strings"})
            else:
                for idx, step in enumerate(steps):
                    problem = validate_safe_latex(step, max_len=240)
                    if problem:
                        errors.append({"path": f"/params/steps/{idx}", "message": problem})
                if "highlight_index" in params:
                    hi = params["highlight_index"]
                    if not _is_int(hi) or not (0 <= hi < len(steps)):
                        errors.append(
                            {
                                "path": "/params/highlight_index",
                                "message": f"must be an integer between 0 and {len(steps) - 1}",
                            }
                        )
            for ckey in ("accent_color", "highlight_color", "text_color"):
                if ckey in params:
                    _check_hex(params[ckey], f"/params/{ckey}", errors)
            if "step_duration_s" in params:
                _check_range(params["step_duration_s"], "/params/step_duration_s", errors, lo=0.4, hi=5.0)
            if "hold_s" in params:
                _check_range(params["hold_s"], "/params/hold_s", errors, lo=0.2, hi=10.0)

        elif template == "graph_plot":
            allowed = common_keys | {
                "expression",
                "x_range",
                "y_range",
                "title",
                "x_label",
                "y_label",
                "show_area",
                "line_color",
                "axes_color",
                "duration_s",
            }
            _check_common_keys(params, allowed, errors)
            expr = params.get("expression")
            try:
                parse_safe_expression(expr)
            except SafeExpressionError as exc:
                errors.append({"path": "/params/expression", "message": str(exc)})
            if "x_range" in params:
                _check_axis_range(params["x_range"], "/params/x_range", errors)
            if "y_range" in params:
                _check_axis_range(params["y_range"], "/params/y_range", errors)
            if "title" in params:
                _check_str(params["title"], "/params/title", errors, max_len=120, allow_empty=True)
            for lkey in ("x_label", "y_label"):
                if lkey in params:
                    _check_str(params[lkey], f"/params/{lkey}", errors, max_len=40, allow_empty=True)
            if "show_area" in params and not isinstance(params["show_area"], bool):
                errors.append({"path": "/params/show_area", "message": "must be a boolean"})
            for ckey in ("line_color", "axes_color"):
                if ckey in params:
                    _check_hex(params[ckey], f"/params/{ckey}", errors)
            if "duration_s" in params:
                _check_range(params["duration_s"], "/params/duration_s", errors, lo=1.0, hi=30.0)

        elif template == "number_line":
            allowed = common_keys | {
                "title",
                "min_value",
                "max_value",
                "step",
                "points",
                "jumps",
                "highlight_range",
                "accent_color",
                "duration_s",
            }
            _check_common_keys(params, allowed, errors)
            if "title" in params:
                _check_str(params["title"], "/params/title", errors, max_len=120, allow_empty=True)
            lo = params.get("min_value", -5)
            hi = params.get("max_value", 5)
            step = params.get("step", 1)
            bounds_ok = True
            if not _is_number(lo) or abs(lo) > 1e6:
                errors.append({"path": "/params/min_value", "message": "must be a finite number in [-1e6, 1e6]"})
                bounds_ok = False
            if not _is_number(hi) or abs(hi) > 1e6:
                errors.append({"path": "/params/max_value", "message": "must be a finite number in [-1e6, 1e6]"})
                bounds_ok = False
            if bounds_ok and lo >= hi:
                errors.append({"path": "/params/max_value", "message": "max_value must be greater than min_value"})
                bounds_ok = False
            if not _is_number(step) or step <= 0:
                errors.append({"path": "/params/step", "message": "must be a positive number"})
            elif bounds_ok and (hi - lo) / step > 40:
                errors.append({"path": "/params/step", "message": "produces more than 40 ticks"})

            if "points" in params:
                points = params["points"]
                if not isinstance(points, list) or len(points) > 12:
                    errors.append({"path": "/params/points", "message": "must be a list of at most 12 points"})
                else:
                    for idx, pt in enumerate(points):
                        p = f"/params/points/{idx}"
                        if not isinstance(pt, dict):
                            errors.append({"path": p, "message": "must be an object"})
                            continue
                        for k in sorted(pt):
                            if k not in {"value", "label", "color"}:
                                errors.append({"path": f"{p}/{k}", "message": f"unknown field {k!r}"})
                        val = pt.get("value")
                        if not _is_number(val):
                            errors.append({"path": f"{p}/value", "message": "must be a finite number"})
                        elif bounds_ok and not (lo <= val <= hi):
                            errors.append({"path": f"{p}/value", "message": f"must be within [{lo:g}, {hi:g}]"})
                        if "label" in pt:
                            _check_str(pt["label"], f"{p}/label", errors, max_len=30, allow_empty=True)
                        if "color" in pt:
                            _check_hex(pt["color"], f"{p}/color", errors)

            if "jumps" in params:
                jumps = params["jumps"]
                if not isinstance(jumps, list) or len(jumps) > 8:
                    errors.append({"path": "/params/jumps", "message": "must be a list of at most 8 jumps"})
                else:
                    for idx, jmp in enumerate(jumps):
                        p = f"/params/jumps/{idx}"
                        if not isinstance(jmp, dict):
                            errors.append({"path": p, "message": "must be an object"})
                            continue
                        for k in sorted(jmp):
                            if k not in {"from", "to", "label", "color"}:
                                errors.append({"path": f"{p}/{k}", "message": f"unknown field {k!r}"})
                        for end_key in ("from", "to"):
                            val = jmp.get(end_key)
                            if not _is_number(val):
                                errors.append({"path": f"{p}/{end_key}", "message": "must be a finite number"})
                            elif bounds_ok and not (lo <= val <= hi):
                                errors.append({"path": f"{p}/{end_key}", "message": f"must be within [{lo:g}, {hi:g}]"})
                        if "label" in jmp:
                            _check_str(jmp["label"], f"{p}/label", errors, max_len=30, allow_empty=True)
                        if "color" in jmp:
                            _check_hex(jmp["color"], f"{p}/color", errors)

            if "highlight_range" in params:
                hr = params["highlight_range"]
                if not isinstance(hr, list) or len(hr) != 2 or not all(_is_number(v) for v in hr):
                    errors.append({"path": "/params/highlight_range", "message": "must be [start, end] numbers"})
                elif hr[0] >= hr[1]:
                    errors.append({"path": "/params/highlight_range", "message": "start must be less than end"})
                elif bounds_ok and not (lo <= hr[0] and hr[1] <= hi):
                    errors.append({"path": "/params/highlight_range", "message": f"must lie within [{lo:g}, {hi:g}]"})
            if "accent_color" in params:
                _check_hex(params["accent_color"], "/params/accent_color", errors)
            if "duration_s" in params:
                _check_range(params["duration_s"], "/params/duration_s", errors, lo=1.0, hi=30.0)

        elif template == "bar_race":
            allowed = common_keys | {"title", "unit", "frames", "top_n", "frame_duration_s"}
            _check_common_keys(params, allowed, errors)
            if "title" in params:
                _check_str(params["title"], "/params/title", errors, max_len=120, allow_empty=True)
            if "unit" in params:
                _check_str(params["unit"], "/params/unit", errors, max_len=24, allow_empty=True)
            frames = params.get("frames")
            if not isinstance(frames, list) or not (1 <= len(frames) <= 30):
                errors.append({"path": "/params/frames", "message": "must be a list of 1 to 30 frames"})
            else:
                for fidx, frame in enumerate(frames):
                    fp = f"/params/frames/{fidx}"
                    if not isinstance(frame, dict):
                        errors.append({"path": fp, "message": "must be an object"})
                        continue
                    for k in sorted(frame):
                        if k not in {"label", "bars"}:
                            errors.append({"path": f"{fp}/{k}", "message": f"unknown field {k!r}"})
                    _check_str(frame.get("label"), f"{fp}/label", errors, max_len=40)
                    bars = frame.get("bars")
                    if not isinstance(bars, list) or not (1 <= len(bars) <= 12):
                        errors.append({"path": f"{fp}/bars", "message": "must be a list of 1 to 12 bars"})
                        continue
                    seen_names: set[str] = set()
                    for bidx, bar in enumerate(bars):
                        bp = f"{fp}/bars/{bidx}"
                        if not isinstance(bar, dict):
                            errors.append({"path": bp, "message": "must be an object"})
                            continue
                        for k in sorted(bar):
                            if k not in {"name", "value", "color"}:
                                errors.append({"path": f"{bp}/{k}", "message": f"unknown field {k!r}"})
                        _check_str(bar.get("name"), f"{bp}/name", errors, max_len=40)
                        if isinstance(bar.get("name"), str):
                            if bar["name"] in seen_names:
                                errors.append({"path": f"{bp}/name", "message": "duplicate bar name in frame"})
                            seen_names.add(bar["name"])
                        val = bar.get("value")
                        if not _is_number(val) or val < 0:
                            errors.append({"path": f"{bp}/value", "message": "must be a non-negative finite number"})
                        if "color" in bar:
                            _check_hex(bar["color"], f"{bp}/color", errors)
            if "top_n" in params:
                tn = params["top_n"]
                if not _is_int(tn) or not (1 <= tn <= 12):
                    errors.append({"path": "/params/top_n", "message": "must be an integer between 1 and 12"})
            if "frame_duration_s" in params:
                _check_range(params["frame_duration_s"], "/params/frame_duration_s", errors, lo=0.3, hi=5.0)

        elif template == "vector_transform":
            allowed = common_keys | {"title", "matrix", "vectors", "show_basis", "show_determinant", "duration_s"}
            _check_common_keys(params, allowed, errors)
            if "title" in params:
                _check_str(params["title"], "/params/title", errors, max_len=120, allow_empty=True)
            matrix = params.get("matrix")
            if (
                not isinstance(matrix, list)
                or len(matrix) != 2
                or not all(isinstance(row, list) and len(row) == 2 for row in matrix)
            ):
                errors.append({"path": "/params/matrix", "message": "must be a 2x2 array [[a, b], [c, d]]"})
            else:
                for r in range(2):
                    for c in range(2):
                        if not _is_number(matrix[r][c]) or not (-10 <= matrix[r][c] <= 10):
                            errors.append(
                                {
                                    "path": f"/params/matrix/{r}/{c}",
                                    "message": "must be a finite number between -10 and 10",
                                }
                            )
            if "vectors" in params:
                vecs = params["vectors"]
                if not isinstance(vecs, list) or len(vecs) > 6:
                    errors.append({"path": "/params/vectors", "message": "must be a list of at most 6 vectors"})
                else:
                    for idx, vec in enumerate(vecs):
                        vp = f"/params/vectors/{idx}"
                        if not isinstance(vec, dict):
                            errors.append({"path": vp, "message": "must be an object"})
                            continue
                        for k in sorted(vec):
                            if k not in {"coords", "label", "color"}:
                                errors.append({"path": f"{vp}/{k}", "message": f"unknown field {k!r}"})
                        coords = vec.get("coords")
                        if (
                            not isinstance(coords, list)
                            or len(coords) != 2
                            or not all(_is_number(v) and -10 <= v <= 10 for v in coords)
                        ):
                            errors.append(
                                {"path": f"{vp}/coords", "message": "must be [x, y] with values in [-10, 10]"}
                            )
                        if "label" in vec:
                            _check_str(vec["label"], f"{vp}/label", errors, max_len=30, allow_empty=True)
                        if "color" in vec:
                            _check_hex(vec["color"], f"{vp}/color", errors)
            for bkey in ("show_basis", "show_determinant"):
                if bkey in params and not isinstance(params[bkey], bool):
                    errors.append({"path": f"/params/{bkey}", "message": "must be a boolean"})
            if "duration_s" in params:
                _check_range(params["duration_s"], "/params/duration_s", errors, lo=1.5, hi=30.0)

        elif template == "title_card":
            allowed = common_keys | {"title", "subtitle", "kicker", "accent_color", "text_color", "duration_s"}
            _check_common_keys(params, allowed, errors)
            _check_str(params.get("title"), "/params/title", errors, max_len=140)
            if "subtitle" in params:
                _check_str(params["subtitle"], "/params/subtitle", errors, max_len=240, allow_empty=True)
            if "kicker" in params:
                _check_str(params["kicker"], "/params/kicker", errors, max_len=60, allow_empty=True)
            for ckey in ("accent_color", "text_color"):
                if ckey in params:
                    _check_hex(params[ckey], f"/params/{ckey}", errors)
            if "duration_s" in params:
                _check_range(params["duration_s"], "/params/duration_s", errors, lo=1.0, hi=20.0)

        if errors:
            raise MotionSpecError(errors)

    def render(self, spec: dict[str, Any], out: Path) -> MotionResult:
        """Render a validated spec headless with ``manim -qh`` to ``out``."""
        self.validate(spec)
        ready, reason = self._core_runtime_ready()
        if not ready:
            raise RuntimeError(f"manim engine unavailable: {reason}")

        template, params, _ = self._normalize_spec(spec)
        resolution = params.get("resolution", DEFAULT_RESOLUTION)
        width, height = RESOLUTIONS[resolution]
        fps = int(params.get("fps", DEFAULT_FPS))
        scene_name = TEMPLATE_TO_SCENE[template]
        scenes_file = Path(__file__).resolve().with_name("_manim_scenes.py")

        out = Path(out)
        out.parent.mkdir(parents=True, exist_ok=True)
        has_latex, _ = _has_latex_toolchain()

        payload = {
            "template": template,
            "params": {
                **params,
                "resolution": resolution,
                "width": width,
                "height": height,
                "fps": fps,
                "background_color": params.get("background_color", DEFAULT_BG),
                "has_latex": has_latex,
            },
        }

        with tempfile.TemporaryDirectory(prefix="vs-manim-") as tmp:
            tmp_dir = Path(tmp)
            spec_path = tmp_dir / "spec.json"
            media_dir = tmp_dir / "media"
            spec_path.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")

            env = {
                "PATH": os.environ.get("PATH", ""),
                "HOME": str(tmp_dir),
                "TMPDIR": str(tmp_dir),
                "LANG": os.environ.get("LANG", "C.UTF-8"),
                "MPLBACKEND": "Agg",
                "SDL_VIDEODRIVER": "dummy",
                "PYGAME_HIDE_SUPPORT_PROMPT": "1",
                "shell_escape": "f",
                "openin_any": "p",
                "openout_any": "p",
                "VS_MANIM_SPEC_PATH": str(spec_path),
            }
            if os.environ.get("PYTHONPATH"):
                env["PYTHONPATH"] = os.environ["PYTHONPATH"]
            src_root = str(Path(__file__).resolve().parents[3])
            env["PYTHONPATH"] = f"{src_root}{os.pathsep}{env['PYTHONPATH']}" if env.get("PYTHONPATH") else src_root

            cmd = [
                sys.executable,
                "-m",
                "manim",
                "render",
                "-qh",
                "--disable_caching",
                "--fps",
                str(fps),
                "--resolution",
                f"{width},{height}",
                "--media_dir",
                str(media_dir),
                "--output_file",
                "render.mp4",
                "--format",
                "mp4",
                str(scenes_file),
                scene_name,
            ]
            proc = subprocess.run(
                cmd,
                env=env,
                cwd=str(tmp_dir),
                capture_output=True,
                text=True,
                check=False,
                timeout=DEFAULT_RENDER_TIMEOUT_S,
            )
            if proc.returncode != 0:
                tail = (proc.stderr or proc.stdout or "").strip()[-1200:]
                raise RuntimeError(f"manim render failed (exit {proc.returncode}): {tail}")

            candidates = sorted(p for p in media_dir.rglob("*.mp4") if "partial_movie_files" not in p.parts)
            if not candidates:
                raise RuntimeError("manim completed without producing an MP4 output")

            staging = out.with_suffix(out.suffix + ".part")
            shutil.copyfile(candidates[0], staging)
            os.replace(staging, out)

        probe = _ffprobe_video(out)
        return MotionResult(
            path=out,
            duration_s=float(probe.get("duration_s") or 0.0),
            width=int(probe.get("width") or width),
            height=int(probe.get("height") or height),
            fps=float(probe.get("fps") or fps),
            meta={
                "engine": self.name,
                "template": template,
                "resolution": resolution,
                "latex_used": has_latex and template == "equation_reveal",
                "ffprobe": probe,
            },
        )
