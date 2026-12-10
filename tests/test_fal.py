"""Tests for the fal.ai providers, fully offline via httpx.MockTransport and an injected clock."""

import json
import logging
from typing import Any

import httpx
import pytest

from video_studio.providers.base import MediaResult, ProviderError
from video_studio.providers.fal import (
    DEFAULT_HIGH_VIDEO_DURATION_S,
    DEFAULT_HIGH_VIDEO_PRICE_PER_SECOND_USD,
    HIGH_QUALITY_VIDEO_EDIT_MODEL,
    HIGH_QUALITY_VIDEO_MODEL,
    CostBudget,
    FalClient,
    FalImageProvider,
    FallbackMediaProvider,
    FalVideoProvider,
    _fit_size,
)
from video_studio.timeline import Provenance

SUBMIT_IMAGE_URL = "https://queue.fal.run/fal-ai/flux/schnell"
SUBMIT_VIDEO_URL = "https://queue.fal.run/fal-ai/ltx-video"
SUBMIT_HIGH_VIDEO_URL = f"https://queue.fal.run/{HIGH_QUALITY_VIDEO_MODEL}"
SUBMIT_HIGH_EDIT_URL = f"https://queue.fal.run/{HIGH_QUALITY_VIDEO_EDIT_MODEL}"
STATUS_URL = "https://queue.fal.run/requests/r1/status"
RESULT_URL = "https://queue.fal.run/requests/r1"
IMAGE_URL = "https://media.fal.run/img.png"
VIDEO_URL = "https://media.fal.run/clip.mp4"
REFINED_VIDEO_URL = "https://media.fal.run/clip-refined.mp4"

SUBMIT_RESPONSE = {"request_id": "r1", "status_url": STATUS_URL, "response_url": RESULT_URL}


class FakeClock:
    def __init__(self) -> None:
        self.now = 100.0

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def make_client(handler, clock, timeout_s=10.0, poll_interval_s=0.01):
    http = httpx.Client(transport=httpx.MockTransport(handler))
    client = FalClient(
        "test-key",
        client=http,
        poll_interval_s=poll_interval_s,
        timeout_s=timeout_s,
        sleep=clock.sleep,
        clock=clock.clock,
    )
    return client, http


class RecordingHandler:
    def __init__(self, routes: dict[str, Any], requests_log: list) -> None:
        self._routes = routes
        self._log = requests_log

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self._log.append(request)
        url = str(request.url)
        for prefix, responder in self._routes.items():
            if url == prefix:
                result = responder(request)
                return result if isinstance(result, httpx.Response) else httpx.Response(200, json=result)
        raise AssertionError(f"unexpected request to {url}")


def image_routes(states=("IN_QUEUE", "IN_PROGRESS")):
    polls = iter([*states, "COMPLETED"])
    return {
        SUBMIT_IMAGE_URL: lambda request: SUBMIT_RESPONSE,
        STATUS_URL: lambda request: {"status": next(polls)},
        RESULT_URL: lambda request: {"images": [{"url": IMAGE_URL, "content_type": "image/png"}]},
        IMAGE_URL: lambda request: httpx.Response(200, content=b"\x89PNG-fake"),
    }


def video_routes(states=("IN_QUEUE",)):
    polls = iter([*states, "COMPLETED"])
    return {
        SUBMIT_VIDEO_URL: lambda request: SUBMIT_RESPONSE,
        STATUS_URL: lambda request: {"status": next(polls)},
        RESULT_URL: lambda request: {"video": {"url": VIDEO_URL}},
        VIDEO_URL: lambda request: httpx.Response(200, content=b"\x00\x00mp4clip"),
    }


class FakeProvider:
    def __init__(self, name: str = "fake", fail: bool = False) -> None:
        self.name = name
        self._fail = fail
        self.calls: list[tuple[str, int, int, int]] = []

    def fetch(self, query, index, out_dir, width, height) -> MediaResult:
        self.calls.append((query, index, width, height))
        if self._fail:
            raise ProviderError(f"{self.name} is down", retryable=False)
        return MediaResult(
            path=out_dir / f"{self.name}_{index:02d}.bin",
            kind="video",
            provenance=Provenance(source=self.name, license="test"),
        )


def test_fit_size_caps_long_side_and_snaps_to_16():
    assert _fit_size(1080, 1920) == (816, 1440)
    assert _fit_size(720, 1280) == (720, 1280)
    assert _fit_size(640, 360) == (640, 352)
    assert all(side % 16 == 0 for side in _fit_size(1001, 2003))


