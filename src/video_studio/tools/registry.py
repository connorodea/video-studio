"""Registry of single-purpose media tools (lazy-imported on demand)."""

from __future__ import annotations

from importlib import import_module

from video_studio.tools.base import Tool

TOOLS: dict[str, str] = {
    "bg-remove-image": "video_studio.tools.segment:BgRemoveImageTool",
    "bg-remove-product": "video_studio.tools.segment:BgRemoveProductTool",
    "bg-remove-video": "video_studio.tools.segment:BgRemoveVideoTool",
    "video-mask": "video_studio.tools.segment:VideoMaskTool",
    "text-behind-subject": "video_studio.tools.segment:TextBehindSubjectTool",
}


def get_tool(name: str) -> Tool:
    """Return an instance of the named tool, importing its module lazily."""
    spec = TOOLS.get(name)
    if spec is None:
        raise KeyError(f"unknown tool: {name}")
    module_name, cls_name = spec.split(":", 1)
    module = import_module(module_name)
    cls = getattr(module, cls_name)
    return cls()
