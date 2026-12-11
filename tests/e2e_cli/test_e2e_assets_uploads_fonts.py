"""Real E2E CLI tests for `assets`, `uploads`, and `fonts` create/list/show/delete commands."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.e2e_cli.conftest import E2EServer

pytestmark = pytest.mark.e2e

_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_TEST_TTF = Path(__file__).resolve().parents[1] / "fixtures" / "fonts" / "VSTestBlocks.ttf"


def test_assets_upload_list_delete(e2e_server: E2EServer, sample_mp4: Path) -> None:
    _, api_key = e2e_server.create_tenant("e2e-assets")

    empty_json = e2e_server.run_cli("assets", "list", "--json", api_key=api_key).assert_ok("assets list --json empty")
    assert empty_json.json() == []

    empty_txt = e2e_server.run_cli("assets", "list", api_key=api_key).assert_ok("assets list empty")
    assert "no assets yet" in empty_txt.stdout

    up = e2e_server.run_cli(
        "assets",
        "upload",
        str(sample_mp4),
        "--tags",
        "ocean,tides",
        "--license",
        "CC0",
        "--author",
        "e2e-bot",
        api_key=api_key,
    ).assert_ok("assets upload")
    # Server normalizes underscores to hyphens in asset names (sample_clip.mp4 -> sample-clip.mp4).
    expected_name = sample_mp4.name.replace("_", "-")
    assert expected_name in up.stdout

    listed = e2e_server.run_cli("assets", "list", "--json", api_key=api_key).assert_ok("assets list --json")
    rows = listed.json()
    assert len(rows) == 1
    assert rows[0]["name"] == expected_name
    assert rows[0]["size_bytes"] == sample_mp4.stat().st_size
    assert {"ocean", "tides"}.issubset(set(rows[0]["tags"]))
    assert rows[0]["license"] == "CC0"
    assert rows[0]["author"] == "e2e-bot"

    table = e2e_server.run_cli("assets", "list", api_key=api_key).assert_ok("assets list table")
    assert expected_name in table.stdout

    deleted = e2e_server.run_cli("assets", "delete", expected_name, "--yes", api_key=api_key).assert_ok("assets delete")
    assert expected_name in deleted.stdout

    after = e2e_server.run_cli("assets", "list", "--json", api_key=api_key).assert_ok("assets list after delete")
    assert after.json() == []


def test_uploads_add_list_delete_video_and_audio(
    e2e_server: E2EServer,
    sample_mp4: Path,
    sample_wav: Path,
) -> None:
    _, api_key = e2e_server.create_tenant("e2e-uploads")

    empty = e2e_server.run_cli("uploads", "list", api_key=api_key).assert_ok("uploads list empty")
    assert "no uploads" in empty.stdout

    added_video = e2e_server.run_cli("uploads", "add", str(sample_mp4), api_key=api_key).assert_ok("uploads add mp4")
    assert "ready" in added_video.stdout
    video_ids = _UUID_RE.findall(added_video.stdout)
    assert video_ids, f"expected upload UUID in stdout: {added_video.stdout}"
    video_upload_id = video_ids[0]

    added_audio = e2e_server.run_cli("uploads", "add", str(sample_wav), api_key=api_key).assert_ok("uploads add wav")
    assert "ready" in added_audio.stdout
    audio_ids = _UUID_RE.findall(added_audio.stdout)
    assert audio_ids, f"expected audio upload UUID in stdout: {added_audio.stdout}"
    audio_upload_id = audio_ids[0]

    ls = e2e_server.run_cli("uploads", "list", "--limit", "10", api_key=api_key).assert_ok("uploads list")
    assert video_upload_id in ls.stdout
    assert audio_upload_id in ls.stdout
    assert sample_mp4.name in ls.stdout
    assert sample_wav.name in ls.stdout

    del_v = e2e_server.run_cli("uploads", "delete", video_upload_id, "--yes", api_key=api_key).assert_ok(
        "uploads delete mp4"
    )
    assert "deleted" in del_v.stdout

    del_a = e2e_server.run_cli("uploads", "delete", audio_upload_id, "--yes", api_key=api_key).assert_ok(
        "uploads delete wav"
    )
    assert "deleted" in del_a.stdout

    ls_after = e2e_server.run_cli("uploads", "list", api_key=api_key).assert_ok("uploads list after delete")
    assert video_upload_id not in ls_after.stdout
    assert audio_upload_id not in ls_after.stdout


def test_fonts_upload_list_show_delete(e2e_server: E2EServer) -> None:
    if not _TEST_TTF.is_file():
        pytest.skip(f"test font fixture missing at {_TEST_TTF}")

    _, api_key = e2e_server.create_tenant("e2e-fonts")

    e2e_server.run_cli("fonts", "list", api_key=api_key).assert_ok("fonts list empty")

    up = e2e_server.run_cli(
        "fonts",
        "upload",
        str(_TEST_TTF),
        "--license",
        "Original test font, public domain",
        "--name",
        "E2E Test Blocks",
        api_key=api_key,
    ).assert_ok("fonts upload")
    font_ids = _UUID_RE.findall(up.stdout)
    assert font_ids, f"expected font UUID in stdout: {up.stdout}"
    font_id = font_ids[0]

    ls = e2e_server.run_cli("fonts", "list", api_key=api_key).assert_ok("fonts list")
    assert font_id in ls.stdout
    assert "E2E Test Blocks" in ls.stdout

    show = e2e_server.run_cli("fonts", "show", font_id, api_key=api_key).assert_ok("fonts show")
    assert font_id in show.stdout
    assert "VS Test Blocks" in show.stdout
    assert "ttf" in show.stdout.lower()

    deleted = e2e_server.run_cli("fonts", "delete", font_id, api_key=api_key).assert_ok("fonts delete")
    assert font_id in deleted.stdout

    missing = e2e_server.run_cli("fonts", "show", font_id, api_key=api_key)
    assert missing.returncode != 0