def test_image_happy_path_polls_through_queue(tmp_path):
    clock = FakeClock()
    log: list[httpx.Request] = []
    handler = RecordingHandler(image_routes(), log)
    client, http = make_client(handler, clock)
    with client:
        budget = CostBudget(max_usd=1.0)
        provider = FalImageProvider(client, budget)
        result = provider.fetch("sunset over mountains", 3, tmp_path, 1080, 1920)
    http.close()

    assert result.kind == "image"
    assert result.path == tmp_path / "fal_image_03.png"
    assert result.path.read_bytes() == b"\x89PNG-fake"
    assert result.provenance.source == "fal:fal-ai/flux/schnell"
    assert result.provenance.license == "AI-generated; FLUX.1 [schnell] Apache-2.0"
    assert result.provenance.url is None
    assert result.provenance.author is None
    assert budget.spent_usd == pytest.approx(0.003 * 816 * 1440 / 1e6)

    submit = log[0]
    assert submit.headers["Authorization"] == "Key test-key"
    body = json.loads(submit.content)
    assert body["image_size"] == {"width": 816, "height": 1440}
    assert body["num_images"] == 1
    assert body["enable_safety_checker"] is True
    assert body["prompt"] == (
        "sunset over mountains, vertical 9:16 photograph, natural light, high detail, no text, no watermark"
    )
    assert sum(1 for r in log if str(r.url) == STATUS_URL) == 3


def test_video_happy_path(tmp_path):
    clock = FakeClock()
    log: list[httpx.Request] = []
    handler = RecordingHandler(video_routes(), log)
    client, http = make_client(handler, clock)
    with client:
        budget = CostBudget(max_usd=1.0)
        provider = FalVideoProvider(client, budget, fallback=FakeProvider("unused"))
        result = provider.fetch("city lights at night", 0, tmp_path, 1080, 1920)
    http.close()

    assert result.kind == "video"
    assert result.path == tmp_path / "fal_video_00.mp4"
    assert result.path.read_bytes() == b"\x00\x00mp4clip"
    assert result.provenance.license == "AI-generated; LTX-Video (OpenRAIL-M)"
    assert budget.spent_usd == pytest.approx(0.02)

    body = json.loads(log[0].content)
    assert body["prompt"].startswith("city lights at night, vertical 9:16 video")
    assert body["negative_prompt"] == "text, watermark, low quality, distorted"


def test_completed_with_model_error_is_non_retryable(tmp_path):
    clock = FakeClock()

    def status(request):
        return {"status": "COMPLETED", "error": "model exploded"}

    handler = RecordingHandler(
        {SUBMIT_IMAGE_URL: lambda request: SUBMIT_RESPONSE, STATUS_URL: status, RESULT_URL: lambda request: {}},
        [],
    )
    client, http = make_client(handler, clock)
    with client:
        provider = FalImageProvider(client, CostBudget(max_usd=1.0))
        with pytest.raises(ProviderError) as excinfo:
            provider.fetch("anything", 0, tmp_path, 1080, 1920)
    http.close()
    assert excinfo.value.retryable is False
    assert "model exploded" in str(excinfo.value)


def test_429_is_retried(tmp_path):
    clock = FakeClock()
    attempts = {"n": 0}

    def submit(request):
        attempts["n"] += 1
        if attempts["n"] == 1:
            return httpx.Response(429, json={"error": "rate limited"})
        return SUBMIT_RESPONSE

    log: list[httpx.Request] = []
    handler = RecordingHandler(image_routes(), log)
    handler._routes[SUBMIT_IMAGE_URL] = submit
    client, http = make_client(handler, clock, timeout_s=5.0, poll_interval_s=0.01)
    with client:
        result = FalClient.run(client, "fal-ai/flux/schnell", {"prompt": "x"})
    http.close()
    assert result["images"][0]["url"] == IMAGE_URL
    assert attempts["n"] == 2
    assert sum(1 for r in log if str(r.url) == SUBMIT_IMAGE_URL) == 2


