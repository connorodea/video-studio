"""Lazy tool registry: maps kebab-case tool names to `module:Class` specs."""

from __future__ import annotations

import importlib

from video_studio.tools.base import Tool

TOOLS: dict[str, str] = {
    "bg-extend": "video_studio.tools.generative:BgExtendTool",
    "object-remove": "video_studio.tools.generative:ObjectRemoveTool",
    "object-remove-video": "video_studio.tools.generative:ObjectRemoveVideoTool",
    "talking-photo": "video_studio.tools.generative:TalkingPhotoTool",
}


def get_tool(name: str) -> Tool:
    """Resolve and instantiate a registered tool by kebab-case name."""
    spec = TOOLS.get(name)
    if spec is None:
        raise KeyError(f"unknown tool: {name!r}")
    module_name, cls_name = spec.split(":", 1)
    module = importlib.import_module(module_name)
    cls = getattr(module, cls_name)
    return cls()
