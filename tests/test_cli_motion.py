"""CLI tests for `video-studio motion` (engines, templates, validate, render, beats-analyze)."""

from __future__ import annotations

import json

import httpx
from rich.console import Console

from video_studio import cli
from video_studio.client import Client, ClientConfig


def _mock_client(monkeypatch, handler):
    cfg = ClientConfig("https://studio.example", "test-key")
    http = httpx.Client(base_url=cfg.url, transport=httpx.MockTransport(handler))
    c = Console(width=200, color_system=None, force_terminal=False, record=True)
    monkeypatch.setattr(cli, "_client", lambda: Client(cfg, http=http))
    monkeypatch.setattr(cli, "_console", lambda: c)
    return http, c


def test_motion_engines_json_and_table(monkeypatch, capsys):
    calls = []

    def reply(req: httpx.Request) -> httpx.Response:
        calls.append((req.method, req.url.path))
        return httpx.Response(
            200,
            json=[
                {
                    "name": "beats",
                    "summary": "Beat-synced cuts",
                    "license": "ISC",
                    "available": True,
                    "reason": "",
                }
            ],
        )

    http, console = _mock_client(monkeypatch, reply)
    try:
        assert cli.main(["motion", "engines", "--json"]) == 0
        out = capsys.readouterr()
        assert "error:" not in out.err
        parsed = json.loads(out.out)
        assert parsed[0]["name"] == "beats"
        assert parsed[0]["license"] == "ISC"

        assert cli.main(["motion", "engines"]) == 0
        assert "beats" in console.export_text()
    finally:
        http.close()

    assert calls == [("GET", "/v1/motion/engines"), ("GET", "/v1/motion/engines")]


def test_motion_templates_json_and_error(monkeypatch, capsys):
    calls = []

    def reply(req: httpx.Request) -> httpx.Response:
        calls.append((req.method, req.url.path))
        if req.url.path.endswith("/beats/templates"):
            return httpx.Response(
                200,
                json=[{"id": "beat_cut", "summary": "Cut on beats", "params": {"required": ["audio", "clips"]}}],
            )
        return httpx.Response(404, json={"detail": "unknown motion engine: nope"})

    http, console = _mock_client(monkeypatch, reply)
    try:
        assert cli.main(["motion", "templates", "beats", "--json"]) == 0
        assert json.loads(capsys.readouterr().out)[0]["id"] == "beat_cut"

        assert cli.main(["motion", "templates", "beats"]) == 0
        assert "beat_cut" in console.export_text()

        assert cli.main(["motion", "templates", "nope", "--json"]) == 1
        assert "unknown motion engine" in capsys.readouterr().err
    finally:
        http.close()

    assert calls == [
        ("GET", "/v1/motion/engines/beats/templates"),
        ("GET", "/v1/motion/engines/beats/templates"),
        ("GET", "/v1/motion/engines/nope/templates"),
    ]


