"""Lazy registry of media tools. Each lane adds only its own entries to TOOLS."""

from __future__ import annotations

import importlib

from video_studio.tools.base import Tool

TOOLS: dict[str, str] = {
    "stem-split": "video_studio.tools.audio_ai:StemSplitTool",
    "vocal-remove": "video_studio.tools.audio_ai:VocalRemoveTool",
    "transcribe": "video_studio.tools.audio_ai:TranscribeTool",
    "tts": "video_studio.tools.audio_ai:TTSTool",
    "voice-convert": "video_studio.tools.audio_ai:VoiceConvertTool",
    "sfx-generate": "video_studio.tools.audio_ai:SfxGenerateTool",
}


def get_tool(name: str) -> Tool:
    """Resolve and instantiate a registered tool lazily by kebab-case name."""
    target = TOOLS.get(name)
    if target is None:
        raise KeyError(f"unknown tool: {name!r}")
    module_name, _, attr = target.partition(":")
    if not module_name or not attr:
        raise ValueError(f"invalid tool registry entry for {name!r}: {target!r}")
    module = importlib.import_module(module_name)
    cls = getattr(module, attr)
    return cls()
