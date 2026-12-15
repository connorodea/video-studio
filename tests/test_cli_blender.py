"""CLI, HTTP Client, FastAPI API, tenant isolation, and MCP parity tests for Blender 3D loops."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import anyio
import httpx
import pytest
from fastapi.testclient import TestClient

from tests.test_cli_more import FakeClient, _out, console, use_client  # noqa: F401
from video_studio import cli, cli_output
from video_studio.client import Client, ClientConfig, ClientError
from video_studio.config import get_settings
from video_studio.db import Job, JobStatus, session_scope
from video_studio.storage import job_dir

STATUS_PAYLOAD = {
    "available": True,
    "binary": "/Applications/Blender.app/Contents/MacOS/Blender",
    "version": "Blender 5.2.0 LTS",
    "license": "GPL-3.0-or-later (external headless subprocess only)",
    "remote_mode": "local",
    "colab_enabled": False,
    "plan": "pro",
    "max_frames": 450,
    "supported_aspects": ["9:16", "16:9", "1:1"],
    "supported_qualities": ["proxy", "final"],
    "supported_engines": ["auto", "eevee", "cycles", "workbench"],
    "allowed_asset_licenses": ["CC0-1.0", "CC-BY-4.0"],
    "breakdown_passes": ["solid", "wireframe", "lighting", "final"],
}

JOB_ID = "11111111-2222-4333-8444-555555555555"

JOB_PAYLOAD = {
    "id": JOB_ID,
    "topic": "blender3d:Brushed brass torus",
    "template": "bold",
    "source_job_id": None,
    "status": "succeeded",
    "stage": "done",
    "progress": 1.0,
    "detail": "done",
    "attempts": 1,
    "error": None,
    "result": {"kind": "blender_3d"},
    "created_at": "2026-12-15T00:00:00Z",
    "started_at": "2026-12-15T00:00:01Z",
    "finished_at": "2026-12-15T00:00:05Z",
    "plan": {
        "start_frame": 1,
        "cycle_frames": 90,
        "fps": 30,
        "render_start_frame": 0,
        "render_end_frame": 92,
        "export_start_frame": 1,
        "export_end_frame": 90,
        "export_frame_count": 90,
        "seam_start_frame": 1,
        "seam_end_frame": 91,
    },
    "verify": {
        "ok": True,
        "seam_check": {"passed": True, "pixel_mae": 0.001, "max_transform_diff": 0.0},
        "movie_check": {
            "passed": True,
            "width": 360,
            "height": 640,
            "fps": 30.0,
            "frame_count": 90,
            "color_range": "tv",
            "color_space": "bt709",
        },
    },
    "files": {
        "output.mp4": "https://api.example/v1/media/tok-out",
        "breakdown.mp4": "https://api.example/v1/media/tok-bd",
        "scene.blend": "https://api.example/v1/media/tok-blend",
    },
}

PREFLIGHT_OK = {
    "ok": True,
    "remote": "local",
    "resolution": [360, 640],
    "engine_preference": "eevee",
    "samples": 8,
    "plan": JOB_PAYLOAD["plan"],
    "credits": {"assets": []},
    "warnings": [],
}


# ---------- CLI tests (mocked Client matching tests/test_cli_*.py) ----------


def test_cli_blender_status_engine_table_and_json(console, use_client, capsys) -> None:  # noqa: F811
    fake = use_client(FakeClient(blender_status=STATUS_PAYLOAD))
    assert cli.main(["blender", "status"]) == 0
    assert fake.calls == [("blender_status", (), {})]
    out = _out(console)
    assert "Blender 5.2.0 LTS" in out and "450" in out
    _ = capsys.readouterr()

    assert cli.main(["blender", "status", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == STATUS_PAYLOAD


def test_cli_blender_status_job_id_and_error(use_client, capsys) -> None:  # noqa: F811
    fake = use_client(FakeClient(blender_get_shot=JOB_PAYLOAD))
    assert cli.main(["blender", "status", JOB_ID, "--wait-s", "5", "--json"]) == 0
    assert fake.calls == [("blender_get_shot", (JOB_ID,), {"wait_s": 5})]
    assert json.loads(capsys.readouterr().out)["id"] == JOB_ID

    use_client(FakeClient(blender_status=ClientError("HTTP 503: down", status=503)))
    assert cli.main(["blender", "status", "--json"]) == cli_output.EXIT_SERVER
    assert "HTTP 503" in capsys.readouterr().err


def test_cli_blender_list_table_and_json(console, use_client, capsys) -> None:  # noqa: F811
    fake = use_client(FakeClient(blender_list_shots=[JOB_PAYLOAD]))
    assert cli.main(["blender", "list", "--limit", "10"]) == 0
    assert fake.calls == [("blender_list_shots", (), {"limit": 10, "before": None})]
    assert JOB_ID in _out(console)
    _ = capsys.readouterr()

    assert cli.main(["blender", "list", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert len(rows) == 1 and rows[0]["id"] == JOB_ID


def test_cli_blender_shot_flags_spec_and_download(tmp_path: Path, use_client, capsys) -> None:  # noqa: F811
    def _fake_download(job_id: str, filename: str, dest: Path) -> Path:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"fake-bytes")
        return dest

    fake = use_client(FakeClient(blender_create_shot=JOB_PAYLOAD, blender_get_shot=JOB_PAYLOAD))
    fake.blender_download_file = _fake_download
    dl_dir = tmp_path / "dl"
    rc = cli.main(
        [
            "blender",
            "shot",
            "--subject",
            "Brushed brass torus",
            "--action",
            "Seamless orbital rotation",
            "--mood",
            "dramatic",
            "--camera-move",
            "orbit",
            "--aspect",
            "9:16",
            "--duration",
            "3.0",
            "--fps",
            "30",
            "--quality",
            "proxy",
            "--breakdown",
            "--asset",
            "Studio HDRI|cc0|https://polyhaven.com/a/studio|Poly Haven|hdri",
            "--idempotency-key",
            "shot-key-1",
            "--wait",
            "--download-dir",
            str(dl_dir),
            "--yes",
            "--json",
        ]
    )
    assert rc == 0
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["id"] == JOB_ID
    assert "output.mp4" in parsed["downloaded"]
    assert (dl_dir / "output.mp4").is_file()

    name, args, kwargs = fake.calls[0]
    assert name == "blender_create_shot"
    assert kwargs["idempotency_key"] == "shot-key-1"
    body = args[0]
    assert body["subject"] == "Brushed brass torus"
    assert body["breakdown"] is True
    assert body["assets"][0]["license_id"] == "cc0"


def test_cli_blender_shot_missing_required_fields_fails(use_client, capsys) -> None:  # noqa: F811
    use_client(FakeClient())
    rc = cli.main(["blender", "shot", "--json"])
    assert rc != 0
    err = json.loads(capsys.readouterr().err)
    assert "subject" in err["message"].lower()


def test_cli_blender_download_single_and_all(tmp_path: Path, use_client, capsys) -> None:  # noqa: F811
    def _fake_download(job_id: str, filename: str, dest: Path) -> Path:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(f"data:{filename}".encode())
        return dest

    fake = use_client(FakeClient(blender_get_shot=JOB_PAYLOAD))
    fake.blender_download_file = _fake_download
    single = tmp_path / "shot.mp4"
    assert cli.main(["blender", "download", JOB_ID, "--file", "output.mp4", "-o", str(single), "--json"]) == 0
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["files"]["output.mp4"] == str(single)
    assert single.read_bytes() == b"data:output.mp4"

    # Refuses overwrite without --yes
    assert cli.main(["blender", "download", JOB_ID, "--file", "output.mp4", "-o", str(single), "--json"]) != 0
    _ = capsys.readouterr()

    # Succeeds with --yes
    assert cli.main(["blender", "download", JOB_ID, "--file", "output.mp4", "-o", str(single), "--yes", "--json"]) == 0
    _ = capsys.readouterr()

    # --all downloads every available artifact
    all_dir = tmp_path / "bundle"
    assert cli.main(["blender", "download", JOB_ID, "--all", "-o", str(all_dir), "--yes", "--json"]) == 0
    bundle_out = json.loads(capsys.readouterr().out)
    assert set(bundle_out["files"]) == {"output.mp4", "breakdown.mp4", "scene.blend"}


def test_cli_blender_check_preflight_and_job_qa(use_client, capsys) -> None:  # noqa: F811
    fake = use_client(FakeClient(blender_check_spec=PREFLIGHT_OK))
    rc = cli.main(
        [
            "blender",
            "check",
            "--subject",
            "Kinetic torus",
            "--action",
            "Rotate 360",
            "--aspect",
            "9:16",
            "--json",
        ]
    )
    assert rc == 0
    assert fake.calls[0][0] == "blender_check_spec"
    assert json.loads(capsys.readouterr().out)["ok"] is True

    # Finished job check passing -> exit 0
    use_client(FakeClient(blender_get_shot_check=JOB_PAYLOAD["verify"]))
    assert cli.main(["blender", "check", JOB_ID, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True

    # Finished job check failing -> non-zero exit
    failing = {**JOB_PAYLOAD["verify"], "ok": False}
    use_client(FakeClient(blender_get_shot_check=failing))
    assert cli.main(["blender", "check", JOB_ID, "--json"]) == cli_output.EXIT_ERROR
    assert json.loads(capsys.readouterr().out)["ok"] is False


# ---------- HTTP Client transport tests ----------


def test_client_blender_methods_hit_expected_endpoints(tmp_path: Path) -> None:
    seen: list[tuple[str, str, dict[str, str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, str(request.url.raw_path, "ascii"), dict(request.headers)))
        if request.url.path == "/v1/blender/status":
            return httpx.Response(200, json=STATUS_PAYLOAD)
        if request.url.path == "/v1/blender/check":
            return httpx.Response(200, json=PREFLIGHT_OK)
        if request.url.path == "/v1/blender/shots" and request.method == "POST":
            return httpx.Response(202, json=JOB_PAYLOAD)
        if request.url.path == "/v1/blender/shots" and request.method == "GET":
            return httpx.Response(200, json=[JOB_PAYLOAD])
        if request.url.path == f"/v1/blender/shots/{JOB_ID}":
            return httpx.Response(200, json=JOB_PAYLOAD)
        if request.url.path == f"/v1/blender/shots/{JOB_ID}/check":
            return httpx.Response(200, json=JOB_PAYLOAD["verify"])
        if request.url.path == f"/v1/blender/shots/{JOB_ID}/files/output.mp4":
            return httpx.Response(200, content=b"mp4-binary-payload")
        return httpx.Response(404, json={"detail": "not found"})

    client = Client(ClientConfig(url="https://api.example", api_key="vs_test_key"))
    client.http = httpx.Client(base_url="https://api.example", transport=httpx.MockTransport(handler))
    try:
        assert client.blender_status()["available"] is True
        assert client.blender_check_spec({"spec": {"subject": "Torus", "action": "Spin"}})["ok"] is True
        created = client.blender_create_shot({"subject": "Torus", "action": "Spin"}, idempotency_key="idem-1")
        assert created["id"] == JOB_ID
        assert len(client.blender_list_shots(limit=5)) == 1
        assert client.blender_get_shot(JOB_ID, wait_s=10)["id"] == JOB_ID
        assert client.blender_get_shot_check(JOB_ID)["ok"] is True
        dest = client.blender_download_file(JOB_ID, "output.mp4", tmp_path / "out.mp4")
        assert dest.read_bytes() == b"mp4-binary-payload"
    finally:
        client.http.close()

    assert ("POST", "/v1/blender/shots", seen[2][2]) == seen[2]
    assert seen[2][2].get("idempotency-key") == "idem-1"
    assert seen[4][1] == f"/v1/blender/shots/{JOB_ID}?wait_s=10"


# ---------- MCP parity tests ----------


def test_mcp_registers_and_dispatches_blender_tools(tmp_path: Path) -> None:
    pytest.importorskip("mcp")
    from mcp.shared.memory import create_connected_server_and_client_session

    from video_studio import mcp_server

    def _fake_download(job_id: str, filename: str, dest: Path) -> Path:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"ok")
        return dest

    fake = FakeClient(
        blender_status=STATUS_PAYLOAD,
        blender_check_spec=PREFLIGHT_OK,
        blender_create_shot=JOB_PAYLOAD,
        blender_list_shots=[JOB_PAYLOAD],
        blender_get_shot=JOB_PAYLOAD,
        blender_get_shot_check=JOB_PAYLOAD["verify"],
    )
    fake.blender_download_file = _fake_download
    server = mcp_server.build_server(lambda: fake)
    tools = {t.name for t in anyio.run(server.list_tools)}
    expected = {
        "blender_status",
        "blender_check_shot_spec",
        "blender_create_shot",
        "blender_list_shots",
        "blender_get_shot",
        "blender_get_shot_check",
        "blender_download_shot_file",
    }
    assert expected <= tools

    async def _exercise() -> None:
        async with create_connected_server_and_client_session(server._mcp_server) as session:
            st = await session.call_tool("blender_status", {})
            assert not st.isError and json.loads(st.content[0].text)["available"] is True

            ck = await session.call_tool(
                "blender_check_shot_spec",
                {"spec": {"subject": "Torus", "action": "Rotate"}},
            )
            assert not ck.isError and json.loads(ck.content[0].text)["ok"] is True

            cr = await session.call_tool(
                "blender_create_shot",
                {"subject": "Torus", "action": "Rotate", "aspect": "9:16", "breakdown": True},
            )
            assert not cr.isError and json.loads(cr.content[0].text)["id"] == JOB_ID

            ls = await session.call_tool("blender_list_shots", {"limit": 5})
            assert not ls.isError
            rows = json.loads(ls.content[0].text)
            first = rows[0] if isinstance(rows, list) else rows
            assert first["id"] == JOB_ID

            gt = await session.call_tool("blender_get_shot", {"job_id": JOB_ID})
            assert not gt.isError and json.loads(gt.content[0].text)["id"] == JOB_ID

            qa = await session.call_tool("blender_get_shot_check", {"job_id": JOB_ID})
            assert not qa.isError and json.loads(qa.content[0].text)["ok"] is True

            dl = await session.call_tool(
                "blender_download_shot_file",
                {"job_id": JOB_ID, "filename": "output.mp4", "dest_dir": str(tmp_path)},
            )
            assert not dl.isError and Path(json.loads(dl.content[0].text)["path"]).is_file()

    anyio.run(_exercise)


# ---------- FastAPI API & Tenant Isolation tests (DB-backed) ----------


@pytest.mark.db
def test_api_blender_routes_auth_validation_isolation_and_colab_gate(
    client: TestClient,
    make_tenant,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("video_studio.worker.enqueue", lambda job_id: None)
    tenant_a, auth_a = make_tenant(f"blender-a-{uuid.uuid4().hex[:8]}")
    _, auth_b = make_tenant(f"blender-b-{uuid.uuid4().hex[:8]}")

    # Unauthenticated -> 401
    assert client.get("/v1/blender/status").status_code == 401

    # Authenticated status
    st = client.get("/v1/blender/status", headers=auth_a)
    assert st.status_code == 200, st.text
    assert st.json()["allowed_asset_licenses"] == ["CC0-1.0", "CC-BY-4.0"]

    # Pre-flight check rejects forbidden asset license (422)
    bad_lic = client.post(
        "/v1/blender/check",
        headers=auth_a,
        json={
            "spec": {
                "subject": "Torus",
                "action": "Spin",
                "assets": [
                    {
                        "name": "Bad",
                        "license_id": "all-rights-reserved",
                        "source_url": "https://example.org/x",
                    }
                ],
            }
        },
    )
    assert bad_lic.status_code == 422

    # Pre-flight check rejects unsafe custom bpy code (422)
    bad_bpy = client.post(
        "/v1/blender/check",
        headers=auth_a,
        json={
            "spec": {
                "subject": "Torus",
                "action": "Spin",
                "custom_bpy_code": "import os\nos.system('whoami')",
            }
        },
    )
    assert bad_bpy.status_code == 422

    # Colab remote gate: disabled by default -> 503
    colab_req = client.post(
        "/v1/blender/shots",
        headers=auth_a,
        json={"subject": "Torus", "action": "Spin", "duration_s": 2.0, "fps": 15, "remote": "colab"},
    )
    assert colab_req.status_code == 503

    # Valid shot creation (202) + Idempotency-Key replay
    headers_idem = {**auth_a, "Idempotency-Key": f"blender-{uuid.uuid4().hex}"}
    created = client.post(
        "/v1/blender/shots",
        headers=headers_idem,
        json={"subject": "Brushed brass torus", "action": "Smooth orbit", "duration_s": 2.0, "fps": 15},
    )
    assert created.status_code == 202, created.text
    jid = created.json()["id"]
    replayed = client.post(
        "/v1/blender/shots",
        headers=headers_idem,
        json={"subject": "Brushed brass torus", "action": "Smooth orbit", "duration_s": 2.0, "fps": 15},
    )
    assert replayed.status_code == 202
    assert replayed.json()["id"] == jid

    # Strict 404 cross-tenant isolation
    assert client.get(f"/v1/blender/shots/{jid}", headers=auth_b).status_code == 404
    assert client.get(f"/v1/blender/shots/{jid}/check", headers=auth_b).status_code == 404
    assert client.get(f"/v1/blender/shots/{jid}/files/output.mp4", headers=auth_b).status_code == 404
    assert client.get("/v1/blender/shots", headers=auth_b).json() == []

    # Owner gets 200 on list & show, 409 on check before succeeded
    assert len(client.get("/v1/blender/shots", headers=auth_a).json()) == 1
    assert client.get(f"/v1/blender/shots/{jid}", headers=auth_a).status_code == 200
    assert client.get(f"/v1/blender/shots/{jid}/check", headers=auth_a).status_code == 409

    # Mark succeeded and plant verify.json + credits.json -> verify check & download & path traversal defense
    settings = get_settings()
    jdir = job_dir(settings.data_dir, uuid.UUID(tenant_a), uuid.UUID(jid))
    jdir.mkdir(parents=True, exist_ok=True)
    (jdir / "verify.json").write_text(json.dumps({"ok": True, "seam_check": {"passed": True}}), encoding="utf-8")
    (jdir / "credits.json").write_text(json.dumps({"assets": []}), encoding="utf-8")
    with session_scope() as db:
        db.get(Job, uuid.UUID(jid)).status = JobStatus.SUCCEEDED

    chk = client.get(f"/v1/blender/shots/{jid}/check", headers=auth_a)
    assert chk.status_code == 200 and chk.json()["ok"] is True
    dl = client.get(f"/v1/blender/shots/{jid}/files/credits.json", headers=auth_a)
    assert dl.status_code == 200 and dl.json() == {"assets": []}
    # Path traversal & disallowed filename -> 404
    assert client.get(f"/v1/blender/shots/{jid}/files/..%2Fsecret.txt", headers=auth_a).status_code == 404
    assert client.get(f"/v1/blender/shots/{jid}/files/not_allowed.bin", headers=auth_a).status_code == 404
