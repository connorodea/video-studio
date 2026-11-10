"""End-to-end guard test for the default full pipeline (SW1 item 6).

Proves that a single normal `make` job (`POST /v1/jobs` -> `jobs.execute`, with default `Settings` and NO
`pipeline=` override) runs all 15 director stages, mixes a ducked music bed with beat-snapped visual cuts,
evaluates numeric comparison chart insertion cleanly, runs the post-production finisher, writes SEO tags and
chapters to `metadata.json` (and renders them in `video-studio show`), burns captions, and produces a playable
1080x1920 (9:16) H.264/AAC MP4 verified with `ffprobe`.
"""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
import uuid
import wave
from pathlib import Path

import numpy as np
import pytest
from rich.console import Console

from tests import director_fixtures as dfx
from tests.effects_fixtures import FONT, load_pack_module
from video_studio import cli, jobs, tui
from video_studio.beats import beat_times
from video_studio.client import Client, ClientConfig
from video_studio.config import Settings
from video_studio.db import Job, JobStatus, session_scope
from video_studio.director.llm import ReplayChat
from video_studio.director.measure import integrated_loudness
from video_studio.director.runner import ORDER
from video_studio.graphics.render import RenderResult, browser_status
from video_studio.observability import bind
from video_studio.pipeline import uses_director
from video_studio.storage import job_dir

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")

TOPIC = "Global solar power versus coal generation"

# 8 lines across 4 beats (~89 words -> ~36 s at Bold's 157 wpm target), with a clear integer comparison in line 1.
SCRIPT_LINES: list[tuple[str, str]] = [
    ("b1", "Cheap sunlight now beats burning coal across modern global power grids."),
    ("b2", "Solar installations reached 450 gigawatts while new coal stayed at 120 gigawatts."),
    ("b2", "Utility buyers signed record daytime power contracts across sunny desert regions."),
    ("b3", "Factory automation pushed crystalline silicon panel prices down year after year."),
    ("b3", "Lithium battery banks store bright afternoon sunshine for evening neighborhood demand."),
    ("b3", "Modular solar arrays finish field construction much faster than steam turbines."),
    ("b4", "Transmission engineers now upgrade high voltage lines to carry midday electricity."),
    ("b4", "Affordable clean electrons keep winning whenever fresh power capacity gets built."),
]

SHOT_SPECS: list[tuple[str, str, str, str]] = [
    ("solar farm sunrise", "solar", "push in", ""),
    ("coal power smokestack", "coal", "pull out", "450 vs 120"),
    ("desert solar panels", "desert", "push in", ""),
    ("silicon factory robotics", "factory", "pull out", ""),
    ("grid battery storage", "battery", "push in", ""),
    ("workers mounting panels", "workers", "pull out", ""),
    ("high voltage pylons", "pylons", "push in", ""),
    ("city lights dusk", "city", "pull out", ""),
]


def _ff(*args: str) -> None:
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "-8", "-y", *args], check=True, timeout=120)


def _write_percussive_bed(path: Path, seconds: float = 50.0, bpm: float = 120.0, sr: int = 22050) -> Path:
    """Synthesize a crisp 120 BPM percussive click/drum bed so spectral-flux `beat_times()` detects real beats."""
    rng = np.random.default_rng(19)
    samples = rng.normal(0.0, 0.004, int(seconds * sr))
    hit_len = int(0.035 * sr)
    t = np.arange(hit_len) / sr
    # Percussive click + low punch: broadband onset every 500 ms survives AAC + loudnorm cleanly.
    hit = (0.75 * np.sin(2 * np.pi * 1100 * t) + 0.45 * np.sin(2 * np.pi * 140 * t)) * np.exp(-t / 0.005)
    period = 60.0 / bpm
    k = 1
    while k * period < seconds - 0.1:
        start = int(round(k * period * sr))
        samples[start : start + hit_len] += hit[: len(samples) - start]
        k += 1
    pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype("<i2")
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sr)
        wav.writeframes(pcm.tobytes())
    return path


