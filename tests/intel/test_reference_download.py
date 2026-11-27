"""Reference page downloads through mocked subprocesses and the real media analysis path."""

import json
import logging
import os
import subprocess
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.test_agent import agent_on as agent_on
from tests.test_agent import model as model
from tests.test_agent import text
from tests.test_api_intel_profiles import FORMAT, FORMAT_JSON, REFERENCE, _evidence_video
from tests.upload_fixtures import fake_transcriber, make_video, needs_ffmpeg
from video_studio import cli, format_service, reference_service
from video_studio.config import Settings, get_settings
from video_studio.intel import reference_download as download
from video_studio.intel.profile import ProfileMediaProvider, probe_video_stream
from video_studio.render import RenderError
from video_studio.timeline import REFERENCE_ANALYSIS_ONLY, Asset, Provenance, Timeline

URL = "https://www.youtube.com/watch?v=reference88&tracking=discard-me"
CANONICAL = "https://www.youtube.com/watch?v=reference88"
AUDIT_URL = "https://youtu.be/reference88"
CHANNEL = "UC_blockable"
METADATA = {
    "id": "reference88",
    "title": "Test reference",
    "channel": "Reference channel",
    "channel_id": CHANNEL,
    "webpage_url": CANONICAL,
    "duration": 4,
    "formats": [
        {"height": 480, "vcodec": "avc1"},
        {"height": 1080, "vcodec": "avc1"},
        {"vcodec": "none"},
    ],
}


@pytest.fixture
def settings(tmp_path):
    return Settings(data_dir=tmp_path / "data", reference_downloads=True)


@pytest.fixture
def fake_yt_dlp(monkeypatch):
    """Record every yt-dlp argv and emulate its two calls, keeping local ffmpeg real."""
    popen = subprocess.Popen

    def install(*, media=b"sample", metadata=None, error="", after_metadata=None):
        calls = []

        class Child:
            returncode = 0

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                pass

            def poll(self):
                return self.returncode

            def communicate(self, timeout):
                if "--dump-single-json" in self.argv:
                    if after_metadata:
                        after_metadata()
                    return json.dumps(METADATA if metadata is None else metadata), ""
                info = Path(self.argv[self.argv.index("--load-info-json") + 1])
                stored = json.loads(info.read_bytes())
                assert "webpage_url" not in stored
                assert [fmt.get("height") for fmt in stored["formats"]] == [480, None]
                output = Path(self.argv[self.argv.index("--output") + 1].replace("%(ext)s", "mp4"))
                assert output.parent == self.cwd
                if error:
                    output.with_suffix(".mp4.part").write_bytes(media)
                    self.returncode = 1
                    return "", error
                output.write_bytes(media)
                return f"{output}\n", ""

        def create(argv, *args, **kwargs):
            if "yt_dlp" not in argv:
                return popen(argv, *args, **kwargs)
            assert isinstance(argv, list)
            assert kwargs["shell"] is False and "--no-playlist" in argv
            assert "--ignore-config" in argv
            assert "VS_SIGNING_SECRET" not in kwargs["env"]
            child = Child()
            child.argv, child.cwd = argv, kwargs["cwd"]
            calls.append(argv)
            return child

        monkeypatch.setattr(download.subprocess, "Popen", create)
        return calls

    return install


def _provider(settings, tenant=None):
    return download.YtDlpReferenceMediaProvider(tenant_id=tenant or uuid.uuid4(), settings=settings)


def _attempt(provider, url, work):
    work.mkdir(parents=True)
    try:
        return provider.fetch_profile_media(url, work)
    finally:
        download.cleanup_work(work)


def _job(settings, url=URL):
    job = reference_service.make_job(
        None, settings, uuid.uuid4(), reference_service.ProfileRequest(media_url=url), None
    )
    job.id = uuid.uuid4()
    return job


def _audits(caplog):
    return [record for record in caplog.records if getattr(record, "event", None) == "reference.download"]