def test_400_is_non_retryable_and_not_retried():
    clock = FakeClock()

    def submit(request):
        return httpx.Response(400, json={"error": "bad request"})

    handler = RecordingHandler(
        {SUBMIT_IMAGE_URL: submit, STATUS_URL: lambda request: {}, RESULT_URL: lambda request: {}},
        [],
    )
    client, http = make_client(handler, clock)
    with client:
        with pytest.raises(ProviderError) as excinfo:
            client.run("fal-ai/flux/schnell", {"prompt": "x"})
    http.close()
    assert excinfo.value.retryable is False
    assert sum(1 for r in handler._log if str(r.url) == SUBMIT_IMAGE_URL) == 1


def test_poll_timeout_is_retryable():
    clock = FakeClock()
    handler = RecordingHandler(
        {
            SUBMIT_IMAGE_URL: lambda request: SUBMIT_RESPONSE,
            STATUS_URL: lambda request: {"status": "IN_PROGRESS"},
            RESULT_URL: lambda request: {},
        },
        [],
    )
    client, http = make_client(handler, clock, timeout_s=0.2, poll_interval_s=0.05)
    with client:
        with pytest.raises(ProviderError) as excinfo:
            client.run("fal-ai/flux/schnell", {"prompt": "x"})
    http.close()
    assert excinfo.value.retryable is True


def test_budget_refusal_happens_before_any_http_call(tmp_path):
    clock = FakeClock()
    log: list[httpx.Request] = []
    handler = RecordingHandler(image_routes(), log)
    client, http = make_client(handler, clock)
    with client:
        budget = CostBudget(max_usd=0.0)
        provider = FalImageProvider(client, budget)
        with pytest.raises(ProviderError) as excinfo:
            provider.fetch("expensive query", 0, tmp_path, 1080, 1920)
    http.close()
    assert excinfo.value.retryable is False
    assert log == []
    assert budget.spent_usd == 0.0


def test_oversize_download_is_rejected(tmp_path):
    clock = FakeClock()
    big = b"x" * 256
    handler = RecordingHandler(
        {IMAGE_URL: lambda request: httpx.Response(200, content=big)},
        [],
    )
    client, http = make_client(handler, clock)
    dest = tmp_path / "out.png"
    with client:
        with pytest.raises(ProviderError) as excinfo:
            client.download(IMAGE_URL, dest, max_bytes=64)
    http.close()
    assert excinfo.value.retryable is False
    assert not dest.exists()
    assert not (tmp_path / "out.png.part").exists()


def test_video_provider_delegates_beyond_video_scenes(tmp_path):
    clock = FakeClock()
    log: list[httpx.Request] = []
    handler = RecordingHandler(video_routes(), log)
    client, http = make_client(handler, clock)
    fallback = FakeProvider("stock")
    with client:
        budget = CostBudget(max_usd=1.0)
        provider = FalVideoProvider(client, budget, fallback=fallback, video_scenes=1)
        result = provider.fetch("quiet forest", 1, tmp_path, 1080, 1920)
    http.close()
    assert result.path.name == "stock_01.bin"
    assert fallback.calls == [("quiet forest", 1, 1080, 1920)]
    assert log == []
    assert budget.spent_usd == 0.0


def test_fallback_media_provider_on_primary_failure(tmp_path, caplog):
    primary = FakeProvider("primary", fail=True)
    secondary = FakeProvider("secondary")
    provider = FallbackMediaProvider(primary, secondary)
    assert provider.name == "primary+secondary"
    with caplog.at_level(logging.WARNING, logger="video_studio.providers.budget"):
        result = provider.fetch("storm clouds", 2, tmp_path, 1080, 1920)
    assert result.path.name == "secondary_02.bin"
    assert primary.calls == [("storm clouds", 2, 1080, 1920)]
    assert secondary.calls == [("storm clouds", 2, 1080, 1920)]
    assert any("primary provider primary failed" in record.message for record in caplog.records)


def test_build_providers_wires_fal_with_free_fallback(monkeypatch):
    from video_studio.config import Settings
    from video_studio.pipeline import build_providers
    from video_studio.providers.base import ProviderError as PE

    media = build_providers(
        Settings(media_provider="fal", fal_api_key="k", replicate_api_token="", pexels_api_key="")
    ).media
    assert media.name == "fal_video+fal_image+procedural"
    images_only = build_providers(
        Settings(media_provider="fal", fal_api_key="k", replicate_api_token="", fal_video_scenes=0)
    ).media
    assert images_only.name == "fal_image+procedural"
    with pytest.raises(PE):
        build_providers(Settings(media_provider="fal", fal_api_key="", replicate_api_token=""))


