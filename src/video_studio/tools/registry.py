"""Lazy registry of media tools."""

from __future__ import annotations

import importlib

from video_studio.tools.base import Tool

TOOLS: dict[str, str] = {
    "video-upscale": "video_studio.tools.enhance:VideoUpscaleTool",
    "frame-interpolate": "video_studio.tools.enhance:FrameInterpolateTool",
    "depth-map": "video_studio.tools.enhance:DepthMapTool",
    "pose-map": "video_studio.tools.enhance:PoseMapTool",
    "noise-remove": "video_studio.tools.enhance:NoiseRemoveTool",
}


def get_tool(name: str) -> Tool:
    """Import and instantiate the registered tool named `name`."""
    spec = TOOLS.get(name)
    if spec is None:
        raise KeyError(f"unknown tool: {name}")
    module_name, _, attr = spec.partition(":")
    module = importlib.import_module(module_name)
    cls = getattr(module, attr)
    return cls()
