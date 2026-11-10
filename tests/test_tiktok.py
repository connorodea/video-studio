"""TikTok Content Posting API adapter (UPS-683, slice 1). Every request goes through httpx.MockTransport: no network."""

import json

import httpx
import pytest

from video_studio import publisher
from video_studio.publisher import Publisher, PublishError
from video_studio.tiktok import CHUNK_BYTES, TikTokPublisher

TOKEN = "act.tt-SECRET-token-value-1234567890"
UPLOAD_URL = "https://open-upload.tiktokapis.com/video/?upload_id=abc123&X-Amz=1"
PUBLISH_ID = "v_pub_url~v2.1234567890"
MIB = 1024 * 1024


def _video(tmp_path, size: int):
    path = tmp_path / "video.mp4"
    path.write_bytes(bytes(i % 251 for i in range(size)))
    return path


class FakeTikTok:
    """Routes the three TikTok endpoints. Each test sets the responses it needs; every call is recorded."""

    def __init__(self, *, init=None, chunk_statuses=None, status=None):
        self.calls: list[httpx.Request] = []
        self.chunks: list[bytes] = []
        self.init_response = init or (
            200,
            {
                "data": {"publish_id": PUBLISH_ID, "upload_url": UPLOAD_URL},
                "error": {"code": "ok", "message": "", "log_id": "l1"},
            },
        )
        self.chunk_statuses = list(chunk_statuses or [])
        self.status_response = status or (
            200,
            {"data": {"status": "PUBLISH_COMPLETE"}, "error": {"code": "ok", "message": "", "log_id": "l2"}},
        )

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        url = str(request.url)
        if url == "https://open.tiktokapis.com/v2/post/publish/video/init/":
            code, body = self.init_response
            return httpx.Response(code, json=body)
        if url == UPLOAD_URL:
            self.chunks.append(request.content)
            if self.chunk_statuses:
                code, body = self.chunk_statuses.pop(0)
                return httpx.Response(code, json=body) if body is not None else httpx.Response(code)
            last = request.headers["Content-Range"].split("/")[0].split(" ")[1].split("-")[1]
            total = int(request.headers["Content-Range"].split("/")[1])
            return httpx.Response(201 if int(last) + 1 == total else 206)
        if url == "https://open.tiktokapis.com/v2/post/publish/status/fetch/":
            code, body = self.status_response
            return httpx.Response(code, json=body)
        raise AssertionError(f"unexpected request to {url}")

    def transport(self):
        return httpx.MockTransport(self)

    def init_body(self) -> dict:
        init = next(c for c in self.calls if str(c.url).endswith("/video/init/"))
        return json.loads(init.content)


def _err(code: str, message: str = "") -> dict:
    return {"error": {"code": code, "message": message, "log_id": "log"}}


def _no_sleep(_seconds: float) -> None:
    return None


def _publisher(fake: FakeTikTok, sleeps: list | None = None) -> TikTokPublisher:
    return TikTokPublisher(
        TOKEN,
        transport=fake.transport(),
        sleep=(sleeps.append if sleeps is not None else _no_sleep),
    )


def test_tiktok_satisfies_the_common_publisher_protocol():
    pub = TikTokPublisher(TOKEN)
    assert isinstance(pub, Publisher)
    assert pub.platform == "tiktok"
    assert "tiktok" in publisher.PLATFORMS
    assert isinstance(publisher.publisher_for("tiktok", TOKEN), TikTokPublisher)
    with pytest.raises(PublishError) as exc:
        publisher.publisher_for("myspace", TOKEN)
    assert exc.value.kind == "unsupported_platform"


# --- happy path ----------------------------------------------------------------------------------------------------


def test_single_chunk_direct_post_happy_path(tmp_path):
    video = _video(tmp_path, 1 * MIB)
    fake = FakeTikTok()

    publish_id = _publisher(fake).publish(video, title="Quiet morning #shorts", privacy="SELF_ONLY")

    assert publish_id == PUBLISH_ID
    init = fake.init_body()
    assert init["post_info"] == {
        "title": "Quiet morning #shorts",
        "privacy_level": "SELF_ONLY",
        "disable_duet": False,
        "disable_comment": False,
        "disable_stitch": False,
    }
    assert init["source_info"] == {
        "source": "FILE_UPLOAD",
        "video_size": 1 * MIB,
        "chunk_size": 1 * MIB,
        "total_chunk_count": 1,
    }
    init_request = fake.calls[0]
    assert init_request.headers["Authorization"] == f"Bearer {TOKEN}"
    assert fake.chunks == [video.read_bytes()]
    upload = fake.calls[1]
    assert upload.method == "PUT"
    assert upload.headers["Content-Type"] == "video/mp4"
    assert upload.headers["Content-Range"] == f"bytes 0-{MIB - 1}/{MIB}"
    assert "authorization" not in {k.lower() for k in upload.headers}


