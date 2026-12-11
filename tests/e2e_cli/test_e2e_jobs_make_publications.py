"""Real E2E CLI tests for `make` (real offline MP4 + ffprobe), `jobs`, `watch`, `show`, `publications`, and `purge`."""

from __future__ import annotations

import json
import re
import shutil
import uuid
from pathlib import Path

import pytest

from tests.e2e_cli.conftest import E2EServer, ffprobe_json

pytestmark = pytest.mark.e2e

_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def _assert_valid_portrait_mp4(mp4: Path) -> dict:
    assert mp4.is_file() and mp4.stat().st_size > 1024, f"MP4 missing or empty: {mp4}"
    info = ffprobe_json(mp4)
    streams = info.get("streams") or []
    video_streams = [s for s in streams if s.get("codec_type") == "video"]
    audio_streams = [s for s in streams if s.get("codec_type") == "audio"]

    assert len(video_streams) == 1, f"expected 1 video stream, got {video_streams}"
    v = video_streams[0]
    assert v.get("codec_name") == "h264", f"unexpected video codec: {v}"
    dims = (int(v["width"]), int(v["height"]))
    assert dims == (1080, 1920), f"expected 9:16 1080x1920, got {dims}"

    assert len(audio_streams) == 1, f"expected 1 audio stream, got {audio_streams}"
    a = audio_streams[0]
    assert a.get("codec_name") == "aac", f"unexpected audio codec: {a}"

    duration = float(info["format"]["duration"])
    assert 0.5 < duration < 120.0, f"unexpected duration: {duration}s"
    return info


def test_make_offline_mp4_jobs_show_publications_and_purge(e2e_server: E2EServer, tmp_path: Path) -> None:
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg/ffprobe not installed")
    if not shutil.which("espeak-ng") and not shutil.which("espeak"):
        pytest.skip("espeak-ng/espeak not installed")

    _, api_key = e2e_server.create_tenant("e2e-make-pub")

    # 1. Create a tiny 2-sentence script so offline espeak + procedural ffmpeg finishes quickly.
    script_file = tmp_path / "tides.txt"
    script_file.write_text(
        "[ocean waves] The moon pulls on Earth's oceans.\n\n[coastline] That gravity creates two tides every day.\n",
        encoding="utf-8",
    )
    out_dir = tmp_path / "make-out"

    made = e2e_server.run_cli(
        "make",
        "How ocean tides work",
        "--script-file",
        str(script_file),
        "--template",
        "bold",
        "--no-effects",
        "--out",
        str(out_dir),
        api_key=api_key,
        timeout=180.0,
    ).assert_ok("video-studio make")

    job_ids = _UUID_RE.findall(made.stdout)
    assert job_ids, f"expected job UUID in make output: {made.stdout}"
    job_id = job_ids[0]

    # Locate downloaded output.mp4, captions.srt, and timeline.json.
    mp4_matches = list(out_dir.rglob("output.mp4"))
    assert len(mp4_matches) == 1, f"expected output.mp4 under {out_dir}; found {mp4_matches}"
    job_out_dir = mp4_matches[0].parent
    _assert_valid_portrait_mp4(mp4_matches[0])

    srt_path = job_out_dir / "captions.srt"
    assert srt_path.is_file(), "captions.srt missing"
    srt_text = srt_path.read_text(encoding="utf-8")
    assert "-->" in srt_text, f"invalid SRT content: {srt_text[:200]}"

    timeline_path = job_out_dir / "timeline.json"
    assert timeline_path.is_file(), "timeline.json missing"
    timeline_data = json.loads(timeline_path.read_text(encoding="utf-8"))
    assert timeline_data.get("duration_ms", 0) > 0

    # 2. `jobs` list shows our succeeded job.
    jobs_res = e2e_server.run_cli("jobs", "--limit", "10", api_key=api_key).assert_ok("jobs --limit 10")
    assert job_id[:8] in jobs_res.stdout
    assert "succeeded" in jobs_res.stdout

    # 3. `watch` returns 0 immediately on an already-succeeded job.
    e2e_server.run_cli("watch", job_id, api_key=api_key).assert_ok("watch succeeded job")

    # 4. `show` downloads the finished job into a fresh directory and ffprobe confirms playable MP4.
    show_dir = tmp_path / "show-out"
    e2e_server.run_cli("show", job_id, "--out", str(show_dir), api_key=api_key).assert_ok("show job")
    show_mp4s = list(show_dir.rglob("output.mp4"))
    assert len(show_mp4s) == 1, f"expected output.mp4 from `show`; found {show_mp4s}"
    _assert_valid_portrait_mp4(show_mp4s[0])

    # Unknown job id fails non-zero.
    missing_show = e2e_server.run_cli("show", str(uuid.uuid4()), "--out", str(tmp_path / "missing"), api_key=api_key)
    assert missing_show.returncode != 0

    # 5. Publications lifecycle against the real succeeded job + a real channel profile.
    ch_res = e2e_server.run_cli(
        "channels",
        "create",
        "e2e-pub-channel",
        "--name",
        "E2E Pub Channel",
        "--youtube-channel-id",
        "UC1234567890123456789012",
        api_key=api_key,
    ).assert_ok("channels create for publications")
    channel_id = _UUID_RE.findall(ch_res.stdout)[0]

    e2e_server.run_cli("publications", "list", api_key=api_key).assert_ok("publications list empty")

    pub_created = e2e_server.run_cli(
        "publications",
        "create",
        job_id,
        "--channel",
        channel_id,
        "--title",
        "How Ocean Tides Work",
        "--description",
        "E2E test publication",
        "--tags",
        "tides,ocean,science",
        "--privacy",
        "private",
        api_key=api_key,
    ).assert_ok("publications create")
    pub_ids = _UUID_RE.findall(pub_created.stdout)
    assert pub_ids, f"expected publication UUID in stdout: {pub_created.stdout}"
    pub_id = pub_ids[0]
    assert "draft" in pub_created.stdout

    pub_list = e2e_server.run_cli(
        "publications",
        "list",
        "--channel",
        channel_id,
        "--state",
        "draft",
        api_key=api_key,
    ).assert_ok("publications list filtered")
    assert pub_id in pub_list.stdout

    pub_show = e2e_server.run_cli("publications", "show", pub_id, api_key=api_key).assert_ok("publications show")
    pub_data = pub_show.json()
    assert pub_data["id"] == pub_id
    assert pub_data["state"] == "draft"
    assert pub_data["metadata"]["title"] == "How Ocean Tides Work"

    pub_edit = e2e_server.run_cli(
        "publications",
        "edit",
        pub_id,
        "--title",
        "How Ocean Tides Work (Updated)",
        "--privacy",
        "unlisted",
        api_key=api_key,
    ).assert_ok("publications edit")
    assert "v2" in pub_edit.stdout

    pub_submit = e2e_server.run_cli("publications", "submit", pub_id, api_key=api_key).assert_ok("publications submit")
    assert "awaiting_review" in pub_submit.stdout

    pub_cancel = e2e_server.run_cli("publications", "cancel", pub_id, api_key=api_key).assert_ok("publications cancel")
    assert "canceled" in pub_cancel.stdout

    # 6. `purge` deletes the job's video files from the server cleanly.
    purged = e2e_server.run_cli("purge", job_id, "--yes", api_key=api_key).assert_ok("purge job")
    assert "files deleted" in purged.stdout
