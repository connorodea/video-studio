import base64
import io
from types import SimpleNamespace

import openai
import pytest
from PIL import Image

from video_studio.animation import cli, openrouter, providers


def png_b64():
    b = io.BytesIO()
    Image.new("RGB", (32, 32), (10, 20, 30)).save(b, "PNG")
    return base64.b64encode(b.getvalue()).decode()


class FakeClient:
    """Stands in for openai.OpenAI; records every call."""

    def __init__(self, message=None, chat_errors=(), image_data=None):
        self.calls = []
        self.message = message or SimpleNamespace(model_dump=lambda **k: {"role": "assistant", "content": "hi"})
        self.chat_errors = list(chat_errors)
        self.image_data = [SimpleNamespace(b64_json=png_b64())] if image_data is None else image_data
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._chat))
        self.images = SimpleNamespace(generate=self._gen, edit=self._edit)

    def _chat(self, **kw):
        self.calls.append(("chat", kw))
        if self.chat_errors:
            raise self.chat_errors.pop(0)
        return SimpleNamespace(choices=[SimpleNamespace(message=self.message)])

    def _gen(self, **kw):
        self.calls.append(("generate", kw))
        return SimpleNamespace(data=self.image_data)

    def _edit(self, **kw):
        self.calls.append(("edit", kw))
        return SimpleNamespace(data=self.image_data)


def use(monkeypatch, client):
    monkeypatch.setattr(providers, "_client", lambda: client)
    monkeypatch.setenv("AU_PROVIDER", "openai")
    monkeypatch.setenv("AU_IMAGE_PROVIDER", "openai")
    return client


def bad_request(msg):
    r = SimpleNamespace(status_code=400, headers={}, request=None)
    return openai.BadRequestError(msg, response=r, body=None)


def test_provider_default_follows_key(monkeypatch):
    assert providers.provider() == "openrouter"
    monkeypatch.setenv("OPENAI_API_KEY", "sk-x")
    assert providers.provider() == "openai"
    monkeypatch.setenv("AU_PROVIDER", "openrouter")
    assert providers.provider() == "openrouter"
    monkeypatch.setenv("AU_PROVIDER", "nope")
    with pytest.raises(RuntimeError, match="AU_PROVIDER"):
        providers.provider()


def test_openrouter_path_delegates(monkeypatch):
    monkeypatch.setenv("AU_PROVIDER", "openrouter")
    monkeypatch.setattr(openrouter, "chat", lambda m, t=None, model=None: {"content": "via-or"})
    assert providers.chat([{"role": "user", "content": "x"}])["content"] == "via-or"


def test_chat_sends_tools_model_and_reasoning_none(monkeypatch):
    c = use(monkeypatch, FakeClient())
    tools = [{"type": "function", "function": {"name": "t"}}]
    assert providers.chat([{"role": "user", "content": "x"}], tools)["content"] == "hi"
    kind, kw = c.calls[0]
    assert kw["model"] == "gpt-6-luna" and kw["tools"] == tools and kw["reasoning_effort"] == "none"


def test_chat_model_env_override(monkeypatch):
    c = use(monkeypatch, FakeClient())
    monkeypatch.setenv("AU_DIRECTOR_MODEL", "gpt-5.5")
    providers.chat([])
    assert c.calls[0][1]["model"] == "gpt-5.5"


def test_chat_retries_without_reasoning_effort(monkeypatch):
    c = use(monkeypatch, FakeClient(chat_errors=[bad_request("Unrecognized request argument: reasoning_effort")]))
    providers.chat([])
    assert len(c.calls) == 2 and "reasoning_effort" not in c.calls[1][1]


def test_chat_other_bad_request_raises(monkeypatch):
    use(monkeypatch, FakeClient(chat_errors=[bad_request("context too long")]))
    with pytest.raises(openai.BadRequestError):
        providers.chat([])


def test_image_generate_without_refs(monkeypatch, tmp_path):
    c = use(monkeypatch, FakeClient())
    out = providers.generate_image("a lighthouse", tmp_path / "a.png")
    assert Image.open(out).size == (32, 32)
    kind, kw = c.calls[0]
    assert kind == "generate" and kw["size"] == "1536x1024" and kw["model"] == "gpt-image-2"
    assert kw["quality"] == "medium"


def test_image_edit_with_refs(monkeypatch, tmp_path):
    c = use(monkeypatch, FakeClient())
    ref = tmp_path / "key.png"
    Image.new("RGB", (8, 8)).save(ref)
    providers.generate_image("beat", tmp_path / "b.png", [ref])
    kind, kw = c.calls[0]
    assert kind == "edit" and len(kw["image"]) == 1 and kw["size"] == "1536x1024"


def test_image_no_data_retries_then_fails(monkeypatch, tmp_path):
    c = use(monkeypatch, FakeClient(image_data=[]))
    with pytest.raises(RuntimeError, match="no image"):
        providers.generate_image("x", tmp_path / "c.png")
    assert len(c.calls) == 3


def test_price_estimate(monkeypatch):
    monkeypatch.setenv("AU_PROVIDER", "openai")
    monkeypatch.setenv("AU_IMAGE_PROVIDER", "openai")
    assert providers.image_price() == (0.041, False)
    monkeypatch.setenv("AU_IMAGE_QUALITY", "high")
    assert providers.image_price() == (0.165, False)
    monkeypatch.setenv("AU_IMAGE_MODEL", "mystery")
    assert providers.image_price() == (None, False)
    monkeypatch.setenv("AU_PROVIDER", "openrouter")
    assert providers.image_price()[0] == 0.08


def test_make_prints_unverified_openai_cost(monkeypatch, capsys):
    monkeypatch.setenv("AU_PROVIDER", "openai")
    monkeypatch.setenv("AU_IMAGE_PROVIDER", "openai")
    from video_studio.animation import formats

    class Stop(Exception):
        pass

    class D:
        def __init__(self, *a):
            pass

        def run(self, *a):
            raise Stop

    monkeypatch.setattr(cli, "Director", D)
    fmt = formats.size(formats.load(formats.DEFAULT), 2, None)
    with pytest.raises(Stop):
        cli.plan(SimpleNamespace(out="/tmp/au-prov-test", max_images=8, script=None), fmt, "t")
    assert "$0.33, unverified; openai" in capsys.readouterr().out
