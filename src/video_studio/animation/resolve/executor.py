"""Run an Edl in DaVinci Resolve through its scripting API and render the result.

Resolve's API cannot add its own dissolves, set audio gain or keyframe the Inspector, so the EDL only asks
for what it can do: cuts, V2 overlay clips with a blend mode and opacity, per-clip LUTs, Fusion titles,
markers and a render. Properties the API documents but that need a live Resolve to confirm are listed in
UNVERIFIED and checked by `au resolve status --probe`.
"""

from __future__ import annotations

import time
from pathlib import Path

from ..env import get as env_get
from .edl import Edl

# Inspector "CompositeMode" enum. Order taken from Resolve's Composite Mode list; confirm live. Override with
# AU_RESOLVE_COMPOSITE_<NAME>=<int> if a Resolve release orders it differently.
COMPOSITE = {"normal": 0, "add": 1, "screen": 5}
UNVERIFIED = (
    "CompositeMode enum values",
    "InsertFusionTitleIntoTimeline target track and 5 s default length",
    "AppendToTimeline recordFrame on Resolve 21.2",
    "LoadRenderPreset name 'YouTube 1080p'",
)
PRESETS = ("YouTube 1080p", "YouTube - 1080p")
CODEC = {"h264": "H.264", "h265": "H.265"}


class ExecError(RuntimeError):
    pass


def composite(mode: str) -> int:
    return int(env_get(f"AU_RESOLVE_COMPOSITE_{mode.upper()}", COMPOSITE[mode]))


def tc(frames: int, fps: int) -> str:
    h, rest = divmod(frames, fps * 3600)
    m, rest = divmod(rest, fps * 60)
    s, f = divmod(rest, fps)
    return f"{h:02}:{m:02}:{s:02}:{f:02}"