def high_video_routes(states=("IN_QUEUE",), include_edit: bool = False):
    polls = iter([*states, "COMPLETED", *((*states, "COMPLETED") if include_edit else ())])
    results = iter([{"video": {"url": VIDEO_URL}}, *([{"video": {"url": REFINED_VIDEO_URL}}] if include_edit else [])])
    routes = {
        SUBMIT_HIGH_VIDEO_URL: lambda request: SUBMIT_RESPONSE,
        STATUS_URL: lambda request: {"status": next(polls)},
        RESULT_URL: lambda request: next(results),
        VIDEO_URL: lambda request: httpx.Response(200, content=b"\x00\x00mp4audio-clip"),
    }
    if include_edit:
        routes[SUBMIT_HIGH_EDIT_URL] = lambda request: SUBMIT_RESPONSE
        routes[REFINED_VIDEO_URL] = lambda request: httpx.Response(200, content=b"\x00\x00mp4refined-clip")
    return routes


def test_high_quality_default_price_matches_published_fal_720p_rate(tmp_path):
    """Pin the default 720p price estimate ($0.125/s on https://fal.ai/models/google/gemini-omni-flash) and ensure
    the $0.75 default cap fits the default 5 s clip while refusing longer/uncapped spend."""
    from pathlib import Path as _Path

    from video_studio.config import Settings

    repo_root = _Path(__file__).resolve().parents[1]
    assert DEFAULT_HIGH_VIDEO_PRICE_PER_SECOND_USD == 0.125
    assert Settings.model_fields["fal_high_video_price_per_second_usd"].default == 0.125
    env_example = (repo_root / ".env.example").read_text()
    assert "# VS_FAL_HIGH_VIDEO_PRICE_PER_SECOND_USD=0.125" in env_example
    assert "VS_FAL_MAX_USD_PER_JOB=0.75" in env_example

    license_doc = (repo_root / "docs" / "P0_LICENSE_AUDIT.md").read_text()
    omni_line = next(line for line in license_doc.splitlines() if "google/gemini-omni-flash" in line)
    assert "https://ai.google.dev/gemini-api/terms" in omni_line
    assert "https://fal.ai/terms" in omni_line
    assert "https://fal.ai/models/google/gemini-omni-flash" in omni_line
    assert "estimate" in omni_line.lower() and "720p" in omni_line
    assert "and follow-up prompt refinement" not in omni_line
    assert "EEA" in omni_line and "Switzerland" in omni_line and "United Kingdom" in omni_line

    clock = FakeClock()
    log: list[httpx.Request] = []
    handler = RecordingHandler(high_video_routes(), log)
    client, http = make_client(handler, clock)
    with client:
        default_cap = Settings.model_fields["fal_max_usd_per_job"].default
        assert default_cap == 0.75
        budget = CostBudget(max_usd=default_cap)
        provider = FalVideoProvider(
            client,
            budget,
            fallback=FakeProvider("unused"),
            quality="high",
        )
        assert provider.estimate_cost(8) == pytest.approx(1.0)
        assert provider.estimate_cost() == pytest.approx(DEFAULT_HIGH_VIDEO_DURATION_S * 0.125)
        # An 8 s ($1.00) or 10 s ($1.25) clip exceeds the $0.75 default cap before any HTTP call is sent.
        with pytest.raises(ProviderError, match="cost budget exceeded"):
            provider.fetch("8s clip exceeds 75c cap", 0, tmp_path, 1080, 1920, duration_s=8)
        with pytest.raises(ProviderError, match="cost budget exceeded"):
            provider.fetch("10s clip exceeds 75c cap", 0, tmp_path, 1080, 1920, duration_s=10)
        assert log == []
        assert budget.spent_usd == 0.0
        # The default 5 s clip ($0.625) fits inside the $0.75 default cap and succeeds.
        clip = provider.fetch("default 5s clip fits 75c cap", 0, tmp_path, 1080, 1920)
        assert clip.kind == "video"
        assert budget.spent_usd == pytest.approx(0.625)
    http.close()