def _build_percussive_effects_pack(root: Path) -> Path:
    """Build a FilmFusion effects pack whose `music-dark-meditations` track has real 120 BPM percussive beats."""
    lib = root / "library"
    tr = lib / "FILM_FUSION" / "TRANSITIONS"
    ov = lib / "FILM_FUSION" / "OVERLAYS"
    sfx = lib / "FILM_FUSION" / "SFX"
    music = lib / "FILM_FUSION" / "BG_MUSIC"
    lut_dir = lib / "FILM_FUSION" / "MOTION TEMPLATES" / "LUTS"
    fonts = lib / "FILM_FUSION" / "FONTS" / "_fonts (.ttf)"
    for d in (tr, ov, sfx, music, lut_dir, fonts):
        d.mkdir(parents=True, exist_ok=True)

    _ff(
        "-f",
        "lavfi",
        "-i",
        "color=c=black:s=320x180:r=24:d=0.5,drawbox=x=90:y=40:w=140:h=100:color=white:t=fill",
        "-pix_fmt",
        "yuv420p",
        str(tr / "FG_Transition_04_S.mp4"),
    )
    _ff(
        "-f",
        "lavfi",
        "-i",
        "color=c=gray:s=320x180:r=25:d=2,noise=alls=35:allf=t",
        "-pix_fmt",
        "yuv420p",
        str(ov / "16mm FILM GRAIN.mp4"),
    )
    _ff(
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=900:duration=0.25",
        "-ar",
        "44100",
        str(sfx / "resized_60fps_transition_sfx.wav"),
    )
    _write_percussive_bed(music / "dark-meditations.wav", seconds=50.0, bpm=120.0)

    rows = [
        f"{min(r * 1.0 + 0.03, 1):.3f} {g * 0.98:.3f} {b * 0.94:.3f}" for b in (0, 1) for g in (0, 1) for r in (0, 1)
    ]
    (lut_dir / "PGS Cinematic Tones 01.cube").write_text("TITLE cinematic\nLUT_3D_SIZE 2\n" + "\n".join(rows) + "\n")
    shutil.copyfile(FONT, fonts / "DejaVuBold-Ab3x.ttf")

    out = root / "pack"
    pack_mod = load_pack_module()
    pack_mod.build_pack(lib, out, log=lambda _m: None)
    return out


@pytest.fixture(scope="module")
def percussive_effects_pack(tmp_path_factory) -> Path:
    return _build_percussive_effects_pack(tmp_path_factory.mktemp("e2e-percussive-pack"))


class _DirectorAndChartChat(ReplayChat):
    """Replays scripted director stage replies and deterministically echoes chart rows if `chart_plan` runs."""

    def structured(self, step, model, system, user, schema, budget, temperature=0.2, images=None):
        if step == "chart_plan":
            rows = json.loads(user.splitlines()[0])["untrusted_data"]["rows"]
            self.calls.append(step)
            self.last_user[step] = user
            return schema.model_validate(
                {
                    "chart": "bar",
                    "labels": [str(r["label"]) for r in rows],
                    "values": [r["value"] for r in rows],
                }
            )
        return super().structured(step, model, system, user, schema, budget, temperature=temperature, images=images)


