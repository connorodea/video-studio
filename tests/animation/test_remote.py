import json
import shlex
import subprocess
from pathlib import Path

import pytest

from video_studio.animation import cli, remote


class Calls:
    """Stands in for subprocess.run: records every command, and when the rsync that fetches
    the video runs, drops the files the host would have produced."""

    def __init__(self, work: Path, final: Path, rc: int = 0, produce: bool = True):
        self.work, self.final, self.rc, self.produce, self.cmds = work, final, rc, produce, []

    def __call__(self, cmd, **kw):
        self.cmds.append(cmd)
        if cmd[0] == "ssh" and "docker" in cmd[-1] and self.rc:
            return subprocess.CompletedProcess(cmd, self.rc, "", "docker: no such image")
        if cmd[0] == "rsync" and cmd[-2].startswith("HetznerVS:") and self.produce:
            self.final.write_bytes(b"mp4")
            (self.work / "youtube.json").write_text(json.dumps({"title": "T", "video": "/work/x.mp4"}))
        return subprocess.CompletedProcess(cmd, 0, "", "")


@pytest.fixture
def work(tmp_path):
    w = tmp_path / "out" / "my-topic"
    w.mkdir(parents=True)
    return w


def render(work, calls, monkeypatch, **kw):
    monkeypatch.setattr(remote.subprocess, "run", calls)
    return remote.render(work, calls.final, {"name": "short_reflection"}, "auto", kw.get("music"), log=lambda m: None)


def test_ships_runs_and_fetches_in_order(work, monkeypatch):
    calls = Calls(work, work / "my-video.mp4")
    assert render(work, calls, monkeypatch) == work / "my-video.mp4"
    kinds = [c[0] + (" docker" if "docker" in c[-1] else "") for c in calls.cmds]
    assert kinds == ["ssh", "rsync", "ssh docker", "ssh", "ssh", "rsync"]
    mkdir, ship, run, _archive, _clean, fetch = calls.cmds
    assert mkdir[-3:-1] == ["mkdir", "-p"] and mkdir[-1] == "/srv/animationunlimited/jobs/my-topic"
    assert ship[-2:] == [f"{work}/", "HetznerVS:/srv/animationunlimited/jobs/my-topic/"]
    assert fetch[-2:] == ["HetznerVS:/srv/animationunlimited/jobs/my-topic/", f"{work}/"]


def test_docker_command_is_capped_isolated_and_stays_in_its_job_folder(work, monkeypatch):
    calls = Calls(work, work / "v.mp4")
    render(work, calls, monkeypatch)
    argv = shlex.split(calls.cmds[2][-1])
    assert argv[:3] == ["docker", "run", "--rm"]
    flag = lambda f: argv[argv.index(f) + 1]
    assert (flag("--cpus"), flag("--memory"), flag("--network")) == ("2", "3g", "none")
    assert flag("-v") == "/srv/animationunlimited/jobs/my-topic:/work"
    assert flag("--cpu-shares") == "256" and flag("--pids-limit") == "512"
    assert flag("--pull") == "never" and "--privileged" not in argv
    i = argv.index("animationunlimited-render:0.2")
    assert argv[i + 1 : i + 4] == ["au", "render", "/work"] and flag("--backend") == "opentoonz"
    assert flag("--format") == "/work/format.json"
    assert json.loads((work / "format.json").read_text()) == {"name": "short_reflection"}


def test_environment_overrides_host_image_and_caps(work, monkeypatch):
    monkeypatch.setenv("AU_REMOTE_HOST", "other")
    monkeypatch.setenv("AU_REMOTE_CPUS", "1")
    monkeypatch.setenv("AU_REMOTE_MEMORY", "2g")
    monkeypatch.setenv("AU_REMOTE_IMAGE", "img:9")
    calls = Calls(work, work / "v.mp4")
    monkeypatch.setattr(remote.subprocess, "run", lambda c, **k: calls.__call__(c, **k))
    calls.cmds.clear()
    cmd = remote.docker_command(remote.conf(), "j", ["--x"])
    assert shlex.split(cmd)[-5:] == ["img:9", "au", "render", "/work", "--x"] and "2g" in cmd and "--cpus 1" in cmd


def test_ship_leaves_out_what_the_host_rebuilds_and_fetch_leaves_out_silent_video(work, monkeypatch):
    calls = Calls(work, work / "v.mp4")
    render(work, calls, monkeypatch)
    ship, fetch = calls.cmds[1], calls.cmds[5]
    assert "--exclude=toonz/" in ship and "--exclude=*.mp4" in ship and "--delete" not in ship
    assert fetch.index("--exclude=silent.mp4") < fetch.index("--include=*.mp4") and fetch[-3] == "--exclude=*"
    assert "--delete" not in fetch


