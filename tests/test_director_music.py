"""Tests for copyright-free Director background music library, selection, attribution, fail-fast, and audibility QC.

Covers:
  1. Library validation: refuses missing license, missing/bad URL, missing CC-BY-4.0 attribution,
     missing other-royalty-free license_url, and any non-commercial (NC) / no-derivatives (ND) tracks.
  2. Library add with mocked `yt-dlp` and `curl` downloads -> 48 kHz `.m4a` normalization,
     measured loudness/BPM/duration, JSON record, `list`, `verify`, and `remove-from-index`.
  3. Seed script `scripts/music_library_seed.py` + `scripts/music_library_seed.example.yaml` validation.
  4. Per-act selection by mood/BPM/duration without repeats (unless library < acts) + crossfaded looping.
  5. Default `--music library` and `--music auto` NEVER call ElevenLabs; empty library fails fast at plan time
     with "video-studio music library add"; `music_mode="off"` is refused.
  6. Attribution lands in `SOURCES.md` and YouTube description (`metadata.json` & `youtube_metadata.md`),
     surviving the 5,000-character YouTube description cap.
  7. Always-audible music mix (~-20 to -24 LUFS under VO with ducking, >= -30 LUFS in gaps),
     inaudible-music detector + automatic re-mix, silent track rejection, and `run_summary.json` fields.
"""

from __future__ import annotations

import importlib.util
import json
import math
import struct
import subprocess
import wave
from pathlib import Path
from typing import Any

import httpx
import pytest

from video_studio import music_library as ml
from video_studio import proc
from video_studio.agentic_director.audio_qc import (
    MUSIC_GAP_MIN_LUFS,
    MUSIC_UNDER_VO_MAX_LUFS,
    MUSIC_UNDER_VO_MIN_LUFS,
    MusicAudibilityError,
    evaluate_music_audibility,
    mix_master_audio,
)
from video_studio.agentic_director.engine import AgenticDirectorEngine, FakeDirectorBrain
from video_studio.agentic_director.live_audio import (
    LibraryActMusicProvider,
    resolve_live_music_provider,
)
from video_studio.agentic_director.models import (
    CostLogEntry,
    DirectorRunSpec,
    FactCheckClaim,
    FactCheckReport,
    StoryboardScene,
    StyleFrame,
)
from video_studio.agentic_director.publish_kit import MAX_YOUTUBE_DESCRIPTION_CHARS, build_publish_kit
from video_studio.config import Settings


