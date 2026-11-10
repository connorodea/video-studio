"""Unit tests for finishing an exported timeline in DaVinci Resolve, using a fake Resolve object.

No Resolve process is started here. The live round trip is in test_resolve_finish_live.py.
"""

import json
import subprocess
from pathlib import Path

import pytest

from video_studio import resolve_finish as rf
from video_studio.edit_ops import Edl, Segment
from video_studio.resolve_finish import (
    FinishPlan,
    ResolveCleanupError,
    ResolveFinishError,
    ResolveRenderError,
    ResolveTimeoutError,
    ResolveUnavailableError,
    finish_with_resolve,
    media_paths_from_fcpxml,
    project_name_for,
    run_finish,
)
from video_studio.studio.timeline_export import ExportSource, to_fcpxml

# --- fakes -----------------------------------------------------------------------------------------


class FakeMediaPool:
    def __init__(self, calls, *, timeline_ok=True):
        self.calls = calls
        self.timeline_ok = timeline_ok

    def ImportMedia(self, infos):  # noqa: N802 - Resolve API name
        self.calls.append("ImportMedia")
        return [object() for _ in infos]

    def ImportTimelineFromFile(self, path, options=None):  # noqa: N802
        self.calls.append("ImportTimelineFromFile")
        return object() if self.timeline_ok else None


class FakeProject:
    def __init__(self, name, pm, *, statuses=("Complete",), produce_output=True):
        self.name = name
        self.pm = pm
        self.statuses = list(statuses)
        self.produce_output = produce_output
        self.render_settings = {}
        self.render_started = False

    def _log(self, method):
        self.pm.calls.append(method)

    def GetName(self):  # noqa: N802
        return self.name

    def SetSetting(self, key, value):  # noqa: N802
        self._log("SetSetting")
        self.pm.settings[key] = value
        return True

    def GetMediaPool(self):  # noqa: N802
        return self.pm.media_pool

    def SetCurrentTimeline(self, timeline):  # noqa: N802
        self._log("SetCurrentTimeline")
        return True

    def SetCurrentRenderFormatAndCodec(self, fmt, codec):  # noqa: N802
        self._log("SetCurrentRenderFormatAndCodec")
        self.pm.codec = (fmt, codec)
        return True

    def SetRenderSettings(self, settings):  # noqa: N802
        self._log("SetRenderSettings")
        self.render_settings = dict(settings)
        return True

    def AddRenderJob(self):  # noqa: N802
        self._log("AddRenderJob")
        return "job-1"

    def StartRendering(self, job_ids):  # noqa: N802
        self._log("StartRendering")
        self.render_started = True
        if self.produce_output:
            target = Path(self.render_settings["TargetDir"]) / f"{self.render_settings['CustomName']}.mp4"
            target.write_bytes(b"\x00" * 64)
        return True

    def GetRenderJobStatus(self, job_id):  # noqa: N802
        self._log("GetRenderJobStatus")
        state = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
        return {"JobStatus": state, "Error": "codec unsupported" if state == "Failed" else ""}

    def StopRendering(self):  # noqa: N802
        self._log("StopRendering")


class FakeProjectManager:
    def __init__(self, *, existing=(), statuses=("Complete",), timeline_ok=True, delete_ok=True, produce_output=True):
        self.calls: list[str] = []
        self.settings: dict[str, str] = {}
        self.codec = None
        self.media_pool = FakeMediaPool(self.calls, timeline_ok=timeline_ok)
        self.projects: dict[str, FakeProject] = {}
        self.current: FakeProject | None = None
        self.delete_ok = delete_ok
        self.statuses = statuses
        self.produce_output = produce_output
        for name in existing:
            self.projects[name] = FakeProject(name, self)
        if existing:
            self.current = self.projects[existing[0]]

    def GetCurrentProject(self):  # noqa: N802
        self.calls.append("GetCurrentProject")
        return self.current

    def CreateProject(self, name):  # noqa: N802
        self.calls.append("CreateProject")
        if name in self.projects:
            return None
        project = FakeProject(name, self, statuses=self.statuses, produce_output=self.produce_output)
        self.projects[name] = project
        self.current = project
        return project

    def CloseProject(self, project):  # noqa: N802
        self.calls.append("CloseProject")
        if self.current is project:
            self.current = None
        return True

    def DeleteProject(self, name):  # noqa: N802
        self.calls.append("DeleteProject")
        if not self.delete_ok or name not in self.projects or self.current is self.projects[name]:
            return False
        del self.projects[name]
        return True

    def LoadProject(self, name):  # noqa: N802
        self.calls.append("LoadProject")
        if name not in self.projects:
            return None
        self.current = self.projects[name]
        return self.current

    def GetProjectListInCurrentFolder(self):  # noqa: N802
        self.calls.append("GetProjectListInCurrentFolder")
        return sorted(self.projects)


