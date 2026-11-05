"""FLUX schnell image generation on Replicate (default), fal and Runware. Stdlib HTTP + Pillow.

AU_IMAGE_PROVIDER=replicate|runware|fal|openai picks the provider (default replicate). The first
three fall back in the order replicate -> fal -> runware when a key is missing or a call fails
with an auth/quota error (HTTP 401/402/403, or 429 after retries). `openai` never takes part in
a fallback, in either direction: it is opt-in only. Prices and sources: docs/IMAGE_PROVIDERS.md.
"""

from __future__ import annotations

import base64
import io
import json
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from PIL import Image

from .env import get as env_get

ORDER = ("replicate", "fal", "runware")
KEYS = {"replicate": "REPLICATE_API_TOKEN", "fal": "FAL_KEY", "runware": "RUNWARE_API_KEY"}
SIZE = {"replicate": (1344, 768), "runware": (1344, 768), "fal": (1280, 720)}  # fal bills whole megapixels

# USD per image at SIZE, with whether the provider's own page/API confirmed it (docs/IMAGE_PROVIDERS.md).
PRICES = {
    "replicate": (0.003, True),  # $3 per thousand output images, model page
    "fal": (0.003, True),  # $0.003 per megapixel, rounded up; 1280x720 is under 1 MP
    "runware": (0.0019, False),  # "~$0.0018 per megapixel" on the model page; examples disagree
}
REDUX_PRICE = 0.003  # replicate black-forest-labs/flux-redux-schnell, $3 per thousand

# Replicate's FLUX Redux takes ONLY an image: no prompt. Every beat would be a near-copy of the
# key art, so references stay off unless AU_IMAGE_REFERENCE=redux. fal and Runware: no reference.
REPLICATE_MODEL = "black-forest-labs/flux-schnell"
REDUX_MODEL = "black-forest-labs/flux-redux-schnell"
RUNWARE_MODEL = "runware:100@1"


class AuthOrQuotaError(RuntimeError):
    """Key rejected or out of credit: the caller may fall back to the next provider."""


_dead: set[str] = set()  # providers that failed auth/quota this process: skip them from then on
_usage: dict[str, int] = {}
_lock = threading.Lock()


def selected() -> str:
    p = env_get("AU_IMAGE_PROVIDER", "").strip().lower() or "replicate"
    if p not in (*ORDER, "openai"):
        raise RuntimeError(f"AU_IMAGE_PROVIDER must be replicate, runware, fal or openai, got '{p}'")
    return p


def has_key(p: str) -> bool:
    return bool(env_get(KEYS[p]))


def chain() -> list[str]:
    """Providers to try, in order. Empty for openai (opt-in, never a fallback)."""
    p = selected()
    if p == "openai":
        return []
    order = [p] + [q for q in ORDER if q != p]
    return [q for q in order if has_key(q) and q not in _dead]


def reference_mode() -> str:
    m = env_get("AU_IMAGE_REFERENCE", "none").strip().lower()
    if m not in ("none", "redux"):
        raise RuntimeError(f"AU_IMAGE_REFERENCE must be none or redux, got '{m}'")
    return m


def price() -> tuple[float | None, bool]:
    c = chain()
    return PRICES[c[0]] if c else (None, False)


def usage() -> dict[str, int]:
    """How many images each 'provider/reference' made this run: recorded in the storyboard."""
    with _lock:
        return dict(_usage)


def _count(provider: str, reference: str) -> None:
    with _lock:
        k = f"{provider}/{reference}"
        _usage[k] = _usage.get(k, 0) + 1


def _request(req: urllib.request.Request, timeout: int = 180) -> bytes:
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            body = e.read().decode(errors="replace")[:300]
            if e.code in (401, 402, 403):
                raise AuthOrQuotaError(f"HTTP {e.code}: {body}") from e
            if e.code == 429:
                if attempt == 3:
                    raise AuthOrQuotaError(f"HTTP 429 after retries: {body}") from e
                try:
                    wait = float(e.headers.get("Retry-After") or json.loads(body).get("retry_after") or 0)
                except (ValueError, TypeError, AttributeError):
                    wait = 0
                time.sleep(min(max(wait, 2**attempt * 2), 20))
                continue
            if e.code in (500, 502, 503) and attempt < 3:
                time.sleep(2**attempt * 3)
                continue
            raise RuntimeError(f"HTTP {e.code}: {body}") from e
        except urllib.error.URLError as e:
            if attempt == 3:
                raise RuntimeError(f"network error: {e.reason}") from e
            time.sleep(2**attempt * 2)
    raise RuntimeError("retries exhausted")


