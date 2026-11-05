"""Render on a remote Docker host.

`au ... --backend remote` builds the storyboard and the voiceover here, ships the work folder
to the host, runs `au render /work --backend opentoonz` inside the animationunlimited-render
image there, and fetches the finished MP4 back. Nothing is installed on the host except the
image and the job folders under AU_REMOTE_ROOT.
"""

from __future__ import annotations

import json
import re
import shlex
import subprocess
from pathlib import Path

from . import animate
from .env import get as env_get

DEFAULTS = {
    "AU_REMOTE_HOST": "HetznerVS",
    "AU_REMOTE_ROOT": "/srv/animationunlimited/jobs",
    "AU_REMOTE_IMAGE": "animationunlimited-render:0.2",
    "AU_REMOTE_CPUS": "2",
    "AU_REMOTE_MEMORY": "3g",
    "AU_REMOTE_STORAGE": "/mnt/au-storage",
}

# The remote side rebuilds all of these, so they are not worth sending.
SHIP_EXCLUDES = ["toonz/", "silent.mp4", "*.mp4", "mix.wav", "frames.txt"]


def conf() -> dict[str, str]:
    return {k: env_get(k, v) for k, v in DEFAULTS.items()}


def job_name(work: Path) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", work.resolve().name).strip("-.") or "job"


def _run(cmd: list[str]) -> None:
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"{Path(cmd[0]).name} failed ({r.returncode}): {(r.stderr or r.stdout).strip()[-800:]}")


def docker_command(c: dict[str, str], job: str, au_args: list[str]) -> str:
    """The one command run on the host. CPU and memory capped, CPU weight a quarter of the default
    (1024) so a busy neighbour always wins; no network, so the render can neither reach nor disturb
    anything else that runs there."""
    return shlex.join(
        [
            "docker",
            "run",
            "--rm",
            "--pull",
            "never",
            "--name",
            f"au-render-{job}",
            "--cpus",
            c["AU_REMOTE_CPUS"],
            "--cpu-shares",
            "256",
            "--memory",
            c["AU_REMOTE_MEMORY"],
            "--pids-limit",
            "512",
            "--network",
            "none",
            "-v",
            f"{c['AU_REMOTE_ROOT']}/{job}:/work",
            c["AU_REMOTE_IMAGE"],
            "au",
            "render",
            "/work",
            *au_args,
        ]
    )


def render(work: Path, final: Path, fmt: dict, tts: str, music: str | None, log=print) -> Path:
    """Render `work` (storyboard + audio already built) remotely; return the local path of `final`."""
    c, job = conf(), job_name(work)
    remote_dir = f"{c['AU_REMOTE_ROOT']}/{job}"
    (work / "format.json").write_text(json.dumps(fmt, indent=2))
    args = ["--backend", "opentoonz", "--format", "/work/format.json", "--tts", tts]
    if music:
        keep = work / "music" / Path(music).name
        keep.parent.mkdir(exist_ok=True)
        keep.write_bytes(Path(music).read_bytes())
        args += ["--music", f"/work/music/{keep.name}"]
    animate.grain_frames(work / "overlay")  # the host has no Drive assets: ship the film-grain frames with the job
    ssh = ["ssh", "-o", "BatchMode=yes", c["AU_REMOTE_HOST"]]
    log(f"   remote: shipping {work} -> {c['AU_REMOTE_HOST']}:{remote_dir}")
    _run([*ssh, "mkdir", "-p", shlex.quote(remote_dir)])
    _run(
        ["rsync", "-az", *[f"--exclude={p}" for p in SHIP_EXCLUDES], f"{work}/", f"{c['AU_REMOTE_HOST']}:{remote_dir}/"]
    )
    log(f"   remote: rendering in {c['AU_REMOTE_IMAGE']} (cpus {c['AU_REMOTE_CPUS']}, memory {c['AU_REMOTE_MEMORY']})")
    _run([*ssh, docker_command(c, job, args)])
    store, mp4 = f"{c['AU_REMOTE_STORAGE']}/videos/{job}", shlex.quote(final.name)
    log(f"   remote: archiving to {c['AU_REMOTE_HOST']}:{store}")
    keep = " ".join([mp4, "thumbnail.png", "youtube.json"])
    _run(
        [
            *ssh,
            f"cd {shlex.quote(remote_dir)} && test -s {mp4} && mkdir -p {shlex.quote(store)} && "
            f"cp -f {keep} {shlex.quote(store)}/ && test -s {shlex.quote(store)}/{mp4}",
        ]
    )
    # Only now, with the encode safe on the Storage Box, drop the frames and PNG overlays that fill the scratch volume.
    _run([*ssh, f"cd {shlex.quote(remote_dir)} && rm -rf toonz captions silent.mp4 images/*_layers"])
    log("   remote: fetching the video")
    _run(
        [
            "rsync",
            "-az",
            "--exclude=silent.mp4",
            "--include=*.mp4",
            "--include=thumbnail.png",
            "--include=youtube.json",
            "--include=captions.srt",
            "--exclude=*",
            f"{c['AU_REMOTE_HOST']}:{remote_dir}/",
            f"{work}/",
        ]
    )
    if not final.exists():
        raise RuntimeError(f"remote render finished but {final.name} did not come back from {c['AU_REMOTE_HOST']}")
    meta = work / "youtube.json"
    if meta.exists():  # the host wrote its own /work paths; point them at this machine
        j = json.loads(meta.read_text())
        j.update(video=str(final), thumbnail=str(work / "thumbnail.png"))
        meta.write_text(json.dumps(j, indent=2))
    return final
