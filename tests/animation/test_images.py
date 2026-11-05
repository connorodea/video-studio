import io
import json
import urllib.error
from types import SimpleNamespace

import pytest
from PIL import Image

from video_studio.animation import cli, director, formats, images, providers


def img_bytes(fmt="PNG", size=(64, 36)):
    b = io.BytesIO()
    Image.new("RGB", size, (9, 8, 7)).save(b, fmt)
    return b.getvalue()


class Net:
    """Scripts images._request: URL substring -> bytes | Exception | list of those. Records every request."""

    def __init__(self, monkeypatch, routes):
        self.routes, self.calls = routes, []
        monkeypatch.setattr(images, "_request", self)

    def __call__(self, req, timeout=0):
        body = json.loads(req.data) if req.data else None
        self.calls.append((req.full_url, body, dict(req.header_items())))
        for frag, resp in self.routes.items():
            if frag in req.full_url:
                if isinstance(resp, list):
                    resp = resp.pop(0)
                if isinstance(resp, Exception):
                    raise resp
                return resp if isinstance(resp, bytes) else json.dumps(resp).encode()
        raise AssertionError(f"unexpected request {req.full_url}")

    def to(self, frag):
        return [c for c in self.calls if frag in c[0]]


def keys(monkeypatch, *names):
    for n in names:
        monkeypatch.setenv(images.KEYS[n], "k-" + n)


REPLICATE_OK = {"status": "succeeded", "output": ["https://r.example/out.webp"]}


def test_default_is_replicate_and_chain_order(monkeypatch):
    keys(monkeypatch, "runware", "fal", "replicate")
    assert images.selected() == "replicate"
    assert images.chain() == ["replicate", "fal", "runware"]
    monkeypatch.setenv("AU_IMAGE_PROVIDER", "runware")
    assert images.chain() == ["runware", "replicate", "fal"]


def test_missing_keys_are_skipped_and_openai_never_joins(monkeypatch):
    keys(monkeypatch, "fal")
    assert images.chain() == ["fal"]
    monkeypatch.setenv("AU_IMAGE_PROVIDER", "openai")
    keys(monkeypatch, "replicate", "fal")
    assert images.chain() == []
    monkeypatch.setenv("AU_IMAGE_PROVIDER", "bogus")
    with pytest.raises(RuntimeError, match="AU_IMAGE_PROVIDER"):
        images.selected()


def test_replicate_request_and_webp_becomes_png(monkeypatch, tmp_path):
    keys(monkeypatch, "replicate")
    net = Net(monkeypatch, {"predictions": REPLICATE_OK, "r.example": img_bytes("WEBP")})
    out = providers.generate_image("a lighthouse", tmp_path / "a.png")
    url, body, headers = net.to("predictions")[0]
    assert url.endswith("/models/black-forest-labs/flux-schnell/predictions")
    assert body["input"]["aspect_ratio"] == "16:9" and body["input"]["output_format"] == "png"
    assert "a lighthouse" in body["input"]["prompt"] and headers["Authorization"] == "Bearer k-replicate"
    assert Image.open(out).format == "PNG"
    assert images.usage() == {"replicate/none": 1}


def test_replicate_polls_until_done(monkeypatch, tmp_path):
    keys(monkeypatch, "replicate")
    Net(
        monkeypatch,
        {
            "/v1/predictions/p1": REPLICATE_OK,
            "r.example": img_bytes(),  # first match wins: poll URL first
            "predictions": {"status": "starting", "urls": {"get": "https://api.replicate.com/v1/predictions/p1"}},
        },
    )
    monkeypatch.setattr(images.time, "sleep", lambda s: None)
    assert providers.generate_image("x", tmp_path / "a.png").exists()


def test_redux_is_opt_in_and_sends_the_reference_image(monkeypatch, tmp_path):
    keys(monkeypatch, "replicate")
    ref = tmp_path / "key.png"
    Image.new("RGB", (8, 8)).save(ref)
    net = Net(monkeypatch, {"predictions": REPLICATE_OK, "r.example": img_bytes()})
    providers.generate_image("beat", tmp_path / "b.png", [ref])
    assert "flux-schnell/predictions" in net.calls[0][0] and "redux_image" not in net.calls[0][1]["input"]
    monkeypatch.setenv("AU_IMAGE_REFERENCE", "redux")
    providers.generate_image("beat", tmp_path / "c.png", [ref])
    url, body, _ = net.to("predictions")[1]
    assert url.endswith("flux-redux-schnell/predictions")
    assert body["input"]["redux_image"].startswith("data:image/png;base64,") and "prompt" not in body["input"]
    assert images.usage() == {"replicate/none": 1, "replicate/redux": 1}


def test_fal_request_stays_under_one_megapixel(monkeypatch, tmp_path):
    keys(monkeypatch, "fal")
    net = Net(monkeypatch, {"fal.run": {"images": [{"url": "https://f.example/i.png"}]}, "f.example": img_bytes()})
    providers.generate_image("x", tmp_path / "a.png")
    url, body, headers = net.calls[0]
    assert url == "https://fal.run/fal-ai/flux/schnell" and headers["Authorization"] == "Key k-fal"
    w, h = body["image_size"]["width"], body["image_size"]["height"]
    assert w * 9 == h * 16 and w * h < 1_000_000  # 1280x720: 16:9, billed as 1 MP


