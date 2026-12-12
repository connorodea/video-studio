"""Motion engines: pluggable renderers that turn a declarative spec into a video file.

Engines never execute caller-supplied code. A spec picks a built-in template and fills its parameters; the
engine validates every parameter before it renders.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol


class MotionSpecError(ValueError):
    """The spec is invalid. `errors` lists JSON-pointer paths with messages."""

    def __init__(self, errors: list[dict[str, str]]):
        super().__init__("; ".join(f"{e['path']}: {e['message']}" for e in errors))
        self.errors = errors


@dataclass(frozen=True)
class MotionResult:
    path: Path
    duration_s: float
    width: int
    height: int
    fps: float
    meta: dict[str, Any] = field(default_factory=dict)


class MotionEngine(Protocol):
    name: str
    summary: str
    license: str  # SPDX id of the upstream project the engine builds on

    def available(self) -> tuple[bool, str]:
        """(True, "") when the engine's dependencies are installed, else (False, how to install)."""

    def templates(self) -> list[dict[str, Any]]:
        """Each template: {"id", "summary", "params": JSON Schema}."""

    def validate(self, spec: dict[str, Any]) -> None:
        """Raise MotionSpecError on any invalid field."""

    def render(self, spec: dict[str, Any], out: Path) -> MotionResult:
        """Render to `out` (MP4 unless the spec says otherwise). Deterministic for the same spec."""