@pytest.mark.parametrize(
    ("url", "enabled", "message"),
    [
        (URL, False, "inspect_reference_video"),
        ("https://www.youtube.com.evil.test/watch?v=reference88", True, "host is not allowed"),
        ("https://evil.youtube.com/watch?v=reference88", True, "host is not allowed"),
        ("https://user:password@youtube.com/watch?v=reference88", True, "host is not allowed"),
        ("https://www.youtube.com/playlist?list=playlist", True, "one reference video"),
    ],
)
def test_refuses_before_running(settings, fake_yt_dlp, tmp_path, url, enabled, message):
    calls = fake_yt_dlp()
    settings.reference_downloads = enabled
    provider = _provider(settings)
    assert isinstance(provider, ProfileMediaProvider)
    with pytest.raises(download.ReferenceDownloadError, match=message) as exc:
        _attempt(provider, url, tmp_path / "work")
    assert not exc.value.retryable and calls == []


def test_rechecks_flag_after_enqueue(settings, fake_yt_dlp):
    calls = fake_yt_dlp()
    job = _job(settings)
    settings.reference_downloads = False
    with pytest.raises(download.ReferenceDownloadError, match="inspect_reference_video"):
        reference_service.measure_job(job, settings, lambda *args: None, lambda: None)
    assert not calls


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://m.youtube.com/shorts/reference88?ignored=1", CANONICAL),
        ("https://youtu.be/reference88?ignored=1", CANONICAL),
        ("https://tiktok.com/@channel/video/123?ignored=1", "https://www.tiktok.com/@channel/video/123"),
        ("https://instagram.com/reel/abc/?ignored=1", "https://www.instagram.com/reel/abc/"),
    ],
)
def test_canonicalizes_allowed_pages(url, expected):
    assert download.page_url(url) == expected


def test_blocklist_matches_video_aliases():
    for entry, source in [
        ("https://www.tiktok.com/embed/123", "https://www.tiktok.com/@channel/video/123"),
        ("https://www.instagram.com/p/abc/", "https://www.instagram.com/reel/abc/"),
    ]:
        assert download.matches_blocklist({download.blocklist_entry(entry)}, {"url": download.page_url(source)})


@pytest.mark.parametrize(
    ("extra", "max_seconds", "message"),
    [
        ({}, 3, "no longer than 3 seconds"),
        ({"duration": None}, 3600, "known duration"),
        ({"_type": "playlist", "entries": [{}]}, 3600, "one public"),
        ({"availability": "needs_auth"}, 3600, "one public"),
        ({"live_status": "is_live"}, 3600, "one public"),
        ({"formats": [{"height": 720, "vcodec": "avc1"}]}, 3600, "480p"),
    ],
)
def test_checks_metadata_before_download(settings, fake_yt_dlp, tmp_path, extra, max_seconds, message):
    calls = fake_yt_dlp(metadata={**METADATA, **extra})
    settings.reference_max_seconds = max_seconds
    with pytest.raises(download.ReferenceDownloadError, match=message) as exc:
        _attempt(_provider(settings), URL, tmp_path / "work")
    assert not exc.value.retryable
    assert len(calls) == 1 and "--dump-single-json" in calls[0]
    assert calls[0][-1] == CANONICAL


@pytest.mark.parametrize(("entry", "metadata_calls"), [(CHANNEL, 1), (AUDIT_URL, 0)])
def test_cli_blocklist_refuses_across_tenants(
    settings, fake_yt_dlp, tmp_path, monkeypatch, capsys, entry, metadata_calls
):
    monkeypatch.setenv("VS_DATA_DIR", str(settings.data_dir))
    get_settings.cache_clear()
    calls = fake_yt_dlp()
    assert cli.main(["reference", "blocklist", "add", entry]) == 0
    assert cli.main(["reference", "blocklist", "list"]) == 0
    assert capsys.readouterr().out.strip() == download.blocklist_entry(entry)
    for number in (1, 2):
        with pytest.raises(download.ReferenceDownloadError, match="rights-holder") as exc:
            _attempt(_provider(settings), URL, tmp_path / f"work-{number}")
        assert not exc.value.retryable
    assert len(calls) == metadata_calls * 2
    assert cli.main(["reference", "blocklist", "remove", entry]) == 0
    assert cli.main(["reference", "blocklist", "list"]) == 0
    assert capsys.readouterr().out == ""


