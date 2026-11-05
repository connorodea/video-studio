"""Provider layer: the director's chat goes to OpenAI or OpenRouter; images go to images.py (FLUX).

AU_PROVIDER=openai|openrouter picks one; unset means openai when OPENAI_API_KEY is set,
else openrouter. Signatures match openrouter.py so callers only change the module name.
"""
from __future__ import annotations

import base64
import os
from pathlib import Path

import openai

from . import images, openrouter
from .openrouter import data_url  # noqa: F401  (re-exported: same data: URL for both providers)
from .planner.config import PROJECT_ID

OPENAI_DIRECTOR_MODEL = "gpt-6-luna"
OPENAI_IMAGE_MODEL = "gpt-image-2"
IMAGE_SIZE = "1536x1024"

# USD per 1536x1024 image, from third-party tables of OpenAI's list prices (not OpenAI's own
# page, which could not be checked): treat as unverified. Input reference images cost extra.
OPENAI_IMAGE_PRICES = {
    "gpt-image-2": {"low": 0.005, "medium": 0.041, "high": 0.165},
}
OPENROUTER_IMAGE_PRICE = 0.08


def provider() -> str:
    p = os.environ.get("AU_PROVIDER", "").strip().lower()
    if p in ("openai", "openrouter"):
        return p
    if p:
        raise RuntimeError(f"AU_PROVIDER must be 'openai' or 'openrouter', got '{p}'")
    return "openai" if os.environ.get("OPENAI_API_KEY") else "openrouter"


def image_model() -> str:
    return os.environ.get("AU_IMAGE_MODEL") or OPENAI_IMAGE_MODEL


def image_quality() -> str:
    return os.environ.get("AU_IMAGE_QUALITY", "medium")


def image_provider() -> str:
    """Who makes the images: the first FLUX provider with a key, or openai/openrouter when opted in."""
    if images.selected() != "openai":
        c = images.chain()
        return c[0] if c else images.selected()
    return provider()


def image_price() -> tuple[float | None, bool]:
    """(USD per image or None if unknown, verified?). FLUX prices come from docs/IMAGE_PROVIDERS.md."""
    if images.selected() != "openai":
        return images.price()
    if provider() == "openrouter":
        return OPENROUTER_IMAGE_PRICE, False
    return OPENAI_IMAGE_PRICES.get(image_model(), {}).get(image_quality()), False


def _client() -> openai.OpenAI:
    key = os.environ.get("OPENAI_API_KEY")
    if not key:
        raise RuntimeError("OPENAI_API_KEY is not set.")
    return openai.OpenAI(api_key=key, project=PROJECT_ID, max_retries=3, timeout=300)


def chat(messages: list[dict], tools: list[dict] | None = None, model: str | None = None) -> dict:
    if provider() == "openrouter":
        return openrouter.chat(messages, tools, model)
    kwargs: dict = {"model": model or os.environ.get("AU_DIRECTOR_MODEL") or OPENAI_DIRECTOR_MODEL,
                    "messages": messages}
    if tools:
        kwargs["tools"] = tools
    effort = os.environ.get("AU_DIRECTOR_REASONING", "none")  # gpt-6 rejects tools with any other effort
    client = _client()
    try:
        resp = client.chat.completions.create(**kwargs, reasoning_effort=effort) if effort != "off" \
            else client.chat.completions.create(**kwargs)
    except openai.BadRequestError as e:
        if "reasoning_effort" not in str(e) or effort == "off":
            raise
        resp = client.chat.completions.create(**kwargs)  # model without a reasoning knob
    return resp.choices[0].message.model_dump(exclude_none=True)


def generate_image(prompt: str, out: Path, references: list[Path] = ()) -> Path:
    """One 16:9 image. FLUX schnell by default; AU_IMAGE_PROVIDER=openai opts in to the OpenAI path."""
    if images.selected() != "openai":
        return images.generate(prompt, out, list(references))
    if provider() == "openrouter":
        return openrouter.generate_image(prompt, out, references)
    text = prompt + "\nLandscape. No text, letters or watermarks."
    client, common = _client(), {"model": image_model(), "size": IMAGE_SIZE, "quality": image_quality()}
    for _ in range(3):
        if references:
            files = [open(r, "rb") for r in references]
            try:
                resp = client.images.edit(image=files, prompt=text, **common)
            finally:
                for f in files:
                    f.close()
        else:
            resp = client.images.generate(prompt=text, **common)
        if resp.data and resp.data[0].b64_json:
            out.write_bytes(base64.b64decode(resp.data[0].b64_json))
            return out
    raise RuntimeError(f"image model returned no image for: {prompt[:80]}")