def test_music_is_copied_into_the_job_and_passed_by_container_path(work, monkeypatch, tmp_path):
    song = tmp_path / "bed song.mp3"
    song.write_bytes(b"x")
    calls = Calls(work, work / "v.mp4")
    render(work, calls, monkeypatch, music=str(song))
    assert (work / "music" / "bed song.mp3").read_bytes() == b"x"
    argv = shlex.split(calls.cmds[2][-1])
    assert argv[argv.index("--music") + 1] == "/work/music/bed song.mp3"


def test_youtube_json_points_at_local_files_after_fetch(work, monkeypatch):
    calls = Calls(work, work / "v.mp4")
    render(work, calls, monkeypatch)
    j = json.loads((work / "youtube.json").read_text())
    assert j["video"] == str(work / "v.mp4") and j["thumbnail"] == str(work / "thumbnail.png")


def test_a_failed_docker_run_raises_with_the_host_message_and_does_not_fetch(work, monkeypatch):
    calls = Calls(work, work / "v.mp4", rc=125)
    with pytest.raises(RuntimeError, match="no such image"):
        render(work, calls, monkeypatch)
    assert [c[0] for c in calls.cmds] == ["ssh", "rsync", "ssh"]  # no archive, no clean-up, no fetch


def test_missing_video_after_fetch_is_an_error(work, monkeypatch):
    calls = Calls(work, work / "v.mp4", produce=False)
    with pytest.raises(RuntimeError, match="did not come back"):
        render(work, calls, monkeypatch)


def test_video_is_archived_to_the_storage_box_before_scratch_is_cleaned(work, monkeypatch):
    calls = Calls(work, work / "my-video.mp4")
    render(work, calls, monkeypatch)
    archive, clean = calls.cmds[3][-1], calls.cmds[4][-1]
    assert "cd /srv/animationunlimited/jobs/my-topic" in archive
    assert "mkdir -p /mnt/au-storage/videos/my-topic" in archive
    assert "cp -f my-video.mp4 thumbnail.png youtube.json /mnt/au-storage/videos/my-topic/" in archive
    assert "test -s /mnt/au-storage/videos/my-topic/my-video.mp4" in archive  # copy verified
    assert clean == "cd /srv/animationunlimited/jobs/my-topic && rm -rf toonz captions silent.mp4 images/*_layers"
    assert (
        "rm -rf images" not in clean and "*.mp4" not in clean
    )  # the reference pictures stay; only derived layer folders go


def test_storage_root_can_be_overridden(work, monkeypatch):
    monkeypatch.setenv("AU_REMOTE_STORAGE", "/mnt/other")
    calls = Calls(work, work / "v.mp4")
    render(work, calls, monkeypatch)
    assert "/mnt/other/videos/my-topic" in calls.cmds[3][-1]


def test_failed_archive_keeps_the_frames_and_stops(work, monkeypatch):
    calls = Calls(work, work / "v.mp4")

    def run(cmd, **kw):
        if cmd[0] == "ssh" and "au-storage" in cmd[-1]:
            return subprocess.CompletedProcess(cmd, 1, "", "No space left")
        return calls(cmd, **kw)

    monkeypatch.setattr(remote.subprocess, "run", run)
    with pytest.raises(RuntimeError, match="No space left"):
        remote.render(work, calls.final, {}, "auto", None, log=lambda m: None)
    assert not any("rm -rf" in c[-1] for c in calls.cmds)


def test_job_name_is_a_safe_folder_name(tmp_path):
    assert remote.job_name(tmp_path / "a b;rm -rf") == "a-b-rm--rf"


def test_localize_finds_images_by_name_in_the_work_folder(tmp_path):
    (tmp_path / "images").mkdir()
    (tmp_path / "images" / "beat_01.png").write_bytes(b"x")
    sb = {
        "beats": [{"image": "/Users/someone/out/t/images/beat_01.png"}],
        "key_art": "/Users/someone/out/t/images/beat_01.png",
    }
    out = cli.localize(sb, tmp_path)
    assert out["beats"][0]["image"] == str(tmp_path / "images" / "beat_01.png") == out["key_art"]


def test_localize_keeps_a_path_that_exists(tmp_path):
    here = tmp_path / "a.png"
    here.write_bytes(b"x")
    assert cli.localize({"beats": [{"image": str(here)}]}, tmp_path)["beats"][0]["image"] == str(here)


def test_cli_accepts_remote_backend(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(cli, "produce", lambda work, fmt, backend, tts, music, looks=None: seen.append(backend))
    assert cli.main(["render", str(tmp_path), "--backend", "remote"]) == 0 and seen == ["remote"]