def test_high_quality_cost_cap_cannot_be_switched_off():
    from pydantic import ValidationError

    from video_studio.config import Settings

    for bad_price in (0, 0.0, -0.001, -1.0):
        with pytest.raises(ValidationError):
            Settings(fal_high_video_price_per_second_usd=bad_price)
        with pytest.raises(ValidationError):
            Settings(fal_video_quality="high", fal_high_video_price_per_second_usd=bad_price)
    for bad_cap in (0, 0.0, -0.25):
        with pytest.raises(ValidationError):
            Settings(fal_max_usd_per_job=bad_cap)

    clock = FakeClock()
    log: list[httpx.Request] = []
    client, http = make_client(RecordingHandler({}, log), clock)
    with client:
        for bad_rate in (0, 0.0, -0.1, float("nan"), float("inf"), False):
            with pytest.raises(ValueError, match="price_per_second"):
                FalVideoProvider(
                    client,
                    CostBudget(max_usd=1.0),
                    fallback=FakeProvider("unused"),
                    quality="high",
                    price_per_second=bad_rate,  # type: ignore[arg-type]
                )
            with pytest.raises(ValueError, match="price_per_video"):
                FalVideoProvider(
                    client,
                    CostBudget(max_usd=1.0),
                    fallback=FakeProvider("unused"),
                    price_per_video=bad_rate,  # type: ignore[arg-type]
                )
            with pytest.raises(ValueError, match="price_per_megapixel"):
                FalImageProvider(
                    client,
                    CostBudget(max_usd=1.0),
                    price_per_megapixel=bad_rate,  # type: ignore[arg-type]
                )
    http.close()
    assert log == []


def test_high_quality_tier_reachable_through_pipeline_at_default_cap_and_rejects_unreachable_cap(tmp_path, caplog):
    from pydantic import ValidationError

    from video_studio.config import Settings
    from video_studio.pipeline import build_providers

    # Unreachable caps when fal_video_quality="high" and fal_video_scenes > 0 fail at config validation time.
    with pytest.raises(ValidationError, match="VS_FAL_MAX_USD_PER_JOB"):
        Settings(fal_video_quality="high", fal_max_usd_per_job=0.25)
    with pytest.raises(ValidationError, match="VS_FAL_MAX_USD_PER_JOB"):
        Settings(fal_video_quality="high", fal_high_video_duration_s=8)
    # When video scenes are disabled (0), image-only caps below one clip remain valid.
    images_only = Settings(fal_video_quality="high", fal_video_scenes=0, fal_max_usd_per_job=0.10)
    assert images_only.fal_video_scenes == 0

    # At the default cap ($0.75), build_providers produces a working Omni Flash clip on scene 0 + FLUX image on scene 1
    # without any budget fallback warning.
    settings = Settings(
        media_provider="fal",
        fal_api_key="k",
        replicate_api_token="",
        pexels_api_key="",
        fal_video_quality="high",
    )
    built = build_providers(settings)
    media, budgets = built.media, built.media_budgets
    assert len(budgets) == 1

    polls = iter(["COMPLETED", "COMPLETED"])
    results = iter(
        [
            {"video": {"url": VIDEO_URL}},
            {"images": [{"url": IMAGE_URL, "content_type": "image/png"}]},
        ]
    )
    routes = {
        SUBMIT_HIGH_VIDEO_URL: lambda request: SUBMIT_RESPONSE,
        SUBMIT_IMAGE_URL: lambda request: SUBMIT_RESPONSE,
        STATUS_URL: lambda request: {"status": next(polls)},
        RESULT_URL: lambda request: next(results),
        VIDEO_URL: lambda request: httpx.Response(200, content=b"\x00\x00mp4audio-clip"),
        IMAGE_URL: lambda request: httpx.Response(200, content=b"\x89PNG-fake"),
    }
    log: list[httpx.Request] = []
    mock_http = httpx.Client(transport=httpx.MockTransport(RecordingHandler(routes, log)))
    fal_client = media._primary._client
    fal_client.close()
    fal_client._client = mock_http
    fal_client._owns_client = True
    try:
        with caplog.at_level(logging.WARNING, logger="video_studio.providers.budget"):
            scene0 = media.fetch("waves crashing on cliffs", 0, tmp_path, 1080, 1920)
            scene1 = media.fetch("coastal trail", 1, tmp_path, 1080, 1920)
    finally:
        fal_client.close()

    assert scene0.kind == "video"
    assert scene0.provenance.source == "fal:google/gemini-omni-flash"
    assert scene1.kind == "image"
    assert scene1.provenance.source == "fal:fal-ai/flux/schnell"
    assert caplog.records == []
    assert budgets[0].spent_usd == pytest.approx(0.625 + 0.003 * 816 * 1440 / 1e6)
    assert budgets[0].spent_usd <= settings.fal_max_usd_per_job