def _scripted_36s_replies() -> list[dict]:
    """Recorded LLM replies for a ~36 s, 4-beat, 8-shot director run containing a numeric comparison."""
    return [
        {
            "step": "brief",
            "reply": {
                "audience": "curious viewers following clean energy",
                "goal": "understand why solar deployment outpaced coal",
                "tone": "clear, grounded, brisk",
                "length_s": 36,
                "key_message": "cheap solar modules changed global power additions",
            },
        },
        {
            "step": "angle",
            "reply": {
                "angle": "cheap solar modules overtook coal",
                "hooks": [
                    {
                        "text": "Cheap sunlight now beats burning coal across modern global power grids.",
                        "on_screen": "Solar passes coal",
                        "device": "fact",
                    },
                    {
                        "text": "Why are grid operators choosing solar panels over coal plants?",
                        "on_screen": "Grid shift",
                        "device": "question",
                    },
                    {
                        "text": "Desert silicon fields are replacing giant smokestacks worldwide.",
                        "on_screen": "Silicon vs smoke",
                        "device": "image",
                    },
                ],
            },
        },
        {
            "step": "angle:judge",
            "reply": {
                "hooks": [
                    {"index": 0, "scores": {"stop": 9}, "total": 8.5, "note": "strong concrete opener"},
                    {"index": 1, "scores": {"stop": 7}, "total": 7.2, "note": "clear question"},
                    {"index": 2, "scores": {"stop": 7}, "total": 7.0, "note": "vivid"},
                ],
                "chosen": 0,
                "feedback": "",
            },
        },
        {
            "step": "outline",
            "reply": {
                "beats": [
                    {
                        "id": "b1",
                        "role": "hook",
                        "purpose": "open with global power shift",
                        "start_s": 0,
                        "duration_s": 3.5,
                    },
                    {
                        "id": "b2",
                        "role": "point",
                        "purpose": "compare solar and coal gigawatts",
                        "start_s": 3.5,
                        "duration_s": 11.0,
                    },
                    {
                        "id": "b3",
                        "role": "point",
                        "purpose": "silicon cost and battery storage",
                        "start_s": 14.5,
                        "duration_s": 11.5,
                    },
                    {
                        "id": "b4",
                        "role": "close",
                        "purpose": "transmission and takeaway",
                        "start_s": 26.0,
                        "duration_s": 10.0,
                    },
                ]
            },
        },
        {"step": "outline:judge", "reply": dfx.critique(8.5)},
        {
            "step": "script",
            "reply": {
                "title": "Why Solar Passed Coal",
                "lines": [{"beat": b, "text": t, "say": "", "claims": []} for b, t in SCRIPT_LINES],
            },
        },
        {"step": "critic", "reply": dfx.critique(8.5)},
        {
            "step": "verify:facts",
            "reply": {
                "lines": [
                    {"index": i, "verdict": "ok", "rewrite": None, "reason": ""} for i in range(len(SCRIPT_LINES))
                ]
            },
        },
        {
            "step": "shots",
            "reply": {
                "style": {
                    "look": "clean documentary daylight",
                    "palette": "warm gold and slate blue",
                    "lighting": "natural sunlight",
                    "lens": "wide documentary",
                    "avoid": ["logos", "watermarks"],
                },
                "shots": [
                    {
                        "id": f"s{i + 1}",
                        "beat": beat,
                        "line": i,
                        "intent": f"documentary view of {query}",
                        "source": "stock_photo",
                        "subject": subject,
                        "query": query,
                        "camera": camera,
                        "on_screen": on_screen,
                    }
                    for i, ((beat, _), (query, subject, camera, on_screen)) in enumerate(
                        zip(SCRIPT_LINES, SHOT_SPECS, strict=True)
                    )
                ],
            },
        },
        {"step": "shots:judge", "reply": dfx.critique(8.5)},
        {
            "step": "final_qa",
            "reply": {
                "frames": [
                    {"index": k, "visual": 8, "caption_legible": True, "matches_narration": 8, "note": ""}
                    for k in range(len(SCRIPT_LINES))
                ],
                "total": 8.5,
                "problems": [],
            },
        },
    ]


def _ffprobe_json(path: Path) -> dict:
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    return json.loads(proc.stdout)


def _render_console(renderable) -> str:
    console = Console(width=140, record=True, color_system=None)
    console.print(renderable)
    return console.export_text()


