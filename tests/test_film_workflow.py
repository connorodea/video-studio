"""End-to-end API tests for the film workflow (stubbed models), shot reference-frame gates, and a real 10s render."""

import base64
import io
import json
import subprocess

import pytest
from PIL import Image

import video_studio.api  # noqa: F401
from video_studio import film, film_llm, film_renderer
from video_studio.storage import job_dir


class StubFilmChat:
    """Stubbed structured-output chat recording every model id, step, and attached image."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def structured(self, step, model, system, user, schema, budget, temperature=0.2, images=None):
        self.calls.append({"step": step, "model": model, "images": len(images or []), "user": user})
        if step == "film:ideas":
            ideas = [
                {
                    "index": i,
                    "title": f"Silent Story {i}",
                    "summary": f"Line one of distinct story {i}. Line two shows the turning point without voiceover.",
                    "true_story": i in (2, 7),
                    "fact_check_required": i == 2,  # true_story=True on #7 should still force fact_check_required=True
                    "fact_check_notes": "Verify dates and names." if i in (2, 7) else "",
                }
                for i in range(1, 11)
            ]
            return schema.model_validate({"ideas": ideas})
        if step == "film:plan":
            return schema.model_validate(
                {
                    "title": "THE LANTERN",
                    "scenes": [
                        {
                            "id": "sc1",
                            "duration_s": 1.2,
                            "kind": "calm",
                            "visual": "Small figure stands beside a glowing streetlamp.",
                            "camera": "locked",
                            "narrator_text": "One two three four five six seven eight nine ten",
                            "hud_day": 1,
                            "sfx": ["whoosh"],
                            "has_shadow": True,
                        },
                        {
                            "id": "sc2",
                            "duration_s": 1.0,
                            "kind": "montage",
                            "visual": "Figure sprints across dark skyline.",
                            "camera": "parallax_scroll",
                            "narrator_text": "Keep going.",
                            "dialogue_text": "Quit now.",
                            "hud_day": 14,
                            "hud_pop": "+14",
                            "sfx": ["pop", "hit"],
                            "impact_flash": True,
                            "has_shadow": True,
                        },
                        {
                            "id": "sc3",
                            "duration_s": 1.0,
                            "kind": "title_card",
                            "visual": "Title card types on letter by letter.",
                            "camera": "slow_push_in",
                            "narrator_text": "LANTERN",
                            "dialogue_text": "Hold the light.",
                            "sfx": ["typewriter"],
                        },
                    ],
                }
            )
        if step == "film:revise":
            return schema.model_validate(
                {
                    "title": "THE BRIGHT LANTERN",
                    "scenes": [
                        {
                            "id": "sc1",
                            "duration_s": 1.0,
                            "kind": "calm",
                            "visual": "Updated brighter streetlamp opening.",
                            "camera": "locked",
                            "narrator_text": "Day one starts bright.",
                            "hud_day": 1,
                            "sfx": ["whoosh"],
                            "has_shadow": True,
                        },
                        {
                            "id": "sc2",
                            "duration_s": 1.0,
                            "kind": "title_card",
                            "visual": "Title card types on.",
                            "camera": "slow_push_in",
                            "narrator_text": "BRIGHT",
                            "sfx": ["typewriter"],
                        },
                    ],
                }
            )
        if step == "film:thumbnails":
            return schema.model_validate(
                {
                    "thumbnails": [
                        {"index": 1, "text": "ONE TWO THREE FOUR FIVE", "visual": "Wide dark stage"},
                        {"index": 2, "text": "DAY ONE", "visual": "Character vs shadow"},
                        {"index": 3, "text": "THE SPARK", "visual": "Lantern closeup"},
                    ]
                }
            )
        if step == "film:titles":
            return schema.model_validate(
                {
                    "titles": [
                        "The Quiet Lantern",
                        "30 Days Without Quitting",
                        "Outrunning Your Own Shadow",
                        "Why Day 1 Is Loudest",
                        "Keep One Small Light",
                    ]
                }
            )
        raise AssertionError(f"unexpected step: {step}")


def _tiny_png_b64() -> str:
    buf = io.BytesIO()
    Image.new("RGB", (64, 36), (18, 22, 34)).save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


@pytest.fixture
def stub_chat(monkeypatch):
    chat = StubFilmChat()
    monkeypatch.setattr(film_llm, "get_chat", lambda _settings: chat)
    return chat


def test_full_film_workflow_with_approval_and_frame_gates(client, make_tenant, stub_chat, data_dir):
    tenant_a, h_a = make_tenant("film-a")
    _, h_b = make_tenant("film-b")

    # 0. Activate a small fast style bible (max 6 narrator words)
    sb = client.post(
        "/v1/style-bibles",
        json={
            "name": "WorkflowBible",
            "style_id": "ink_wash",
            "activate": True,
            "config": {
                "format": {"width": 640, "height": 360, "fps": 12},
                "text_rules": {"narrator_max_words": 6},
            },
        },
        headers=h_a,
    )
    assert sb.status_code == 201

    # 1. Ideas from vision reference screenshot -> 10 ideas, true-story fact-check flags, vision model used
    r_ideas = client.post(
        "/v1/films/ideas",
        json={"reference_image_b64": _tiny_png_b64(), "topic_hint": "quiet discipline"},
        headers=h_a,
    )
    assert r_ideas.status_code == 202, r_ideas.text
    ideas_job = r_ideas.json()
    assert ideas_job["status"] == "succeeded"
    ideas = ideas_job["result"]["ideas"]
    assert len(ideas) == 10
    assert ideas_job["result"]["reference_used"] is True
    assert ideas[1]["true_story"] is True and ideas[1]["fact_check_required"] is True
    assert ideas[6]["true_story"] is True and ideas[6]["fact_check_required"] is True
    assert stub_chat.calls[-1]["images"] == 1

    # 2. Plan film -> status awaiting_approval, enforces style bible max 6 words, uses Haiku 5.5 default!
    r_plan = client.post(
        "/v1/films/plan",
        json={"idea": ideas[0]["summary"]},
        headers=h_a,
    )
    assert r_plan.status_code == 202, r_plan.text
    plan_data = r_plan.json()
    film_id = plan_data["film_id"]
    assert plan_data["film"]["status"] == "awaiting_approval"
    assert plan_data["film"]["style_id"] == "ink_wash"
    assert len(plan_data["film"]["scenes"][0]["narrator_text"].split()) <= 6
    assert "haiku-5.5" in stub_chat.calls[-1]["model"]

    # Render is BLOCKED (409) while awaiting_approval
    blocked = client.post(f"/v1/films/{film_id}/render", json={}, headers=h_a)
    assert blocked.status_code == 409

    # 3. Revise film -> bumps revision, stays awaiting_approval
    r_rev = client.post(f"/v1/films/{film_id}/revise", json={"notes": "Brighter opening"}, headers=h_a)
    assert r_rev.status_code == 202
    assert r_rev.json()["film"]["revision"] == 2
    assert r_rev.json()["film"]["status"] == "awaiting_approval"

    # 4. Approve film -> status approved
    r_app = client.post(f"/v1/films/{film_id}/approve", headers=h_a)
    assert r_app.status_code == 200
    assert r_app.json()["status"] == "approved"

    # 5. Render WITH reference-frame gate (skip_frame_gate=False) -> creates full-res test frame, awaits approval
    r_gate = client.post(f"/v1/films/{film_id}/render", json={"skip_frame_gate": False}, headers=h_a)
    assert r_gate.status_code == 202, r_gate.text
    gate_job = r_gate.json()["job"]
    assert gate_job["status"] == "succeeded"
    assert gate_job["result"]["gate_status"] == "awaiting_frame_approval"
    gate_id = gate_job["result"]["frame_gate"]["id"]
    assert gate_job["result"]["frame_gate"]["width"] == 640
    assert gate_job["result"]["frame_gate"]["height"] == 360

    # Download full-res reference frame PNG + verify tenant B gets 404
    frame_resp = client.get(f"/v1/films/shots/{gate_id}/frame", headers=h_a)
    assert frame_resp.status_code == 200 and frame_resp.headers["content-type"] == "image/png"
    assert client.get(f"/v1/films/shots/{gate_id}/frame", headers=h_b).status_code == 404
    assert client.get(f"/v1/films/{film_id}", headers=h_b).status_code == 404

    # Shot render refuses (409) until gate is approved
    assert client.post(f"/v1/films/shots/{gate_id}/render", json={}, headers=h_a).status_code == 409

    # Approve reference frame gate -> now full render proceeds!
    assert (
        client.post(f"/v1/films/shots/{gate_id}/approve", json={"notes": "looks great"}, headers=h_a).status_code == 200
    )
    r_full = client.post(f"/v1/films/{film_id}/render", json={"skip_frame_gate": False}, headers=h_a)
    assert r_full.status_code == 202
    full_job = r_full.json()["job"]
    assert full_job["status"] == "succeeded"
    assert full_job["result"]["gate_status"] == "approved"
    assert (job_dir(data_dir, tenant_a, full_job["id"]) / "output.mp4").is_file()

    # Subsequent shot preview for a new shot id reuses existing preview PNG when dimensions match!
    r_prev = client.post(
        "/v1/films/shots/preview",
        json={"film_id": film_id, "shot_id": "reuse_check"},
        headers=h_a,
    )
    assert r_prev.status_code == 202
    assert r_prev.json()["result"]["reused_preview"] is True

    # 6. Plain-English fix -> bumps revision and re-renders
    r_fix = client.post(
        f"/v1/films/{film_id}/fix",
        json={"notes": "Make the lantern even warmer"},
        headers=h_a,
    )
    assert r_fix.status_code == 202
    assert r_fix.json()["film"]["revision"] == 3
    assert r_fix.json()["film"]["status"] == "rendered"

    # 7. Export -> status exported
    r_exp = client.post(f"/v1/films/{film_id}/export", json={"quality": "high"}, headers=h_a)
    assert r_exp.status_code == 202
    assert r_exp.json()["film"]["status"] == "exported"
    assert (job_dir(data_dir, tenant_a, r_exp.json()["job"]["id"]) / "output.mp4").is_file()

    # 8. Thumbnails -> 3 at exact 1280x720, text strictly <= 3 words (even though stub returned 5 words!)
    r_th = client.post(f"/v1/films/{film_id}/thumbnails", json={}, headers=h_a)
    assert r_th.status_code == 202
    th_job = r_th.json()["job"]
    thumbs = th_job["result"]["thumbnails"]
    assert len(thumbs) == 3
    for t in thumbs:
        assert (t["width"], t["height"]) == (1280, 720)
        assert len(t["text"].split()) <= 3
        p = job_dir(data_dir, tenant_a, th_job["id"]) / t["file"]
        assert p.is_file()
        with Image.open(p) as im:
            assert im.size == (1280, 720)

    # 9. Titles -> 5 title ideas
    r_ti = client.post(f"/v1/films/{film_id}/titles", headers=h_a)
    assert r_ti.status_code == 202
    assert len(r_ti.json()["job"]["result"]["titles"]) == 5


def test_integration_render_10s_film_from_fixed_scene_list_and_ffprobe(tmp_path):
    """Integration test: render a real 10s 1920x1080 film from a fixed scene list (no model) and verify with ffprobe."""
    scenes = film.default_test_scenes(duration_s=10.0, title="FOCUS")
    out_mp4 = tmp_path / "film_10s.mp4"
    info = film_renderer.render_film(
        scenes,
        style_id="pixel_art",
        style_bible=None,
        out_mp4=out_mp4,
        work_dir=tmp_path / "work",
    )
    assert out_mp4.is_file()
    assert info["width"] == 1920 and info["height"] == 1080 and info["fps"] == 30
    assert info["sfx"]["provenance"]["youtube_safe"] is True
    assert info["sfx"]["event_count"] >= 6

    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(out_mp4)],
        capture_output=True,
        text=True,
        check=True,
    )
    data = json.loads(probe.stdout)
    streams = data["streams"]
    video = next((s for s in streams if s["codec_type"] == "video"), None)
    audio = next((s for s in streams if s["codec_type"] == "audio"), None)
    assert video is not None and audio is not None
    assert video["codec_name"] == "h264"
    assert int(video["width"]) == 1920
    assert int(video["height"]) == 1080
    assert audio["codec_name"] == "aac"
    duration = float(data["format"]["duration"])
    assert 9.5 <= duration <= 10.6, f"expected ~10s film, got {duration}s"
