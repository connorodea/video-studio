"""MCP server (VS-07-009): real MCP client session, tools answered by the real API through the tenant's key."""

import json
from pathlib import Path
from unittest import mock

import anyio
import pytest

pytest.importorskip("mcp")

from mcp.shared.memory import create_connected_server_and_client_session  # noqa: E402

from video_studio.client import Client, ClientConfig  # noqa: E402
from video_studio.mcp_server import build_server  # noqa: E402

VIDEO_TOOLS = {"create_job", "job_status", "job_files", "list_templates", "list_voices"}
STUDIO_TOOLS = {
    "upload_media", "import_media_from_url", "create_project", "list_projects", "list_folders", "get_project",
    "update_project", "delete_project", "transcribe", "get_transcript", "edit_transcript", "list_edits", "undo_edit",
    "edit_with_instruction", "render", "make_clips", "clean_audio", "revoice_phrase", "export_timeline",
    "make_animated_video", "list_jobs", "wait_for_job", "cancel_job", "download_job_files", "get_studio_usage",
    "get_studio_capabilities",
}  # fmt: skip
TOOLS = VIDEO_TOOLS | STUDIO_TOOLS


def _server(client, headers):
    """Client's HTTP goes to the FastAPI test client, so every call runs the real auth and routes."""

    def factory() -> Client:
        cfg = ClientConfig("http://testserver", headers["Authorization"][7:])
        client.headers.update(headers)
        return Client(cfg, http=client)

    return build_server(factory)


def _call(server, name: str, /, **arguments):
    async def go():
        async with create_connected_server_and_client_session(server._mcp_server) as session:
            return await session.call_tool(name, arguments)

    return anyio.run(go)


def _json(result):
    assert not result.isError, result.content
    return json.loads(result.content[0].text)


@pytest.fixture
def isolated_client(client):
    yield client
    client.headers.pop("Authorization", None)


def test_lists_every_tool_with_a_schema():
    async def go():
        async with create_connected_server_and_client_session(build_server(mock.Mock)._mcp_server) as session:
            return (await session.list_tools()).tools

    tools = {t.name: t for t in anyio.run(go)}
    assert set(tools) == TOOLS
    assert tools["create_job"].inputSchema["required"] == ["topic"]
    assert "webhook_url" in tools["create_job"].inputSchema["properties"]
    assert all(t.description for t in tools.values())


def test_create_status_files_through_the_api(isolated_client, make_tenant, monkeypatch):
    monkeypatch.setattr("video_studio.worker.enqueue", mock.Mock())
    _, headers = make_tenant("mcp")
    server = _server(isolated_client, headers)

    job = _json(_call(server, "create_job", topic="How tides work", idempotency_key="mcp-1"))
    assert job["status"] == "queued"
    assert _json(_call(server, "create_job", topic="How tides work", idempotency_key="mcp-1"))["id"] == job["id"]
    assert _json(_call(server, "job_status", job_id=job["id"]))["topic"] == "How tides work"

    early = _call(server, "job_files", job_id=job["id"])
    assert early.isError and "409" in early.content[0].text


def test_templates_and_voices(isolated_client, make_tenant):
    _, headers = make_tenant("mcp-lists")
    server = _server(isolated_client, headers)
    result = _call(server, "list_templates")
    assert not result.isError and "bold" in " ".join(c.text for c in result.content)
    assert not _call(server, "list_voices").isError


def test_other_tenants_job_is_a_tool_error(isolated_client, make_tenant, monkeypatch):
    monkeypatch.setattr("video_studio.worker.enqueue", mock.Mock())
    _, owner = make_tenant("mcp-owner")
    job = isolated_client.post("/v1/jobs", json={"topic": "How tides work"}, headers=owner).json()
    _, other = make_tenant("mcp-other")
    result = _call(_server(isolated_client, other), "job_status", job_id=job["id"])
    assert result.isError and "404" in result.content[0].text


def test_bad_key_is_a_tool_error(isolated_client):
    result = _call(_server(isolated_client, {"Authorization": "Bearer nope"}), "list_templates")
    assert result.isError and "401" in result.content[0].text


def test_server_reads_key_from_config_when_called(monkeypatch):
    """A missing key is reported per call, as a tool error, so the agent can tell the user what to set."""
    monkeypatch.delenv("VS_API_URL", raising=False)
    monkeypatch.delenv("VS_API_KEY", raising=False)
    monkeypatch.setattr("video_studio.client.CONFIG_PATH", Path("/nonexistent/config.json"))
    result = _call(build_server(), "list_templates")
    assert result.isError and "VS_API_KEY" in result.content[0].text


