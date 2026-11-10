"""TDD tests for SW1 full-pipeline defaults and explicit off switches (DEC-0001, DEC-0004)."""

from __future__ import annotations

import hashlib
import json
import wave
from pathlib import Path

import numpy as np
import pytest

from tests import director_fixtures as dfx
from video_studio.config import Settings
from video_studio.director import assemble
from video_studio.director.measure import MediaReport
from video_studio.director.runner import run_director
from video_studio.pipeline import Providers, plan_job_effects, run_pipeline
from video_studio.providers.offline import DeterministicScriptProvider, EspeakTTS, ProceduralMediaProvider
from video_studio.templates import get_template
from video_studio.timeline import EffectAsset, Effects, MusicFx, Provenance, Timeline

PROV = Provenance(source="unit-test", license="CC0-1.0")
SR = 22050


def _click_pack(root: Path, seconds: float = 20.0, bpm: float = 120.0) -> Path:
    """Effects pack with a rhythmic 120 BPM click track for music-dark-meditations."""
    music_dir = root / "music"
    music_dir.mkdir(parents=True, exist_ok=True)
    wav_path = music_dir / "music-dark-meditations.wav"
    rng = np.random.default_rng(7)
    samples = rng.normal(0.0, 0.004, int(seconds * SR))
    t = np.arange(int(0.02 * SR)) / SR
    click = 0.9 * np.sin(2 * np.pi * 1000 * t) * np.exp(-t / 0.004)
    k = 1
    while k * 60.0 / bpm < seconds - 0.05:
        idx = int(round(k * 60.0 / bpm * SR))
        samples[idx : idx + click.size] += click
        k += 1
    pcm = (np.clip(samples, -1, 1) * 32767).astype("<i2")
    with wave.open(str(wav_path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())
    raw = wav_path.read_bytes()
    manifest = {
        "version": 1,
        "license": "attested-by-owner-2026-10-24",
        "assets": [
            {
                "id": "music-dark-meditations",
                "kind": "music",
                "path": "music/music-dark-meditations.wav",
                "source": "unit-test/music-dark-meditations.wav",
                "sha256": hashlib.sha256(raw).hexdigest(),
                "size_bytes": len(raw),
                "duration_ms": int(seconds * 1000),
                "license": "attested-by-owner-2026-10-24",
            }
        ],
    }
    (root / "effects-manifest.json").write_text(json.dumps(manifest))
    return root


@pytest.fixture
def stub_render(monkeypatch):
    """Fast render stub so pipeline wiring tests inspect timeline.json, finisher, and chart wiring quickly."""
    import video_studio.pipeline as pipeline_mod
    import video_studio.render as render_mod

    def fake_render(tl, asset_root, work_dir, out_path, **_kw):
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(b"synthetic-mp4-bytes")
        return out_path

    fake_verify = lambda *_a, **_k: {  # noqa: E731
        "width": 1080,
        "height": 1920,
        "duration_ms": 11000,
        "video_codec": "h264",
        "audio_codec": "aac",
    }
    monkeypatch.setattr(assemble, "render", fake_render)
    monkeypatch.setattr(assemble, "verify_output", fake_verify)
    monkeypatch.setattr(assemble, "measure", lambda _p: MediaReport(duration_s=11.0, loudness_lufs=-16.5))
    monkeypatch.setattr(
        assemble,
        "sample_frames",
        lambda _p, times, out_dir: [_tiny_jpg(out_dir, i) for i in range(len(times))],
    )
    monkeypatch.setattr(pipeline_mod, "render", fake_render)
    monkeypatch.setattr(pipeline_mod, "verify_output", fake_verify)
    monkeypatch.setattr(render_mod, "verify_output", fake_verify)


def _tiny_jpg(out_dir: Path, i: int) -> Path:
    from PIL import Image

    out_dir.mkdir(parents=True, exist_ok=True)
    p = out_dir / f"f{i}.jpg"
    Image.new("RGB", (36, 64), (20, 30, 40)).save(p)
    return p


def test_settings_defaults_and_explicit_off_switches(tmp_path, monkeypatch):
    for key in (
        "VS_PIPELINE",
        "VS_DIRECTOR_MUSIC",
        "VS_BEAT_SYNC",
        "VS_SEO_METADATA",
        "VS_CHART_INSERT",
        "VS_FINISHER",
    ):
        monkeypatch.delenv(key, raising=False)

    s = Settings(data_dir=tmp_path, _env_file=None)
    assert s.pipeline == "director"
    assert s.director_music == "auto"
    assert s.beat_sync is True
    assert s.seo_metadata is True
    assert s.chart_insert == "auto"
    assert s.finisher == "auto"

    monkeypatch.setenv("VS_PIPELINE", "legacy")
    monkeypatch.setenv("VS_DIRECTOR_MUSIC", "off")
    monkeypatch.setenv("VS_BEAT_SYNC", "false")
    monkeypatch.setenv("VS_SEO_METADATA", "false")
    monkeypatch.setenv("VS_CHART_INSERT", "off")
    monkeypatch.setenv("VS_FINISHER", "off")
    off = Settings(data_dir=tmp_path, _env_file=None)
    assert off.pipeline == "legacy"
    assert off.director_music == "off"
    assert off.beat_sync is False
    assert off.seo_metadata is False
    assert off.chart_insert == "off"
    assert off.finisher == "off"


def test_effects_beat_sync_is_on_by_default_when_music_is_present():
    bed = EffectAsset(id="bed", kind="music", path="bed.wav", sha256="0" * 64, duration_ms=10_000, provenance=PROV)
    with_music = Effects(seed="s", assets=[bed], music=MusicFx(asset_id="bed", offset_ms=0))
    assert with_music.beat_sync is True
    assert Effects(seed="s", assets=[]).beat_sync is False
    explicit_off = Effects(seed="s", assets=[bed], music=MusicFx(asset_id="bed", offset_ms=0), beat_sync=False)
    assert explicit_off.beat_sync is False


def test_legacy_plan_job_effects_injects_music_and_respects_switches(tmp_path):
    pack = _click_pack(tmp_path / "pack")
    spans = [(0, 1130), (1130, 1750), (2880, 1120)]
    fx_on = plan_job_effects(
        get_template("bold"), Settings(data_dir=tmp_path, effects_dir=pack, _env_file=None), "job-1", spans
    )
    assert fx_on is not None and fx_on.music is not None
    assert fx_on.music.asset_id == "music-dark-meditations"
    assert fx_on.beat_sync is True

    fx_no_beat = plan_job_effects(
        get_template("bold"),
        Settings(data_dir=tmp_path, effects_dir=pack, beat_sync=False, _env_file=None),
        "job-1",
        spans,
    )
    assert fx_no_beat is not None and fx_no_beat.music is not None
    assert fx_no_beat.beat_sync is False

    fx_no_music = plan_job_effects(
        get_template("bold"),
        Settings(data_dir=tmp_path, effects_dir=pack, director_music="off", _env_file=None),
        "job-1",
        spans,
    )
    assert fx_no_music is None


def test_director_persists_beat_snapped_cuts_chart_shot_and_finisher(tmp_path, stub_render, monkeypatch):
    pack = _click_pack(tmp_path / "pack", seconds=20.0, bpm=120.0)

    def fake_chart(sentences, job_dir, settings, **_kw):
        if getattr(settings, "chart_insert", "auto") == "off":
            return None
        out = job_dir / "media" / "chart_00.mp4"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom")
        return {
            "path": str(out),
            "rel_path": "media/chart_00.mp4",
            "duration_ms": 3000,
            "sentence_index": 1,
            "points": [{"label": "Arms", "value": 8}, {"label": "Minds", "value": 9}],
        }

    monkeypatch.setattr("video_studio.director.charts.maybe_insert_chart_shot", fake_chart)

    deps, _ = dfx.deps(dfx.scripted())
    job_on = tmp_path / "director-on"
    settings_on = Settings(data_dir=tmp_path, effects_dir=pack, director_music="auto", _env_file=None)
    summary = run_director(
        "Why octopuses are so intelligent",
        job_on,
        deps,
        settings_on,
        template=get_template("bold"),
        max_duration_ms=15_000,
        config=dfx.config(),
    )

    tl_on = Timeline.model_validate_json((job_on / "timeline.json").read_text())
    assert tl_on.effects is not None and tl_on.effects.music is not None
    assert tl_on.effects.beat_sync is True
    assert any(a.path == "media/chart_00.mp4" and a.kind == "video" for a in tl_on.assets)
    assert summary["finisher"]["finisher"] in ("ffmpeg", "resolve")
    verify_json = json.loads((job_on / "verify.json").read_text())
    assert verify_json["finisher"] == summary["finisher"]

    # Compare cut positions with beat_sync=False on the same seed/audio to prove timeline.json persisted beat snapping.
    deps_off, _ = dfx.deps(dfx.scripted())
    job_unsnapped = tmp_path / "director-unsnapped"
    run_director(
        "Why octopuses are so intelligent",
        job_unsnapped,
        deps_off,
        Settings(
            data_dir=tmp_path,
            effects_dir=pack,
            director_music="auto",
            beat_sync=False,
            chart_insert="off",
            finisher="off",
            _env_file=None,
        ),
        template=get_template("bold"),
        max_duration_ms=15_000,
        config=dfx.config(),
        seed=job_on.name,
    )
    tl_unsnapped = Timeline.model_validate_json((job_unsnapped / "timeline.json").read_text())
    assert tl_unsnapped.effects is not None and tl_unsnapped.effects.beat_sync is False
    assert not any(a.path == "media/chart_00.mp4" for a in tl_unsnapped.assets)
    assert [v.start_ms for v in tl_on.visuals()] != [v.start_ms for v in tl_unsnapped.visuals()]
    verify_off = json.loads((job_unsnapped / "verify.json").read_text())
    assert verify_off["finisher"]["finisher"] == "off"


def test_plan_only_director_run_skips_finisher(tmp_path):
    deps, _ = dfx.deps(dfx.load_recorded("octopus"))
    job = tmp_path / "plan-only"
    out = run_director(
        "Why octopuses are so intelligent",
        job,
        deps,
        dfx.settings(tmp_path),
        template=get_template("cinematic"),
        max_duration_ms=90_000,
        config=dfx.config(),
        until="verify",
    )
    assert "finisher" not in out
    assert not (job / "finisher.json").exists()


def test_legacy_pipeline_persists_beat_snapped_cuts_chart_shot_and_finisher(tmp_path, stub_render, monkeypatch):
    pack = _click_pack(tmp_path / "pack", seconds=30.0, bpm=120.0)

    def fake_chart(sentences, job_dir, settings, **_kw):
        if getattr(settings, "chart_insert", "auto") == "off":
            return None
        out = job_dir / "media" / "chart_00.mp4"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom")
        return {
            "path": str(out),
            "rel_path": "media/chart_00.mp4",
            "duration_ms": 3000,
            "sentence_index": 1,
            "points": [{"label": "Solar", "value": 45}, {"label": "Coal", "value": 18}],
        }

    monkeypatch.setattr("video_studio.director.charts.maybe_insert_chart_shot", fake_chart)

    providers = Providers(DeterministicScriptProvider(), ProceduralMediaProvider(), EspeakTTS(), director=None)
    job_on = tmp_path / "legacy-on"
    summary = run_pipeline(
        "How solar compares with coal",
        job_on,
        providers,
        Settings(data_dir=tmp_path, pipeline="legacy", effects_dir=pack, _env_file=None),
        template=get_template("bold"),
        seed="same-seed",
    )
    tl_on = Timeline.model_validate_json((job_on / "timeline.json").read_text())
    assert tl_on.effects is not None and tl_on.effects.music is not None and tl_on.effects.beat_sync is True
    assert any(a.path == "media/chart_00.mp4" and a.kind == "video" for a in tl_on.assets)
    assert summary["finisher"]["finisher"] in ("ffmpeg", "resolve")
    assert json.loads((job_on / "verify.json").read_text())["finisher"] == summary["finisher"]

    job_off = tmp_path / "legacy-off"
    summary_off = run_pipeline(
        "How solar compares with coal",
        job_off,
        providers,
        Settings(
            data_dir=tmp_path,
            pipeline="legacy",
            effects_dir=pack,
            beat_sync=False,
            chart_insert="off",
            finisher="off",
            _env_file=None,
        ),
        template=get_template("bold"),
        seed="same-seed",
    )
    tl_off = Timeline.model_validate_json((job_off / "timeline.json").read_text())
    assert tl_off.effects is not None and tl_off.effects.beat_sync is False
    assert not any(a.path == "media/chart_00.mp4" for a in tl_off.assets)
    assert [v.start_ms for v in tl_on.visuals()] != [v.start_ms for v in tl_off.visuals()]
    assert summary_off["finisher"]["finisher"] == "off"