def test_large_video_uploads_in_ordered_chunks(tmp_path):
    size = CHUNK_BYTES + 2 * MIB
    video = _video(tmp_path, size)
    fake = FakeTikTok()
    progress: list[float] = []

    publish_id = _publisher(fake).publish(video, title="Long", privacy="SELF_ONLY", on_progress=progress.append)

    assert publish_id == PUBLISH_ID
    assert fake.init_body()["source_info"]["total_chunk_count"] == 2
    ranges = [c.headers["Content-Range"] for c in fake.calls[1:]]
    assert ranges == [
        f"bytes 0-{CHUNK_BYTES - 1}/{size}",
        f"bytes {CHUNK_BYTES}-{size - 1}/{size}",
    ]
    assert b"".join(fake.chunks) == video.read_bytes()
    assert progress[-1] == 1.0


def test_status_reports_published_and_failed(tmp_path):
    fake = FakeTikTok(status=(200, {"data": {"status": "PUBLISH_COMPLETE"}, "error": {"code": "ok"}}))
    assert _publisher(fake).status(PUBLISH_ID).state == "published"

    failed = FakeTikTok(
        status=(200, {"data": {"status": "FAILED", "fail_reason": "video_duration_too_short"}, "error": {"code": "ok"}})
    )
    result = _publisher(failed).status(PUBLISH_ID)
    assert result.state == "failed" and result.reason == "video_duration_too_short"

    processing = FakeTikTok(status=(200, {"data": {"status": "PROCESSING_UPLOAD"}, "error": {"code": "ok"}}))
    assert _publisher(processing).status(PUBLISH_ID).state == "processing"


# --- expired or revoked token --------------------------------------------------------------------------------------


def test_expired_token_is_a_clear_non_retryable_auth_error(tmp_path):
    video = _video(tmp_path, 1 * MIB)
    fake = FakeTikTok(init=(401, _err("access_token_invalid", f"token {TOKEN} expired")))

    with pytest.raises(PublishError) as exc:
        _publisher(fake).publish(video, title="t", privacy="SELF_ONLY")

    assert exc.value.kind == "auth"
    assert exc.value.retryable is False
    assert exc.value.outcome_unknown is False
    assert "reconnect TikTok" in str(exc.value)
    assert TOKEN not in str(exc.value)
    assert len(fake.calls) == 1  # no upload was attempted with a dead token


def test_token_rejected_inside_a_200_envelope_is_still_auth(tmp_path):
    video = _video(tmp_path, 1 * MIB)
    fake = FakeTikTok(init=(200, _err("access_token_invalid")))
    with pytest.raises(PublishError) as exc:
        _publisher(fake).publish(video, title="t", privacy="SELF_ONLY")
    assert exc.value.kind == "auth" and not exc.value.retryable


def test_missing_publish_video_scope_is_refused_as_auth(tmp_path):
    video = _video(tmp_path, 1 * MIB)
    fake = FakeTikTok(init=(403, _err("scope_not_authorized")))
    with pytest.raises(PublishError) as exc:
        _publisher(fake).publish(video, title="t", privacy="SELF_ONLY")
    assert exc.value.kind == "auth" and not exc.value.retryable
    assert "video.publish" in str(exc.value)


# --- upstream failures ---------------------------------------------------------------------------------------------


def test_upstream_5xx_on_init_is_retryable_and_names_no_body(tmp_path):
    video = _video(tmp_path, 1 * MIB)
    fake = FakeTikTok(init=(503, {"error": {"code": "internal", "message": f"upstream echoed {TOKEN}"}}))

    with pytest.raises(PublishError) as exc:
        _publisher(fake).publish(video, title="t", privacy="SELF_ONLY")

    assert exc.value.kind == "network"
    assert exc.value.retryable is True
    assert exc.value.outcome_unknown is False  # nothing was created yet
    assert TOKEN not in str(exc.value)
    assert "upstream echoed" not in str(exc.value)