class FakeResolve:
    def __init__(self, pm):
        self.pm = pm

    def GetProjectManager(self):  # noqa: N802
        return self.pm


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def make_plan(tmp_path: Path, **overrides) -> FinishPlan:
    stage = tmp_path / "stage"
    stage.mkdir(exist_ok=True)
    base = dict(
        project_name=project_name_for("job42", "abcd1234"),
        timeline_path=str(tmp_path / "timeline.fcpxml"),
        media_paths=(str(tmp_path / "clip.mp4"),),
        stage_dir=str(stage),
        out_name="final",
        timeline_name="Edit",
        width=1080,
        height=1920,
        format="mp4",
        codec="H264",
        timeout_s=30.0,
        poll_s=1.0,
    )
    base.update(overrides)
    return FinishPlan(**base)


def run(pm, plan):
    clock = FakeClock()
    return run_finish(FakeResolve(pm), plan, clock=clock, sleep=clock.sleep)


# --- project naming --------------------------------------------------------------------------------


def test_project_name_is_prefixed_with_job_and_short_uuid():
    name = project_name_for("job42")
    assert name.startswith("vs-job42-")
    assert len(name.rsplit("-", 1)[1]) == 8
    assert project_name_for("job42") != project_name_for("job42")


@pytest.mark.parametrize("job_id", ["", "../etc", "has space", "x" * 41])
def test_project_name_rejects_unsafe_job_ids(job_id):
    with pytest.raises(ValueError):
        project_name_for(job_id)


def test_run_finish_refuses_a_project_name_it_did_not_generate(tmp_path):
    pm = FakeProjectManager(existing=["my-production-project"])
    with pytest.raises(ValueError):
        run(pm, make_plan(tmp_path, project_name="my-production-project"))
    assert "CreateProject" not in pm.calls


# --- call order and render settings ----------------------------------------------------------------


def test_happy_path_calls_resolve_in_order_and_cleans_up(tmp_path):
    pm = FakeProjectManager()
    plan = make_plan(tmp_path)

    result = run(pm, plan)

    assert pm.calls == [
        "GetCurrentProject",
        "CreateProject",
        "SetSetting",
        "SetSetting",
        "ImportMedia",
        "ImportTimelineFromFile",
        "SetCurrentTimeline",
        "SetCurrentRenderFormatAndCodec",
        "SetRenderSettings",
        "AddRenderJob",
        "StartRendering",
        "GetRenderJobStatus",
        "CloseProject",
        "DeleteProject",
        "GetProjectListInCurrentFolder",
    ]
    assert pm.settings == {"timelineResolutionWidth": "1080", "timelineResolutionHeight": "1920"}
    assert pm.codec == ("mp4", "H264")
    assert plan.project_name not in pm.projects  # deleted at the end
    assert result["output"] == str(Path(plan.stage_dir) / "final.mp4")
    assert result["project_name"] == plan.project_name
    assert result["remaining_project_names"] == []


