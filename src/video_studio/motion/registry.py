"""Registry of pluggable motion engines.

Each lane adds only its own line to ENGINES so parallel branches merge cleanly.
"""

from __future__ import annotations

import importlib

from video_studio.motion.base import MotionEngine

# fmt: off
ENGINES: dict[str, str] = {
    "filmstyles": "video_studio.motion.engines.filmstyles:Engine",
}
# fmt: on


def get_engine(name: str) -> MotionEngine:
    """Lazily import and instantiate the named motion engine."""
    if name not in ENGINES:
        known = ", ".join(sorted(ENGINES)) or "(none)"
        raise KeyError(f"unknown motion engine {name!r}; available: {known}")
    module_name, _, attr_name = ENGINES[name].partition(":")
    module = importlib.import_module(module_name)
    cls = getattr(module, attr_name)
    return cls()