def test_daily_limit_serializes_competing_downloads_and_resets(settings, fake_yt_dlp, tmp_path, monkeypatch):
    settings.reference_daily_downloads = 1
    barrier = threading.Barrier(2)
    calls = fake_yt_dlp(after_metadata=lambda: barrier.wait(timeout=5))
    provider = _provider(settings)

    def attempt(number):
        try:
            _attempt(provider, URL, tmp_path / str(number))
        except download.ReferenceDownloadError as exc:
            assert not exc.retryable and "Daily reference download limit reached" in str(exc)
            return "limited"
        return "downloaded"

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(attempt, (1, 2))) == ["downloaded", "limited"]
    assert sum("--load-info-json" in argv for argv in calls) == 1
    with pytest.raises(download.ReferenceDownloadError, match="Daily reference download limit reached"):
        _attempt(provider, URL, tmp_path / "already-limited")
    assert len(calls) == 3

    calls = fake_yt_dlp()
    _attempt(_provider(settings), URL, tmp_path / "other-tenant")
    monkeypatch.setattr(download, "utcnow", lambda: datetime.fromisoformat("2040-01-02T00:00:00+00:00"))
    _attempt(provider, URL, tmp_path / "next-day")
    assert sum("--load-info-json" in argv for argv in calls) == 2


@pytest.mark.parametrize(
    ("stderr", "retryable"),
    [
        ("HTTP Error 429: private upstream diagnostics", True),
        ("Connection reset by peer, private upstream diagnostics", True),
        ("HTTP Error 403: private upstream diagnostics", False),
    ],
)
def test_failed_download_deletes_partial_media_and_audits(settings, fake_yt_dlp, caplog, stderr, retryable):
    caplog.set_level(logging.INFO, logger="video_studio.audit")
    job = _job(settings)
    fake_yt_dlp(error=stderr)
    with pytest.raises(download.ReferenceDownloadError) as exc:
        reference_service.measure_job(job, settings, lambda *args: None, lambda: None)
    assert exc.value.retryable is retryable and "private upstream diagnostics" not in str(exc.value)
    assert list(settings.data_dir.glob("tenants/*/intel/reference-work/*")) == []
    (entry,) = _audits(caplog)
    assert entry.tenant == str(job.tenant_id) and entry.url == AUDIT_URL
    assert entry.bytes == len(b"sample") and entry.outcome == "failed"
    assert entry.started_at <= entry.finished_at <= entry.deleted_at


def test_size_cap_and_cleanup_when_unreadable(settings, fake_yt_dlp, caplog):
    caplog.set_level(logging.INFO, logger="video_studio.audit")
    calls = fake_yt_dlp()
    settings.reference_max_bytes = 5
    job = _job(settings)
    with pytest.raises(download.ReferenceDownloadError, match="size limit") as exc:
        reference_service.measure_job(job, settings, lambda *args: None, lambda: None)
    assert not exc.value.retryable
    assert calls[1][calls[1].index("--max-filesize") + 1] == "5"

    settings.reference_max_bytes = 6
    with pytest.raises(RenderError):
        reference_service.measure_job(job, settings, lambda *args: None, lambda: None)
    assert [audit.outcome for audit in _audits(caplog)] == ["failed", "analysis_failed"]
    assert list(settings.data_dir.glob("tenants/*/intel/reference-work/*")) == []


@needs_ffmpeg
def test_cleans_audio_and_frames_when_analysis_fails(settings, fake_yt_dlp, tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="video_studio.audit")
    video = make_video(tmp_path / "reference.mp4", size="270x480")
    fake_yt_dlp(media=video.read_bytes())
    monkeypatch.setattr("video_studio.voiceover.asr_available", lambda: True)
    monkeypatch.setattr("video_studio.caption_pipeline.whisper_transcriber", lambda *_, **__: fake_transcriber())

    def fail_after_decoding(_source, work, *_):
        assert (work / "speech.wav").is_file()
        (work / "partial.jpg").write_bytes(b"partial")
        raise RenderError("frame sampling failed")

    monkeypatch.setattr(reference_service, "_frames", fail_after_decoding)
    with pytest.raises(RenderError, match="frame sampling failed"):
        reference_service.measure_job(_job(settings), settings, lambda *args: None, lambda: None)
    assert list(settings.data_dir.glob("tenants/*/intel/reference-work/*")) == []
    (entry,) = _audits(caplog)
    assert entry.outcome == "analysis_failed" and entry.deleted_at