def _json(url: str, payload, headers: dict) -> dict | list:
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json", **headers}
    )
    return json.loads(_request(req))


def _download(url: str) -> bytes:
    return _request(urllib.request.Request(url))


def _data_url(path: Path) -> str:
    mime = "image/jpeg" if path.suffix.lower() in (".jpg", ".jpeg") else "image/png"
    return f"data:{mime};base64,{base64.b64encode(Path(path).read_bytes()).decode()}"


def _replicate(prompt: str, redux_ref: Path | None) -> bytes:
    key = env_get(KEYS["replicate"])
    if redux_ref:
        model, inp = REDUX_MODEL, {"redux_image": _data_url(redux_ref)}
    else:
        model, inp = REPLICATE_MODEL, {"prompt": prompt}
    inp |= {"aspect_ratio": "16:9", "megapixels": "1", "num_outputs": 1, "output_format": "png"}
    headers = {"Authorization": f"Bearer {key}", "Prefer": "wait=60"}
    pred = _json(f"https://api.replicate.com/v1/models/{model}/predictions", {"input": inp}, headers)
    deadline = time.time() + 180
    while pred.get("status") not in ("succeeded", "failed", "canceled") and time.time() < deadline:
        time.sleep(1.5)
        pred = json.loads(
            _request(urllib.request.Request(pred["urls"]["get"], headers={"Authorization": f"Bearer {key}"}))
        )
    if pred.get("status") != "succeeded":
        raise RuntimeError(f"replicate prediction {pred.get('status')}: {str(pred.get('error'))[:200]}")
    out = pred["output"]
    return _download(out[0] if isinstance(out, list) else out)


def _fal(prompt: str) -> bytes:
    w, h = SIZE["fal"]
    res = _json(
        "https://fal.run/fal-ai/flux/schnell",
        {
            "prompt": prompt,
            "image_size": {"width": w, "height": h},
            "num_images": 1,
            "num_inference_steps": 4,
            "output_format": "png",
        },
        {"Authorization": f"Key {env_get(KEYS['fal'])}"},
    )
    return _download(res["images"][0]["url"])


def _runware(prompt: str) -> bytes:
    w, h = SIZE["runware"]
    res = _json(
        "https://api.runware.ai/v1",
        [
            {
                "taskType": "imageInference",
                "taskUUID": str(uuid.uuid4()),
                "model": RUNWARE_MODEL,
                "positivePrompt": prompt,
                "width": w,
                "height": h,
                "steps": 4,
                "numberResults": 1,
                "outputType": "URL",
                "outputFormat": "PNG",
            }
        ],
        {"Authorization": f"Bearer {env_get(KEYS['runware'])}"},
    )
    if res.get("errors"):
        raise RuntimeError(f"runware: {res['errors'][0].get('message', res['errors'][0])}")
    return _download(res["data"][0]["imageURL"])


def _save_png(data: bytes, out: Path) -> Path:
    Image.open(io.BytesIO(data)).convert("RGB").save(out, "PNG")  # WEBP/JPEG/PNG in, PNG out
    return out


def generate(prompt: str, out: Path, references: list[Path] = ()) -> Path:
    """One 16:9 PNG from the first provider in the chain that works."""
    errors = []
    for p in chain():
        redux = p == "replicate" and bool(references) and reference_mode() == "redux"
        text = prompt + "\nLandscape 16:9. No text, letters or watermarks."
        try:
            data = (
                _replicate(text, references[0] if redux else None)
                if p == "replicate"
                else _fal(text)
                if p == "fal"
                else _runware(text)
            )
        except AuthOrQuotaError as e:
            _dead.add(p)
            errors.append(f"{p}: {e}")
            continue
        _count(p, "redux" if redux else "none")
        return _save_png(data, out)
    raise RuntimeError(
        "no image provider worked. Set REPLICATE_API_TOKEN, FAL_KEY or RUNWARE_API_KEY"
        + (": " + "; ".join(errors) if errors else "")
    )
