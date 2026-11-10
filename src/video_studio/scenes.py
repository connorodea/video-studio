"""Scene cut detection for uploaded footage (UPS-680).

Uses PySceneDetect (BSD-3-Clause, pinned in pyproject.toml; see docs/P0_LICENSE_AUDIT.md). The library
is imported lazily so the rest of the app does not pay for OpenCV at import time.
"""

from __future__ import annotations

import os
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

_UNREADABLE = "Could not find scenes: this file is empty or not a readable video, so try again with an MP4 or MOV file."


class SceneError(ValueError):
    """Why scenes could not be found, in one plain sentence the user can act on."""


@contextmanager
def _quiet_native_stderr() -> Iterator[None]:
    """Hide OpenCV/FFmpeg chatter on file descriptor 2 while detecting.

    Process-wide while active. Only the CLI calls this, so the user sees one plain sentence instead of codec logs.
    """
    try:
        saved = os.dup(2)
    except OSError:
        yield
        return
    devnull = os.open(os.devnull, os.O_WRONLY)
    try:
        os.dup2(devnull, 2)
        yield
    finally:
        os.dup2(saved, 2)
        os.close(saved)
        os.close(devnull)


def detect_scenes(path: str | Path) -> list[tuple[float, float]]:
    """Return (start_s, end_s) for each scene of the video at `path`, using PySceneDetect's ContentDetector.

    Defaults are the library's own (threshold 27, minimum scene length 15 frames). A video with no cuts is one scene.
    Raises SceneError with a plain sentence if the file is missing, empty, or not a readable video.
    """
    src = Path(path)
    if not src.is_file():
        raise SceneError(f"Could not find scenes: there is no file at {src}, so check the path and try again.")
    if src.stat().st_size == 0:
        raise SceneError(_UNREADABLE)

    from scenedetect import ContentDetector, detect, open_video

    try:
        with _quiet_native_stderr():
            scene_list = detect(str(src), ContentDetector())
            if not scene_list:
                duration = open_video(str(src)).duration.seconds
                if duration <= 0:
                    raise SceneError(_UNREADABLE)
                return [(0.0, float(duration))]
    except SceneError:
        raise
    except Exception as exc:  # PySceneDetect raises VideoOpenFailure and backend errors
        raise SceneError(_UNREADABLE) from exc
    return [(start.seconds, end.seconds) for start, end in scene_list]


def format_scene_lines(scenes: Sequence[tuple[float, float]]) -> list[str]:
    """Plain lines such as 'Scene 1: 0:00 to 0:07' (whole seconds, rounded down)."""
    return [f"Scene {i}: {_clock(start)} to {_clock(end)}" for i, (start, end) in enumerate(scenes, 1)]


def scene_cuts_ms(scenes: Sequence[tuple[float, float]]) -> list[int]:
    """Scene boundaries in milliseconds, sorted and de-duplicated: every scene start plus the final end."""
    if not scenes:
        return []
    points = {round(start * 1000) for start, _ in scenes} | {round(scenes[-1][1] * 1000)}
    return sorted(points)


def _clock(seconds: float) -> str:
    total = int(seconds)
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"
