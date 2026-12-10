"""fal.ai queue-API media providers: cheap AI images and short vertical video clips."""

import math
import time
from pathlib import Path
from types import TracebackType
from typing import Any
from urllib.parse import urlsplit

import httpx

from video_studio.providers import netguard
from video_studio.providers.base import MediaResult, ProviderError
from video_studio.providers.budget import CostBudget, FallbackMediaProvider  # noqa: F401  (re-exported)
from video_studio.timeline import Provenance

QUEUE_URL = "https://queue.fal.run"
MAX_IMAGE_BYTES = 50 * 1024 * 1024
MAX_VIDEO_BYTES = 200 * 1024 * 1024
LONG_SIDE_CAP = 1440
SIZE_STEP = 16

DEFAULT_VIDEO_MODEL = "fal-ai/ltx-video"
HIGH_QUALITY_VIDEO_MODEL = "google/gemini-omni-flash"
HIGH_QUALITY_VIDEO_EDIT_MODEL = "google/gemini-omni-flash/edit"
VIDEO_QUALITY_TIERS = ("default", "high")
VIDEO_QUALITY_MODELS: dict[str, str] = {
    "default": DEFAULT_VIDEO_MODEL,
    "high": HIGH_QUALITY_VIDEO_MODEL,
}
WIRED_VIDEO_MODELS: frozenset[str] = frozenset(VIDEO_QUALITY_MODELS.values())

HIGH_VIDEO_ASPECT_RATIOS = ("9:16", "16:9")
HIGH_VIDEO_MIN_DURATION_S = 3
HIGH_VIDEO_MAX_DURATION_S = 10
DEFAULT_HIGH_VIDEO_DURATION_S = 5
# Pre-call cost estimate assuming fal's published 720p rate on https://fal.ai/models/google/gemini-omni-flash
# ($21.875 / 1M tokens, ~$0.125/s at 720p). fal's queue schema (prompt, aspect_ratio, duration) exposes no output
# resolution field and returns no billing figure in the response, so higher-resolution output would exceed this rate.
DEFAULT_HIGH_VIDEO_PRICE_PER_SECOND_USD = 0.125

IMAGE_PROMPT = "{query}, vertical 9:16 photograph, natural light, high detail, no text, no watermark"
VIDEO_PROMPT = "{query}, vertical 9:16 video, smooth camera motion, natural light, high detail, no text, no watermark"
HIGH_VIDEO_PROMPT = (
    "{query}, {aspect_ratio} video with natural synchronized sound, smooth camera motion, "
    "natural light, high detail, no text, no watermark"
)
VIDEO_NEGATIVE_PROMPT = "text, watermark, low quality, distorted"

IMAGE_LICENSE = "AI-generated; FLUX.1 [schnell] Apache-2.0"
VIDEO_LICENSE = "AI-generated; LTX-Video (OpenRAIL-M)"
HIGH_VIDEO_LICENSE = "AI-generated; Google Gemini Omni Flash (with generated audio, via fal.ai)"

IMAGE_EXTENSIONS = {"image/jpeg": "jpg", "image/png": "png"}


def _video_aspect_ratio(width: int, height: int) -> str:
    """Require 9:16 or 16:9 dimensions for Gemini Omni Flash clips."""
    if width <= 0 or height <= 0:
        raise ProviderError("Gemini Omni Flash clip width and height must be positive", retryable=False)
    if width * 16 == height * 9:
        return "9:16"
    if width * 9 == height * 16:
        return "16:9"
    raise ProviderError(
        f"Gemini Omni Flash supports only 9:16 or 16:9 aspect ratios (got {width}x{height})",
        retryable=False,
    )