@needs_ffmpeg
def test_profile_uses_asr_and_frames_and_cleans_every_work_file(settings, fake_yt_dlp, tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="video_studio.audit")
    video = _evidence_video(tmp_path, size="270x480")
    calls = fake_yt_dlp(media=video.read_bytes())
    monkeypatch.setattr("video_studio.voiceover.asr_available", lambda: True)
    transcribe = fake_transcriber()
    monkeypatch.setattr("video_studio.caption_pipeline.whisper_transcriber", lambda *_, **__: transcribe)
    job = _job(settings)
    measured, evidence = reference_service.measure_job(job, settings, lambda *args: None, lambda: None)
    assert measured.word_count == 5 and measured.wpm == pytest.approx(75)
    assert measured.duration_s == 4 and (measured.width, measured.height) == (270, 480)
    assert probe_video_stream(video).has_audio
    captions = subprocess.check_output(
        ["ffmpeg", "-v", "error", "-i", str(video), "-map", "0:s:0", "-f", "srt", "-"], text=True
    )
    assert "Look at these five words." in captions
    assert measured.provenance == evidence["provenance"] == REFERENCE_ANALYSIS_ONLY
    assert len(evidence["frames"]) == 4 and evidence["source"]["channel_id"] == CHANNEL
    assert calls[1][calls[1].index("--format") + 1] == "bv*[height<=480]+ba/b[height<=480]/b"
    assert transcribe.calls and not transcribe.calls[0][0].exists()
    assert list(settings.data_dir.glob("tenants/*/intel/reference-work/*")) == []
    (entry,) = _audits(caplog)
    assert entry.bytes == video.stat().st_size and entry.outcome == "succeeded"
    assert entry.started_at <= entry.finished_at <= entry.deleted_at
    output = reference_service.persist(job, settings, measured, evidence)
    ref = reference_service.ReferenceProfileOut(id=job.id, provenance=output["provenance"], profile=measured)
    request = format_service.FormatRequest(reference_profile_id=job.id)
    messages, frames = format_service._messages(None, settings, job.tenant_id, request, ref)
    content = messages[0]["content"]
    data = json.loads(content[0]["text"])["untrusted_data"]
    assert data["transcript"] == "Hello world. This is fast!"
    assert data["metadata"]["title"] == "Test reference"
    assert len(content[1:]) == frames == 4 and all(item["type"] == "image" for item in content[1:])
    asset = Asset(
        id="ref",
        kind="video",
        path="media.mp4",
        sha256="0" * 64,
        provenance=Provenance(source="http", license=output["provenance"]),
    )
    with pytest.raises(ValueError, match=REFERENCE_ANALYSIS_ONLY):
        Timeline(duration_ms=1000, assets=[asset], items=[])

    folder = settings.data_dir / "tenants" / str(job.tenant_id) / "intel" / "profiles" / str(job.id)
    old = time.time() - reference_service.EVIDENCE_TTL_S - 60
    for path in folder.iterdir():
        os.utime(path, (old, old))
    assert reference_service.sweep(settings) == 1
    kept = reference_service.read_evidence(settings, job.tenant_id, job.id)
    assert kept["transcript"] == data["transcript"] and "frames" not in kept
    assert set(path.name for path in folder.iterdir()) == {reference_service.SOURCE_EVIDENCE, "profile.json"}


def test_sweep_audits_interrupted_download(settings, fake_yt_dlp, caplog):
    caplog.set_level(logging.INFO, logger="video_studio.audit")
    fake_yt_dlp()
    provider = _provider(settings)
    root = settings.data_dir / "tenants" / str(provider.tenant_id) / "intel" / "reference-work"
    abandoned, active = root / "abandoned", root / "active"
    abandoned.mkdir(parents=True)
    active.mkdir()
    staged = provider.fetch_profile_media(URL, abandoned)
    assert staged.provenance == REFERENCE_ANALYSIS_ONLY
    old = time.time() - reference_service.EVIDENCE_TTL_S - 60
    os.utime(abandoned, (old, old))
    assert reference_service.sweep(settings) == 1
    assert not abandoned.exists() and active.exists()
    (entry,) = _audits(caplog)
    assert entry.outcome == "abandoned" and entry.url == AUDIT_URL and entry.deleted_at


