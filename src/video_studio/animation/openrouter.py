"""Thin OpenRouter client: chat (with tools) and image generation. Stdlib only."""

from __future__ import annotations

import base64
import json
import time
import urllib.error
import urllib.request
from pathlib import Path

from .env import get as env_get

URL = "https://openrouter.ai/api/v1/chat/completions"
DIRECTOR_MODEL = env_get("AU_DIRECTOR_MODEL", "google/gemini-3.8-flash")
IMAGE_MODEL = env_get("AU_IMAGE_MODEL", "google/gemini-3.1-flash-image")


def _key() -> str:
    k = env_get("OPENROUTER_API_KEY")
    if not k:
        raise RuntimeError("OPENROUTER_API_KEY is not set.")
    return k


def post(payload: dict, timeout: int = 300) -> dict:
    req = urllib.request.Request(
        URL,
        data=json.dumps(payload).encode(),
        headers={
            "Authorization": f"Bearer {_key()}",
            "Content-Type": "application/json",
            "X-Title": "AnimationUnlimited",
        },
    )
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            body = e.read().decode()[:500]
            if e.code in (429, 500, 502, 503) and attempt < 3:
                time.sleep(2**attempt * 3)
                continue
            raise RuntimeError(f"OpenRouter {e.code}: {body}") from e
    raise RuntimeError("OpenRouter: retries exhausted")


def chat(messages: list[dict], tools: list[dict] | None = None, model: str | None = None) -> dict:
    payload = {"model": model or DIRECTOR_MODEL, "messages": messages}
    if tools:
        payload["tools"] = tools
    return post(payload)["choices"][0]["message"]


def data_url(path: Path) -> str:
    mime = "image/jpeg" if path.suffix.lower() in (".jpg", ".jpeg") else "image/png"
    return f"data:{mime};base64,{base64.b64encode(path.read_bytes()).decode()}"


def generate_image(prompt: str, out: Path, references: list[Path] = ()) -> Path:
    """Generate one 16:9 image. References keep characters and style consistent."""
    content = [{"type": "text", "text": prompt + "\nAspect ratio 16:9, landscape. No text, letters or watermarks."}]
    content += [{"type": "image_url", "image_url": {"url": data_url(r)}} for r in references]
    for _ in range(3):  # image models sometimes answer with text only
        msg = post(
            {
                "model": IMAGE_MODEL,
                "messages": [{"role": "user", "content": content}],
                "modalities": ["image", "text"],
                "image_config": {"aspect_ratio": "16:9"},
            }
        )["choices"][0]["message"]
        images = msg.get("images") or []
        if images:
            url = images[0]["image_url"]["url"]
            out.write_bytes(base64.b64decode(url.split(",", 1)[1]))
            return out
    raise RuntimeError(f"image model returned no image for: {prompt[:80]}")
