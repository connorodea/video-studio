"""Extended real E2E CLI tests: `drafts render`, `export`, `batch`, `experiment`, `cancel`, `ask`, `clips`, `scenes`."""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest

from tests.e2e_cli.conftest import E2EServer, ffprobe_json

pytestmark = pytest.mark.e2e

_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def test_clips_and_scenes_local_commands(e2e_server: E2EServer, sample_mp4: Path, tmp_path: Path) -> None:
    srt_file = tmp_path / "sample.srt"
    srt_file.write_text(
        "1\n00:00:00,000 --> 00:00:12,000\nHere is a surprising fact about ocean tides.\n\n"
        "2\n00:00:12,000 --> 00:00:26,000\nThe moon pulls water toward it twice every day!\n",
        encoding="utf-8",
    )
    clips = e2e_server.run_cli("clips", str(srt_file), "--min", "15", "--max", "30", "--json").assert_ok("clips --json")
    data = clips.json()
    assert isinstance(data, list) and len(data) >= 1
    assert "score" in data[0]

    scenes = e2e_server.run_cli("scenes", str(sample_mp4)).assert_ok("scenes")
    assert "Scene 1:" in scenes.stdout


def test_ask_reports_agent_off_cleanly(e2e_server: E2EServer) -> None:
    # Server has VS_AGENT_ENABLED=false by default: `ask` must exit 1 with a friendly message (no traceback).
    res = e2e_server.run_cli("ask", "make a video about tides")
    assert res.returncode == 1
    assert "agent is off" in res.combined.lower()
    assert "Traceback" not in res.combined


def test_channels_credential_remove_when_unset(e2e_server: E2EServer) -> None:
    _, api_key = e2e_server.create_tenant("e2e-cred-remove")
    ch = e2e_server.run_cli("channels", "create", "e2e-cred-ch", "--name", "Cred Channel", api_key=api_key).assert_ok(
        "channels create"
    )
    profile_id = _UUID_RE.findall(ch.stdout)[0]

    res = e2e_server.run_cli("channels", "credential", "remove", profile_id, "--yes", api_key=api_key).assert_ok(
        "channels credential remove --yes"
    )
    assert "disconnected" in res.stdout


def test_drafts_render_export_and_cancel(e2e_server: E2EServer, tmp_path: Path) -> None:
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg/ffprobe not installed")
    if not shutil.which("espeak-ng") and not shutil.which("espeak"):
        pytest.skip("espeak-ng/espeak not installed")

    _, api_key = e2e_server.create_tenant("e2e-draft-export")
    script_file = tmp_path / "short.txt"
    script_file.write_text(
        "[ocean] The moon pulls the ocean.\n\n[shore] Water rises twice each day.\n",
        encoding="utf-8",
    )
    draft = e2e_server.run_cli(
        "drafts", "create", "Short tides", "--script-file", str(script_file), api_key=api_key
    ).assert_ok("drafts create")
    draft_id = _UUID_RE.findall(draft.stdout)[0]

    rendered = e2e_server.run_cli(
        "drafts", "render", draft_id, "--template", "bold", "--no-effects", api_key=api_key, timeout=60.0
    ).assert_ok("drafts render")
    job_id = _UUID_RE.findall(rendered.stdout)[0]

    # Wait for the asynchronously queued draft render to finish before exporting.
    e2e_server.run_cli("watch", job_id, api_key=api_key, timeout=180.0).assert_ok("watch draft render job")

    # Re-export the succeeded job as square (1080x1080) and ffprobe the output.
    exp_dir = tmp_path / "export-square"
    e2e_server.run_cli(
        "export", job_id, "--preset", "square", "--out", str(exp_dir), api_key=api_key, timeout=180.0
    ).assert_ok("export --preset square")
    mp4s = list(exp_dir.rglob("output.mp4"))
    assert len(mp4s) == 1, f"expected exported output.mp4 under {exp_dir}; found {mp4s}"
    info = ffprobe_json(mp4s[0])
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    assert (int(v["width"]), int(v["height"])) == (1080, 1080)

    # Cancelling an already-succeeded job should fail cleanly (non-zero, no traceback).
    cancelled = e2e_server.run_cli("cancel", job_id, api_key=api_key)
    assert cancelled.returncode != 0
    assert "Traceback" not in cancelled.combined


def test_batch_and_experiment(e2e_server: E2EServer, tmp_path: Path) -> None:
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg/ffprobe not installed")
    if not shutil.which("espeak-ng") and not shutil.which("espeak"):
        pytest.skip("espeak-ng/espeak not installed")

    _, api_key = e2e_server.create_tenant("e2e-batch-exp")

    topics_file = tmp_path / "topics.txt"
    topics_file.write_text("How rainbows form in rain\n", encoding="utf-8")
    batch_res = e2e_server.run_cli(
        "batch", str(topics_file), "--name", "e2e-mini-batch", "--template", "bold", api_key=api_key, timeout=180.0
    ).assert_ok("batch")
    assert "1/1 succeeded" in batch_res.stdout

    exp_res = e2e_server.run_cli(
        "experiment",
        "create",
        "Why sky is blue",
        "--templates",
        "bold,minimal",
        api_key=api_key,
        timeout=180.0,
    ).assert_ok("experiment create")
    exp_ids = _UUID_RE.findall(exp_res.stdout)
    assert exp_ids, f"expected experiment UUID in stdout: {exp_res.stdout}"
    exp_id = exp_ids[0]

    show = e2e_server.run_cli("experiment", "show", exp_id, api_key=api_key).assert_ok("experiment show")
    assert exp_id in show.stdout

    rec = e2e_server.run_cli(
        "experiment",
        "record",
        exp_id,
        "--variant",
        "A",
        "--impressions",
        "200",
        "--views",
        "80",
        "--likes",
        "15",
        "--watch-seconds",
        "12.5",
        api_key=api_key,
    ).assert_ok("experiment record")
    assert "200" in rec.stdout and "80" in rec.stdout
