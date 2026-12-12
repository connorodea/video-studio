"""Registry of pluggable motion engines.

Each entry maps an engine name to ``module:Class`` so optional heavy dependencies stay lazy until an engine is
requested.
"""

from __future__ import annotations

import importlib

from video_studio.motion.base import MotionEngine

# One engine per line, with a trailing comma, so parallel branches union cleanly.
# fmt: off
ENGINES: dict[str, str] = {
    "manim": "video_studio.motion.engines.manim:Engine",
}
# fmt: on


def get_engine(name: str) -> MotionEngine:
    """Lazily import and instantiate the motion engine registered under ``name``."""
    target = ENGINES.get(name)
    if target is None:
        known = ", ".join(sorted(ENGINES)) or "(none)"
        raise KeyError(f"unknown motion engine {name!r}; available: {known}")
    module_path, _, attr = target.partition(":")
    if not module_path or not attr:
        raise ValueError(f"invalid motion engine target for {name!r}: {target!r}")
    module = importlib.import_module(module_path)
    engine_cls = getattr(module, attr)
    return engine_cls()