def test_high_quality_refine_http_failure_keeps_conservative_budget_charge(tmp_path):
    clock = FakeClock()
    polls = iter(["COMPLETED"])
    routes = {
        SUBMIT_HIGH_VIDEO_URL: lambda request: SUBMIT_RESPONSE,
        STATUS_URL: lambda request: {"status": next(polls)},
        RESULT_URL: lambda request: {"video": {"url": VIDEO_URL}},
        VIDEO_URL: lambda request: httpx.Response(200, content=b"\x00\x00mp4audio-clip"),
        SUBMIT_HIGH_EDIT_URL: lambda request: httpx.Response(
            403,
            json={"detail": "editing uploaded videos is not available in the EEA, Switzerland, and the United Kingdom"},
        ),
    }
    log: list[httpx.Request] = []
    client, http = make_client(RecordingHandler(routes, log), clock)
    with client:
        budget = CostBudget(max_usd=1.50)
        provider = FalVideoProvider(
            client,
            budget,
            fallback=FakeProvider("unused"),
            quality="high",
            duration_s=5,
        )
        initial = provider.fetch("harbor at dusk", 0, tmp_path, 1080, 1920)
        assert initial.path.exists()
        assert budget.spent_usd == pytest.approx(0.625)
        with pytest.raises(ProviderError, match="EEA") as excinfo:
            provider.refine("warm lantern glow", tmp_path, index=0)
        assert excinfo.value.retryable is False
        assert not (tmp_path / "fal_video_refined_00.mp4").exists()
        assert provider.video_url_for(0) == VIDEO_URL
        assert budget.spent_usd == pytest.approx(1.25)
    http.close()


def test_high_quality_tier_uses_gemini_omni_flash_9_16_and_16_9(tmp_path):
    clock = FakeClock()
    log: list[httpx.Request] = []
    handler = RecordingHandler(high_video_routes(), log)
    client, http = make_client(handler, clock)
    with client:
        budget = CostBudget(max_usd=1.0)
        provider = FalVideoProvider(
            client,
            budget,
            fallback=FakeProvider("unused"),
            quality="high",
            duration_s=8,
        )
        assert provider.quality == "high"
        assert provider.active_model == "google/gemini-omni-flash"
        assert provider.has_generated_audio is True
        result = provider.fetch("waves crashing on cliffs", 0, tmp_path, 1080, 1920)
    http.close()

    assert result.kind == "video"
    assert result.path == tmp_path / "fal_video_00.mp4"
    assert result.path.read_bytes() == b"\x00\x00mp4audio-clip"
    assert result.provenance.source == "fal:google/gemini-omni-flash"
    assert "Gemini Omni Flash" in result.provenance.license
    assert "audio" in result.provenance.license.lower()
    assert budget.spent_usd == pytest.approx(1.0)

    submit = log[0]
    assert str(submit.url) == SUBMIT_HIGH_VIDEO_URL
    body = json.loads(submit.content)
    assert body["aspect_ratio"] == "9:16"
    assert body["duration"] == 8
    assert "waves crashing on cliffs" in body["prompt"]
    assert "sound" in body["prompt"].lower()

    # 16:9 horizontal clip
    log_16_9: list[httpx.Request] = []
    handler_16_9 = RecordingHandler(high_video_routes(), log_16_9)
    client_16_9, http_16_9 = make_client(handler_16_9, clock)
    with client_16_9:
        budget_16_9 = CostBudget(max_usd=1.0)
        provider_16_9 = FalVideoProvider(
            client_16_9,
            budget_16_9,
            fallback=FakeProvider("unused"),
            quality="high",
            duration_s=5,
        )
        res_16_9 = provider_16_9.fetch("sunrise over ocean", 0, tmp_path / "wide", 1920, 1080)
    http_16_9.close()
    assert res_16_9.kind == "video"
    assert budget_16_9.spent_usd == pytest.approx(0.625)
    body_16_9 = json.loads(log_16_9[0].content)
    assert body_16_9["aspect_ratio"] == "16:9"
    assert body_16_9["duration"] == 5