def test_main_exits_with_a_message_without_credentials(monkeypatch):
    from video_studio.mcp_server import main

    monkeypatch.delenv("VS_API_URL", raising=False)
    monkeypatch.delenv("VS_API_KEY", raising=False)
    monkeypatch.setattr("video_studio.client.CONFIG_PATH", Path("/nonexistent/config.json"))
    with pytest.raises(SystemExit, match="VS_API_KEY"):
        main()


# ---------- the video-editing tools: a real MCP session, the real API, real ffmpeg ----------

WORDS = [
    ("Hello", 200, 600),
    ("um", 650, 900),
    ("world.", 950, 1300),
    ("This", 2700, 2950),
    ("is", 3000, 3150),
    ("fast!", 3200, 3800),
]


@pytest.fixture
def studio(isolated_client, make_tenant, monkeypatch, tmp_path):
    import shutil

    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    from tests.upload_fixtures import make_video
    from video_studio.edit_ops import Word

    monkeypatch.setattr(
        "video_studio.studio.jobs.make_transcriber",
        lambda settings, deadline, model: lambda wav, language, keep: ([Word(*w) for w in WORDS], "en"),
    )

    def download(self, url, dest):  # the signed link points at the test server, which only the test client reaches
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(isolated_client.get(url.replace("http://testserver", "")).content)
        return dest

    monkeypatch.setattr(Client, "download", download)
    _, headers = make_tenant("mcp-studio")
    return _server(isolated_client, headers), make_video(tmp_path / "talk.mp4", 4.0, "640x360"), tmp_path


def test_edit_a_video_from_upload_to_download(studio):
    server, video, tmp_path = studio
    project = _json(_call(server, "upload_media", file_path=str(video), name="Demo", folder="/mcp"))
    assert project["status"] == "needs_transcript" and project["folder"] == "/mcp"
    job = _json(_call(server, "transcribe", project_id=project["id"]))
    done = _json(_call(server, "wait_for_job", job_id=job["id"], timeout_seconds=30))
    assert done["status"] == "succeeded" and done["result"]["words"] == len(WORDS)
    words = json.loads(_call(server, "get_transcript", project_id=project["id"]).content[0].text)
    assert [w["text"] for w in words["words"]][:3] == ["Hello", "um", "world."]
    edit = _json(
        _call(server, "edit_transcript", project_id=project["id"], ops=[{"op": "remove_fillers"}], label="fillers")
    )
    assert [r["text"] for r in edit["edit"]["diff"]["removed"]] == ["um"]
    srt = _call(server, "get_transcript", project_id=project["id"], format="srt", edited=True).content[0].text
    assert srt.startswith("1\n00:00:00,200") and "um" not in srt.split()
    render = _json(_call(server, "render", project_id=project["id"], caption_style="pop"))
    finished = _json(_call(server, "wait_for_job", job_id=render["id"], timeout_seconds=120))
    assert finished["status"] == "succeeded", finished["error"]
    saved = _json(
        _call(
            server,
            "download_job_files",
            job_id=finished["id"],
            dest_dir=str(tmp_path / "out"),
            names=["output.mp4", "edit.edl"],
        )
    )
    assert (tmp_path / "out" / "output.mp4").stat().st_size > 1000 and set(saved["saved"]) == {"output.mp4", "edit.edl"}
    saved_to = tmp_path / "cut.otio"
    _call(server, "export_timeline", project_id=project["id"], format="otio", save_to=str(saved_to))
    assert json.loads(saved_to.read_text())["OTIO_SCHEMA"].startswith("Timeline.")
    assert _json(_call(server, "undo_edit", project_id=project["id"]))["edit"]["undone"] is True
    listed = _call(server, "list_projects", query="demo")  # a list comes back as one content block per item
    assert [json.loads(c.text)["name"] for c in listed.content] == ["Demo"]
    assert _json(_call(server, "get_studio_usage", days=1))["totals"]["renders"]["quantity"] == 1
    assert "move_words" in _json(_call(server, "get_studio_capabilities"))["edit_operations"]


def test_studio_tool_errors_carry_the_api_reason(studio):
    server, _, _ = studio
    missing = _call(server, "upload_media", file_path="/nonexistent/file.mp4")
    assert missing.isError and "no file" in missing.content[0].text
    bad = _call(server, "get_project", project_id="00000000-0000-0000-0000-000000000000")
    assert bad.isError and "404" in bad.content[0].text
    refused = _call(server, "import_media_from_url", url="http://example.com/a.mp4")
    assert refused.isError and "422" in refused.content[0].text
    cancelled = _call(server, "make_animated_video", topic="Why we dream")
    assert cancelled.isError and "503" in cancelled.content[0].text
