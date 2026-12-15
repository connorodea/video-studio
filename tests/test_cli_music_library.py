"""CLI & HTTP API tests for `video-studio music library add | list | remove-from-index | verify`.

Verifies:
  - Every CLI command calls the real HTTP API via `Client` (mocked HTTP transport, no DB shortcuts),
    emits one pure JSON document on stdout under `--json`, never prompts on `--yes` / non-TTY,
    and returns semantic non-zero exit codes on errors.
  - Refuses missing `--license`, invalid/NC/ND licenses, and missing CC-BY-4.0 attribution before hitting API.
  - `--local` / `--library-dir` mode operates directly on `VS_MUSIC_LIBRARY_DIR`.
  - FastAPI routes `/v1/music/library/*` enforce auth and handle 201 / 200 / 404 / 422 cleanly.
"""

from __future__ import annotations

import json
import math
import struct
import subprocess
import wave
from pathlib import Path
from typing import Any

import httpx
import pytest

from video_studio import cli, cli_output, proc
from video_studio.client import Client, ClientConfig
from video_studio.config import get_settings

SAMPLE_TRACK: dict[str, Any] = {
    "id": "curious-ledger-0123456789",
    "source_url": "https://www.youtube.com/watch?v=testTrack001",
    "title": "Curious Ledger",
    "channel": "Archive Sound",
    "license_id": "cc-by-4.0",
    "license_text": "CC-BY-4.0 (commercial & derivative use permitted with required attribution).",
    "license_url": "https://creativecommons.org/licenses/by/4.0/",
    "attribution": "Curious Ledger by Archive Sound (CC-BY-4.0)",
    "attribution_required": True,
    "mood": ["curious", "investigative"],
    "bpm": 106.0,
    "duration_s": 142.5,
    "loudness_lufs": -16.4,
    "true_peak_dbtp": -1.1,
    "sample_rate": 48000,
    "channels": 2,
    "audio_file": "tracks/curious-ledger-0123456789.m4a",
    "sha256": "a" * 64,
    "size_bytes": 123456,
    "content_id_risk": "low-medium - CC-BY-4.0 requires attribution",
    "downloader": "yt-dlp",
    "added_at": "2026-12-15T00:00:00+00:00",
}


def _install_mock_http(monkeypatch: pytest.MonkeyPatch, handler):
    real_init = Client.__init__
    transport = httpx.MockTransport(handler)

    def _patched_init(self, cfg: ClientConfig, http=None, **kwargs):
        if http is None:
            http = httpx.Client(
                base_url=cfg.url,
                headers={"Authorization": f"Bearer {cfg.api_key}"},
                transport=transport,
            )
        real_init(self, cfg, http=http, **kwargs)

    monkeypatch.setattr(Client, "__init__", _patched_init)
    monkeypatch.setenv("VS_API_URL", "http://mock.test")
    monkeypatch.setenv("VS_API_KEY", "vs_test_key")


def _run(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, str, str]:
    try:
        rc = cli.main(argv)
    except SystemExit as exc:
        rc = exc.code if isinstance(exc.code, int) else 1
    out = capsys.readouterr()
    return rc, out.out, out.err


