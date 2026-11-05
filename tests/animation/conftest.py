import json
import subprocess

import pytest
from PIL import Image

from video_studio.animation import env, images, media, openrouter, providers


@pytest.fixture(autouse=True)
def no_paid_apis(monkeypatch):
    """No test may reach OpenRouter or OpenAI: fail loudly if one tries."""

    def boom(*a, **k):
        raise AssertionError("a test tried to call a paid API")

    monkeypatch.setattr(openrouter, "post", boom)
    monkeypatch.setattr(media.urllib.request, "urlopen", boom)
    monkeypatch.setattr(providers, "_client", boom)
    monkeypatch.setenv("AU_ASSETS", "/nonexistent-au-assets")  # no film grain from the real Drive
    monkeypatch.setenv("AU_LAYERS", "0")  # no ONNX models in unit tests; layered runs opt in
    # Clear each setting under both names: env.get reads the VS_ name first, so a developer's .env must not leak in.
    for k in (
        "AU_PROVIDER",
        "OPENROUTER_API_KEY",
        "OPENAI_API_KEY",
        *images.KEYS.values(),
        "AU_IMAGE_PROVIDER",
        "AU_IMAGE_REFERENCE",
    ):
        monkeypatch.delenv(k, raising=False)
        monkeypatch.delenv(env.vs_name(k), raising=False)
    for k in ("AU_ASSETS", "AU_LAYERS"):
        monkeypatch.delenv(env.vs_name(k), raising=False)
    monkeypatch.setattr(images, "_request", boom)  # tests that want HTTP script it themselves
    monkeypatch.setattr(images, "_dead", set())
    monkeypatch.setattr(images, "_usage", {})


def fake_image(prompt, out, references=()):
    Image.new("RGB", (640, 360), (40, 60, 90)).save(out)
    return out


def scripted_chat(steps):
    """A fake openrouter.chat: each call returns the next scripted list of (tool, args)."""
    it = iter(steps)

    def chat(messages, tools=None, model=None):
        calls = [
            {"id": f"c{i}", "function": {"name": n, "arguments": json.dumps(a)}} for i, (n, a) in enumerate(next(it))
        ]
        return {"role": "assistant", "content": "", "tool_calls": calls}

    return chat


def fake_tts(seconds=1.2):
    def tts(text, out_wav, fmt, engine="auto"):
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                f"sine=f=220:d={seconds}",
                "-ar",
                "48000",
                "-ac",
                "2",
                str(out_wav),
            ],
            check=True,
        )
        return media.duration(out_wav)

    return tts