def test_render_settings_request_vertical_mp4_with_audio_and_all_frames(tmp_path):
    pm = FakeProjectManager()
    plan = make_plan(tmp_path)
    captured = {}
    original = FakeProject.StartRendering

    def spy(self, job_ids):
        captured.update(self.render_settings)
        return original(self, job_ids)

    FakeProject.StartRendering = spy
    try:
        run(pm, plan)
    finally:
        FakeProject.StartRendering = original

    assert captured == {
        "SelectAllFrames": True,
        "TargetDir": plan.stage_dir,
        "CustomName": "final",
        "UseUniqueFilenames": False,
        "ExportVideo": True,
        "ExportAudio": True,
        "FormatWidth": 1080,
        "FormatHeight": 1920,
    }


def test_media_and_timeline_are_imported_from_the_plan(tmp_path):
    seen = {}

    class SpyPool(FakeMediaPool):
        def ImportMedia(self, infos):  # noqa: N802
            seen["media"] = [info["FilePath"] for info in infos]
            return super().ImportMedia(infos)

        def ImportTimelineFromFile(self, path, options=None):  # noqa: N802
            seen["timeline"] = (path, options)
            return super().ImportTimelineFromFile(path, options)

    pm = FakeProjectManager()
    pm.media_pool = SpyPool(pm.calls)
    plan = make_plan(tmp_path)
    run(pm, plan)
    assert seen["media"] == list(plan.media_paths)
    assert seen["timeline"][0] == plan.timeline_path
    assert seen["timeline"][1]["timelineName"] == "Edit"


# --- isolation ------------------------------------------------------------------------------------


def test_only_the_throwaway_project_is_deleted_and_the_users_project_is_restored(tmp_path):
    pm = FakeProjectManager(existing=["keep-me"])
    plan = make_plan(tmp_path)

    run(pm, plan)

    assert "keep-me" in pm.projects  # never deleted
    assert pm.current is pm.projects["keep-me"]  # restored after cleanup
    assert pm.calls.count("DeleteProject") == 1
    assert plan.project_name not in pm.projects


def test_a_project_that_is_not_ours_is_never_closed_or_deleted_on_failure(tmp_path):
    pm = FakeProjectManager(existing=["keep-me"], timeline_ok=False)
    plan = make_plan(tmp_path)

    with pytest.raises(ResolveFinishError):
        run(pm, plan)

    assert "keep-me" in pm.projects
    assert plan.project_name not in pm.projects


# --- failure paths -------------------------------------------------------------------------------


def test_timeout_stops_the_render_and_still_deletes_the_project(tmp_path):
    pm = FakeProjectManager(statuses=("Rendering",))
    plan = make_plan(tmp_path, timeout_s=5.0, poll_s=1.0)

    with pytest.raises(ResolveTimeoutError):
        run(pm, plan)

    assert "StopRendering" in pm.calls
    assert "CloseProject" in pm.calls
    assert "DeleteProject" in pm.calls
    assert plan.project_name not in pm.projects


def test_failed_timeline_import_cleans_up_without_rendering(tmp_path):
    pm = FakeProjectManager(timeline_ok=False)
    plan = make_plan(tmp_path)

    with pytest.raises(ResolveFinishError, match="timeline"):
        run(pm, plan)

    assert "StartRendering" not in pm.calls
    assert "DeleteProject" in pm.calls
    assert plan.project_name not in pm.projects


def test_render_failed_state_surfaces_resolve_error_and_cleans_up(tmp_path):
    pm = FakeProjectManager(statuses=("Failed",))
    plan = make_plan(tmp_path)

    with pytest.raises(ResolveRenderError, match="codec unsupported"):
        run(pm, plan)

    assert "DeleteProject" in pm.calls
    assert plan.project_name not in pm.projects


def test_missing_output_file_is_a_render_error(tmp_path):
    pm = FakeProjectManager(produce_output=False)
    plan = make_plan(tmp_path)

    with pytest.raises(ResolveRenderError, match="no output"):
        run(pm, plan)

    assert "DeleteProject" in pm.calls


def test_cleanup_failure_after_success_is_reported(tmp_path):
    pm = FakeProjectManager(delete_ok=False)
    plan = make_plan(tmp_path)

    with pytest.raises(ResolveCleanupError, match="delete"):
        run(pm, plan)