def _write_pulsed_wav(
    path: Path,
    *,
    duration_s: float = 3.0,
    freq: float = 220.0,
    bpm: float = 120.0,
    amplitude: float = 0.25,
    sample_rate: int = 44100,
    channels: int = 2,
) -> Path:
    """Write a deterministic rhythmic chord WAV (zero network, zero external assets)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    n_samples = int(duration_s * sample_rate)
    beat_hz = bpm / 60.0
    frames = bytearray()
    for i in range(n_samples):
        t = i / sample_rate
        # Rhythmic pulse envelope at target BPM so onset/BPM detector sees a real beat
        phase = (t * beat_hz) % 1.0
        pulse = 0.35 + 0.65 * math.exp(-6.0 * phase)
        val = (
            amplitude
            * pulse
            * (
                0.60 * math.sin(2.0 * math.pi * freq * t)
                + 0.25 * math.sin(2.0 * math.pi * (freq * 1.5) * t)
                + 0.15 * math.sin(2.0 * math.pi * (freq * 2.0) * t)
            )
        )
        s = max(-32767, min(32767, int(val * 32767)))
        if channels == 2:
            frames.extend(struct.pack("<hh", s, s))
        else:
            frames.extend(struct.pack("<h", s))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(frames))
    return path


def _write_silent_wav(path: Path, *, duration_s: float = 2.0, sample_rate: int = 48000, channels: int = 2) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    n_samples = int(duration_s * sample_rate)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00\x00" * n_samples * channels)
    return path


def _write_gapped_speech_wav(path: Path, *, sample_rate: int = 48000) -> tuple[Path, float]:
    """Write a 4.0 s VO WAV with a clear 0.8 s silence gap in the middle so gap audibility is measured directly."""
    path.parent.mkdir(parents=True, exist_ok=True)
    dur = 4.0
    n_samples = int(dur * sample_rate)
    frames = bytearray()
    for i in range(n_samples):
        t = i / sample_rate
        # VO speaks 0.0-1.6s and 2.4-4.0s; 1.6-2.4s is a clean 0.8s VO gap!
        if 1.6 <= t <= 2.4:
            sig = 0.0
        else:
            sig = 0.22 * math.sin(2.0 * math.pi * 175.0 * t) + 0.10 * math.sin(2.0 * math.pi * 350.0 * t)
        s = max(-32767, min(32767, int(sig * 32767)))
        frames.extend(struct.pack("<h", s))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(frames))
    return path, dur


def _seed_local_library(
    lib_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    tracks_spec: list[dict[str, Any]],
) -> list[ml.MusicLibraryTrack]:
    """Populate `lib_dir` via real `ml.add_track` with mocked curl/yt-dlp producing real synthetic WAVs."""
    real_run = proc.run_bounded
    src_by_url = {item["url"]: item for item in tracks_spec}

    def fake_run(cmd: list[str], *args: Any, **kwargs: Any):
        if cmd and cmd[0] == "curl":
            url = cmd[-1]
            out_idx = cmd.index("-o") + 1
            out_path = Path(cmd[out_idx])
            spec = src_by_url[url]
            _write_pulsed_wav(
                out_path,
                duration_s=float(spec.get("duration_s", 3.0)),
                freq=float(spec.get("freq", 220.0)),
                bpm=float(spec.get("bpm", 110.0)),
            )
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        if cmd and len(cmd) >= 6 and cmd[0] == "uv" and cmd[5] == "yt-dlp":
            url = cmd[-1]
            out_tmpl = cmd[cmd.index("-o") + 1]
            work_dir = Path(out_tmpl).parent
            spec = src_by_url[url]
            wav_tmp = work_dir / "source.wav"
            _write_pulsed_wav(
                wav_tmp,
                duration_s=float(spec.get("duration_s", 3.0)),
                freq=float(spec.get("freq", 196.0)),
                bpm=float(spec.get("bpm", 104.0)),
            )
            (work_dir / "source.info.json").write_text(
                json.dumps(
                    {
                        "title": spec.get("info_title", spec.get("title", "Mock YT Track")),
                        "channel": spec.get("info_channel", spec.get("channel", "YT Audio Library")),
                        "license": spec.get("upstream_license", ""),
                    }
                ),
                encoding="utf-8",
            )
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(proc, "run_bounded", fake_run)
    records: list[ml.MusicLibraryTrack] = []
    for item in tracks_spec:
        rec = ml.add_track(
            lib_dir,
            item["url"],
            license_id=item["license"],
            attribution=item.get("attribution", ""),
            mood=item.get("mood", ["documentary"]),
            title=item.get("title"),
            channel=item.get("channel"),
            license_url=item.get("license_url", ""),
            bpm=item.get("bpm"),
        )
        records.append(rec)
    monkeypatch.setattr(proc, "run_bounded", real_run)
    return records


# ---------- 1. License & metadata validation ----------


def test_library_add_refuses_missing_license_url_attribution_and_nc_nd(tmp_path: Path):
    # Missing license id
    with pytest.raises(ml.MusicLibraryValidationError, match="license id is required"):
        ml.add_track(tmp_path / "lib", "https://www.youtube.com/watch?v=abc123", license_id=None)

    with pytest.raises(ml.MusicLibraryValidationError, match="license id is required"):
        ml.add_track(tmp_path / "lib", "https://www.youtube.com/watch?v=abc123", license_id="")

    # Missing or invalid source URL
    with pytest.raises(ml.MusicLibraryValidationError, match="source URL"):
        ml.add_track(tmp_path / "lib", "", license_id="cc0")
    with pytest.raises(ml.MusicLibraryValidationError, match="http"):
        ml.add_track(tmp_path / "lib", "file:///etc/passwd", license_id="cc0")

    # CC-BY-4.0 requires attribution
    with pytest.raises(ml.MusicLibraryValidationError, match="attribution"):
        ml.add_track(tmp_path / "lib", "https://www.youtube.com/watch?v=abc123", license_id="cc-by-4.0", attribution="")

    # other-royalty-free requires license_url
    with pytest.raises(ml.MusicLibraryValidationError, match="license-url"):
        ml.add_track(tmp_path / "lib", "https://example.invalid/track.mp3", license_id="other-royalty-free")

    # Non-commercial and No-Derivatives are strictly rejected everywhere
    for bad_license in ("cc-by-nc-4.0", "cc-by-nd-4.0", "non-commercial", "no-derivatives", "CC BY-NC-SA"):
        with pytest.raises(ml.MusicLibraryValidationError, match="non-commercial|no-derivatives"):
            ml.add_track(tmp_path / "lib", "https://example.invalid/track.mp3", license_id=bad_license)

    with pytest.raises(ml.MusicLibraryValidationError, match="non-commercial|no-derivatives"):
        ml.add_track(
            tmp_path / "lib",
            "https://example.invalid/track.mp3",
            license_id="other-royalty-free",
            license_url="https://example.invalid/terms",
            license_text="Free for non-commercial use only",
        )


# ---------- 2. Mocked yt-dlp & curl downloads + 48 kHz normalize + index CRUD + verify ----------


def test_library_add_mocked_ytdlp_and_curl_normalizes_measures_and_verifies(tmp_path: Path, monkeypatch):
    lib_dir = tmp_path / "music_lib"
    seen_yt_cmds: list[list[str]] = []
    seen_curl_cmds: list[list[str]] = []
    real_run = proc.run_bounded

    def fake_run(cmd: list[str], *args: Any, **kwargs: Any):
        if cmd and len(cmd) >= 6 and cmd[0] == "uv" and cmd[5] == "yt-dlp":
            seen_yt_cmds.append(list(cmd))
            work_dir = Path(cmd[cmd.index("-o") + 1]).parent
            _write_pulsed_wav(work_dir / "source.wav", duration_s=3.2, freq=180.0, bpm=108.0, sample_rate=44100)
            (work_dir / "source.info.json").write_text(
                json.dumps({"title": "Archival Pulse", "channel": "Studio Library Channel", "license": ""}),
                encoding="utf-8",
            )
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        if cmd and cmd[0] == "curl":
            seen_curl_cmds.append(list(cmd))
            out_path = Path(cmd[cmd.index("-o") + 1])
            _write_pulsed_wav(out_path, duration_s=2.8, freq=260.0, bpm=90.0, sample_rate=22050)
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(proc, "run_bounded", fake_run)

    # 1. YouTube URL -> yt-dlp with exact required flags
    rec_yt = ml.add_track(
        lib_dir,
        "https://www.youtube.com/watch?v=testYtTrack01",
        license_id="youtube-audio-library",
        mood="curious, investigative",
    )
    assert len(seen_yt_cmds) == 1
    yt_cmd = seen_yt_cmds[0]
    assert yt_cmd[:8] == [
        "uv",
        "tool",
        "run",
        "--from",
        "yt-dlp[default]",
        "yt-dlp",
        "--remote-components",
        "ejs:github",
    ]
    assert "-x" in yt_cmd and "--audio-format" in yt_cmd and "m4a" in yt_cmd
    assert rec_yt.downloader == "yt-dlp"
    assert rec_yt.title == "Archival Pulse"
    assert rec_yt.channel == "Studio Library Channel"
    assert rec_yt.sample_rate == 48000
    assert rec_yt.channels == 2
    assert rec_yt.duration_s >= 2.5
    assert rec_yt.loudness_lufs is not None
    assert 60.0 <= rec_yt.bpm <= 180.0
    assert (lib_dir / rec_yt.audio_file).is_file()

    # 2. Direct audio URL -> curl
    rec_curl = ml.add_track(
        lib_dir,
        "https://cdn.example.invalid/tracks/warm-resolve.wav",
        license_id="cc-by-4.0",
        attribution="Warm Resolve by Jane Composer (CC-BY-4.0) https://creativecommons.org/licenses/by/4.0/",
        mood=["warm", "resolving"],
        title="Warm Resolve",
        channel="Jane Composer",
    )
    assert len(seen_curl_cmds) == 1
    assert rec_curl.downloader == "curl"
    assert rec_curl.sample_rate == 48000
    assert rec_curl.attribution_required is True

    # 3. Upstream yt-dlp NC license metadata is rejected even if caller passed youtube-audio-library!
    def fake_run_nc(cmd: list[str], *args: Any, **kwargs: Any):
        if cmd and len(cmd) >= 6 and cmd[0] == "uv" and cmd[5] == "yt-dlp":
            work_dir = Path(cmd[cmd.index("-o") + 1]).parent
            _write_pulsed_wav(work_dir / "source.wav", duration_s=2.0)
            (work_dir / "source.info.json").write_text(
                json.dumps({"title": "Bad Track", "channel": "X", "license": "Creative Commons BY-NC-ND"}),
                encoding="utf-8",
            )
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(proc, "run_bounded", fake_run_nc)
    with pytest.raises(ml.MusicLibraryValidationError, match="non-commercial|no-derivatives"):
        ml.add_track(lib_dir, "https://www.youtube.com/watch?v=ncTrack99", license_id="youtube-audio-library")

    monkeypatch.setattr(proc, "run_bounded", real_run)

    # 4. List, verify, corrupt detection, remove-from-index
    all_tracks = ml.list_tracks(lib_dir)
    assert len(all_tracks) == 2
    assert len(ml.list_tracks(lib_dir, mood="warm")) == 1
    assert len(ml.list_tracks(lib_dir, license_id="cc-by-4.0")) == 1

    verified = ml.verify_library(lib_dir)
    assert verified["ok"] is True
    assert verified["valid_tracks"] == 2 and verified["invalid_tracks"] == 0

    # Corrupt one file -> verify catches sha256 mismatch
    audio_file_path = lib_dir / rec_curl.audio_file
    audio_file_path.write_bytes(b"corrupted")
    bad_verify = ml.verify_library(lib_dir)
    assert bad_verify["ok"] is False
    assert bad_verify["invalid_tracks"] == 1
    assert any("sha256" in p for t in bad_verify["tracks"] for p in t["problems"])

    # remove-from-index keeps file by default, removes from index
    rm = ml.remove_from_index(lib_dir, rec_curl.id, delete_audio=False)
    assert rm["removed"] is True and rm["audio_deleted"] is False
    assert audio_file_path.is_file()
    assert len(ml.list_tracks(lib_dir)) == 1
    assert ml.verify_library(lib_dir)["ok"] is True


# ---------- 3. Seed script & example YAML ----------


def _load_seed_script():
    path = Path(__file__).resolve().parents[1] / "scripts" / "music_library_seed.py"
    spec = importlib.util.spec_from_file_location("music_library_seed", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_seed_script_and_example_yaml_placeholder_only(tmp_path: Path, monkeypatch, capsys):
    seed_mod = _load_seed_script()
    example_yaml = Path(__file__).resolve().parents[1] / "scripts" / "music_library_seed.example.yaml"
    assert example_yaml.is_file()
    text = example_yaml.read_text(encoding="utf-8")
    assert "REPLACE_WITH" in text
    assert "Attribution not required" in text

    entries = seed_mod.load_seed_yaml(example_yaml)
    assert len(entries) >= 3
    for e in entries:
        assert "REPLACE_WITH" in str(e["url"]) or "example.invalid" in str(e["url"])

    # Dry run validates example YAML cleanly with zero downloads
    rc_dry = seed_mod.main([str(example_yaml), "--dry-run", "--library-dir", str(tmp_path / "dry"), "--json"])
    assert rc_dry == 0
    dry_doc = json.loads(capsys.readouterr().out)
    assert dry_doc["ok"] is True and dry_doc["added_count"] == len(entries)

    # Real run against mocked curl/yt-dlp seeds library
    custom_yaml = tmp_path / "seed.yaml"
    custom_yaml.write_text(
        """