def test_runware_request(monkeypatch, tmp_path):
    keys(monkeypatch, "runware")
    net = Net(
        monkeypatch, {"api.runware.ai": {"data": [{"imageURL": "https://w.example/i.png"}]}, "w.example": img_bytes()}
    )
    providers.generate_image("x", tmp_path / "a.png")
    task = net.calls[0][1][0]
    assert task["model"] == "runware:100@1" and (task["width"], task["height"]) == (1344, 768)
    assert task["outputFormat"] == "PNG" and net.calls[0][2]["Authorization"] == "Bearer k-runware"


def http_err(code, body="{}"):
    return urllib.error.HTTPError("u", code, "x", {}, io.BytesIO(body.encode()))


def test_auth_error_falls_back_replicate_to_fal_to_runware(monkeypatch, tmp_path):
    keys(monkeypatch, "replicate", "fal", "runware")
    Net(
        monkeypatch,
        {
            "api.replicate.com": images.AuthOrQuotaError("HTTP 401"),
            "fal.run": images.AuthOrQuotaError("HTTP 402"),
            "api.runware.ai": {"data": [{"imageURL": "https://w.example/i.png"}]},
            "w.example": img_bytes(),
        },
    )
    providers.generate_image("x", tmp_path / "a.png")
    assert images.usage() == {"runware/none": 1} and images._dead == {"replicate", "fal"}
    assert images.chain() == ["runware"]  # dead providers are not retried for every later image


def test_missing_replicate_key_uses_fal(monkeypatch, tmp_path):
    keys(monkeypatch, "fal")
    Net(monkeypatch, {"fal.run": {"images": [{"url": "https://f.example/i.png"}]}, "f.example": img_bytes()})
    providers.generate_image("x", tmp_path / "a.png")
    assert images.usage() == {"fal/none": 1}


def test_request_maps_http_codes(monkeypatch):
    monkeypatch.undo()  # use the real _request with a faked urlopen
    monkeypatch.setattr(images.time, "sleep", lambda s: None)

    def run(errors):
        it = iter(errors)

        def urlopen(req, timeout=0):
            e = next(it)
            if isinstance(e, Exception):
                raise e
            return SimpleNamespace(read=lambda: e, __enter__=lambda s: s, __exit__=lambda *a: None)

        monkeypatch.setattr(images.urllib.request, "urlopen", urlopen)
        return images._request(SimpleNamespace(), 1)

    for code in (401, 402, 403):
        with pytest.raises(images.AuthOrQuotaError):
            run([http_err(code)])
    with pytest.raises(images.AuthOrQuotaError, match="429"):
        run([http_err(429)] * 4)
    with pytest.raises(RuntimeError, match="HTTP 422") as e:
        run([http_err(422)])
    assert not isinstance(e.value, images.AuthOrQuotaError)  # a bad prompt must not trigger a fallback


def test_all_providers_fail_never_reaches_openai(monkeypatch, tmp_path):
    keys(monkeypatch, "replicate")
    Net(monkeypatch, {"api.replicate.com": images.AuthOrQuotaError("HTTP 402")})
    with pytest.raises(RuntimeError, match="no image provider worked"):
        providers.generate_image("x", tmp_path / "a.png")  # providers._client is booby-trapped by conftest


def test_no_keys_at_all_errors_clearly(tmp_path):
    with pytest.raises(RuntimeError, match="REPLICATE_API_TOKEN"):
        providers.generate_image("x", tmp_path / "a.png")


def test_prices_follow_the_chain(monkeypatch):
    assert providers.image_price() == (None, False)
    keys(monkeypatch, "runware")
    assert providers.image_price() == (0.0019, False)
    keys(monkeypatch, "fal")
    assert providers.image_price() == (0.003, True)
    keys(monkeypatch, "replicate")
    assert providers.image_price() == (0.003, True) and providers.image_provider() == "replicate"


def test_make_prints_verified_flux_cost(monkeypatch, capsys):
    keys(monkeypatch, "replicate")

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
        cli.plan(SimpleNamespace(out="/tmp/au-flux-test", max_images=8, script=None), fmt, "t")
    out = capsys.readouterr().out
    assert "≈$0.02; replicate" in out and "unverified" not in out


def test_director_adds_style_bible_and_drops_references(monkeypatch, tmp_path):
    keys(monkeypatch, "replicate")
    seen = []
    monkeypatch.setattr(
        providers, "generate_image", lambda prompt, out, references=(): seen.append((prompt, list(references))) or out
    )
    fmt = {"style_bible": "STYLE-BIBLE-TEXT"}
    d = director.Director(fmt, tmp_path, 5, log=lambda *a: None)
    d.images["key_art"] = tmp_path / "key.png"
    d.generate_images([{"name": "beat_01", "prompt": "a hill", "references": ["key_art"]}])
    assert seen[0][1] == [] and "a hill" in seen[0][0] and "STYLE-BIBLE-TEXT" in seen[0][0]
    monkeypatch.setenv("AU_IMAGE_PROVIDER", "openai")  # openai keeps its reference path
    d.generate_images([{"name": "beat_02", "prompt": "a hill", "references": ["key_art"]}])
    assert seen[1][1] == [tmp_path / "key.png"] and "STYLE-BIBLE-TEXT" not in seen[1][0]


def test_storyboard_records_reference_usage(monkeypatch, tmp_path):
    keys(monkeypatch, "replicate")
    images._count("replicate", "none")
    d = director.Director({"style_bible": "s"}, tmp_path, 5, log=lambda *a: None)
    d.images["a"] = tmp_path / "a.png"
    sb = d.finish({"beats": [{"image": "a"}]})
    assert sb["image_generation"] == {"replicate/none": 1}