@needs_ffmpeg
@pytest.mark.db
@pytest.mark.render
def test_full_pipeline_default_make_job(
    client,
    make_tenant,
    data_dir,
    percussive_effects_pack,
    monkeypatch,
    tmp_path,
    caplog,
):
    """One normal `make` job with default Settings runs every built-in feature and produces a verified 9:16 MP4."""
    for env_key in (
        "VS_PIPELINE",
        "VS_DIRECTOR_MUSIC",
        "VS_BEAT_SYNC",
        "VS_SEO_METADATA",
        "VS_CHART_INSERT",
        "VS_FINISHER",
    ):
        monkeypatch.delenv(env_key, raising=False)

    # Out-of-the-box Settings: NO `pipeline=` override!
    settings = Settings(
        data_dir=data_dir,
        effects_dir=percussive_effects_pack,
        openrouter_api_key="sk-fake",
        _env_file=None,
    )
    assert settings.pipeline == "director"
    assert uses_director(settings) is True

    # Fake ONLY external network/TTS boundaries so `jobs.execute(..., providers=None)` runs `build_providers`.
    chat = _DirectorAndChartChat(_scripted_36s_replies())
    monkeypatch.setattr("video_studio.worker.enqueue", lambda _job_id: None)
    monkeypatch.setattr("video_studio.research.llm.OpenRouterChat", lambda _key: chat)
    monkeypatch.setattr("video_studio.pipeline._tts_factory", lambda _s: lambda _voice, speed: dfx.ToneTTS(speed))
    monkeypatch.setattr("video_studio.pipeline._aligner_factory", lambda _s: lambda: None)
    monkeypatch.setattr("video_studio.research.from_settings", lambda _s: None)

    tenant_id, headers = make_tenant("e2e-full-default", plan="business")
    api_key = headers["Authorization"].removeprefix("Bearer ").strip()

    create_resp = client.post("/v1/jobs", json={"topic": TOPIC}, headers=headers)
    assert create_resp.status_code == 202, create_resp.text
    job_id = create_resp.json()["id"]

    with caplog.at_level(logging.INFO):
        try:
            status = jobs.execute(uuid.UUID(job_id), settings, None, final_attempt=True)
        finally:
            bind(job_id=None, tenant_id=None)

    assert status == JobStatus.SUCCEEDED
    jdir = job_dir(data_dir, uuid.UUID(tenant_id), uuid.UUID(job_id))
    with session_scope() as db:
        job_row = db.get(Job, uuid.UUID(job_id))
        assert job_row is not None
        result = dict(job_row.result or {})

    # 1. Director stages ran (all 15 passed).
    assert result["director"]["pipeline"] == "director"
    assert len(ORDER) == 15
    assert [s["id"] for s in result["director"]["stages"]] == ORDER
    assert [s["status"] for s in result["director"]["stages"]] == ["passed"] * 15
    state = json.loads((jdir / "director" / "state.json").read_text())
    assert set(state["stages"]) == set(ORDER)
    assert [state["stages"][s]["status"] for s in ORDER] == ["passed"] * 15

    # 2. Music bed + beat-snapped visual cuts persisted in timeline.json.
    tl = json.loads((jdir / "timeline.json").read_text())
    assert tl["effects"] is not None
    assert tl["effects"]["music"] is not None
    assert tl["effects"]["music"]["asset_id"] == "music-dark-meditations"
    assert tl["effects"]["music"]["duck"] is True
    assert tl["effects"]["beat_sync"] is True
    music_fx_assets = [a for a in tl["effects"]["assets"] if a["kind"] == "music"]
    assert len(music_fx_assets) == 1 and music_fx_assets[0]["id"] == "music-dark-meditations"
    audio_items = [i for i in tl["items"] if i["type"] == "audio"]
    assert len(audio_items) >= 1 and audio_items[0]["asset_id"] == "narration"

    music_file = percussive_effects_pack / music_fx_assets[0]["path"]
    detected_beats = beat_times(music_file)
    assert len(detected_beats) >= 80, f"expected percussive beats in {music_file}, got {len(detected_beats)}"
    offset_s = tl["effects"]["music"]["offset_ms"] / 1000.0
    beat_grid_ms = {round((b - offset_s) * 1000) for b in detected_beats if b >= offset_s}

    timing_art = json.loads((jdir / "director" / "12_timing.json").read_text())
    raw_cuts_ms = [s["start_ms"] for s in timing_art["shots"][1:]]
    visuals = sorted((i for i in tl["items"] if i["type"] == "visual"), key=lambda i: i["start_ms"])
    snapped_cuts_ms = [v["start_ms"] for v in visuals[1:]]
    assert snapped_cuts_ms != raw_cuts_ms, "beat sync should shift at least one cut from raw speech timing"
    assert any(
        snapped in beat_grid_ms and snapped != raw for snapped, raw in zip(snapped_cuts_ms, raw_cuts_ms, strict=True)
    ), f"no visual cut snapped onto beat grid; raw={raw_cuts_ms}, snapped={snapped_cuts_ms}"

    # 3. Numeric comparison script & chart insert handled cleanly.
    from video_studio.director.charts import extract_numeric_comparison

    script_json = json.loads((jdir / "script.json").read_text())
    extracted = extract_numeric_comparison(script_json["sentences"])
    assert extracted is not None
    _, chart_points, comp_idx = extracted
    assert comp_idx == 1
    assert [int(p.value) for p in chart_points] == [450, 120]

    chromium_ok, _ = browser_status()
    if chromium_ok:
        assert (jdir / "media" / "chart_00.mp4").is_file()
        assert any(a["path"] == "media/chart_00.mp4" for a in tl["assets"])
    else:
        assert "chart insert skipped" in caplog.text

    # 4. metadata.json has tags and chapters, and `video-studio show` displays them cleanly.
    meta_path = jdir / "metadata.json"
    assert meta_path.is_file()
    meta = json.loads(meta_path.read_text())
    assert isinstance(meta.get("tags"), list) and len(meta["tags"]) >= 3
    assert any(t in meta["tags"] for t in ("solar", "coal", "gigawatts"))
    assert isinstance(meta.get("chapters"), list) and len(meta["chapters"]) >= 3
    assert meta["chapters"][0]["start_ms"] == 0
    for earlier, later in zip(meta["chapters"], meta["chapters"][1:], strict=False):
        assert later["start_ms"] - earlier["start_ms"] >= 10_000
        assert later["title"].strip()

    client.headers.update(headers)
    cli_client = Client(ClientConfig("http://testserver", api_key), http=client)

    def _testclient_download(url: str, dest: Path) -> Path:
        dest.parent.mkdir(parents=True, exist_ok=True)
        resp = client.get(url)
        assert resp.status_code == 200, resp.text
        dest.write_bytes(resp.content)
        return dest

    monkeypatch.setattr(cli_client, "download", _testclient_download)
    show_console = Console(width=140, record=True, color_system=None)
    downloaded = cli._report(cli_client, cli_client.job(job_id), tmp_path / "show", show_console, open_after=False)
    assert "metadata.json" in downloaded and downloaded["metadata.json"].is_file()
    show_text = show_console.export_text()
    table_text = _render_console(tui.summary_table(result, downloaded))
    for rendered in (show_text, table_text):
        assert "Finished with" in rendered
        assert "Tags" in rendered
        assert meta["tags"][0] in rendered
        assert "Chapters" in rendered
        assert "0:00" in rendered
        assert meta["chapters"][0]["title"] in rendered
        low = rendered.lower()
        assert "tenant" not in low and "api key" not in low

    # 5. Finisher recorded across result, finisher.json, verify.json, and metadata.json.
    assert result["finisher"]["finisher"] in ("ffmpeg", "resolve")
    finisher_json = json.loads((jdir / "finisher.json").read_text())
    assert finisher_json["finisher"] == result["finisher"]["finisher"]
    verify_json = json.loads((jdir / "verify.json").read_text())
    assert verify_json["finisher"]["finisher"] == result["finisher"]["finisher"]
    assert meta["finisher"]["finisher"] == result["finisher"]["finisher"]

    # 6. Captions present + playable 1080x1920 (9:16) H.264/AAC MP4 with real audio verified via ffprobe.
    srt_text = (jdir / "captions.srt").read_text()
    assert "-->" in srt_text and "450" in srt_text and "120 gigawatts" in srt_text
    tl_captions = [i for i in tl["items"] if i["type"] == "caption"]
    assert len(tl_captions) >= 8
    assert "450 gigawatts" in " ".join(c["text"] for c in tl_captions)

    mp4_path = jdir / "output.mp4"
    assert mp4_path.is_file() and mp4_path.stat().st_size > 50_000
    probe = _ffprobe_json(mp4_path)
    assert "mp4" in probe["format"]["format_name"]
    duration_s = float(probe["format"]["duration"])
    assert duration_s >= 30.0
    assert abs(duration_s - tl["duration_ms"] / 1000.0) <= 0.25

    v_streams = [s for s in probe["streams"] if s["codec_type"] == "video"]
    a_streams = [s for s in probe["streams"] if s["codec_type"] == "audio"]
    assert len(v_streams) == 1 and len(a_streams) == 1
    assert v_streams[0]["codec_name"] == "h264"
    assert v_streams[0]["pix_fmt"] == "yuv420p"
    assert (v_streams[0]["width"], v_streams[0]["height"]) == (1080, 1920)
    assert a_streams[0]["codec_name"] == "aac"
    lufs = integrated_loudness(mp4_path)
    assert -35.0 <= lufs <= -10.0, f"expected audible mixed narration + music, got {lufs} LUFS"
    print(
        "FFPROBE_PROOF:",
        json.dumps(
            {
                "format_name": probe["format"]["format_name"],
                "duration_s": round(duration_s, 3),
                "size_bytes": mp4_path.stat().st_size,
                "video": {
                    "codec_name": v_streams[0]["codec_name"],
                    "pix_fmt": v_streams[0]["pix_fmt"],
                    "width": v_streams[0]["width"],
                    "height": v_streams[0]["height"],
                },
                "audio": {
                    "codec_name": a_streams[0]["codec_name"],
                    "sample_rate": a_streams[0].get("sample_rate"),
                    "channels": a_streams[0].get("channels"),
                    "loudness_lufs": round(lufs, 2),
                },
            }
        ),
    )