tracks:
  - url: "https://cdn.example.invalid/seed1.wav"
    license: cc0
    attribution: ""
    mood: [curious, documentary]
    title: "Seed One"
  - url: "https://cdn.example.invalid/seed2.wav"
    license: cc-by-4.0
    attribution: "Seed Two by Composer (CC-BY-4.0)"
    mood: [warm, resolving]
    title: "Seed Two"
""".strip()
        + "\n",
        encoding="utf-8",
    )
    real_run = proc.run_bounded

    def fake_curl(cmd: list[str], *args: Any, **kwargs: Any):
        if cmd and cmd[0] == "curl":
            _write_pulsed_wav(Path(cmd[cmd.index("-o") + 1]), duration_s=2.5)
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(proc, "run_bounded", fake_curl)
    lib_dir = tmp_path / "seeded_lib"
    rc = seed_mod.main([str(custom_yaml), "--library-dir", str(lib_dir), "--json"])
    assert rc == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["ok"] is True and doc["added_count"] == 2
    assert len(ml.list_tracks(lib_dir)) == 2


# ---------- 4. Per-act selection by mood/BPM/duration, no repeats, loop+crossfade ----------


def test_director_music_selection_by_mood_no_repeats_and_crossfade_loop(tmp_path: Path, monkeypatch):
    lib_dir = tmp_path / "mood_lib"
    _seed_local_library(
        lib_dir,
        monkeypatch,
        [
            {
                "url": "https://cdn.example.invalid/curious.wav",
                "license": "youtube-audio-library",
                "mood": ["curious", "investigative"],
                "title": "Curious Investigation",
                "channel": "Archive Beats",
                "bpm": 106.0,
                "duration_s": 2.2,
                "freq": 165.0,
            },
            {
                "url": "https://cdn.example.invalid/tension.wav",
                "license": "cc-by-4.0",
                "attribution": "Dark Tension by Studio Artist — CC-BY-4.0",
                "mood": ["tension", "dramatic", "dark"],
                "title": "Dark Tension",
                "channel": "Studio Artist",
                "bpm": 122.0,
                "duration_s": 2.2,
                "freq": 196.0,
            },
            {
                "url": "https://cdn.example.invalid/warm.wav",
                "license": "cc0",
                "mood": ["warm", "resolving", "calm"],
                "title": "Warm Resolution",
                "channel": "Public Domain Audio",
                "bpm": 86.0,
                "duration_s": 2.2,
                "freq": 246.94,
            },
        ],
    )

    provider = LibraryActMusicProvider(lib_dir)
    cost_log: list[CostLogEntry] = []

    # Act 1: curious investigative -> picks "Curious Investigation" and crossfade-loops 2.2s -> 5.0s!
    r1 = provider.generate_act_bed(
        1,
        "curious investigative",
        5.0,
        tmp_path / "act1.wav",
        brief="House 435",
        budget=None,
        cost_log=cost_log,
        idempotency_key="k1",
    )
    # Act 2: dramatic tension -> picks "Dark Tension" (no repeat!)
    r2 = provider.generate_act_bed(
        2,
        "dramatic tension",
        4.0,
        tmp_path / "act2.wav",
        brief="House 435",
        budget=None,
        cost_log=cost_log,
        idempotency_key="k2",
    )
    # Act 3: warm resolving -> picks "Warm Resolution" (no repeat!)
    r3 = provider.generate_act_bed(
        3,
        "warm resolving",
        4.0,
        tmp_path / "act3.wav",
        brief="House 435",
        budget=None,
        cost_log=cost_log,
        idempotency_key="k3",
    )

    assert r1.title == "Curious Investigation"
    assert r2.title == "Dark Tension"
    assert r3.title == "Warm Resolution"
    assert len({r1.track_id, r2.track_id, r3.track_id}) == 3
    assert all(r.cost_usd == 0.0 and r.provider == "music_library" for r in (r1, r2, r3))
    assert r2.attribution == "Dark Tension by Studio Artist — CC-BY-4.0"
    assert r2.attribution_required is True
    assert r1.path.is_file() and r2.path.is_file() and r3.path.is_file()

    # Check looped act 1 bed actually reaches ~5.0s duration!
    with wave.open(str(r1.path), "rb") as wf:
        dur1 = wf.getnframes() / float(wf.getframerate())
    assert dur1 == pytest.approx(5.0, abs=0.25)

    # Act 4 (more acts than library size 3): cleanly cycles without error
    r4 = provider.generate_act_bed(
        4,
        "curious",
        3.0,
        tmp_path / "act4.wav",
        brief="House 435",
        budget=None,
        cost_log=cost_log,
        idempotency_key="k4",
    )
    assert r4.path.is_file()


# ---------- 5. Fail fast on empty library, default=library, auto=library (never ElevenLabs!) ----------


def test_empty_library_fails_fast_at_plan_time_and_auto_never_calls_elevenlabs(tmp_path: Path):
    empty_dir = tmp_path / "empty_music_lib"
    # Even when FAL_KEY IS configured, default (`library`) and `auto` MUST use library and fail fast when empty!
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path,
        music_library_dir=empty_dir,
        fal_api_key="fal-should-never-be-called",
    )

    for mode in ("library", "auto"):
        with pytest.raises(ml.MusicLibraryEmptyError, match="video-studio music library add"):
            resolve_live_music_provider(settings, music_mode=mode, offline_fixture=False)

    # music_mode="off" is refused because background music is required for every Director video
    with pytest.raises(ml.MusicLibraryEmptyError, match="required"):
        resolve_live_music_provider(settings, music_mode="off", offline_fixture=False)

    # Engine fails fast at plan time BEFORE calling brain.plan_tasks()!
    brain_called = {"n": 0}

    class _FailIfCalledBrain(FakeDirectorBrain):
        def plan_tasks(self, spec: DirectorRunSpec):
            brain_called["n"] += 1
            return super().plan_tasks(spec)

    engine = AgenticDirectorEngine(settings=settings, brain=_FailIfCalledBrain())
    spec = DirectorRunSpec(
        brief="Why the U.S. House has been frozen at 435 seats since 1929",
        offline_fixture=False,
    )
    assert spec.music_mode == "library"
    with pytest.raises(ml.MusicLibraryEmptyError, match="video-studio music library add"):
        engine.run(spec, output_dir=tmp_path / "should_not_run")
    assert brain_called["n"] == 0, "Engine must fail fast at plan time before invoking brain/LLM!"


# ---------- 6. Attribution lands in SOURCES.md + YouTube description (even under 5000-char cap) ----------


def test_attribution_lands_in_sources_md_and_youtube_description_surviving_5000_char_cap(tmp_path: Path):
    sf = StyleFrame(
        name="Archival",
        palette={"bg": "#0A1020", "accent": "#F0B94A", "ink": "#F3ECDD"},
        font_display="Georgia",
        font_body="Inter",
        lighting="editorial",
        illustration_style="engraving",
    )
    scenes = [
        StoryboardScene(
            scene_id="S01",
            beat_id="B01",
            act_index=1,
            act_mood="curious",
            kind="code_graphics",
            title="Intro",
            narration_text="Opening scene narration.",
            target_duration_s=4.0,
        )
    ]
    # Add tons of claims so raw description exceeds 5,000 chars -> Music attribution MUST STILL survive!
    many_claims = [
        FactCheckClaim(
            claim_id=f"C{i:02d}",
            claim_text=f"Claim number {i} with long verifiable documentary context.",
            verdict="true",
            source_url=f"https://example.invalid/source/{i}/" + ("x" * 90),
            source_title=f"Primary Historical Record Volume {i} Detailed Citation",
            excerpt="Verified excerpt.",
        )
        for i in range(1, 55)
    ]
    required_attr = "Midnight Ledger by Elena Composer (CC-BY-4.0) https://creativecommons.org/licenses/by/4.0/"
    act_beds = [
        {
            "act_index": 1,
            "track_id": "midnight-ledger-1234",
            "title": "Midnight Ledger",
            "channel": "Elena Composer",
            "license_id": "cc-by-4.0",
            "source_url": "https://www.youtube.com/watch?v=attrTest01",
            "attribution": required_attr,
            "attribution_required": True,
        },
        {
            "act_index": 2,
            "track_id": "yt-al-5678",
            "title": "Quiet Archive",
            "channel": "YT Audio Library",
            "license_id": "youtube-audio-library",
            "source_url": "https://www.youtube.com/watch?v=attrTest02",
            "attribution": "",
            "attribution_required": False,
        },
    ]

    dummy_mp4 = tmp_path / "output.mp4"
    dummy_mp4.write_bytes(b"mp4")
    kit = build_publish_kit(
        brief="A detailed documentary brief.",
        title="House Frozen at 435",
        scenes=scenes,
        style_frame=sf,
        factcheck=FactCheckReport(claims=many_claims),
        master_mp4=dummy_mp4,
        master_probe={"duration_s": 180.0, "width": 1920, "height": 1080},
        out_dir=tmp_path / "kit",
        act_music_beds=act_beds,
    )

    sources_text = Path(kit.sources_md_path).read_text(encoding="utf-8")
    assert "## Music Credits" in sources_text
    assert "Midnight Ledger" in sources_text
    assert required_attr in sources_text
    assert "Quiet Archive" in sources_text
    assert "youtube-audio-library" in sources_text

    meta = json.loads(Path(kit.metadata_json_path).read_text(encoding="utf-8"))
    assert len(meta["description"]) <= MAX_YOUTUBE_DESCRIPTION_CHARS
    assert required_attr in meta["description"]
    assert required_attr in meta["music_attributions"]

    yt_md = Path(kit.youtube_metadata_md_path).read_text(encoding="utf-8")
    assert required_attr in yt_md


# ---------- 7. Always audible mix, inaudible-music detector, auto re-mix, and run_summary ----------


def test_inaudible_music_detector_auto_remix_and_silent_rejection(tmp_path: Path):
    vo_path, vo_dur = _write_gapped_speech_wav(tmp_path / "vo_gapped.wav")
    scene = StoryboardScene(
        scene_id="S01",
        beat_id="B01",
        act_index=1,
        act_mood="curious",
        kind="code_graphics",
        title="Act 1",
        narration_text="Opening narration with a clear pause in the middle.",
        target_duration_s=vo_dur,
    )

    # 1. Direct detector catches missing and silent music beds
    missing_qc = evaluate_music_audibility(tmp_path / "does_not_exist.wav", vo_path, act_bed_count=0)
    assert missing_qc.passed is False
    assert "music_missing" in missing_qc.defects
    assert missing_qc.audible_in_gaps is False

    silent_bed = _write_silent_wav(tmp_path / "silent.wav", duration_s=vo_dur)
    silent_qc = evaluate_music_audibility(silent_bed, vo_path, act_bed_count=1)
    assert silent_qc.passed is False
    assert "music_inaudible_silent" in silent_qc.defects

    # 2. Direct detector catches a -42 LUFS near-inaudible bed (live run 3 regression!)
    quiet_bed = _write_pulsed_wav(tmp_path / "quiet.wav", duration_s=vo_dur, amplitude=0.005, sample_rate=48000)
    quiet_qc = evaluate_music_audibility(quiet_bed, vo_path, act_bed_count=1)
    assert quiet_qc.passed is False
    assert any("music_too_quiet_under_vo" in d for d in quiet_qc.defects)
    assert quiet_qc.recommended_gain_delta_db > 10.0

    # 3. mix_master_audio fails hard on a silent bed (never ships inaudible music)
    def _silent_bed_fn(_act: int, _mood: str, dur: float, out_path: Path) -> dict[str, Any]:
        _write_silent_wav(out_path, duration_s=dur)
        return {"provider": "music_library", "track_id": "silent-1"}

    with pytest.raises(MusicAudibilityError, match="silent|inaudible"):
        mix_master_audio(
            [(scene, vo_path, vo_dur)],
            tmp_path / "master_silent.wav",
            work_dir=tmp_path / "work_silent",
            voice_model="fal-ai/gemini-tts:gemini-2.5-pro-tts",
            voice_id="Charon",
            voice_is_stock=True,
            single_model_consistent=True,
            scene_qcs=[],
            music_bed_fn=_silent_bed_fn,
            include_music=True,
        )

    # 4. mix_master_audio with an intentionally quiet initial gain (-26 dB) detects it and AUTO RE-MIXES into spec!
    def _audible_bed_fn(_act: int, _mood: str, dur: float, out_path: Path) -> dict[str, Any]:
        _write_pulsed_wav(out_path, duration_s=dur, freq=180.0, bpm=104.0, amplitude=0.25, sample_rate=48000)
        return {"provider": "music_library", "track_id": "good-1", "title": "Good Track", "license_id": "cc0"}

    master_wav, report = mix_master_audio(
        [(scene, vo_path, vo_dur)],
        tmp_path / "master_remixed.wav",
        work_dir=tmp_path / "work_remixed",
        voice_model="fal-ai/gemini-tts:gemini-2.5-pro-tts",
        voice_id="Charon",
        voice_is_stock=True,
        single_model_consistent=True,
        scene_qcs=[],
        music_bed_fn=_audible_bed_fn,
        include_music=True,
        initial_music_gain_db=-20.0,
    )
    assert master_wav.is_file()
    assert report.music_remix_attempts >= 1, "QC gate should have triggered at least one re-mix"
    assert report.music_qc_passed is True
    assert report.music_lufs is not None
    assert report.music_under_vo_lufs is not None
    assert MUSIC_UNDER_VO_MIN_LUFS <= report.music_under_vo_lufs <= MUSIC_UNDER_VO_MAX_LUFS
    assert report.music_in_gaps_lufs is not None and report.music_in_gaps_lufs >= MUSIC_GAP_MIN_LUFS
    assert report.audible_in_gaps is True


def test_director_live_run_end_to_end_library_music_summary_and_attribution(tmp_path: Path, monkeypatch, capsys):
    """End-to-end test: library music -> engine -> publish kit (SOURCES.md + description) -> run_summary.json."""
    lib_dir = tmp_path / "e2e_music_lib"
    _seed_local_library(
        lib_dir,
        monkeypatch,
        [
            {
                "url": "https://cdn.example.invalid/act1-curious.wav",
                "license": "cc-by-4.0",
                "attribution": "Curious Ledger by Civic Sound (CC-BY-4.0) https://creativecommons.org/licenses/by/4.0/",
                "mood": ["curious", "investigative", "analytical"],
                "title": "Curious Ledger",
                "channel": "Civic Sound",
                "bpm": 106.0,
                "duration_s": 3.0,
                "freq": 170.0,
            },
            {
                "url": "https://cdn.example.invalid/act2-warm.wav",
                "license": "youtube-audio-library",
                "mood": ["warm", "resolving", "calm"],
                "title": "Warm Closing",
                "channel": "YT Audio Library",
                "bpm": 88.0,
                "duration_s": 3.0,
                "freq": 220.0,
            },
        ],
    )

    script_path = Path(__file__).resolve().parents[1] / "scripts" / "director_live_run.py"
    spec = importlib.util.spec_from_file_location("director_live_run_music_e2e", script_path)
    assert spec is not None and spec.loader is not None
    live_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(live_mod)

    # Use offline_fixture=True with a populated library -> LibraryActMusicProvider is used directly!
    out_dir = tmp_path / "e2e_out"
    settings = Settings(_env_file=None, data_dir=tmp_path, music_library_dir=lib_dir)
    rc = live_mod.main(
        [
            "--brief",
            "Why the U.S. House has been frozen at 435 seats since 1929",
            "--format",
            "16:9",
            "--duration",
            "8",
            "--fps",
            "6",
            "--offline-fixture",
            "--out-dir",
            str(out_dir),
            "--json",
        ],
        settings=settings,
    )
    assert rc == 0
    stdout_doc = json.loads(capsys.readouterr().out)
    assert stdout_doc["status"] == "awaiting_approval"
    assert len(stdout_doc["music_tracks"]) >= 2
    assert stdout_doc["music_lufs"] is not None
    assert stdout_doc["audible_in_gaps"] is True

    # Verify run_summary.json contains music_tracks, music_lufs, audible_in_gaps
    summary = json.loads((out_dir / "run_summary.json").read_text(encoding="utf-8"))
    assert len(summary["music_tracks"]) >= 2
    assert all(t["provider"] == "music_library" for t in summary["music_tracks"])
    assert summary["music_lufs"] is not None
    assert summary["audible_in_gaps"] is True
    assert summary["music_qc_passed"] is True

    # Verify production_log records track + license + attribution per act, zero ElevenLabs spend
    plog = json.loads((out_dir / "production_log.json").read_text(encoding="utf-8"))
    beds = plog["audio_qc"]["act_music_beds"]
    assert all(b["provider"] == "music_library" for b in beds)
    assert any(b["license_id"] == "cc-by-4.0" and "Civic Sound" in b["attribution"] for b in beds)
    assert not any("elevenlabs" in str(c.get("model", "")).lower() for c in plog["cost_log"])

    # Verify attribution landed in SOURCES.md and YouTube description
    sources_md = (out_dir / "SOURCES.md").read_text(encoding="utf-8")
    meta = json.loads((out_dir / "metadata.json").read_text(encoding="utf-8"))
    assert "## Music Credits" in sources_md
    assert "Curious Ledger by Civic Sound (CC-BY-4.0)" in sources_md
    assert "Curious Ledger by Civic Sound (CC-BY-4.0)" in meta["description"]

    # Verify empty library fails cleanly in director_live_run.py (exit 1, structured JSON error, zero OpenRouter calls)
    or_called = {"n": 0}

    def fail_if_called_or(_req: httpx.Request) -> httpx.Response:
        or_called["n"] += 1
        return httpx.Response(500)

    empty_settings = Settings(
        _env_file=None,
        data_dir=tmp_path,
        music_library_dir=tmp_path / "really_empty",
        openrouter_api_key="or-fake-key",
    )
    rc_empty = live_mod.main(
        [
            "--brief",
            "Why the U.S. House has been frozen at 435 seats since 1929",
            "--out-dir",
            str(tmp_path / "empty_out"),
            "--json",
        ],
        settings=empty_settings,
        http_client=httpx.Client(transport=httpx.MockTransport(fail_if_called_or)),
    )
    assert rc_empty == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    err_doc = json.loads(captured.err)
    assert err_doc["type"] == "MusicLibraryEmptyError"
    assert "video-studio music library add" in err_doc["error"]
    assert or_called["n"] == 0