def test_purge_removes_matching_profiles_across_tenants(settings, monkeypatch):
    jobs = {}
    folders = []
    for channel in (CHANNEL, CHANNEL, "different"):
        job = _job(settings)
        folder = settings.data_dir / "tenants" / str(job.tenant_id) / "intel" / "profiles" / str(job.id)
        folder.mkdir(parents=True)
        (folder / reference_service.SOURCE_EVIDENCE).write_text(json.dumps({"source": {"channel_id": channel}}))
        for name in ("frames", "profile", "format"):
            (folder / f"{name}.json").write_text("{}")
        job.result = {"profile_id": str(job.id)}
        jobs[job.id] = job
        folders.append(folder)

    def select_job(query):
        parameters = query.compile().params
        job = jobs[parameters["id_1"]]
        assert job.tenant_id == parameters["tenant_id_1"]
        return job

    @contextmanager
    def session_scope():
        yield SimpleNamespace(scalar=select_job)

    monkeypatch.setattr(reference_service, "session_scope", session_scope)
    assert reference_service.purge_blocked(settings, CHANNEL) == 2
    for job, folder in zip(jobs.values(), folders, strict=True):
        if folder == folders[-1]:
            assert job.purged_at is None and len(list(folder.iterdir())) == 4
        else:
            assert job.purged_at and job.result is None and list(folder.iterdir()) == []


@needs_ffmpeg
@pytest.mark.db
def test_page_job_api_and_rights_holder_purge(client, make_tenant, tmp_path, monkeypatch, fake_yt_dlp, model):
    tenant, headers = make_tenant()
    _, other = make_tenant()
    monkeypatch.setenv("VS_REFERENCE_DOWNLOADS", "true")
    get_settings.cache_clear()
    video = make_video(tmp_path / "reference.mp4", size="270x480")
    fake_yt_dlp(media=video.read_bytes())
    monkeypatch.setattr("video_studio.voiceover.asr_available", lambda: True)
    monkeypatch.setattr("video_studio.caption_pipeline.whisper_transcriber", lambda *_, **__: fake_transcriber())

    response = client.post(REFERENCE, json={"media_url": URL}, headers=headers)
    assert response.status_code == 202, response.text
    job = response.json()
    assert job["status"] == "succeeded" and job["result"]["provenance"] == REFERENCE_ANALYSIS_ONLY
    ref_url = f"{REFERENCE}/{job['id']}"
    assert client.get(ref_url, headers=headers).json()["profile"]["wpm"] == pytest.approx(75)
    assert client.get(ref_url, headers=other).status_code == 404
    assert client.get(f"/v1/jobs/{job['id']}/files", headers=headers).json()["files"] == {}
    wire = model(text(json.dumps(FORMAT_JSON)))
    out = client.post(FORMAT, json={"reference_profile_id": job["id"]}, headers=headers)
    assert out.status_code == 201 and out.json()["provenance"] == REFERENCE_ANALYSIS_ONLY, out.text
    content = wire.requests[0]["messages"][0]["content"]
    assert len(content) == 5
    private = reference_service.read_evidence(get_settings(), uuid.UUID(tenant), uuid.UUID(job["id"]))
    assert "frames" not in private and private["transcript"] == "Hello world. This is fast!"

    assert cli.main(["reference", "blocklist", "add", CHANNEL, "--purge"]) == 0
    assert client.get(ref_url, headers=headers).status_code == 404
    assert client.get(REFERENCE, headers=headers).json() == []
    assert client.get(f"{FORMAT}/{job['id']}", headers=headers).status_code == 404
    assert not reference_service.read_evidence(get_settings(), uuid.UUID(tenant), uuid.UUID(job["id"]))