def _validate_positive_price(value: float, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a finite number > 0 so the cost cap cannot be disabled (got {value!r})")
    return float(value)


def _validate_high_duration(duration_s: int) -> int:
    if (
        isinstance(duration_s, bool)
        or not isinstance(duration_s, int)
        or not (HIGH_VIDEO_MIN_DURATION_S <= duration_s <= HIGH_VIDEO_MAX_DURATION_S)
    ):
        raise ProviderError(
            f"Gemini Omni Flash clip duration must be between {HIGH_VIDEO_MIN_DURATION_S} and "
            f"{HIGH_VIDEO_MAX_DURATION_S} seconds (got {duration_s!r})",
            retryable=False,
        )
    return duration_s


def _fit_size(width: int, height: int) -> tuple[int, int]:
    """Scale (width, height) so the long side fits LONG_SIDE_CAP; snap each side to a multiple of 16."""
    long_side = max(width, height)
    scale = LONG_SIDE_CAP / long_side if long_side > LONG_SIDE_CAP else 1.0

    def snap(value: float) -> int:
        return max(SIZE_STEP, int(round(value * scale / SIZE_STEP)) * SIZE_STEP)

    return snap(width), snap(height)


class FalClient:
    """Minimal fal.ai queue client: submit, poll until COMPLETED, fetch result, stream download."""

    def __init__(
        self,
        api_key: str,
        client: httpx.Client | None = None,
        poll_interval_s: float = 1.0,
        timeout_s: float = 300.0,
        sleep=time.sleep,
        clock=time.monotonic,
    ) -> None:
        self._api_key = api_key
        self._poll_interval_s = poll_interval_s
        self._timeout_s = timeout_s
        self._sleep = sleep
        self._clock = clock
        self._owns_client = client is None
        if client is None:
            client = httpx.Client(timeout=httpx.Timeout(self._timeout_s, connect=10.0))
        self._client = client

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> "FalClient":
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def run(self, model_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        deadline = self._clock() + self._timeout_s
        submit = self._request_json("POST", f"{QUEUE_URL}/{model_id}", payload, deadline)
        status_url = submit.get("status_url") if isinstance(submit, dict) else None
        response_url = submit.get("response_url") if isinstance(submit, dict) else None
        request_id = submit.get("request_id") if isinstance(submit, dict) else None
        if not isinstance(status_url, str) or not isinstance(response_url, str) or not isinstance(request_id, str):
            raise ProviderError("fal submit response missing request_id/status_url/response_url", retryable=False)

        while True:
            status = self._request_json("GET", status_url, None, deadline)
            state = status.get("status") if isinstance(status, dict) else None
            if state == "COMPLETED":
                if status.get("error"):
                    raise ProviderError(f"fal request {request_id} failed: {status['error']}", retryable=False)
                return self._request_json("GET", response_url, None, deadline)
            if state not in ("IN_QUEUE", "IN_PROGRESS"):
                raise ProviderError(f"fal request {request_id} reported unknown status {state!r}", retryable=False)
            if self._clock() >= deadline:
                raise ProviderError(
                    f"fal request {request_id} did not complete within {self._timeout_s}s", retryable=True
                )
            self._sleep(self._poll_interval_s)
            if self._clock() >= deadline:
                raise ProviderError(
                    f"fal request {request_id} did not complete within {self._timeout_s}s", retryable=True
                )

    def download(self, url: str, dest: Path, max_bytes: int) -> Path:
        netguard.require_public_https(url)
        deadline = self._clock() + self._timeout_s
        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.parent / f"{dest.name}.part"
        while True:
            try:
                with self._client.stream("GET", url) as response:
                    status_code = response.status_code
                    if status_code == 429 or status_code >= 500:
                        if self._clock() >= deadline:
                            raise ProviderError(
                                f"fal download of {url} kept failing with HTTP {status_code}", retryable=True
                            )
                        self._sleep(self._poll_interval_s)
                        continue
                    if status_code >= 400:
                        raise ProviderError(f"fal download of {url} failed with HTTP {status_code}", retryable=False)
                    declared = response.headers.get("Content-Length", "")
                    if declared.isdigit() and int(declared) > max_bytes:
                        raise ProviderError(
                            f"fal download of {url} exceeds {max_bytes} bytes (declared {declared})", retryable=False
                        )
                    written = 0
                    with part.open("wb") as handle:
                        for chunk in response.iter_bytes():
                            written += len(chunk)
                            if written > max_bytes:
                                raise ProviderError(f"fal download of {url} exceeds {max_bytes} bytes", retryable=False)
                            handle.write(chunk)
                    part.replace(dest)
                    return dest
            except httpx.HTTPError as exc:
                part.unlink(missing_ok=True)
                raise ProviderError(f"fal download of {url} failed: {exc}", retryable=True) from exc
            except Exception:
                part.unlink(missing_ok=True)
                raise

    def _auth(self, url: str) -> dict[str, str]:
        # The key goes only to fal's own API hosts; result URLs may point at third-party storage.
        host = urlsplit(url).hostname or ""
        return {"Authorization": f"Key {self._api_key}"} if host == "fal.run" or host.endswith(".fal.run") else {}

    def _request_json(
        self,
        method: str,
        url: str,
        payload: dict[str, Any] | None,
        deadline: float,
    ) -> dict[str, Any]:
        while True:
            try:
                response = self._client.request(method, url, json=payload, headers=self._auth(url))
            except httpx.HTTPError as exc:
                raise ProviderError(f"fal {method} {url} failed: {exc}", retryable=True) from exc
            if response.status_code == 429 or response.status_code >= 500:
                if self._clock() >= deadline:
                    raise ProviderError(
                        f"fal {method} {url} kept failing with HTTP {response.status_code}", retryable=True
                    )
                self._sleep(self._poll_interval_s)
                continue
            if response.status_code >= 400:
                # fal explains auth and billing failures in "detail" (e.g. an exhausted balance).
                try:
                    detail = response.json().get("detail")
                except (ValueError, AttributeError):
                    detail = None
                cleaned_detail = str(detail) if detail else ""
                if self._api_key and self._api_key in cleaned_detail:
                    cleaned_detail = cleaned_detail.replace(self._api_key, "[REDACTED]")
                reason = f": {cleaned_detail[:200]}" if cleaned_detail else ""
                raise ProviderError(
                    f"fal {method} {url} failed with HTTP {response.status_code}{reason}", retryable=False
                )
            try:
                return response.json()
            except ValueError as exc:
                raise ProviderError(f"fal {method} {url} returned malformed JSON", retryable=False) from exc


class FalImageProvider:
    name = "fal_image"

    def __init__(
        self,
        client: FalClient,
        budget: CostBudget,
        model: str = "fal-ai/flux/schnell",
        price_per_megapixel: float = 0.003,
    ) -> None:
        self._client = client
        self._budget = budget
        self._model = model
        self._price_per_megapixel = _validate_positive_price(price_per_megapixel, "price_per_megapixel")

    def fetch(self, query: str, index: int, out_dir: Path, width: int, height: int) -> MediaResult:
        request_width, request_height = _fit_size(width, height)
        cost = self._price_per_megapixel * (request_width * request_height) / 1_000_000
        self._budget.charge(cost, f"fal image {query!r}")
        payload = {
            "prompt": IMAGE_PROMPT.format(query=query),
            "image_size": {"width": request_width, "height": request_height},
            "num_images": 1,
            "enable_safety_checker": True,
        }
        result = self._client.run(self._model, payload)
        image = (result.get("images") or [None])[0] if isinstance(result, dict) else None
        url = image.get("url") if isinstance(image, dict) else None
        if not isinstance(url, str):
            raise ProviderError("fal image response missing image url", retryable=False)
        content_type = image.get("content_type") if isinstance(image, dict) else None
        extension = IMAGE_EXTENSIONS.get(content_type, "png")
        dest = out_dir / f"fal_image_{index:02d}.{extension}"
        self._client.download(url, dest, MAX_IMAGE_BYTES)
        return MediaResult(
            path=dest,
            kind="image",
            provenance=Provenance(
                source=f"fal:{self._model}",
                license=IMAGE_LICENSE,
                url=None,
                author=None,
            ),
        )


class FalVideoProvider:
    name = "fal_video"

    def __init__(
        self,
        client: FalClient,
        budget: CostBudget,
        fallback: Any,
        video_scenes: int = 1,
        model: str = DEFAULT_VIDEO_MODEL,
        price_per_video: float = 0.02,
        quality: str = "default",
        high_model: str = HIGH_QUALITY_VIDEO_MODEL,
        duration_s: int = DEFAULT_HIGH_VIDEO_DURATION_S,
        price_per_second: float = DEFAULT_HIGH_VIDEO_PRICE_PER_SECOND_USD,
    ) -> None:
        if quality not in VIDEO_QUALITY_TIERS:
            raise ValueError(f"unknown video quality {quality!r}; choose one of {', '.join(VIDEO_QUALITY_TIERS)}")
        checked_video_price = _validate_positive_price(price_per_video, "price_per_video")
        checked_second_price = _validate_positive_price(price_per_second, "price_per_second")
        if quality == "high":
            _validate_high_duration(duration_s)
        self._client = client
        self._budget = budget
        self._fallback = fallback
        self._video_scenes = video_scenes
        self._model = model
        self._price_per_video = checked_video_price
        self._quality = quality
        self._high_model = high_model
        self._duration_s = duration_s
        self._price_per_second = checked_second_price
        self._video_urls_by_index: dict[int, str] = {}

    @property
    def quality(self) -> str:
        return self._quality

    @property
    def active_model(self) -> str:
        return self._high_model if self._quality == "high" else self._model

    @property
    def has_generated_audio(self) -> bool:
        return self._quality == "high"

    def video_url_for(self, index: int = 0) -> str | None:
        return self._video_urls_by_index.get(index)

    def estimate_cost(self, duration_s: int | None = None) -> float:
        """Estimated USD cost for one clip (assumes fal's 720p rate for high quality; no resolution/billing field)."""
        if self._quality == "high":
            dur = _validate_high_duration(self._duration_s if duration_s is None else duration_s)
            return round(self._price_per_second * dur, 9)
        return self._price_per_video

    def fetch(
        self,
        query: str,
        index: int,
        out_dir: Path,
        width: int,
        height: int,
        *,
        duration_s: int | None = None,
        follow_up_prompt: str | None = None,
    ) -> MediaResult:
        if index >= self._video_scenes:
            return self._fallback.fetch(query, index, out_dir, width, height)
        if self._quality == "high":
            return self._fetch_high(
                query,
                index,
                out_dir,
                width,
                height,
                duration_s=duration_s,
                follow_up_prompt=follow_up_prompt,
            )
        self._budget.charge(self.estimate_cost(), f"fal video {query!r}")
        payload = {
            "prompt": VIDEO_PROMPT.format(query=query),
            "negative_prompt": VIDEO_NEGATIVE_PROMPT,
        }
        result = self._client.run(self._model, payload)
        video = result.get("video") if isinstance(result, dict) else None
        url = video.get("url") if isinstance(video, dict) else None
        if not isinstance(url, str):
            raise ProviderError("fal video response missing video url", retryable=False)
        dest = out_dir / f"fal_video_{index:02d}.mp4"
        self._client.download(url, dest, MAX_VIDEO_BYTES)
        return MediaResult(
            path=dest,
            kind="video",
            provenance=Provenance(
                source=f"fal:{self._model}",
                license=VIDEO_LICENSE,
                url=None,
                author=None,
            ),
        )

    def _fetch_high(
        self,
        query: str,
        index: int,
        out_dir: Path,
        width: int,
        height: int,
        *,
        duration_s: int | None = None,
        follow_up_prompt: str | None = None,
    ) -> MediaResult:
        dur = _validate_high_duration(self._duration_s if duration_s is None else duration_s)
        ratio = _video_aspect_ratio(width, height)
        clip_cost = self.estimate_cost(dur)
        if follow_up_prompt is not None:
            if not follow_up_prompt.strip():
                raise ProviderError("follow-up refinement prompt must not be empty", retryable=False)
            total_cost = clip_cost * 2
            if not self._budget.can_afford(total_cost):
                self._budget.charge(total_cost, f"fal high video + refine {query!r}")
        self._budget.charge(clip_cost, f"fal high video {query!r}")
        payload = {
            "prompt": HIGH_VIDEO_PROMPT.format(query=query, aspect_ratio=ratio),
            "aspect_ratio": ratio,
            "duration": dur,
        }
        result = self._client.run(self._high_model, payload)
        video = result.get("video") if isinstance(result, dict) else None
        url = video.get("url") if isinstance(video, dict) else None
        if not isinstance(url, str):
            raise ProviderError("fal video response missing video url", retryable=False)
        self._video_urls_by_index[index] = url
        if follow_up_prompt is not None:
            return self.refine(
                follow_up_prompt,
                out_dir,
                index=index,
                video_url=url,
                duration_s=dur,
                filename=f"fal_video_{index:02d}.mp4",
            )
        dest = out_dir / f"fal_video_{index:02d}.mp4"
        self._client.download(url, dest, MAX_VIDEO_BYTES)
        return MediaResult(
            path=dest,
            kind="video",
            provenance=Provenance(
                source=f"fal:{self._high_model}",
                license=HIGH_VIDEO_LICENSE,
                url=None,
                author=None,
            ),
        )

    def refine(
        self,
        prompt: str,
        out_dir: Path,
        index: int = 0,
        *,
        video_url: str | None = None,
        duration_s: int | None = None,
        filename: str | None = None,
    ) -> MediaResult:
        """Refine a Gemini Omni Flash clip with a follow-up prompt via google/gemini-omni-flash/edit.

        Internal Python helper only (not wired to any CLI/API/pipeline entry point). Per fal's edit OpenAPI,
        editing uploaded videos is not available in the EEA, Switzerland, and the United Kingdom. fal's edit schema
        exposes no duration parameter or billing read-back, so pre-call cost is estimated from `duration_s`.
        """
        if self._quality != "high":
            raise ProviderError(
                "follow-up prompt refinement requires high quality (google/gemini-omni-flash)",
                retryable=False,
            )
        cleaned = prompt.strip() if isinstance(prompt, str) else ""
        if not cleaned:
            raise ProviderError("follow-up refinement prompt must not be empty", retryable=False)
        target_url = video_url if video_url is not None else self._video_urls_by_index.get(index)
        if not isinstance(target_url, str) or not target_url:
            raise ProviderError("cannot refine clip without a prior video_url", retryable=False)
        netguard.require_public_https(target_url)
        dur = _validate_high_duration(self._duration_s if duration_s is None else duration_s)
        cost = self.estimate_cost(dur)
        self._budget.charge(cost, f"fal refine video {cleaned!r}")
        edit_model = f"{self._high_model}/edit"
        result = self._client.run(edit_model, {"prompt": cleaned, "video_url": target_url})
        video = result.get("video") if isinstance(result, dict) else None
        url = video.get("url") if isinstance(video, dict) else None
        if not isinstance(url, str):
            raise ProviderError("fal refine response missing video url", retryable=False)
        self._video_urls_by_index[index] = url
        dest = out_dir / (filename or f"fal_video_refined_{index:02d}.mp4")
        self._client.download(url, dest, MAX_VIDEO_BYTES)
        return MediaResult(
            path=dest,
            kind="video",
            provenance=Provenance(
                source=f"fal:{edit_model}",
                license=HIGH_VIDEO_LICENSE,
                url=None,
                author=None,
            ),
        )