def test_cleanup_failure_does_not_mask_the_original_error(tmp_path):
    pm = FakeProjectManager(timeline_ok=False, delete_ok=False)
    plan = make_plan(tmp_path)

    with pytest.raises(ResolveFinishError) as info:
        run(pm, plan)

    assert not isinstance(info.value, ResolveCleanupError)
    assert any("delete" in note for note in getattr(info.value, "__notes__", []))


def test_missing_project_manager_is_unavailable(tmp_path):
    class NoManager:
        def GetProjectManager(self):  # noqa: N802
            return None

    plan = make_plan(tmp_path)
    with pytest.raises(ResolveUnavailableError):
        run_finish(NoManager(), plan)


# --- FCPXML media discovery ---------------------------------------------------------------------


def _fcpxml(*srcs: str) -> str:
    # Same shape as studio/timeline_export.py: the file URL lives in <media-rep src=...> under <asset>.
    assets = "".join(
        f'<asset id="r{i + 2}" name="a{i}" hasVideo="1" hasAudio="1" format="r1">'
        f'<media-rep kind="original-media" src="{src}"/></asset>'
        for i, src in enumerate(srcs)
    )
    fmt = '<format id="r1" frameDuration="1/30s" width="1080" height="1920"/>'
    return f'<?xml version="1.0"?>\n<fcpxml version="1.10"><resources>{fmt}{assets}</resources></fcpxml>\n'


def test_media_paths_match_the_real_exporter_output(tmp_path):
    job = tmp_path / "job"
    job.mkdir()
    clip = job / "clip.mp4"
    clip.write_bytes(b"x")
    source = ExportSource(
        name="clip.mp4", path=str(clip), duration_ms=5000, width=1080, height=1920, fps=30.0, has_audio=True
    )
    xml = to_fcpxml(Edl(5000, (Segment(0, 5000, 0),), ()), source, (), name="Real")
    assert media_paths_from_fcpxml(xml, job) == [str(clip)]


def test_media_paths_are_read_from_fcpxml_assets_inside_the_job_dir(tmp_path):
    job = tmp_path / "job"
    job.mkdir()
    clip = job / "clip one.mp4"
    clip.write_bytes(b"x")
    xml = _fcpxml(clip.as_uri())
    assert media_paths_from_fcpxml(xml, job) == [str(clip)]


def test_media_outside_the_job_dir_is_refused(tmp_path):
    job = tmp_path / "job"
    job.mkdir()
    xml = _fcpxml("file:///etc/passwd")
    with pytest.raises(ValueError, match="outside"):
        media_paths_from_fcpxml(xml, job)


def test_fcpxml_without_assets_is_refused(tmp_path):
    job = tmp_path / "job"
    job.mkdir()
    with pytest.raises(ValueError, match="asset"):
        media_paths_from_fcpxml(_fcpxml(), job)


# --- entry point ---------------------------------------------------------------------------------


def _job_with_timeline(tmp_path: Path) -> tuple[Path, Path]:
    job = tmp_path / "job-abc"
    job.mkdir()
    clip = job / "clip.mp4"
    clip.write_bytes(b"x")
    timeline = job / "timeline.fcpxml"
    timeline.write_text(_fcpxml(clip.as_uri()), encoding="utf-8")
    return job, timeline


def test_finish_with_resolve_reports_missing_resolve_clearly(tmp_path):
    job, timeline = _job_with_timeline(tmp_path)
    with pytest.raises(ResolveUnavailableError, match="DaVinci Resolve Studio"):
        finish_with_resolve(
            job,
            timeline,
            tmp_path / "out.mp4",
            python=tmp_path / "no-such-ResolvePython",
            executable=tmp_path / "no-such-Resolve",
        )


def test_finish_with_resolve_rejects_unknown_preset_and_non_mp4_output(tmp_path):
    job, timeline = _job_with_timeline(tmp_path)
    with pytest.raises(ValueError, match="preset"):
        finish_with_resolve(job, timeline, tmp_path / "out.mp4", preset="nope")
    with pytest.raises(ValueError, match=r"\.mp4"):
        finish_with_resolve(job, timeline, tmp_path / "out.mov")


