"""Conversational agent tools for scene detection, beat sync and charts (UPS-695)."""

import json
import subprocess
import uuid
import wave
from pathlib import Path

import numpy as np
from sqlalchemy import select

from tests.test_agent import _conversation, _run, _say, agent_on, model, text, tool_use
from video_studio.agent import tools
from video_studio.config import get_settings
from video_studio.db import AgentAction, Job, JobStatus, StudioProject, Upload, UploadStatus, session_scope
from video_studio.graphics import chart_agent
from video_studio.graphics.render import RenderResult
from video_studio.render import _ffmpeg
from video_studio.storage import job_dir
from video_studio.upload_api import source_path

__all__ = ["agent_on", "model"]

CSV_SALES = "month,sales\nJan,1200\nFeb,950\nMar,1430\n"
SR = 22050


def _call(name: str, raw: dict, tenant_id, run_id=None, tool_use_id: str = "toolu_1"):
    return tools.execute(get_settings(), name, raw, uuid.UUID(str(tenant_id)), run_id or _run(tenant_id), tool_use_id)


def _trace(client, h, conversation: str) -> list[dict]:
    resp = client.get(f"/v1/agent/conversations/{conversation}/trace", headers=h)
    assert resp.status_code == 200
    return resp.json()


def _make_click_wav(path: Path, seconds: float = 4.0, bpm: float = 120.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(3)
    out = rng.normal(0.0, 0.005, int(seconds * SR))
    t = np.arange(int(0.02 * SR)) / SR
    click = 0.9 * np.sin(2 * np.pi * 1000 * t) * np.exp(-t / 0.004)
    k = 1
    while k * 60.0 / bpm < seconds - 0.05:
        s = int(round(k * 60.0 / bpm * SR))
        out[s : s + click.size] += click
        k += 1
    pcm = (np.clip(out, -1, 1) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())
    return path


def _make_two_scene_video(path: Path) -> Path:
    """Two 2.0s solid-color scenes (cut at 2.0s) muxed with a 120 BPM click track (beats at 0.5s, 1.0s, 1.5s, ...)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    wav_path = path.with_suffix(".clicks.wav")
    _make_click_wav(wav_path, seconds=4.0, bpm=120.0)
    subprocess.run(
        [
            _ffmpeg(),
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=red:s=320x240:d=2:r=25",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=320x240:d=2:r=25",
            "-i",
            str(wav_path),
            "-filter_complex",
            "[0:v][1:v]concat=n=2:v=1:a=0,format=yuv420p[v]",
            "-map",
            "[v]",
            "-map",
            "2:a",
            "-c:v",
            "libx264",
            "-c:a",
            "aac",
            "-shortest",
            "-f",
            "mp4",
            str(path),
        ],
        check=True,
    )
    wav_path.unlink(missing_ok=True)
    return path


def _seed_upload(tenant_id, *, audio: bool = False) -> uuid.UUID:
    tid = uuid.UUID(str(tenant_id))
    with session_scope() as db:
        up = Upload(
            tenant_id=tid,
            filename="beat.wav" if audio else "clip.mp4",
            size_bytes=4096,
            status=UploadStatus.READY,
            sha256="a" * 64,
            duration_ms=3000,
            width=None if audio else 160,
            height=None if audio else 160,
            has_audio=True,
            container="wav" if audio else "mov",
        )
        db.add(up)
        db.flush()
        dst = source_path(get_settings().data_dir, tid, up.id)
        if audio:
            _make_click_wav(dst)
        else:
            _make_two_scene_video(dst)
        return up.id


def _seed_project(tenant_id, upload_id: uuid.UUID) -> uuid.UUID:
    tid = uuid.UUID(str(tenant_id))
    with session_scope() as db:
        project = StudioProject(
            tenant_id=tid,
            name="Scene test project",
            folder="/",
            kind="media",
            upload_id=upload_id,
            duration_ms=3000,
        )
        db.add(project)
        db.flush()
        return project.id


def _seed_finished_job(tenant_id, cuts_ms: tuple[int, ...] = (1420,)) -> uuid.UUID:
    tid = uuid.UUID(str(tenant_id))
    with session_scope() as db:
        job = Job(
            tenant_id=tid,
            topic="Finished sample video",
            template="bold",
            status=JobStatus.SUCCEEDED,
            stage="done",
            progress=1.0,
        )
        db.add(job)
        db.flush()
        jdir = job_dir(get_settings().data_dir, tid, job.id)
        _make_two_scene_video(jdir / "output.mp4")
        points = [0, *cuts_ms, 3000]
        visuals = [
            {
                "type": "visual",
                "asset_id": "v0",
                "start_ms": points[i],
                "duration_ms": points[i + 1] - points[i],
                "motion": "none",
            }
            for i in range(len(points) - 1)
        ]
        timeline = {
            "width": 1080,
            "height": 1920,
            "fps": 30,
            "duration_ms": 3000,
            "assets": [
                {
                    "id": "v0",
                    "kind": "image",
                    "path": "media/0.png",
                    "sha256": "b" * 64,
                    "provenance": {"source": "test", "license": "CC0-1.0"},
                },
            ],
            "items": visuals,
        }
        (jdir / "timeline.json").write_text(json.dumps(timeline))
        return job.id


class _FakeChartChat:
    def __init__(self, reply: dict) -> None:
        self.reply = reply
        self.calls: list[dict] = []

    def structured(self, step, model, system, user, schema, budget, temperature=0.2, images=None):
        self.calls.append({"step": step, "model": model, "user": user, "temperature": temperature})
        return schema.model_validate(self.reply)


def _install_fake_chart(monkeypatch, reply: dict | None = None) -> list[_FakeChartChat]:
    chats: list[_FakeChartChat] = []
    good = reply or {"chart": "bar", "labels": ["Jan", "Feb", "Mar"], "values": [1200, 950, 1430]}

    def make_client(_api_key: str) -> _FakeChartChat:
        chats.append(_FakeChartChat(good))
        return chats[-1]

    def fake_render(scene, out: Path) -> RenderResult:
        out = Path(out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"\x00\x00\x00\x18ftypmp42chart")
        return RenderResult(
            path=out,
            frames=int(round(scene.fps * scene.duration_s)),
            width=scene.width,
            height=scene.height,
            fps=scene.fps,
        )

    monkeypatch.setattr(chart_agent, "OpenRouterChat", make_client)
    monkeypatch.setattr(chart_agent, "render_scene", fake_render)
    return chats


def test_new_media_tools_are_listed_with_expected_pricing_and_grants(client, make_tenant):
    _, h = make_tenant("media-tools-catalog")
    items = {t["name"]: t for t in client.get("/v1/agent/tools", headers=h).json()}

    assert items["find_scenes"]["paid"] is False
    assert items["find_scenes"]["needs_grant"] is False
    assert items["sync_to_beat"]["paid"] is False
    assert items["sync_to_beat"]["needs_grant"] is False
    assert items["make_chart"]["paid"] is True
    assert items["make_chart"]["needs_grant"] is False
    assert tools.is_paid("make_chart") is True
    assert tools.is_paid("find_scenes") is False
    assert tools.is_paid("sync_to_beat") is False


def test_agent_finds_scenes_in_upload_project_and_job(client, make_tenant, model):
    tenant, h = make_tenant("media-scenes-ok")
    upload_id = _seed_upload(tenant)
    project_id = _seed_project(tenant, upload_id)
    job_id = _seed_finished_job(tenant)

    script = model(
        tool_use("find_scenes", {"upload_id": str(upload_id)}, id_="toolu_scene_up"),
        text("Two scenes found at 2.00s."),
    )
    conv = _conversation(client, h)
    out = _say(client, h, conv, f"Find the scene cuts in upload {upload_id}")
    assert out["run"]["status"] == "succeeded"
    assert out["reply"] == "Two scenes found at 2.00s."

    sent = json.loads(script.requests[1]["messages"][-1]["content"][0]["content"])["untrusted_data"]
    assert len(sent["scenes"]) == 2
    assert sent["cuts_ms"] == [0, 2000, 4000]
    assert sent["lines"][0] == "Scene 1: 0:00 to 0:02"

    # Project and finished job sources resolve the same video for the owning tenant.
    for payload in ({"project_id": str(project_id)}, {"job_id": str(job_id)}):
        res_text, is_err = _call("find_scenes", payload, tenant)
        assert not is_err, res_text
        data = json.loads(res_text)["untrusted_data"]
        assert data["cuts_ms"] == [0, 2000, 4000]


def test_find_scenes_enforces_tenant_isolation_and_validates_inputs(client, make_tenant):
    owner, _ = make_tenant("scenes-owner")
    intruder, _ = make_tenant("scenes-intruder")
    upload_id = _seed_upload(owner)
    audio_id = _seed_upload(owner, audio=True)
    project_id = _seed_project(owner, upload_id)
    job_id = _seed_finished_job(owner)

    for payload in (
        {"upload_id": str(upload_id)},
        {"project_id": str(project_id)},
        {"job_id": str(job_id)},
    ):
        run_id = _run(intruder)
        res_text, is_err = _call("find_scenes", payload, intruder, run_id=run_id)
        assert is_err
        assert "404" in res_text
        with session_scope() as db:
            action = db.scalar(select(AgentAction).where(AgentAction.run_id == run_id))
            assert action.outcome == "refused"
            assert action.status_code == 404

    # Audio uploads and ambiguous source arguments are refused cleanly.
    res_audio, is_err = _call("find_scenes", {"upload_id": str(audio_id)}, owner)
    assert is_err and "422" in res_audio and "audio" in res_audio

    res_both, is_err = _call("find_scenes", {"upload_id": str(upload_id), "job_id": str(job_id)}, owner)
    assert is_err and "invalid arguments" in res_both


def test_agent_syncs_cuts_to_the_beat_and_isolates_tenants(client, make_tenant, model):
    tenant, h = make_tenant("media-beats-ok")
    intruder, _ = make_tenant("media-beats-intruder")
    audio_id = _seed_upload(tenant, audio=True)
    job_id = _seed_finished_job(tenant, cuts_ms=(1420,))

    script = model(
        tool_use(
            "sync_to_beat",
            {"upload_id": str(audio_id), "cuts_ms": [430, 1080, 1890]},
            id_="toolu_beat_1",
        ),
        text("Snapped two cuts to the beat."),
    )
    conv = _conversation(client, h)
    out = _say(client, h, conv, "Sync my cuts to the beat")
    assert out["run"]["status"] == "succeeded"

    sent = json.loads(script.requests[1]["messages"][-1]["content"][0]["content"])["untrusted_data"]
    assert len(sent["beats_ms"]) >= 3
    assert len(sent["cuts_ms"]) == 3
    # 430ms and 1080ms sit within 250ms of the 500ms and 1000ms clicks; 1890ms is within 250ms of 2000ms.
    assert abs(sent["cuts_ms"][0] - 500) <= 60
    assert abs(sent["cuts_ms"][1] - 1000) <= 60
    assert sent["moved"] >= 2

    # Without explicit cuts, a finished job uses the scene cuts from its timeline.json.
    res_job, is_err = _call("sync_to_beat", {"job_id": str(job_id)}, tenant)
    assert not is_err, res_job
    job_data = json.loads(res_job)["untrusted_data"]
    assert len(job_data["cuts_ms"]) == 1
    assert abs(job_data["cuts_ms"][0] - 1500) <= 60

    # Cross-tenant calls are refused with 404.
    for payload in ({"upload_id": str(audio_id)}, {"job_id": str(job_id)}):
        res_other, is_err = _call("sync_to_beat", payload, intruder)
        assert is_err and "404" in res_other


def test_agent_makes_chart_video_traces_job_id_and_isolates_tenants(client, make_tenant, model, monkeypatch):
    tenant, h = make_tenant("media-chart-ok")
    intruder, other_h = make_tenant("media-chart-intruder")
    chats = _install_fake_chart(monkeypatch)

    script = model(
        tool_use(
            "make_chart",
            {"request": "bar chart of monthly sales", "csv": CSV_SALES},
            id_="toolu_chart_1",
        ),
        text("Your sales chart video is ready."),
    )
    conv = _conversation(client, h)
    out = _say(client, h, conv, "Make a bar chart of monthly sales from Jan 1200, Feb 950, Mar 1430")
    assert out["run"]["status"] == "succeeded"
    assert out["reply"] == "Your sales chart video is ready."
    assert len(chats) == 1

    sent = json.loads(script.requests[1]["messages"][-1]["content"][0]["content"])["untrusted_data"]
    chart_job_id = sent["id"]
    assert sent["status"] == "succeeded"

    # The trace records the job_id on the paid make_chart action and redacts free-text arguments.
    trace = _trace(client, h, conv)
    action = trace[0]["events"][1]
    assert action["kind"] == "tool_call"
    assert action["tool"] == "make_chart"
    assert action["outcome"] == "ok"
    assert action["job_id"] == chart_job_id
    with session_scope() as db:
        row = db.scalar(select(AgentAction).where(AgentAction.job_id == uuid.UUID(chart_job_id)))
        assert row is not None
        assert row.arguments["request"].startswith("<text, ")
        assert row.arguments["csv"].startswith("<text, ")

    # Repeating the same tool_use_id in the same run returns the same job without another LLM call.
    run_id = uuid.UUID(out["run"]["id"])
    again_text, is_err = _call(
        "make_chart",
        {"request": "bar chart of monthly sales", "csv": CSV_SALES},
        tenant,
        run_id=run_id,
        tool_use_id="toolu_chart_1",
    )
    assert not is_err
    assert json.loads(again_text)["untrusted_data"]["id"] == chart_job_id
    assert len(chats) == 1

    # Another tenant cannot read the chart job or its files.
    assert client.get(f"/v1/jobs/{chart_job_id}", headers=other_h).status_code == 404
    res_other, is_err = _call("get_job", {"job_id": chart_job_id}, intruder)
    assert is_err and "404" in res_other


def test_make_chart_refuses_bad_csv_and_hallucinated_numbers_without_leaving_a_job(client, make_tenant, monkeypatch):
    tenant, _ = make_tenant("media-chart-refuse")
    _install_fake_chart(
        monkeypatch,
        reply={"chart": "bar", "labels": ["Jan", "Feb", "Mar"], "values": [1200, 950, 9999]},
    )

    bad_csv_text, is_err = _call(
        "make_chart", {"request": "bar chart of sales", "csv": "month,sales\nJan,lots\n"}, tenant
    )
    assert is_err and "422" in bad_csv_text and "not a number" in bad_csv_text

    invented_text, is_err = _call("make_chart", {"request": "bar chart of sales", "csv": CSV_SALES}, tenant)
    assert is_err and "422" in invented_text and "not in your data file" in invented_text

    with session_scope() as db:
        jobs = db.scalars(select(Job).where(Job.tenant_id == uuid.UUID(str(tenant)))).all()
        assert jobs == []
