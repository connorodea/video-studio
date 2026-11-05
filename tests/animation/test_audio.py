import array
import re
import subprocess
from pathlib import Path

import pytest

from video_studio.animation import formats, media, render

DUR = 26


def _ff(*args):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *args], check=True)


@pytest.fixture()
def parts(tmp_path):
    silent, voice, bed = tmp_path / "s.mp4", tmp_path / "v.wav", tmp_path / "bed.wav"
    _ff("-f", "lavfi", "-i", f"color=c=0x303030:s=320x180:r=24:d={DUR}", "-pix_fmt", "yuv420p", str(silent))
    # a "voice": 2 s of tone then 2 s of silence, for the first 16 s, then silence to the end
    _ff(
        "-f",
        "lavfi",
        "-i",
        f"sine=f=1000:r=48000:d={DUR}",
        "-af",
        "volume='if(lt(t,16),if(lt(mod(t,4),2),0.5,0),0)':eval=frame,aformat=channel_layouts=stereo",
        str(voice),
    )
    _ff("-f", "lavfi", "-i", "sine=f=400:r=48000:d=5", "-ac", "2", str(bed))  # short on purpose: it must loop
    return silent, voice, bed


def _loudness(path: Path) -> float:
    r = subprocess.run(
        ["ffmpeg", "-nostats", "-i", str(path), "-af", "ebur128", "-f", "null", "-"], capture_output=True, text=True
    )
    return float(re.findall(r"I:\s+(-?[\d.]+) LUFS", r.stderr)[-1])


def _rms_db(path: Path, a: float, b: float, band: float | None = None) -> float:
    """RMS level of a time window, optionally only the narrow band around `band` Hz."""
    af = ["-af", f"bandpass=f={band}:width_type=h:width=40"] if band else []
    raw = subprocess.run(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-ss",
            str(a),
            "-t",
            str(b - a),
            "-i",
            str(path),
            *af,
            "-ac",
            "1",
            "-ar",
            "16000",
            "-f",
            "s16le",
            "-",
        ],
        capture_output=True,
        check=True,
    ).stdout
    x = array.array("h", raw)
    ms = sum(v * v for v in x) / max(len(x), 1)
    return 10 * __import__("math").log10(ms / 32768**2 + 1e-12)


def _mix(parts, tmp_path, audio=None, music=True):
    silent, voice, bed = parts
    return render.mux(silent, voice, tmp_path / "o.mp4", None, None, bed if music else None, 0.1, tmp_path, audio=audio)


@pytest.mark.parametrize("name", ["short_reflection", "long_listicle"])
def test_voice_only_hits_the_format_loudness(parts, tmp_path, name):
    audio = formats.load(name)["audio"]
    out = _mix(parts, tmp_path, audio, music=False)
    assert abs(_loudness(out) - audio["target_lufs"]) < 1.5


@pytest.mark.parametrize("name", ["short_reflection", "long_listicle"])
def test_bed_mix_hits_target_loudness_and_loops(parts, tmp_path, name):
    audio = {**formats.load(name)["audio"], "bed_fade_out_s": 6}
    out = _mix(parts, tmp_path, audio)
    assert abs(media.duration(out) - DUR) < 0.2  # 5 s bed looped under a 26 s voice
    assert abs(_loudness(out) - audio["target_lufs"]) < 2.0


def _gap(out: Path) -> float:
    """How far the bed (voice off) sits below the voice, in dB."""
    return _rms_db(out, 4.4, 5.6) - _rms_db(out, 6.6, 7.6)


def test_bed_sits_below_voice(parts, tmp_path):
    audio = {**formats.load("short_reflection")["audio"], "bed_fade_out_s": 6}
    plain = _gap(_mix(parts, tmp_path, {**audio, "duck": {**audio["duck"], "ratio": 1.0}}))
    assert 14 < plain < 22  # about bed_db (-17) under the voice


def test_bed_is_ducked_while_the_voice_speaks(parts, tmp_path):
    audio = {**formats.load("short_reflection")["audio"], "bed_fade_out_s": 6}

    def bed_drop(a):  # the 400 Hz bed alone: level while voice speaks vs while it is silent
        out = _mix(parts, tmp_path, a)
        return _rms_db(out, 4.4, 5.6, 400) - _rms_db(out, 6.6, 7.6, 400)

    assert abs(bed_drop({**audio, "duck": {**audio["duck"], "ratio": 1.0}})) < 1.5  # no ducking
    assert bed_drop(audio) < -4  # ducked under the voice


def test_bed_fades_out_at_the_end(parts, tmp_path):
    audio = {**formats.load("long_listicle")["audio"], "bed_fade_out_s": 6}
    out = _mix(parts, tmp_path, audio)
    mid_gap, tail = _rms_db(out, 18, 19), _rms_db(out, DUR - 0.8, DUR - 0.1)
    assert mid_gap - tail > 10  # voice ended at 16 s; the bed fades to quiet


def test_deeper_bed_db_is_quieter(parts, tmp_path):
    base = {**formats.load("short_reflection")["audio"], "bed_fade_out_s": 6}
    near = _gap(_mix(parts, tmp_path, {**base, "bed_db": -12}))
    far = _gap(_mix(parts, tmp_path, {**base, "bed_db": -24}))
    assert far - near > 8


def test_cli_exposes_music_and_default_format():
    from video_studio.animation.cli import main

    with pytest.raises(SystemExit):
        main(["make"])
    assert formats.DEFAULT == "short_reflection"
