"""Tests for per-tenant versioned style bibles (CRUD, versioning, activation, isolation, and director obedience)."""

import uuid

import video_studio.api  # noqa: F401
from video_studio.config import Settings
from video_studio.director import plan, shots
from video_studio.director.context import Ctx, DirectorDeps
from video_studio.director.llm import Director, ReplayChat
from video_studio.director.models import Brief, DirectorScript, Line, Verification
from video_studio.director.runner import config_from
from video_studio.style_bible import director_prompt_block
from video_studio.templates import get_template


def test_style_bible_crud_versioning_activation_and_tenant_isolation(client, make_tenant):
    _, h_a = make_tenant("bible-a")
    _, h_b = make_tenant("bible-b")

    # Also works via /v1/presets with kind="style_bible"
    via_presets = client.post(
        "/v1/presets",
        json={"kind": "style_bible", "name": "PresetBible", "config": {"notes": "stored in presets"}},
        headers=h_a,
    )
    assert via_presets.status_code == 201, via_presets.text
    assert via_presets.json()["kind"] == "style_bible"

    # Dedicated /v1/style-bibles API
    r1 = client.post(
        "/v1/style-bibles",
        json={
            "name": "ChannelMain",
            "style_id": "pixel_art",
            "activate": True,
            "config": {"text_rules": {"narrator_max_words": 7}, "notes": "first version"},
        },
        headers=h_a,
    )
    assert r1.status_code == 201, r1.text
    b1 = r1.json()
    assert b1["version"] == 1
    assert b1["active"] is True
    assert b1["style_id"] == "pixel_art"
    assert b1["config"]["text_rules"]["narrator_max_words"] == 7

    # Duplicate name -> 409
    dup = client.post("/v1/style-bibles", json={"name": "ChannelMain"}, headers=h_a)
    assert dup.status_code == 409

    # Edit bumps version and preserves version 1 in history
    edited = client.patch(
        f"/v1/style-bibles/{b1['id']}",
        json={
            "config": {"text_rules": {"narrator_max_words": 5}, "notes": "tighter captions"},
            "rewrite_for_style": "ink_wash",
        },
        headers=h_a,
    )
    assert edited.status_code == 200, edited.text
    b2 = edited.json()
    assert b2["version"] == 2
    assert b2["style_id"] == "ink_wash"
    assert b2["config"]["text_rules"]["narrator_max_words"] == 5

    # Historical version lookup
    v1 = client.get(f"/v1/style-bibles/{b1['id']}", params={"version": 1}, headers=h_a)
    assert v1.status_code == 200
    assert v1.json()["version"] == 1
    assert v1.json()["style_id"] == "pixel_art"
    assert v1.json()["config"]["text_rules"]["narrator_max_words"] == 7

    # Second bible + switching active via /use
    r2 = client.post("/v1/style-bibles", json={"name": "SecondShow", "style_id": "chalkboard"}, headers=h_a)
    assert r2.status_code == 201
    b_second = r2.json()
    assert b_second["active"] is False

    use = client.post(f"/v1/style-bibles/{b_second['id']}/use", headers=h_a)
    assert use.status_code == 200 and use.json()["active"] is True

    active = client.get("/v1/style-bibles/active", headers=h_a)
    assert active.status_code == 200 and active.json()["id"] == b_second["id"]

    # First bible is now inactive
    prev = client.get(f"/v1/style-bibles/{b1['id']}", headers=h_a)
    assert prev.json()["active"] is False

    # Tenant isolation: tenant B cannot see, edit, activate, or delete tenant A's bible
    assert client.get("/v1/style-bibles", headers=h_b).json() == []
    assert client.get("/v1/style-bibles/active", headers=h_b).status_code == 404
    assert client.get(f"/v1/style-bibles/{b1['id']}", headers=h_b).status_code == 404
    assert client.patch(f"/v1/style-bibles/{b1['id']}", json={"name": "Stolen"}, headers=h_b).status_code == 404
    assert client.post(f"/v1/style-bibles/{b1['id']}/use", headers=h_b).status_code == 404
    assert client.delete(f"/v1/style-bibles/{b1['id']}", headers=h_b).status_code == 404

    # Delete works for owner
    assert client.delete(f"/v1/style-bibles/{b_second['id']}", headers=h_a).status_code == 200
    assert client.get(f"/v1/style-bibles/{b_second['id']}", headers=h_a).status_code == 404


