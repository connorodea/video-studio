"""Tiny synthetic talking-head stand-ins made with ffmpeg's built-in sources (no media files in the repo)."""

import shutil
import subprocess
from pathlib import Path

import pytest

from video_studio.edit_ops import Word

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")

# A tone with a silent hole from 1.5 s to 2.6 s, standing in for speech with a long pause.
SPEECH_WORDS = [
    Word("Hello", 200, 600),
    Word("world.", 700, 1300),
    Word("This", 2700, 2950),
    Word("is", 3000, 3150),
    Word("fast!", 3200, 3800),
]


def make_video(path: Path, seconds: float = 4.0, size: str = "640x360", container: str = "mp4") -> Path:
    audio = f"aevalsrc='if(between(t,1.5,2.6),0,0.4*sin(2*PI*330*t))':s=48000:d={seconds}"
    codec = ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac"]
    if container == "webm":
        codec = ["-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8", "-c:a", "libopus"]
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=30:duration={seconds}",
         "-f", "lavfi", "-i", audio, *codec, "-shortest", str(path)],
        check=True,
    )  # fmt: skip
    return path


def make_silent_video(path: Path, seconds: float = 2.0) -> Path:
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size=320x240:rate=30:duration={seconds}",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)],
        check=True,
    )  # fmt: skip
    return path


def fake_transcriber(words=SPEECH_WORDS, language="en"):
    calls = []

    def transcribe(wav, lang, keep_fillers):
        calls.append((Path(wav), lang, keep_fillers))
        return list(words), language

    transcribe.calls = calls
    return transcribe
