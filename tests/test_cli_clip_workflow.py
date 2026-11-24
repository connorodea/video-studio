import argparse
import hashlib
import json
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest

from video_studio import cli
from video_studio import cli_clip_workflow as workflow
from video_studio.client import Client, ClientConfig, ClientError

UPLOAD = "00000000-0000-4000-8000-000000000001"
PROJECT = "00000000-0000-4000-8000-000000000002"
WORKFLOW = "00000000-0000-4000-8000-000000000003"
JOB = "00000000-0000-4000-8000-000000000004"
KEY = "00000000-0000-4000-8000-000000000005"
ROOT = "/v1/studio/clip-workflows"
CLIPS = [{"file": "clip-2.mp4", "start_ms": 1000}, {"file": "clip-1.mp4", "start_ms": 2000}]


def _client(handler):
    cfg = ClientConfig("https://api.example.test", "test-key")
    return Client(
        cfg,
        httpx.Client(
            base_url=cfg.url, transport=httpx.MockTransport(handler), headers={"Authorization": "Bearer test-key"}
        ),
    )


def _run(monkeypatch, client, *args):
    monkeypatch.setattr(cli, "_client", lambda: client)
    parser = argparse.ArgumentParser()
    workflow.register(parser.add_subparsers(required=True))
    parsed = parser.parse_args(["clip-workflow", *args])
    return parsed.func(parsed)


def _row(state="succeeded"):
    return {"id": WORKFLOW, "project_id": PROJECT, "state": state, "clips_job_id": JOB}


def _job(clips=None):
    return {
        "id": JOB,
        "status": "succeeded",
        "kind": "studio_clips",
        "result": {"kind": "studio_clips", "project_id": PROJECT, "clips": CLIPS if clips is None else clips},
    }


@pytest.mark.parametrize("command,entity,path,body", [
    ("project", UPLOAD, "/v1/studio/projects", {"upload_id": UPLOAD, "folder": "/"}),
    ("start", PROJECT, f"/v1/studio/projects/{PROJECT}/clip-workflows",
     {"count": 3, "min_seconds": 20, "max_seconds": 60, "caption_style": "pop"}),
])
def test_ambiguous_write_replays_same_key(monkeypatch, capsys, command, entity, path, body):
    calls = []

    def handler(request):
        calls.append(
            (request.method, request.url.path, request.headers["Idempotency-Key"], json.loads(request.content))
        )
        assert request.headers["Authorization"] == "Bearer test-key"
        if len(calls) == 1:
            raise httpx.ReadError("response lost", request=request)
        return httpx.Response(200, json=_row())

    client = _client(handler)
    args = (command, entity, "--idempotency-key", KEY)
    with pytest.raises(ClientError, match="outcome unknown.*same idempotency key"):
        _run(monkeypatch, client, *args)
    assert len(calls) == 1
    assert _run(monkeypatch, client, *args) == 0
    assert calls == [("POST", path, KEY, body)] * 2
    assert json.loads(capsys.readouterr().out)["id"] == WORKFLOW


def test_keys_required_and_valid(monkeypatch):
    client = _client(lambda _: pytest.fail("no request expected"))
    for args in [("project", UPLOAD), ("start", PROJECT, "--idempotency-key", "bad")]:
        with pytest.raises(SystemExit) as err:
            _run(monkeypatch, client, *args)
        assert err.value.code == 2


def test_discovery_and_cancel(monkeypatch, capsys):
    def handler(request):
        if request.method == "GET":
            assert request.url.path == ROOT
            assert dict(request.url.params) == {
                "limit": "10", "active_only": "true", "project_id": PROJECT, "before": WORKFLOW
            }
            return httpx.Response(200, json=[_row("waiting")])
        assert request.url.path == f"{ROOT}/{WORKFLOW}/cancel"
        return httpx.Response(200, json=_row("cancelled"))

    client = _client(handler)
    assert _run(
        monkeypatch, client, "list", "--project-id", PROJECT, "--active-only", "--before", WORKFLOW, "--limit", "10"
    ) == 0
    assert json.loads(capsys.readouterr().out)[0]["state"] == "waiting"
    assert _run(monkeypatch, client, "cancel", WORKFLOW) == 0
    assert json.loads(capsys.readouterr().out)["state"] == "cancelled"