def test_director_loads_and_obeys_active_style_bible(tmp_path):
    """Director brief + shots stages inject the active style bible and override ShotList.style from it."""
    active_bible = {
        "id": str(uuid.uuid4()),
        "name": "InkNoir",
        "version": 3,
        "style_id": "ink_wash",
        "config": {
            "version": 3,
            "active": True,
            "style_id": "ink_wash",
            "look": {
                "background": "Ink wash parchment with stark midnight shadows",
                "palette": ["#f3efe6", "#e6dfd1", "#1f2421", "#b5382a", "#141615"],
                "lighting": "Single lantern rim highlight",
                "camera_perspective": "side-on 2D stage view",
                "line_style": "expressive brush ink",
                "avoid": ["neon gradients", "stock photos"],
            },
            "camera_rules": {
                "default_framing": "locked wide stage",
                "emotional_move": "slow push-in",
                "object_cuts": "hard cut close-up",
            },
            "text_rules": {"narrator_max_words": 6},
        },
    }
    block = director_prompt_block(active_bible)
    assert "InkNoir" in block and "max 6 words" in block and "Ink wash parchment" in block

    chat = ReplayChat(
        [
            {
                "step": "brief",
                "reply": {
                    "audience": "Animated short-film viewers",
                    "goal": "Feel quiet momentum",
                    "tone": "contemplative, stark",
                    "length_s": 30,
                    "key_message": "Small daily habits compound.",
                },
            },
            {
                "step": "shots",
                "reply": {
                    "style": {
                        "look": "generic look",
                        "palette": "generic palette",
                        "lighting": "flat",
                        "lens": "50mm",
                        "avoid": ["watermarks"],
                    },
                    "shots": [
                        {
                            "id": "s1",
                            "beat": "b1",
                            "line": 0,
                            "intent": "Character lights lantern",
                            "source": "stock_photo",
                            "subject": "lantern",
                            "exclude": [],
                            "query": "dark paper lantern",
                            "prompt": "",
                            "camera": "static",
                            "on_screen": "DAY 1",
                            "weight": 1.0,
                        },
                        {
                            "id": "s2",
                            "beat": "b1",
                            "line": 1,
                            "intent": "Ink brush sweeps",
                            "source": "stock_photo",
                            "subject": "brush",
                            "exclude": [],
                            "query": "calligraphy brush ink",
                            "prompt": "",
                            "camera": "push in",
                            "on_screen": "",
                            "weight": 1.0,
                        },
                        {
                            "id": "s3",
                            "beat": "b1",
                            "line": 2,
                            "intent": "Dawn breaks",
                            "source": "stock_photo",
                            "subject": "horizon",
                            "exclude": [],
                            "query": "misty mountain dawn",
                            "prompt": "",
                            "camera": "static",
                            "on_screen": "",
                            "weight": 1.0,
                        },
                    ],
                },
            },
        ]
    )
    settings = Settings()
    ctx = Ctx(
        topic="How quiet habits build momentum",
        job_dir=tmp_path,
        settings=settings,
        template=get_template("bold"),
        director=Director(chat, config_from(settings)),
        deps=DirectorDeps(chat=chat, tts=lambda _v, _s: None),  # type: ignore[arg-type]
        style_bible=active_bible,
    )

    brief = plan.run_brief(ctx, "")
    assert isinstance(brief, Brief)
    assert "ACTIVE STYLE BIBLE (InkNoir, v3, style=ink_wash)" in chat.last_user["brief"]

    ctx.artifacts["brief"] = brief
    ctx.artifacts["verify"] = Verification(
        method="skipped",
        script=DirectorScript(
            title="Momentum",
            lines=[
                Line(beat="b1", text="Day one begins quietly."),
                Line(beat="b1", text="Each stroke adds weight."),
                Line(beat="b1", text="Then the horizon clears."),
            ],
        ),
    )
    shot_list = shots.run_shots(ctx, "")
    assert "ACTIVE STYLE BIBLE (InkNoir" in chat.last_user["shots"]
    assert shot_list.style.look == "Ink wash parchment with stark midnight shadows"
    assert shot_list.style.lighting == "Single lantern rim highlight"
    assert shot_list.style.lens == "locked wide stage"
    assert "neon gradients" in shot_list.style.avoid
    assert "watermarks" in shot_list.style.avoid