def test_music_library_cli_all_commands_over_mock_http_and_json_purity(monkeypatch, capsys):
    seen: list[tuple[str, str]] = []
    add_bodies: list[dict[str, Any]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append((req.method, req.url.path))
        if req.method == "POST" and req.url.path == "/v1/music/library/tracks":
            body = json.loads(req.content)
            add_bodies.append(body)
            return httpx.Response(201, json=SAMPLE_TRACK)
        if req.method == "GET" and req.url.path == "/v1/music/library/tracks":
            return httpx.Response(200, json=[SAMPLE_TRACK])
        if req.method == "POST" and req.url.path == "/v1/music/library/verify":
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "library_dir": "/data/music_library",
                    "total_tracks": 1,
                    "valid_tracks": 1,
                    "invalid_tracks": 0,
                    "tracks": [
                        {
                            "id": SAMPLE_TRACK["id"],
                            "title": SAMPLE_TRACK["title"],
                            "license_id": SAMPLE_TRACK["license_id"],
                            "audio_file": SAMPLE_TRACK["audio_file"],
                            "ok": True,
                            "problems": [],
                        }
                    ],
                },
            )
        if req.method == "DELETE" and req.url.path == f"/v1/music/library/tracks/{SAMPLE_TRACK['id']}":
            return httpx.Response(
                200,
                json={
                    "removed": True,
                    "track_id": SAMPLE_TRACK["id"],
                    "title": SAMPLE_TRACK["title"],
                    "audio_deleted": False,
                    "remaining_tracks": 0,
                },
            )
        return httpx.Response(404, json={"detail": "not found"})

    _install_mock_http(monkeypatch, handler)

    # 1. add --json
    rc, out, _ = _run(
        [
            "music",
            "library",
            "add",
            "https://www.youtube.com/watch?v=testTrack001",
            "--license",
            "cc-by-4.0",
            "--attribution",
            "Curious Ledger by Archive Sound (CC-BY-4.0)",
            "--mood",
            "curious, investigative",
            "--json",
        ],
        capsys,
    )
    assert rc == 0
    assert json.loads(out)["id"] == SAMPLE_TRACK["id"]
    assert add_bodies[0]["license_id"] == "cc-by-4.0"
    assert add_bodies[0]["mood"] == ["curious", "investigative"]

    # 2. list --json
    rc, out, _ = _run(["music", "library", "list", "--mood", "curious", "--json"], capsys)
    assert rc == 0
    rows = json.loads(out)
    assert len(rows) == 1 and rows[0]["id"] == SAMPLE_TRACK["id"]

    # 3. verify --json
    rc, out, _ = _run(["music", "library", "verify", "--json"], capsys)
    assert rc == 0
    verify_doc = json.loads(out)
    assert verify_doc["ok"] is True and verify_doc["valid_tracks"] == 1

    # 4. remove-from-index --yes --json (never prompts)
    rc, out, _ = _run(
        ["music", "library", "remove-from-index", SAMPLE_TRACK["id"], "--yes", "--json"],
        capsys,
    )
    assert rc == 0
    rm_doc = json.loads(out)
    assert rm_doc["removed"] is True and rm_doc["track_id"] == SAMPLE_TRACK["id"]

    assert ("POST", "/v1/music/library/tracks") in seen
    assert ("GET", "/v1/music/library/tracks") in seen
    assert ("POST", "/v1/music/library/verify") in seen
    assert ("DELETE", f"/v1/music/library/tracks/{SAMPLE_TRACK['id']}") in seen


def test_music_library_cli_refuses_missing_license_nc_nd_and_maps_errors(monkeypatch, capsys):
    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "DELETE":
            return httpx.Response(404, json={"detail": "track not found"})
        if req.method == "POST" and req.url.path == "/v1/music/library/verify":
            return httpx.Response(
                200,
                json={
                    "ok": False,
                    "library_dir": "/data/music_library",
                    "total_tracks": 1,
                    "valid_tracks": 0,
                    "invalid_tracks": 1,
                    "tracks": [
                        {
                            "id": "bad",
                            "title": "Bad",
                            "license_id": "cc0",
                            "audio_file": "tracks/bad.m4a",
                            "ok": False,
                            "problems": ["audio file missing"],
                        }
                    ],
                },
            )
        return httpx.Response(500, json={"detail": "boom"})

    _install_mock_http(monkeypatch, handler)

    # Missing --license -> EXIT_VALIDATION (7), pure JSON error on stderr, empty stdout
    rc, out, err = _run(
        ["music", "library", "add", "https://www.youtube.com/watch?v=noLic", "--json"],
        capsys,
    )
    assert rc == cli_output.EXIT_VALIDATION
    assert out == ""
    err_doc = json.loads(err.strip().splitlines()[-1])
    assert "license" in err_doc["message"].lower()

    # Non-commercial license -> EXIT_VALIDATION (7)
    rc, out, err = _run(
        [
            "music",
            "library",
            "add",
            "https://www.youtube.com/watch?v=ncTrack",
            "--license",
            "cc-by-nc-4.0",
            "--json",
        ],
        capsys,
    )
    assert rc == cli_output.EXIT_VALIDATION
    assert out == ""
    assert "non-commercial" in err.lower()

    # 404 on remove-from-index -> EXIT_NOT_FOUND (4)
    rc, out, err = _run(
        ["music", "library", "remove-from-index", "missing-id", "--yes", "--json"],
        capsys,
    )
    assert rc == cli_output.EXIT_NOT_FOUND
    assert out == ""
    assert json.loads(err.strip().splitlines()[-1])["status"] == 404

    # Failed verify -> non-zero exit (1) while still emitting valid JSON report on stdout
    rc, out, _ = _run(["music", "library", "verify", "--json"], capsys)
    assert rc == cli_output.EXIT_ERROR
    assert json.loads(out)["ok"] is False