@needs_ffmpeg
def test_chart_shot_reaches_timeline_when_renderer_available_and_off_switches_work(monkeypatch, tmp_path):
    """When Chromium is available, `maybe_insert_chart_shot` produces a 1080x1920 chart clip wired into timeline;
    explicit off-switches cleanly disable each default feature."""
    from video_studio.director import charts
    from video_studio.finisher import finish_render

    # Verify explicit off-switches on Settings.
    off = Settings(
        data_dir=tmp_path / "off-data",
        pipeline="legacy",
        director_music="off",
        beat_sync=False,
        seo_metadata=False,
        chart_insert="off",
        finisher="off",
        _env_file=None,
    )
    assert uses_director(off) is False
    assert off.director_music == "off"
    assert off.beat_sync is False
    assert off.seo_metadata is False
    assert off.chart_insert == "off"
    assert off.finisher == "off"

    jdir = tmp_path / "chart-job"
    jdir.mkdir(parents=True)
    stub_mp4 = jdir / "stub_out.mp4"
    stub_mp4.write_bytes(b"mp4")
    assert finish_render(off, jdir, jdir / "timeline.json", stub_mp4)["finisher"] == "off"
    assert charts.maybe_insert_chart_shot([s for _, s in SCRIPT_LINES], jdir, off) is None

    # Now enable chart_insert and stub browser_status + render_scene with a real 1080x1920 3s FFmpeg chart MP4.
    def _fake_render_scene(spec, out: Path) -> RenderResult:
        out.parent.mkdir(parents=True, exist_ok=True)
        _ff(
            "-f",
            "lavfi",
            "-i",
            f"testsrc2=size={spec.width}x{spec.height}:rate={spec.fps}:duration={spec.duration_s}",
            "-pix_fmt",
            "yuv420p",
            "-c:v",
            "libx264",
            str(out),
        )
        return RenderResult(
            path=out,
            frames=int(spec.fps * spec.duration_s),
            width=spec.width,
            height=spec.height,
            fps=spec.fps,
        )

    monkeypatch.setattr("video_studio.graphics.render.browser_status", lambda: (True, ""))
    monkeypatch.setattr("video_studio.director.charts.browser_status", lambda: (True, ""), raising=False)
    monkeypatch.setattr("video_studio.graphics.chart_agent.render_scene", _fake_render_scene)

    on = Settings(data_dir=tmp_path / "on-data", openrouter_api_key="sk-fake", _env_file=None)
    inserted = charts.maybe_insert_chart_shot(
        [s for _, s in SCRIPT_LINES],
        jdir,
        on,
        chat=_DirectorAndChartChat([]),
        model="anthropic/claude-haiku-5.5",
    )
    assert inserted is not None
    assert inserted["rel_path"] == "media/chart_00.mp4"
    assert inserted["sentence_index"] == 1
    assert inserted["points"] == [{"label": p["label"], "value": p["value"]} for p in inserted["points"]]
    assert [p["value"] for p in inserted["points"]] == [450, 120]
    probe = _ffprobe_json(jdir / inserted["rel_path"])
    v_stream = next(s for s in probe["streams"] if s["codec_type"] == "video")
    assert (v_stream["width"], v_stream["height"]) == (1080, 1920)

    # Also prove `assemble.build_timeline` wires `media/chart_00.mp4` into Timeline.assets for sentence 1.
    from video_studio.director import assemble
    from video_studio.director.context import Ctx, DirectorDeps
    from video_studio.director.llm import Budget, Director
    from video_studio.director.runner import STAGES, artifact_path, config_from, run_director
    from video_studio.providers.offline import ProceduralMediaProvider
    from video_studio.templates import DEFAULT_TEMPLATE, get_template

    tl_jdir = tmp_path / "chart-tl-job"
    chat = _DirectorAndChartChat(_scripted_36s_replies())
    deps = DirectorDeps(
        chat=chat,
        tts=lambda _v, s: dfx.ToneTTS(s),
        fallback_media=ProceduralMediaProvider(),
    )
    run_director(TOPIC, tl_jdir, deps, on, until="timing")
    cfg = config_from(on)
    ctx = Ctx(
        topic=TOPIC,
        job_dir=tl_jdir,
        settings=on,
        template=get_template(DEFAULT_TEMPLATE),
        director=Director(chat, cfg, Budget(cfg.max_usd, cfg.max_seconds)),
        deps=deps,
        max_duration_ms=None,
        seed="chart-seed",
    )
    for stage in ORDER[: ORDER.index("timing") + 1]:
        raw = json.loads(artifact_path(tl_jdir, stage).read_text())
        ctx.artifacts[stage] = None if raw is None else STAGES[stage][1].model_validate(raw)  # type: ignore[assignment]
    tl = assemble.build_timeline(ctx, 0.0, False)
    chart_assets = [a for a in tl.assets if a.path == "media/chart_00.mp4"]
    assert len(chart_assets) == 1
    assert chart_assets[0].kind == "video"
    assert chart_assets[0].provenance.source == "chart_agent"