class Run:
    """One execution; keeps the Resolve handles and a log of what each step did."""

    def __init__(self, resolve, edl: Edl, log=print, sleep=time.sleep, poll_s: float = 2.0):
        self.resolve, self.edl, self.log, self.sleep, self.poll_s = resolve, edl, log, sleep, poll_s
        self.notes: list[str] = []

    # --- project -------------------------------------------------------------
    def project(self, name: str):
        pm = self.resolve.GetProjectManager()
        base, n = name, 1
        while pm.CreateProject(name) is None:  # name taken: never touch Connor's existing projects
            n += 1
            name = f"{base} {n}"
            if n > 50:
                raise ExecError("could not create a Resolve project (is a database selected?)")
        project = pm.GetCurrentProject()
        e = self.edl
        for k, v in (
            ("timelineResolutionWidth", e.width),
            ("timelineResolutionHeight", e.height),
            ("timelineFrameRate", e.fps),
            ("timelinePlaybackFrameRate", e.fps),
            ("timelineOutputResolutionWidth", e.width),
            ("timelineOutputResolutionHeight", e.height),
        ):
            if not project.SetSetting(k, str(v)):
                self.notes.append(f"project setting {k}={v} was refused")
        self.name = name
        return project

    def media(self, mp, paths: list[str]) -> dict:
        items = mp.ImportMedia(sorted(set(paths)))
        if not items or len(items) != len(set(paths)):
            raise ExecError(f"Resolve imported {len(items or [])} of {len(set(paths))} media files")
        return {Path(p).name: it for p, it in zip(sorted(set(paths)), items)}

    def frames_of(self, item) -> int:
        try:
            return int(float(item.GetClipProperty("Frames")))
        except (TypeError, ValueError):
            return 0

    # --- timeline ------------------------------------------------------------
    def build(self, project):
        e, mp = self.edl, project.GetMediaPool()
        paths = [c.source for c in e.clips] + [o.source for o in e.overlays] + [a.source for a in e.audio]
        pool = self.media(mp, paths)
        tl = mp.CreateEmptyTimeline(self.name)
        if tl is None:
            raise ExecError("Resolve would not create the timeline")
        project.SetCurrentTimeline(tl)
        start = tl.GetStartFrame()
        want = {"video": 1 + bool(e.overlays), "audio": 1 + any(a.role == "music" for a in e.audio)}
        for kind, n in want.items():
            while tl.GetTrackCount(kind) < n:
                tl.AddTrack(kind)

        v1 = mp.AppendToTimeline(
            [
                {
                    "mediaPoolItem": pool[Path(c.source).name],
                    "mediaType": 1,
                    "trackIndex": 1,
                    "startFrame": e.frames(c.src_in),
                    "endFrame": e.frames(c.src_out) - 1,
                    "recordFrame": start + e.frames(c.rec_in),
                }
                for c in e.clips
            ]
        )
        if not v1 or len(v1) != len(e.clips):
            raise ExecError(f"AppendToTimeline placed {len(v1 or [])} of {len(e.clips)} picture clips")
        if e.look.lut:
            bad = sum(not it.SetLUT(1, e.look.lut) for it in v1)
            if bad:
                self.notes.append(f"LUT {Path(e.look.lut).name} refused on {bad} of {len(v1)} clips")
        self.log(f"      resolve: {len(v1)} picture clips, lut={Path(e.look.lut).name if e.look.lut else '-'}")

        for o in e.overlays:
            self.overlay(mp, tl, pool, start, o)
        for a in e.audio:
            placed = mp.AppendToTimeline(
                [
                    {
                        "mediaPoolItem": pool[Path(a.source).name],
                        "mediaType": 2,
                        "trackIndex": a.track,
                        "startFrame": e.frames(a.src_in),
                        "endFrame": e.frames(a.src_out) - 1,
                        "recordFrame": start + e.frames(a.rec_in),
                    }
                ]
            )
            if not placed:
                self.notes.append(f"{a.role} audio at {a.rec_in:.1f}s was not placed")
        for t in e.titles:
            self.title(tl, start, t)
        for m in e.markers:
            tl.AddMarker(e.frames(m.seconds), m.color, m.name, "", 1)
        return tl

    def overlay(self, mp, tl, pool, start: int, o) -> None:
        e = self.edl
        item = pool[Path(o.source).name]
        have = self.frames_of(item)
        need = e.frames(o.seconds)
        pos, rows = 0, []
        while pos < need:  # loop a short texture clip to cover the span
            take = min(have or need, need - pos)
            rows.append(
                {
                    "mediaPoolItem": item,
                    "mediaType": 1,
                    "trackIndex": 2,
                    "startFrame": 0,
                    "endFrame": take - 1,
                    "recordFrame": start + e.frames(o.rec_in) + pos,
                }
            )
            pos += take
        for it in mp.AppendToTimeline(rows) or []:
            it.SetProperty("CompositeMode", composite(o.mode))
            it.SetProperty("Opacity", round(o.opacity * 100, 1))

    def title(self, tl, start: int, t) -> None:
        e = self.edl
        tl.SetCurrentTimecode(tc(start + e.frames(t.rec_in), e.fps))
        item = tl.InsertFusionCompositionIntoTimeline() if t.template else tl.InsertFusionTitleIntoTimeline("Text+")
        if not item:
            self.notes.append(f"title '{t.text[:30]}' was not inserted")
            return
        if t.template and not item.ImportFusionComp(t.template):
            self.notes.append(f"title template {Path(t.template).name} would not load; left as an empty comp")
        comp = item.GetFusionCompByIndex(1)
        for tool in (comp.GetToolList(False) or {}).values() if comp else ():
            inputs = tool.GetInputList() or {}
            if "StyledText" in inputs or "StyledText" in inputs.values():
                tool.SetInput("StyledText", t.text)
                return
        self.notes.append(f"title '{t.text[:30]}': no StyledText input found, text not set")

    # --- render --------------------------------------------------------------
    def render(self, project) -> Path:
        r, e = self.edl.render, self.edl
        out = Path(r.out_dir)
        out.mkdir(parents=True, exist_ok=True)
        if not any(project.LoadRenderPreset(p) for p in PRESETS):
            self.notes.append("preset 'YouTube 1080p' not found; format/codec set by hand")
        project.SetCurrentRenderFormatAndCodec("mp4", CODEC[r.codec])
        settings = {
            "SelectAllFrames": True,
            "TargetDir": str(out),
            "CustomName": r.basename,
            "ExportVideo": True,
            "ExportAudio": r.audio,
            "FormatWidth": e.width,
            "FormatHeight": e.height,
            "FrameRate": e.fps,
        }
        if not project.SetRenderSettings(settings):
            raise ExecError("Resolve refused the render settings")
        job = project.AddRenderJob()
        if not job:
            raise ExecError("Resolve would not queue the render job")
        if not project.StartRendering(job):
            raise ExecError("Resolve would not start rendering")
        while project.IsRenderingInProgress():
            st = project.GetRenderJobStatus(job) or {}
            self.log(f"      resolve render: {st.get('JobStatus', '?')} {st.get('CompletionPercentage', '')}%")
            self.sleep(self.poll_s)
        st = project.GetRenderJobStatus(job) or {}
        if st.get("JobStatus") not in ("Complete", None):
            raise ExecError(f"Resolve render ended as {st.get('JobStatus')}: {st.get('Error', '')}")
        done = out / f"{r.basename}.mp4"
        if not done.exists():
            raise ExecError(f"Resolve reported done but {done} is missing")
        return done


def execute(resolve, edl: Edl, log=print, sleep=time.sleep) -> tuple[Path, list[str]]:
    """Create a Resolve project from `edl`, render it, save the project beside the render. Returns (video, notes)."""
    edl.validate()
    run = Run(resolve, edl, log, sleep)
    project = run.project(edl.name[:60] or "AnimationUnlimited")
    run.build(project)
    video = run.render(project)
    pm = resolve.GetProjectManager()
    pm.SaveProject()
    drp = Path(edl.render.out_dir) / f"{run.name}.drp"
    if not pm.ExportProject(run.name, str(drp)):
        run.notes.append("project saved in Resolve but .drp export failed")
    return video, run.notes