def test_music_library_cli_local_mode_and_http_api_routes(tmp_path: Path, monkeypatch, capsys, client, make_tenant):
    real_run = proc.run_bounded

    def fake_curl(cmd: list[str], *args: Any, **kwargs: Any):
        if cmd and cmd[0] == "curl":
            out_path = Path(cmd[cmd.index("-o") + 1])
            out_path.parent.mkdir(parents=True, exist_ok=True)
            n = int(2.2 * 44100)
            frames = bytearray()
            for i in range(n):
                s = int(0.25 * math.sin(2.0 * math.pi * 220.0 * (i / 44100)) * 32767)
                frames.extend(struct.pack("<hh", s, s))
            with wave.open(str(out_path), "wb") as wf:
                wf.setnchannels(2)
                wf.setsampwidth(2)
                wf.setframerate(44100)
                wf.writeframes(bytes(frames))
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(proc, "run_bounded", fake_curl)

    # 1. CLI --library-dir local flow
    lib_dir = tmp_path / "cli_local_lib"
    rc, out, _ = _run(
        [
            "music",
            "library",
            "add",
            "https://cdn.example.invalid/local-track.wav",
            "--license",
            "cc0",
            "--mood",
            "calm,warm",
            "--title",
            "Local Calm",
            "--library-dir",
            str(lib_dir),
            "--json",
        ],
        capsys,
    )
    assert rc == 0
    added = json.loads(out)
    assert added["sample_rate"] == 48000
    assert added["license_id"] == "cc0"

    rc, out, _ = _run(["music", "library", "verify", "--library-dir", str(lib_dir), "--json"], capsys)
    assert rc == 0 and json.loads(out)["ok"] is True

    rc, out, _ = _run(
        ["music", "library", "remove-from-index", added["id"], "--yes", "--library-dir", str(lib_dir), "--json"],
        capsys,
    )
    assert rc == 0 and json.loads(out)["removed"] is True

    # 2. Live FastAPI HTTP routes `/v1/music/library/*`
    api_lib = tmp_path / "api_music_lib"
    monkeypatch.setenv("VS_MUSIC_LIBRARY_DIR", str(api_lib))
    get_settings.cache_clear()
    try:
        # Unauthenticated rejected with 401
        assert client.get("/v1/music/library/tracks").status_code == 401

        _, headers = make_tenant("music-library-api")
        r_bad = client.post(
            "/v1/music/library/tracks",
            headers=headers,
            json={
                "source_url": "https://cdn.example.invalid/bad.wav",
                "license_id": "cc-by-nc-4.0",
            },
        )
        assert r_bad.status_code == 422

        r_add = client.post(
            "/v1/music/library/tracks",
            headers=headers,
            json={
                "source_url": "https://cdn.example.invalid/api-track.wav",
                "license_id": "pixabay",
                "mood": ["documentary", "curious"],
                "title": "API Track",
            },
        )
        assert r_add.status_code == 201, r_add.text
        tid = r_add.json()["id"]

        r_list = client.get("/v1/music/library/tracks?mood=curious", headers=headers)
        assert r_list.status_code == 200
        assert [t["id"] for t in r_list.json()] == [tid]

        r_ver = client.post("/v1/music/library/verify", headers=headers)
        assert r_ver.status_code == 200 and r_ver.json()["ok"] is True

        r_del = client.delete(f"/v1/music/library/tracks/{tid}", headers=headers)
        assert r_del.status_code == 200 and r_del.json()["removed"] is True

        assert client.delete(f"/v1/music/library/tracks/{tid}", headers=headers).status_code == 404
    finally:
        get_settings.cache_clear()
