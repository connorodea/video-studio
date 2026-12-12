"""Registry of pluggable motion engines.

Each lane adds a single entry to `ENGINES` so parallel branches merge cleanly.
`get_engine(name)` imports the engine class lazily so optional dependencies are never required at import time.
"""

from __future__ import annotations

import importlib
from typing import Any

from video_studio.motion.base import MotionEngine

# fmt: off
ENGINES: dict[str, str] = {
    "beats": "video_studio.motion.engines.beats:Engine",
}
# fmt: on


def get_engine(name: str) -> MotionEngine:
    """Return an instance of the registered motion engine `name`, importing lazily."""
    target = ENGINES.get(name)
    if target is None:
        raise KeyError(f"unknown motion engine: {name!r}")
    module_name, _, attr = target.partition(":")
    if not module_name or not attr:
        raise ValueError(f"invalid engine target for {name!r}: {target!r}")
    module = importlib.import_module(module_name)
    cls = getattr(module, attr)
    return cls()


def list_engines() -> list[dict[str, Any]]:
    """Return availability metadata for every registered motion engine."""
    rows: list[dict[str, Any]] = []
    for name in sorted(ENGINES):
        try:
            engine = get_engine(name)
            ok, reason = engine.available()
            rows.append(
                {
                    "name": engine.name,
                    "summary": engine.summary,
                    "license": engine.license,
                    "available": bool(ok),
                    "reason": str(reason or ""),
                }
            )
        except Exception as exc:
            rows.append(
                {
                    "name": name,
                    "summary": "",
                    "license": "",
                    "available": False,
                    "reason": str(exc),
                }
            )
    return rows