def test_motion_validate_valid_and_invalid(tmp_path, monkeypatch, capsys):
    spec_file = tmp_path / "spec.json"
    spec_file.write_text(json.dumps({"template": "beat_cut", "audio": "upload:1", "clips": ["upload:2"]}))
    calls = []

    def reply(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        calls.append((req.method, req.url.path, body))
        if body["spec"].get("audio"):
            return httpx.Response(200, json={"valid": True, "engine": "beats", "errors": []})
        return httpx.Response(
            200,
            json={"valid": False, "engine": "beats", "errors": [{"path": "/audio", "message": "required"}]},
        )

    http, _ = _mock_client(monkeypatch, reply)
    monkeypatch.setattr(httpx, "stream", lambda method, url, **kw: http.stream(method, url))
    try:
        assert cli.main(["motion", "validate", "beats", str(spec_file), "--json"]) == 0
        assert json.loads(capsys.readouterr().out) == {"valid": True, "engine": "beats", "errors": []}

        bad_file = tmp_path / "bad.json"
        bad_file.write_text(json.dumps({"template": "beat_cut", "audio": ""}))
        assert cli.main(["motion", "validate", "beats", str(bad_file), "--json"]) == 1
        payload = json.loads(capsys.readouterr().out)
        assert payload["valid"] is False
        assert payload["errors"][0]["path"] == "/audio"

        assert cli.main(["motion", "validate", "beats", str(tmp_path / "missing.json")]) == 1
        assert "spec file not found" in capsys.readouterr().err
    finally:
        http.close()

    assert len(calls) == 2
    assert calls[0][0:2] == ("POST", "/v1/motion/validate")


def test_motion_render_waits_downloads_and_reports_json(tmp_path, monkeypatch, capsys):
    spec_file = tmp_path / "spec.json"
    spec_file.write_text(json.dumps({"template": "beat_cut", "audio": "upload:a", "clips": ["upload:b"]}))
    out_mp4 = tmp_path / "out.mp4"
    calls = []

    def reply(req: httpx.Request) -> httpx.Response:
        calls.append((req.method, req.url.path, dict(req.headers)))
        if req.url.path == "/v1/motion/renders":
            return httpx.Response(202, json={"id": "job-123", "status": "queued"})
        if req.url.path == "/v1/jobs/job-123":
            return httpx.Response(
                200,
                json={
                    "id": "job-123",
                    "status": "succeeded",
                    "result": {"width": 1080, "height": 1920, "fps": 30.0, "duration_ms": 6000},
                },
            )
        if req.url.path == "/v1/jobs/job-123/files":
            return httpx.Response(200, json={"files": {"output.mp4": "https://studio.example/v1/media/tok"}})
        if req.url.path == "/v1/media/tok":
            return httpx.Response(200, content=b"fake-mp4-bytes")
        return httpx.Response(404, json={"detail": "unexpected"})

    http, _ = _mock_client(monkeypatch, reply)
    monkeypatch.setattr(httpx, "stream", lambda method, url, **kw: http.stream(method, url))
    try:
        assert (
            cli.main(
                [
                    "motion",
                    "render",
                    "beats",
                    str(spec_file),
                    "-o",
                    str(out_mp4),
                    "--idempotency-key",
                    "idem-1",
                    "--yes",
                    "--json",
                ]
            )
            == 0
        )
        data = json.loads(capsys.readouterr().out)
        assert data["job"]["id"] == "job-123"
        assert data["path"] == str(out_mp4)
        assert data["ffprobe"]["width"] == 1080
        assert out_mp4.read_bytes() == b"fake-mp4-bytes"
    finally:
        http.close()

    assert [c[:2] for c in calls] == [
        ("POST", "/v1/motion/renders"),
        ("GET", "/v1/jobs/job-123"),
        ("GET", "/v1/jobs/job-123/files"),
        ("GET", "/v1/media/tok"),
    ]
    assert calls[0][2]["idempotency-key"] == "idem-1"


def test_motion_render_no_wait_and_failure(tmp_path, monkeypatch, capsys):
    spec_file = tmp_path / "spec.json"
    spec_file.write_text(json.dumps({"template": "beat_cut", "audio": "upload:a", "clips": ["upload:b"]}))

    def reply(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/v1/motion/renders":
            return httpx.Response(202, json={"id": "job-fail", "status": "queued"})
        if req.url.path == "/v1/jobs/job-fail":
            return httpx.Response(200, json={"id": "job-fail", "status": "failed", "error": "boom"})
        return httpx.Response(404, json={"detail": "unexpected"})

    http, _ = _mock_client(monkeypatch, reply)
    monkeypatch.setattr(httpx, "stream", lambda method, url, **kw: http.stream(method, url))
    try:
        assert cli.main(["motion", "render", "beats", str(spec_file), "--no-wait", "--json"]) == 0
        assert json.loads(capsys.readouterr().out)["status"] == "queued"

        assert cli.main(["motion", "render", "beats", str(spec_file), "--json"]) == 1
        captured = capsys.readouterr()
        assert json.loads(captured.out)["status"] == "failed"
        assert "boom" in captured.err
    finally:
        http.close()


def test_motion_beats_analyze_uploads_file_and_prints_json(tmp_path, monkeypatch, capsys):
    audio = tmp_path / "track.mp3"
    audio.write_bytes(b"ID3-test-audio")
    calls = []

    def reply(req: httpx.Request) -> httpx.Response:
        calls.append((req.method, req.url.path, req.headers.get("content-type", "")))
        return httpx.Response(
            200,
            json={
                "duration_s": 6.0,
                "sample_rate": 22050,
                "tempo_bpm": 120.0,
                "beat_count": 12,
                "beat_times": [0.5, 1.0],
                "onset_strength": {"mean": 0.2, "max": 1.0, "per_beat": [0.9, 0.8], "times": [], "values": []},
                "sections": [{"index": 0, "start_s": 0.0, "end_s": 6.0, "duration_s": 6.0, "mean_energy": 0.5}],
            },
        )

    http, console = _mock_client(monkeypatch, reply)
    try:
        assert cli.main(["motion", "beats-analyze", str(audio), "--json"]) == 0
        out = capsys.readouterr()
        assert "error:" not in out.err
        parsed = json.loads(out.out)
        assert parsed["tempo_bpm"] == 120.0
        assert parsed["beat_count"] == 12

        assert cli.main(["motion", "beats-analyze", str(audio)]) == 0
        assert "120.0 BPM" in console.export_text()

        assert cli.main(["motion", "beats-analyze", str(tmp_path / "missing.mp3"), "--json"]) == 1
        assert "audio file not found" in capsys.readouterr().err
    finally:
        http.close()

    assert len(calls) == 2
    assert calls[0][0:2] == ("POST", "/v1/motion/beats/analyze")
    assert "multipart/form-data" in calls[0][2]