def test_a_transient_chunk_failure_is_retried_in_process(tmp_path):
    video = _video(tmp_path, 1 * MIB)
    fake = FakeTikTok(chunk_statuses=[(500, None), (502, None)])
    sleeps: list[float] = []

    assert _publisher(fake, sleeps).publish(video, title="t", privacy="SELF_ONLY") == PUBLISH_ID

    # Two failed PUTs, then the same bytes went through: no second init, so no duplicate post.
    assert len([c for c in fake.calls if str(c.url).endswith("/video/init/")]) == 1
    assert len(fake.chunks) == 3
    assert all(c == video.read_bytes() for c in fake.chunks)
    assert sleeps == [1, 2]


def test_persistent_chunk_failure_is_retryable_with_unknown_outcome(tmp_path):
    video = _video(tmp_path, 1 * MIB)
    fake = FakeTikTok(chunk_statuses=[(500, None)] * 10)

    with pytest.raises(PublishError) as exc:
        _publisher(fake, []).publish(video, title="t", privacy="SELF_ONLY")

    assert exc.value.kind == "network"
    assert exc.value.retryable is True
    assert exc.value.outcome_unknown is True  # the last chunk may have landed before the connection failed


def test_rate_limit_is_retryable(tmp_path):
    video = _video(tmp_path, 1 * MIB)
    fake = FakeTikTok(init=(429, _err("rate_limit_exceeded")))
    with pytest.raises(PublishError) as exc:
        _publisher(fake).publish(video, title="t", privacy="SELF_ONLY")
    assert exc.value.kind == "rate_limited" and exc.value.retryable


def test_a_client_error_on_the_upload_is_a_permanent_rejection(tmp_path):
    video = _video(tmp_path, 1 * MIB)
    fake = FakeTikTok(chunk_statuses=[(400, _err("invalid_file_upload"))])
    with pytest.raises(PublishError) as exc:
        _publisher(fake).publish(video, title="t", privacy="SELF_ONLY")
    assert exc.value.kind == "rejected" and exc.value.retryable is False
    assert "invalid_file_upload" in str(exc.value)


def test_upload_url_off_tiktok_is_refused_before_any_bytes_are_sent(tmp_path):
    video = _video(tmp_path, 1 * MIB)
    fake = FakeTikTok(
        init=(
            200,
            {"data": {"publish_id": PUBLISH_ID, "upload_url": "https://evil.example.com/up"}, "error": {"code": "ok"}},
        )
    )
    with pytest.raises(PublishError) as exc:
        _publisher(fake).publish(video, title="t", privacy="SELF_ONLY")
    assert exc.value.kind == "bad_response"
    assert fake.chunks == []


def test_unparseable_init_answer_is_bad_response(tmp_path):
    video = _video(tmp_path, 1 * MIB)
    fake = FakeTikTok(init=(200, {"error": {"code": "ok"}}))
    with pytest.raises(PublishError) as exc:
        _publisher(fake).publish(video, title="t", privacy="SELF_ONLY")
    assert exc.value.kind == "bad_response"


# --- inputs refused locally -----------------------------------------------------------------------------------------


def test_bad_inputs_never_reach_the_network(tmp_path):
    fake = FakeTikTok()
    pub = _publisher(fake)
    with pytest.raises(PublishError) as missing:
        pub.publish(tmp_path / "nope.mp4", title="t", privacy="SELF_ONLY")
    assert missing.value.kind == "missing_file"

    video = _video(tmp_path, 1 * MIB)
    with pytest.raises(PublishError) as empty_title:
        pub.publish(video, title="", privacy="SELF_ONLY")
    assert empty_title.value.kind == "rejected"

    with pytest.raises(PublishError) as long_title:
        pub.publish(video, title="x" * 2201, privacy="SELF_ONLY")
    assert long_title.value.kind == "rejected"

    with pytest.raises(PublishError) as bad_privacy:
        pub.publish(video, title="t", privacy="PUBLIC_ON_MARS")
    assert bad_privacy.value.kind == "rejected"

    with pytest.raises(PublishError) as bad_id:
        pub.status("../../etc")
    assert bad_id.value.kind == "rejected"

    assert fake.calls == []


def test_default_privacy_is_self_only(tmp_path):
    video = _video(tmp_path, 1 * MIB)
    fake = FakeTikTok()
    _publisher(fake).publish(video, title="t")
    assert fake.init_body()["post_info"]["privacy_level"] == "SELF_ONLY"
