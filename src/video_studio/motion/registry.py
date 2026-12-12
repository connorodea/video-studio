"""Registry of pluggable motion engines with lazy imports."""

from __future__ import annotations

import importlib

from video_studio.motion.base import MotionEngine

# One engine per line, with a trailing comma, so parallel branches add their own line and merge cleanly.
# fmt: off
ENGINES: dict[str, str] = {
    "pixel": "video_studio.motion.engines.pixel:Engine",
}
# fmt: on


def get_engine(name: str) -> MotionEngine:
    """Lazily import and instantiate a registered motion engine by name."""
    target = ENGINES.get(name)
    if target is None:
        known = ", ".join(sorted(ENGINES)) or "(none)"
        raise KeyError(f"unknown motion engine {name!r}; available: {known}")
    module_name, _, attr_name = target.partition(":")
    module = importlib.import_module(module_name)
    cls = getattr(module, attr_name)
    return cls()
