"""Media tool registry mapping kebab-case tool names to lazy `module:Class` targets."""

from __future__ import annotations

import importlib

from video_studio.tools.base import Tool

TOOLS: dict[str, str] = {
    "social-resize": "video_studio.tools.image_basic:SocialResizeTool",
    "checkerboard": "video_studio.tools.image_basic:CheckerboardTool",
    "color-extract": "video_studio.tools.image_basic:ColorExtractTool",
    "coordinate-find": "video_studio.tools.image_basic:CoordinateFindTool",
    "speech-bubble": "video_studio.tools.image_basic:SpeechBubbleTool",
    "image-board": "video_studio.tools.image_basic:ImageBoardTool",
}


def get_tool(name: str) -> Tool:
    if name not in TOOLS:
        raise KeyError(f"unknown tool: {name}")
    module_name, class_name = TOOLS[name].split(":", 1)
    module = importlib.import_module(module_name)
    cls = getattr(module, class_name)
    return cls()