def test_high_quality_duration_and_aspect_ratio_validation(tmp_path):
    clock = FakeClock()
    log: list[httpx.Request] = []
    handler = RecordingHandler(high_video_routes(), log)
    client, http = make_client(handler, clock)
    with client:
        with pytest.raises(ValueError, match="quality"):
            FalVideoProvider(client, CostBudget(1.0), fallback=FakeProvider("unused"), quality="ultra")
        with pytest.raises(ProviderError, match="duration"):
            FalVideoProvider(client, CostBudget(1.0), fallback=FakeProvider("unused"), quality="high", duration_s=11)
        with pytest.raises(ProviderError, match="duration"):
            FalVideoProvider(client, CostBudget(1.0), fallback=FakeProvider("unused"), quality="high", duration_s=2)
        provider = FalVideoProvider(client, CostBudget(1.0), fallback=FakeProvider("unused"), quality="high")
        with pytest.raises(ProviderError, match="9:16 or 16:9"):
            provider.fetch("square clip", 0, tmp_path, 1080, 1080)
        with pytest.raises(ProviderError, match="duration"):
            provider.fetch("too long", 0, tmp_path, 1080, 1920, duration_s=12)
    http.close()
    assert log == []


def test_high_quality_refine_by_follow_up_prompt(tmp_path):
    clock = FakeClock()
    log: list[httpx.Request] = []
    handler = RecordingHandler(high_video_routes(include_edit=True), log)
    client, http = make_client(handler, clock)
    with client:
        budget = CostBudget(max_usd=1.50)
        provider = FalVideoProvider(
            client,
            budget,
            fallback=FakeProvider("unused"),
            quality="high",
            duration_s=5,
        )
        initial = provider.fetch("lanterns floating on a river", 0, tmp_path, 1080, 1920)
        assert initial.path.read_bytes() == b"\x00\x00mp4audio-clip"
        assert provider.video_url_for(0) == VIDEO_URL

        refined = provider.refine("add warm golden twilight reflections", tmp_path, index=0)
        assert provider.video_url_for(0) == REFINED_VIDEO_URL
    http.close()

    assert refined.kind == "video"
    assert refined.path == tmp_path / "fal_video_refined_00.mp4"
    assert refined.path.read_bytes() == b"\x00\x00mp4refined-clip"
    assert refined.provenance.source == "fal:google/gemini-omni-flash/edit"
    assert budget.spent_usd == pytest.approx(1.25)

    edit_req = next(r for r in log if str(r.url) == SUBMIT_HIGH_EDIT_URL)
    edit_body = json.loads(edit_req.content)
    assert edit_body == {
        "prompt": "add warm golden twilight reflections",
        "video_url": VIDEO_URL,
    }


def test_high_quality_refine_tracks_video_url_per_scene_index(tmp_path):
    clock = FakeClock()
    scene_0_url = "https://media.fal.run/scene0.mp4"
    scene_1_url = "https://media.fal.run/scene1.mp4"
    polls = iter(["COMPLETED", "COMPLETED", "COMPLETED"])
    results = iter(
        [
            {"video": {"url": scene_0_url}},
            {"video": {"url": scene_1_url}},
            {"video": {"url": REFINED_VIDEO_URL}},
        ]
    )
    routes = {
        SUBMIT_HIGH_VIDEO_URL: lambda request: SUBMIT_RESPONSE,
        SUBMIT_HIGH_EDIT_URL: lambda request: SUBMIT_RESPONSE,
        STATUS_URL: lambda request: {"status": next(polls)},
        RESULT_URL: lambda request: next(results),
        scene_0_url: lambda request: httpx.Response(200, content=b"\x00\x00scene0"),
        scene_1_url: lambda request: httpx.Response(200, content=b"\x00\x00scene1"),
        REFINED_VIDEO_URL: lambda request: httpx.Response(200, content=b"\x00\x00scene0-refined"),
    }
    log: list[httpx.Request] = []
    handler = RecordingHandler(routes, log)
    client, http = make_client(handler, clock)
    with client:
        budget = CostBudget(max_usd=2.0)
        provider = FalVideoProvider(
            client,
            budget,
            fallback=FakeProvider("unused"),
            video_scenes=2,
            quality="high",
            duration_s=4,
        )
        provider.fetch("scene zero", 0, tmp_path, 1080, 1920)
        provider.fetch("scene one", 1, tmp_path, 1080, 1920)
        assert provider.video_url_for(0) == scene_0_url
        assert provider.video_url_for(1) == scene_1_url
        assert provider.video_url_for(2) is None

        # Refining scene 0 after scene 1 was fetched must refine scene 0's clip, not scene 1's.
        refined_0 = provider.refine("add mist to scene zero", tmp_path, index=0)
        assert refined_0.path == tmp_path / "fal_video_refined_00.mp4"

        # Refining an unfetched scene index without an explicit video_url is refused before any HTTP call.
        calls_before = len(log)
        with pytest.raises(ProviderError, match="prior video_url"):
            provider.refine("missing scene", tmp_path, index=2)
        assert len(log) == calls_before
    http.close()

    edit_req = next(r for r in log if str(r.url) == SUBMIT_HIGH_EDIT_URL)
    assert json.loads(edit_req.content) == {
        "prompt": "add mist to scene zero",
        "video_url": scene_0_url,
    }