@pytest.mark.parametrize("state,exit_code", [("succeeded", 0), ("failed", 1), ("cancelled", 1)])
def test_wait_reports_terminal_result(monkeypatch, capsys, state, exit_code):
    states = iter(["transcribing", "clipping", state])
    monkeypatch.setattr(workflow.time, "sleep", lambda _: None)
    client = _client(lambda _: httpx.Response(200, json=_row(next(states))))
    assert _run(monkeypatch, client, "wait", WORKFLOW) == exit_code
    assert json.loads(capsys.readouterr().out)["state"] == state


def test_timeout_leaves_workflow_running(monkeypatch):
    clock = iter([0, 2])
    monkeypatch.setattr(workflow.time, "monotonic", lambda: next(clock))
    client = _client(lambda _: httpx.Response(200, json=_row("waiting")))
    with pytest.raises(ClientError, match="still waiting; resume"):
        _run(monkeypatch, client, "wait", WORKFLOW, "--timeout", "1")


@pytest.mark.parametrize("state", [None, [], "other"])
def test_invalid_workflow_state(monkeypatch, state):
    client = _client(lambda _: httpx.Response(200, json=_row(state)))
    with pytest.raises(ClientError, match="invalid clipping workflow response"):
        _run(monkeypatch, client, "status", WORKFLOW)


def _bundle_client(
    monkeypatch,
    *,
    job=None,
    state="succeeded",
    manifest=None,
    fail=None,
    missing=None,
    files_status=200,
    media=None,
    confirm_handler=None,
):
    file_requests = []
    downloads = []
    clips = CLIPS if manifest is None else manifest

    def handler(request):
        assert request.headers["Authorization"] == "Bearer test-key"
        if request.url.path == f"{ROOT}/{WORKFLOW}":
            return httpx.Response(200, json=_row(state))
        if request.url.path == f"/v1/jobs/{JOB}":
            return httpx.Response(200, json=_job() if job is None else job)
        if request.url.path == f"/v1/jobs/{JOB}/clip-export-confirmation":
            assert request.method == "POST"
            assert json.loads(request.content) == {"confirm_downloaded": True}
            if confirm_handler is not None:
                return confirm_handler(request)
            return httpx.Response(200, json={"job_id": JOB, "download_confirmed_at": "2026-11-24T20:40:00Z"})
        assert request.url.path == f"/v1/jobs/{JOB}/files"
        file_requests.append(request.url.path)
        if files_status != 200:
            return httpx.Response(files_status, json={"detail": "files purged"})
        return httpx.Response(200, json={"files": {
            name: f"https://storage.example.test/{name}?generation={len(file_requests)}"
            for name in ("clip-1.mp4", "clip-2.mp4", "clips.json") if name != missing
        }})

    @contextmanager
    def stream(method, url, **kwargs):
        assert method == "GET"
        assert kwargs == {"timeout": 120}
        downloads.append(url)
        parsed = httpx.URL(url)
        name = Path(parsed.path).name
        if fail and (status := fail(name, parsed.params["generation"])):
            yield httpx.Response(status)
        else:
            content = json.dumps(clips).encode() if name == "clips.json" else (media or {}).get(name, b"fixture")
            yield httpx.Response(200, content=content)

    monkeypatch.setattr(httpx, "stream", stream)
    return _client(handler), file_requests, downloads


def test_download_refreshes_expired_link_and_keeps_native_order(monkeypatch, tmp_path, capsys):
    client, requests, downloads = _bundle_client(
        monkeypatch, fail=lambda name, gen: 403 if name == "clip-2.mp4" and gen == "1" else None
    )
    out = tmp_path / "export"
    assert _run(monkeypatch, client, "download", WORKFLOW, "--out", str(out)) == 0
    assert len(requests) == 2
    assert len(downloads) == 4
    result = json.loads(capsys.readouterr().out)
    assert result["files"] == ["clip-2.mp4", "clip-1.mp4", "clips.json"]
    assert result["integrity"] == "legacy-unverified"
    assert sorted(p.name for p in out.iterdir()) == ["clip-1.mp4", "clip-2.mp4", "clips.json"]
    assert json.loads((out / "clips.json").read_text()) == CLIPS
    assert not list(tmp_path.glob(".aividio-clips-*"))


