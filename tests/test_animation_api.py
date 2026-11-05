"""The animated job kind through FilmFusion's API and worker. The director and renderer are faked: no paid call."""

import json
import subprocess
from pathlib import Path

import pytest

from video_studio.caption_styles import STYLES
from video_studio.config import get_settings

pytestmark = pytest.mark.db

TOPIC = "Why we keep small promises"


@pytest.fixture
def no_enqueue(monkeypatch):
    calls = []
    monkeypatch.setattr("video_studio.worker.enqueue", lambda job_id: calls.append(job_id))
    return calls


@pytest.fixture
def animation_on(monkeypatch):
    monkeypatch.setenv("VS_ANIMATION_ENABLED", "true")
    monkeypatch.setenv("VS_OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("VS_REPLICATE_API_TOKEN", "r8-test")
    get_settings.cache_clear()
    yield monkeypatch
    get_settings.cache_clear()


@pytest.fixture
def animation_off(monkeypatch):
    monkeypatch.setenv("VS_ANIMATION_ENABLED", "false")
    get_settings.cache_clear()
    yield monkeypatch
    get_settings.cache_clear()


def test_animation_route_says_why_it_is_off(client, make_tenant, animation_off):
    _, h = make_tenant()
    body = client.get("/v1/animation", headers=h).json()
    assert body["enabled"] is False and "VS_ANIMATION_ENABLED" in body["reason"]
    assert body["formats"] == ["short_reflection", "long_listicle"]
    assert client.get("/v1/animation").status_code == 401


def test_animation_route_on(client, make_tenant, animation_on):
    _, h = make_tenant()
    assert client.get("/v1/animation", headers=h).json() == {
        "enabled": True,
        "reason": None,
        "formats": ["short_reflection", "long_listicle"],
    }


def test_animated_job_refused_when_off(client, make_tenant, animation_off, no_enqueue):
    _, h = make_tenant()
    r = client.post("/v1/jobs", json={"topic": TOPIC, "kind": "animated"}, headers=h)
    assert r.status_code == 422 and "VS_ANIMATION_ENABLED" in r.text
    assert no_enqueue == [] and client.get("/v1/jobs", headers=h).json() == []


@pytest.mark.parametrize(
    "extra",
    [
        {"voice": "af_sky"},
        {"speed": 1.1},
        {"visuals": "stock"},
        {"transition": "fade"},
        {"effects": False},
        {"caption_style": next(iter(STYLES))},
        {"animation_format": "made_up"},
        {"minutes": 0},
        {"chapters": 41},
    ],
)
def test_animated_job_rejects_short_only_fields(client, make_tenant, animation_on, no_enqueue, extra):
    _, h = make_tenant()
    r = client.post("/v1/jobs", json={"topic": TOPIC, "kind": "animated", **extra}, headers=h)
    assert r.status_code == 422, r.text
    assert no_enqueue == []


@pytest.mark.parametrize("extra", [{"animation_format": "long_listicle"}, {"minutes": 3}, {"chapters": 4}])
def test_short_job_rejects_animation_fields(client, make_tenant, no_enqueue, extra):
    _, h = make_tenant()
    assert client.post("/v1/jobs", json={"topic": TOPIC, **extra}, headers=h).status_code == 422


def test_animated_job_stores_its_options(client, make_tenant, animation_on, no_enqueue):
    _, h = make_tenant()
    body = {"topic": TOPIC, "kind": "animated", "animation_format": "long_listicle", "minutes": 4, "chapters": 3}
    job = client.post("/v1/jobs", json=body, headers=h).json()
    assert job["options"] == {"kind": "animated", "format": "long_listicle", "minutes": 4, "chapters": 3}
    assert len(no_enqueue) == 1


def _fake_pipeline(monkeypatch, calls):
    """cli.plan writes a storyboard and captions; cli.produce returns a real 2 s 1920x1080 MP4."""
    from video_studio.animation import cli

    def plan(args, fmt, topic):
        work = Path(args.out)
        work.mkdir(parents=True, exist_ok=True)
        image = work / "beat.png"
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=c=navy:s=64x36",
                "-frames:v",
                "1",
                str(image),
            ],
            check=True,
        )
        beats = [{"image": str(image), "narration": "Keep the small promise."}]
        (work / "storyboard.json").write_text(json.dumps({"title": "Small promises", "beats": beats}))
        (work / "youtube.json").write_text(json.dumps({"title": "Small promises", "description": "d", "tags": ["t"]}))
        (work / "captions.srt").write_text("1\n00:00:00,000 --> 00:00:01,500\nKeep the small promise.\n")
        calls.append(("plan", fmt["name"], topic, args.max_images))
        return work

    def produce(work, fmt, backend, *rest):
        out = Path(work) / "final.mp4"
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=c=navy:s=1920x1080:r=24:d=2",
                "-f",
                "lavfi",
                "-i",
                "anullsrc=r=48000:cl=stereo",
                "-t",
                "2",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-shortest",
                str(out),
            ],
            check=True,
        )
        calls.append(("produce", backend))
        return out

    monkeypatch.setattr(cli, "plan", plan)
    monkeypatch.setattr(cli, "produce", produce)


@pytest.mark.render
def test_animated_job_runs_in_the_worker(client, make_tenant, data_dir, animation_on):
    calls = []
    _fake_pipeline(animation_on, calls)
    tenant_id, h = make_tenant()
    job = client.post("/v1/jobs", json={"topic": TOPIC, "kind": "animated"}, headers=h).json()
    job = client.get(f"/v1/jobs/{job['id']}", headers=h).json()
    assert job["status"] == "succeeded", job["error"]
    assert calls[0][:3] == ("plan", "short_reflection", TOPIC) and calls[1] == ("produce", "preview")
    result = job["result"]
    assert (result["kind"], result["width"], result["height"], result["beats"]) == ("animated", 1920, 1080, 1)
    directory = data_dir / "tenants" / tenant_id / "jobs" / job["id"]
    for name in ("output.mp4", "captions.srt", "timeline.json", "script.json", "metadata.json"):
        assert (directory / name).is_file(), name
    timeline = json.loads((directory / "timeline.json").read_text())
    assert (timeline["width"], timeline["height"]) == (1920, 1080)
    assert not (directory / "work").exists()


@pytest.mark.render
def test_animated_job_director_failure_is_not_retried(client, make_tenant, animation_on):
    from video_studio.animation import cli

    def plan(*a):
        raise RuntimeError("director gave up")

    animation_on.setattr(cli, "plan", plan)
    _, h = make_tenant()
    job = client.post("/v1/jobs", json={"topic": TOPIC, "kind": "animated"}, headers=h).json()
    job = client.get(f"/v1/jobs/{job['id']}", headers=h).json()
    assert job["status"] == "failed" and "director gave up" in job["error"]