def test_timeline_outside_the_job_dir_is_refused(tmp_path):
    job, _ = _job_with_timeline(tmp_path)
    elsewhere = tmp_path / "elsewhere.fcpxml"
    elsewhere.write_text("<fcpxml/>", encoding="utf-8")
    with pytest.raises(ValueError, match="job"):
        finish_with_resolve(job, elsewhere, tmp_path / "out.mp4")


# --- driver: attach or start headless ------------------------------------------------------------


class FakeBridge:
    def __init__(self, ready_after: int):
        self.ready_after = ready_after
        self.attempts = 0
        self.resolve = FakeResolve(FakeProjectManager())

    def scriptapp(self, name):
        self.attempts += 1
        return self.resolve if self.attempts > self.ready_after else None


class FakeProc:
    """A child process. ``stubborn`` means it ignores SIGTERM and only exits after kill()."""

    def __init__(self, stubborn: bool = False):
        self.terminated = False
        self.killed = False
        self.stubborn = stubborn

    def poll(self):
        return None

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.killed = True

    def wait(self, timeout=None):
        if self.stubborn and not self.killed:
            raise subprocess.TimeoutExpired(cmd="ResolveFake", timeout=timeout)
        return -9 if self.killed else -15


def test_connect_attaches_to_running_resolve_without_starting_it():
    bridge = FakeBridge(ready_after=0)
    launched = []
    resolve, started = rf._connect_or_start(
        bridge,
        executable=Path("/unused"),
        startup_timeout_s=10,
        popen=lambda *a, **k: launched.append(a),
        clock=FakeClock(),
        sleep=lambda s: None,
        exists=lambda p: True,
    )
    assert resolve is bridge.resolve
    assert started is False
    assert launched == []


def test_connect_starts_resolve_headless_when_absent_and_reports_it_started(tmp_path):
    bridge = FakeBridge(ready_after=2)
    launched = []
    proc = FakeProc()

    def popen(args, **kwargs):
        launched.append(args)
        return proc

    clock = FakeClock()
    resolve, started = rf._connect_or_start(
        bridge,
        executable=Path("/app/Resolve"),
        startup_timeout_s=60,
        popen=popen,
        clock=clock,
        sleep=clock.sleep,
        exists=lambda p: True,
    )
    assert started is True
    assert launched == [["/app/Resolve", "-nogui"]]
    assert resolve is bridge.resolve


def test_connect_startup_timeout_terminates_only_our_child(tmp_path):
    bridge = FakeBridge(ready_after=10**9)
    proc = FakeProc()
    clock = FakeClock()
    with pytest.raises(ResolveUnavailableError, match="did not become ready"):
        rf._connect_or_start(
            bridge,
            executable=Path("/app/Resolve"),
            startup_timeout_s=5,
            popen=lambda args, **kwargs: proc,
            clock=clock,
            sleep=clock.sleep,
            exists=lambda p: True,
        )
    assert proc.terminated is True


def test_stubborn_resolve_is_killed_when_it_ignores_terminate(tmp_path):
    bridge = FakeBridge(ready_after=10**9)
    proc = FakeProc(stubborn=True)
    clock = FakeClock()
    with pytest.raises(ResolveUnavailableError):
        rf._connect_or_start(
            bridge,
            executable=Path("/app/Resolve"),
            startup_timeout_s=5,
            popen=lambda args, **kwargs: proc,
            clock=clock,
            sleep=clock.sleep,
            exists=lambda p: True,
        )
    assert proc.terminated is True
    assert proc.killed is True


def test_driver_error_payload_has_stable_shape():
    # The driver writes this JSON and finish_with_resolve maps it back to an exception class; keep it stable.
    payload = rf._error_payload(ResolveTimeoutError("slow"))
    assert json.loads(json.dumps(payload)) == {"ok": False, "error": "timeout", "message": "slow"}