@pytest.mark.parametrize("options,message,status", [
    ({"manifest": []}, "does not match", None),
    ({"missing": "clip-1.mp4"}, "missing clip-1.mp4", None),
    ({"files_status": 410}, "files purged", 410),
    ({"fail": lambda name, gen: 403}, "HTTP 403", 403),
    ({"fail": lambda name, gen: 503 if name == "clip-1.mp4" else None}, "HTTP 503", 503),
    ({"state": "clipping"}, "wait for success", None),
    ({"job": []}, "not a matching", None),
    ({"job": _job([{"file": "../evil.mp4"}])}, "invalid or duplicate", None),
    ({"job": _job([CLIPS[0], CLIPS[0]])}, "invalid or duplicate", None),
])
def test_download_failures_never_expose_partial_bundle(monkeypatch, tmp_path, options, message, status):
    client, _, _ = _bundle_client(monkeypatch, **options)
    out = tmp_path / "export"
    with pytest.raises(ClientError, match=message) as err:
        _run(monkeypatch, client, "download", WORKFLOW, "--out", str(out))
    assert err.value.status == status
    assert not out.exists()
    assert not list(tmp_path.iterdir())


def test_existing_output_is_preserved(monkeypatch, tmp_path):
    client, requests, downloads = _bundle_client(monkeypatch)
    out = tmp_path / "export"
    out.mkdir()
    (out / "clip-1.mp4").write_bytes(b"existing")
    with pytest.raises(ClientError, match="already exists"):
        _run(monkeypatch, client, "download", WORKFLOW, "--out", str(out))
    assert not requests and not downloads
    assert (out / "clip-1.mp4").read_bytes() == b"existing"


@pytest.mark.parametrize("mode", ["complete", "truncated", "same-size-corrupt", "partial"])
def test_export_verifies_native_clip_bytes(monkeypatch, tmp_path, capsys, mode):
    clips = [{**clip, "size_bytes": 7, "sha256": hashlib.sha256(b"fixture").hexdigest()} for clip in CLIPS]
    media = {}
    if mode == "partial":
        del clips[1]["sha256"]
    elif mode == "truncated":
        media["clip-1.mp4"] = b"fixtur"
    elif mode == "same-size-corrupt":
        media["clip-1.mp4"] = b"corrupt"
    client, _, downloads = _bundle_client(monkeypatch, job=_job(clips), manifest=clips, media=media)
    out = tmp_path / "export"
    if mode == "complete":
        assert _run(monkeypatch, client, "download", WORKFLOW, "--out", str(out)) == 0
        assert json.loads(capsys.readouterr().out)["integrity"] == "sha256-verified"
    else:
        with pytest.raises(ClientError, match="integrity"):
            _run(monkeypatch, client, "download", WORKFLOW, "--out", str(out))
        assert not list(tmp_path.iterdir())
        if mode == "partial":
            assert not downloads


@pytest.mark.parametrize("receipt_mode", ["success", "lost_response", "unsupported"])
def test_export_receipt_follows_finalization(monkeypatch, tmp_path, receipt_mode):
    out = tmp_path / "saved-clips"
    calls = []

    def confirm(request):
        assert (out / "clips.json").is_file()
        assert (out / "clip-1.mp4").is_file()
        assert (out / "clip-2.mp4").is_file()
        calls.append(request)
        if receipt_mode == "lost_response" and len(calls) == 1:
            raise httpx.ReadError("response lost", request=request)
        if receipt_mode == "unsupported":
            return httpx.Response(404, json={"detail": "not found"})
        return httpx.Response(200, json={"job_id": JOB, "download_confirmed_at": "2026-11-24T20:40:00Z"})

    client, *_ = _bundle_client(monkeypatch, confirm_handler=confirm)
    result = workflow._download_bundle(client, WORKFLOW, out)
    assert result["confirmation"] == ("unknown" if receipt_mode == "unsupported" else "recorded")
    assert len(calls) == (2 if receipt_mode == "lost_response" else 1)


def test_incomplete_export_does_not_confirm(monkeypatch, tmp_path):
    def confirm(_request):
        pytest.fail("incomplete bundle must not be acknowledged")

    client, *_ = _bundle_client(monkeypatch, missing="clip-2.mp4", confirm_handler=confirm)
    with pytest.raises(ClientError):
        workflow._download_bundle(client, WORKFLOW, tmp_path / "not-saved")