def test_high_quality_cost_cap_refuses_before_any_http_call(tmp_path):
    clock = FakeClock()
    log: list[httpx.Request] = []
    handler = RecordingHandler(high_video_routes(include_edit=True), log)
    client, http = make_client(handler, clock)
    with client:
        # 10s * $0.125/s = $1.25, which exceeds a $1.00 per-job cost limit.
        budget = CostBudget(max_usd=1.00)
        provider = FalVideoProvider(
            client,
            budget,
            fallback=FakeProvider("unused"),
            quality="high",
            duration_s=10,
        )
        with pytest.raises(ProviderError, match="cost budget exceeded") as excinfo:
            provider.fetch("expensive 10s clip", 0, tmp_path, 1080, 1920)
        assert excinfo.value.retryable is False
        assert log == []
        assert budget.spent_usd == 0.0

        # 5s * $0.125/s = $0.625 fits once, but fetch with follow_up_prompt costs $1.25 total and is refused up front.
        provider_5s = FalVideoProvider(
            client,
            budget,
            fallback=FakeProvider("unused"),
            quality="high",
            duration_s=5,
        )
        with pytest.raises(ProviderError, match="cost budget exceeded"):
            provider_5s.fetch(
                "clip plus refine",
                0,
                tmp_path,
                1080,
                1920,
                follow_up_prompt="make it rain",
            )
        assert log == []
        assert budget.spent_usd == 0.0

        # Initial 5s clip succeeds ($0.625 of $1.00), then refine ($0.625) is refused before sending edit request.
        provider_5s.fetch("initial clip", 0, tmp_path, 1080, 1920)
        assert budget.spent_usd == pytest.approx(0.625)
        calls_after_first = len(log)
        with pytest.raises(ProviderError, match="cost budget exceeded"):
            provider_5s.refine("make it snow", tmp_path, index=0)
        assert len(log) == calls_after_first
        assert budget.spent_usd == pytest.approx(0.625)
    http.close()


def test_fal_error_detail_is_truncated_and_redacts_api_key():
    from video_studio.config import Settings

    assert "secret-fal-key" not in repr(Settings(fal_api_key="secret-fal-key"))

    clock = FakeClock()
    long_detail = "Exhausted balance for key test-key: " + ("x" * 300)
    handler = RecordingHandler(
        {
            SUBMIT_HIGH_VIDEO_URL: lambda request: httpx.Response(402, json={"detail": long_detail}),
        },
        [],
    )
    client, http = make_client(handler, clock)
    with client:
        assert client._auth("https://queue.fal.run/google/gemini-omni-flash") == {"Authorization": "Key test-key"}
        assert client._auth("https://v3b.fal.media/files/output.mp4") == {}
        with pytest.raises(ProviderError) as excinfo:
            client.run(HIGH_QUALITY_VIDEO_MODEL, {"prompt": "x", "aspect_ratio": "9:16", "duration": 5})
    http.close()
    msg = str(excinfo.value)
    assert excinfo.value.retryable is False
    assert "HTTP 402" in msg
    assert "Exhausted balance" in msg
    assert "test-key" not in msg
    assert len(msg) < 300


def test_build_providers_wires_high_quality_tier():
    from video_studio.config import Settings
    from video_studio.pipeline import build_providers

    default_media = build_providers(
        Settings(media_provider="fal", fal_api_key="k", replicate_api_token="", pexels_api_key="")
    ).media
    assert default_media._primary.quality == "default"
    assert default_media._primary.active_model == "fal-ai/ltx-video"

    high_media = build_providers(
        Settings(
            media_provider="fal",
            fal_api_key="k",
            replicate_api_token="",
            pexels_api_key="",
            fal_video_quality="high",
        )
    ).media
    assert high_media._primary.quality == "high"
    assert high_media._primary.active_model == "google/gemini-omni-flash"
    assert high_media._primary.estimate_cost(8) == pytest.approx(1.0)
    assert high_media._primary.estimate_cost() == pytest.approx(0.625)
