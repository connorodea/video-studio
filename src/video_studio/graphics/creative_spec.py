"""Trusted declarative creative adapter to the existing graphics SceneSpec.

No user-provided markup, script, file path or URL crosses this boundary. This
first slice supports text and rectangles; asset/audio binding belongs to the
tenant-scoped job adapter, not this compiler.
"""
from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from video_studio.graphics.scene import (
    MAX_DURATION_S,
    MAX_FPS,
    MAX_HEIGHT,
    MAX_WIDTH,
    SceneSpec,
)

MAX_LAYERS = 64
MAX_KEYFRAMES = 64
MAX_TEXT = 2048
MAX_SPEC_BYTES = 128 * 1024
# Initial internal admission ceiling; not a subscription limit.
MAX_PIXEL_FRAMES = 2_000_000_000

Identifier = Annotated[str, Field(strict=True, pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")]
Color = Annotated[str, Field(strict=True, pattern=r"^#[0-9a-fA-F]{6}([0-9a-fA-F]{2})?$")]
Text = Annotated[str, Field(strict=True, max_length=MAX_TEXT)]
Frame = Annotated[int, Field(strict=True, ge=0)]


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class Keyframe(_StrictModel):
    """Full transform at a layer-relative frame; easing applies to the next segment."""

    frame: Frame
    x: float = Field(default=0, strict=True, ge=-8192, le=8192)
    y: float = Field(default=0, strict=True, ge=-8192, le=8192)
    scale: float = Field(default=1, strict=True, gt=0, le=16)
    rotation: float = Field(default=0, strict=True, ge=-3600, le=3600)
    opacity: float = Field(default=1, strict=True, ge=0, le=1)
    easing: Literal["linear", "hold", "ease_in", "ease_out", "ease_in_out"] = "linear"


class _Layer(_StrictModel):
    id: Identifier
    start_frame: Frame = 0
    end_frame: Frame
    width: int = Field(strict=True, ge=1, le=MAX_WIDTH)
    height: int = Field(strict=True, ge=1, le=MAX_HEIGHT)
    keyframes: tuple[Keyframe, ...] = Field(
        default=(Keyframe(frame=0),), min_length=1, max_length=MAX_KEYFRAMES
    )

    @model_validator(mode="after")
    def _check_timing(self) -> _Layer:
        duration = self.end_frame - self.start_frame
        if duration <= 0:
            raise ValueError("layer interval must be nonempty")
        frames = [key.frame for key in self.keyframes]
        if frames[0] != 0 or frames != sorted(set(frames)) or frames[-1] >= duration:
            raise ValueError("keyframes must start at zero, increase strictly and stay within the layer")
        return self


class RectangleLayer(_Layer):
    kind: Literal["rectangle"]
    color: Color


class TextLayer(_Layer):
    kind: Literal["text"]
    color: Color = "#FFFFFF"
    font_size: int = Field(default=32, strict=True, ge=1, le=512)
    text: Text | None = None
    variable: Identifier | None = None

    @model_validator(mode="after")
    def _check_text(self) -> TextLayer:
        if (self.text is None) == (self.variable is None):
            raise ValueError("set exactly one of text or variable")
        return self


Layer = Annotated[RectangleLayer | TextLayer, Field(discriminator="kind")]


class CreativeSpec(_StrictModel):
    """Authoring contract; SceneSpec remains the existing graphics render input.

    Frames are zero-based. Layer visibility is [start_frame, end_frame).
    Layer order is back-to-front. Static images select a single frame.
    """

    version: Literal["1"] = "1"
    width: int = Field(strict=True, ge=2, le=MAX_WIDTH)
    height: int = Field(strict=True, ge=2, le=MAX_HEIGHT)
    fps: int = Field(default=30, strict=True, ge=1, le=MAX_FPS)
    frame_count: int = Field(strict=True, ge=1, le=int(MAX_DURATION_S * MAX_FPS))
    background: Color = "#000000"
    layers: tuple[Layer, ...] = Field(min_length=1, max_length=MAX_LAYERS)

    @model_validator(mode="after")
    def _check_composition(self) -> CreativeSpec:
        if self.width % 2 or self.height % 2:
            raise ValueError("canvas dimensions must be even")
        if self.frame_count > self.fps * MAX_DURATION_S:
            raise ValueError("composition exceeds maximum duration")
        if self.width * self.height * self.frame_count > MAX_PIXEL_FRAMES:
            raise ValueError("composition exceeds pixel-frame budget")
        if len({layer.id for layer in self.layers}) != len(self.layers):
            raise ValueError("duplicate layer id")
        if any(layer.end_frame > self.frame_count for layer in self.layers):
            raise ValueError("layer ends after composition")
        if len(self.model_dump_json().encode("utf-8")) > MAX_SPEC_BYTES:
            raise ValueError("composition exceeds encoded size budget")
        return self


# Application-owned script. All caller data is read from an inert JSON element,
# assigned through DOM properties, and never passed to HTML or code evaluation.
_DOCUMENT_START = """<!doctype html><html><head><meta charset="utf-8">
<style>
html,body{margin:0;padding:0;overflow:hidden}
#stage{position:relative;overflow:hidden}
.layer{position:absolute;left:0;top:0;transform-origin:0 0;overflow:hidden;
white-space:pre-wrap;overflow-wrap:anywhere;box-sizing:border-box;font-family:sans-serif}
</style></head><body><div id="stage"></div>
<script id="creative-data" type="application/json">"""

_DOCUMENT_END = """
</script><script>
(() => {
  const data = JSON.parse(document.getElementById("creative-data").textContent);
  const stage = document.getElementById("stage");
  stage.style.width = data.width + "px";
  stage.style.height = data.height + "px";
  stage.style.backgroundColor = data.background;
  const nodes = data.layers.map(layer => {
    const node = document.createElement("div");
    node.className = "layer";
    node.style.width = layer.width + "px";
    node.style.height = layer.height + "px";
    if (layer.kind === "rectangle") {
      node.style.backgroundColor = layer.color;
    } else {
      node.style.color = layer.color;
      node.style.fontSize = layer.font_size + "px";
      node.textContent = layer.text;
    }
    stage.appendChild(node);
    return node;
  });

  function ease(kind, t) {
    if (kind === "hold") return 0;
    if (kind === "ease_in") return t * t;
    if (kind === "ease_out") return 1 - (1 - t) * (1 - t);
    if (kind === "ease_in_out") return t < 0.5 ? 2 * t * t : 1 - 2 * (1 - t) * (1 - t);
    return t;
  }

  function state(keys, frame) {
    let index = 0;
    while (index + 1 < keys.length && keys[index + 1].frame <= frame) index += 1;
    const a = keys[index], b = keys[index + 1];
    if (!b) return a;
    const t = ease(a.easing, (frame - a.frame) / (b.frame - a.frame));
    const result = {};
    for (const k of ["x", "y", "scale", "rotation", "opacity"]) {
      result[k] = a[k] + (b[k] - a[k]) * t;
    }
    return result;
  }

  function paint(frame) {
    data.layers.forEach((layer, i) => {
      const node = nodes[i];
      const visible = layer.start_frame <= frame && frame < layer.end_frame;
      node.style.display = visible ? "block" : "none";
      if (!visible) return;
      const s = state(layer.keyframes, frame - layer.start_frame);
      node.style.opacity = String(s.opacity);
      node.style.transform = "translate(" + s.x + "px," + s.y + "px) rotate(" +
        s.rotation + "deg) scale(" + s.scale + ")";
    });
  }

  window.__vsSeek = t => paint(data.still_frame === null ? Math.round(t * data.fps) : data.still_frame);
  window.__vsSeek(0);
})();
</script></body></html>"""


def compile_scene(
    spec: CreativeSpec,
    variables: Mapping[str, str] | None = None,
    *,
    still_frame: int | None = None,
) -> SceneSpec:
    """Bind text variables and emit an existing SceneSpec using trusted markup.

    A selected frame compiles to a one-frame scene. PNG extraction and public
    job orchestration are separate integration steps; this does not write files.
    """
    expected = {
        layer.variable for layer in spec.layers if isinstance(layer, TextLayer) and layer.variable is not None
    }
    supplied = {} if variables is None else dict(variables)
    if set(supplied) != expected:
        raise ValueError("variables must match the declared text slots exactly")
    if any(type(value) is not str or len(value) > MAX_TEXT for value in supplied.values()):
        raise ValueError("each text variable must be a bounded string")
    if still_frame is not None and (type(still_frame) is not int or not 0 <= still_frame < spec.frame_count):
        raise ValueError("still_frame is outside the composition")

    data = spec.model_dump(mode="json")
    for layer in data["layers"]:
        if layer["kind"] == "text":
            variable = layer.pop("variable")
            if variable is not None:
                layer["text"] = supplied[variable]
    data["still_frame"] = still_frame
    # Escape ALL '<' characters, including mixed-case closing script tags.
    encoded = json.dumps(data, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)
    encoded = encoded.replace("<", "\\u003c")
    if len(encoded.encode("utf-8")) > MAX_SPEC_BYTES:
        raise ValueError("bound composition exceeds encoded size budget")

    frame_count = 1 if still_frame is not None else spec.frame_count
    return SceneSpec(
        html=_DOCUMENT_START + encoded + _DOCUMENT_END,
        width=spec.width,
        height=spec.height,
        fps=spec.fps,
        duration_s=frame_count / spec.fps,
    )
