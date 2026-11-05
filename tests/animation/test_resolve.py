"""DaVinci Resolve integration with the scripting API fully mocked: no Resolve needed."""

import json
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from tests.animation.conftest import fake_image, scripted_chat
from video_studio.animation import formats, openrouter
from video_studio.animation.director import Director
from video_studio.animation.resolve import connector, executor, finisher, library, planedit
from video_studio.animation.resolve import edl as edlmod


# --- fakes ---------------------------------------------------------------------
class Item:
    def __init__(self, frames=0):
        self.props, self.lut, self.comp_text = {}, None, None
        self.frames = frames

    def GetClipProperty(self, k):
        return str(self.frames)

    def SetProperty(self, k, v):
        self.props[k] = v
        return True

    def SetLUT(self, n, path):
        self.lut = (n, path)
        return True

    def ImportFusionComp(self, path):
        self.comp_path = path
        return True

    def GetFusionCompByIndex(self, i):
        item = self

        class Tool:
            def GetInputList(self):
                return {1: "StyledText"}

            def SetInput(self, k, v):
                item.comp_text = v

        return type("Comp", (), {"GetToolList": lambda s, sel, *a: {1: Tool()}})()


class Timeline:
    def __init__(self):
        self.tracks, self.rows, self.markers, self.titles = {"video": 1, "audio": 1}, [], [], []
        self.placed = []

    def GetStartFrame(self):
        return 86400

    def GetTrackCount(self, k):
        return self.tracks[k]

    def AddTrack(self, k):
        self.tracks[k] += 1
        return True

    def AddMarker(self, f, color, name, note, dur):
        self.markers.append((f, color, name))
        return True

    def SetCurrentTimecode(self, t):
        self.tc = t

    def InsertFusionTitleIntoTimeline(self, name):
        it = Item()
        self.titles.append((self.tc, name, it))
        return it

    InsertFusionCompositionIntoTimeline = lambda s: s.InsertFusionTitleIntoTimeline("comp")


class Pool:
    def __init__(self, tl, fps_frames):
        self.tl, self.imported, self.frames = tl, [], fps_frames

    def ImportMedia(self, paths):
        self.imported = list(paths)
        return [Item(self.frames.get(Path(p).name, 0)) for p in paths]

    def CreateEmptyTimeline(self, name):
        return self.tl

    def AppendToTimeline(self, rows):
        self.tl.rows += rows
        out = [Item() for _ in rows]
        self.tl.placed += list(zip(rows, out))
        return out


class Project:
    def __init__(self, tl, out_file=None, frames=None):
        self.tl, self.settings, self.render_settings, self.out_file = tl, {}, None, out_file
        self.pool, self.rendering, self.started = Pool(tl, frames or {}), 0, False

    def SetSetting(self, k, v):
        self.settings[k] = v
        return True

    def GetMediaPool(self):
        return self.pool

    def SetCurrentTimeline(self, t):
        return True

    def LoadRenderPreset(self, name):
        return name == "YouTube 1080p"

    def SetCurrentRenderFormatAndCodec(self, f, c):
        self.fc = (f, c)
        return True

    def SetRenderSettings(self, s):
        self.render_settings = s
        return True

    def AddRenderJob(self):
        return "job1"

    def StartRendering(self, job):
        self.started, self.rendering = True, 2
        Path(self.render_settings["TargetDir"], self.render_settings["CustomName"] + ".mp4").write_bytes(b"x")
        return True

    def IsRenderingInProgress(self):
        self.rendering -= 1
        return self.rendering > 0

    def GetRenderJobStatus(self, job):
        return {"JobStatus": "Complete", "CompletionPercentage": 100}


class Manager:
    def __init__(self, project, taken=0):
        self.project, self.taken, self.created = project, taken, []

    def CreateProject(self, name):
        self.created.append(name)
        return None if len(self.created) <= self.taken else self.project

    def GetCurrentProject(self):
        return self.project

    def SaveProject(self):
        return True

    def ExportProject(self, name, path):
        Path(path).write_bytes(b"drp")
        return True


class FakeResolve:
    def __init__(self, project, product="DaVinci Resolve Studio", taken=0):
        self.pm, self.product = Manager(project, taken), product

    def GetProjectManager(self):
        return self.pm

    def GetProductName(self):
        return self.product

    def GetVersionString(self):
        return "21.2.0.1"


# --- library helpers -----------------------------------------------------------
def entry(i, name, cat, ext, tags, rights="own", duration=None):
    return {
        "id": f"{i:064x}",
        "name": name,
        "ext": ext,
        "category": cat,
        "tags": tags,
        "rights": rights,
        "duration": duration,
        "paths": [f"raw/{name}"],
    }


@pytest.fixture
def lib(tmp_path):
    items = [
        entry(1, "Warm.cube", "lut", ".cube", ["cinematic", "warm"]),
        entry(2, "Cold.cube", "lut", ".cube", ["cold", "bw"]),
        entry(3, "burn1.mov", "transition", ".mov", ["film-burn", "short"], duration=1.0),
        entry(4, "leak.mov", "transition", ".mp4", ["light-leak"], duration=0.8),
        entry(5, "grain.mp4", "overlay", ".mp4", ["grain"], duration=6.0),
        entry(6, "Song.mp3", "music", ".mp3", ["bed", "ambient"], duration=100),
        entry(7, "Covers.mp3", "music", ".mp3", ["bed", "ambient"], rights="unlicensed", duration=100),
        entry(8, "Clean Title.setting", "project_template", ".setting", ["title", "clean"]),
        entry(9, "Pack.drfx", "project_template", ".drfx", ["lowerthird"]),
    ]
    (tmp_path / "library.json").write_text(json.dumps({"root": str(tmp_path), "items": items}))
    (tmp_path / "raw").mkdir()
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=f=200:d=5",
            "-f",
            "wav",
            str(tmp_path / "raw" / "Song.mp3"),
        ],
        check=True,
    )  # a real audio file under the library's name
    return library.load(tmp_path)


# --- connector -----------------------------------------------------------------
class Mod:
    def __init__(self, app):
        self.app = app

    def scriptapp(self, name):
        if isinstance(self.app, Exception):
            raise self.app
        return self.app


@pytest.fixture
def installed(monkeypatch):
    monkeypatch.setattr(connector, "installed", lambda env=None: True)
    monkeypatch.setattr(connector, "load_module", lambda env=None, importer=None: Mod(importer))


def go(app, running=True):
    return connector.connect({}, importer=app, is_running=lambda: running)


def test_connect_errors_are_distinct(installed, monkeypatch):
    with pytest.raises(connector.ResolveNotRunning, match="Open DaVinci Resolve"):
        go(None, running=False)
    with pytest.raises(connector.ScriptingDisabled, match="External scripting"):
        go(None)
    with pytest.raises(connector.ScriptingDisabled):
        go(OSError("refused"))
    with pytest.raises(connector.ResolveNotStudio, match="Studio"):
        go(FakeResolve(None, product="DaVinci Resolve"))
    s = go(FakeResolve(None))
    assert s.product == "DaVinci Resolve Studio" and s.version == "21.2.0.1"
    monkeypatch.setattr(connector, "installed", lambda env=None: False)
    with pytest.raises(connector.ResolveNotInstalled, match="Install DaVinci"):
        go(None)


def test_default_env_uses_standard_macos_paths():
    env = connector.default_env({})
    assert env["RESOLVE_SCRIPT_API"].endswith("Developer/Scripting")
    assert env["RESOLVE_SCRIPT_LIB"].endswith("Libraries/Fusion/fusionscript.so")
    assert connector.SCRIPT_MODULES in env["PYTHONPATH"]
    keep = connector.default_env({"RESOLVE_SCRIPT_LIB": "/custom"})
    assert keep["RESOLVE_SCRIPT_LIB"] == "/custom"


def test_status_line(installed):
    assert connector.status({}, importer=FakeResolve(None), is_running=lambda: True) == (
        True,
        "DaVinci Resolve Studio 21.2.0.1",
    )
    ok, line = connector.status({}, importer=None, is_running=lambda: False)
    assert not ok and line.startswith("ResolveNotRunning")


# --- library / plan_edit -------------------------------------------------------
def test_library_picks_by_tag_never_unlicensed(lib):
    assert library.pick(lib, "music", ["bed"])["name"] == "Song.mp3"
    assert library.pick(lib, "lut", ["cold"])["name"] == "Cold.cube"
    assert library.pick(lib, "lut", ["nonexistent"]) is None
    assert library.pick(lib, "title", ["clean"])["ext"] == ".setting"
    assert {e["name"] for e in library.pool(lib, "transition")} == {"burn1.mov", "leak.mov"}
    assert "Covers.mp3" not in {e["name"] for e in library.pool(lib, "music")}
    assert "film-burn" in library.vocabulary(lib)["transition"]


def test_plan_edit_check_rejects_unknown_tags_and_styles(lib):
    assert (
        planedit.check({"lut": {"tags": ["warm"]}, "transition": {"style": "overlay", "tags": ["film-burn"]}}, lib)
        == []
    )
    p = planedit.check({"lut": {"tags": ["sepia"]}, "transition": {"style": "wipe"}, "texture": {"opacity": 3}}, lib)
    assert any("lut: unknown tags ['sepia']" in x for x in p)
    assert any("transition.style" in x for x in p)
    assert any("opacity" in x for x in p)


def test_plan_edit_resolves_tags_to_assets_without_fixed_paths(lib):
    req = {
        "lut": {"tags": ["warm"]},
        "transition": {"style": "overlay", "tags": ["film-burn"], "every": "chapter"},
        "title": {"tags": ["clean"], "seconds": 3},
        "texture": {"tags": ["grain"], "opacity": 0.1},
        "music": {"tags": ["ambient"]},
        "reason": "quiet essay",
    }
    plan = planedit.resolve(req, lib, "seed")
    assert plan["look"]["path"].endswith("raw/Warm.cube")
    assert [c["path"].split("/")[-1] for c in plan["transition"]["clips"]] == ["burn1.mov"]
    assert plan["title"]["path"].endswith("Clean Title.setting") and plan["texture"]["path"].endswith("grain.mp4")
    assert plan["music"].endswith("Song.mp3")
    assert plan["decisions"]["request"]["reason"] == "quiet essay"
    miss = planedit.resolve({"lut": {"tags": ["warm"]}, "texture": {"tags": ["glitch"]}}, lib)
    assert miss["texture"] is None and any("no usable overlay" in n for n in miss["decisions"]["notes"])


def test_default_plan_comes_from_the_formats_asset_tags(lib):
    fmt = {"assets": {"lut": ["cinematic"], "overlay": ["grain"], "transition": ["film-burn"], "music": ["bed"]}}
    plan = planedit.resolve(planedit.default(fmt), lib)
    assert plan["look"]["tags"] == ["cinematic", "warm"] and plan["transition"]["style"] == "overlay"
    none = planedit.resolve(planedit.default({}), lib)
    assert none["look"] is None and none["transition"]["style"] == "cut" and none["music"] is None


# --- EDL -----------------------------------------------------------------------
def segs_for(durs=((("intro", 4), ("chapter", 3), ("beat", 8), ("beat", 8), ("chapter", 3), ("beat", 8)))):
    out, t = [], 0.0
    for i, (k, d) in enumerate(durs):
        out.append({"kind": k, "seconds": float(d), "start": t, "motion": "zoom_in", "chapter": 1 if i > 0 else None})
        t += d
    return out


def plan_for(lib, **over):
    req = {
        "lut": {"tags": ["warm"]},
        "transition": {"style": "overlay", "tags": ["film-burn"], "every": "chapter"},
        "title": {"tags": ["clean"]},
        "texture": {"tags": ["grain"]},
        "music": {"tags": ["ambient"]},
    }
    req.update(over)
    return planedit.resolve(req, lib)


def build(lib, tmp_path, **kw):
    return edlmod.build(
        {"title": "The Moment"},
        segs_for(),
        plan_for(lib, **kw),
        silent="/w/silent.mp4",
        voice="/w/voice.wav",
        music="/w/bed.wav",
        music_seconds=10.0,
        out_dir=tmp_path,
    )


def test_edl_has_contiguous_picture_overlays_titles_and_looped_music(lib, tmp_path):
    e = build(lib, tmp_path)
    assert e.seconds == 34 and [c.rec_in for c in e.clips] == [0, 4, 7, 15, 23, 26]
    assert (e.width, e.height, e.fps) == (1920, 1080, 24) and e.look.lut.endswith("Warm.cube")
    tr = [o for o in e.overlays if o.role == "transition"]
    assert (
        len(tr) == 2
        and tr[0].rec_in == pytest.approx(4 - 0.5)
        and tr[1].rec_in == pytest.approx(23 - 0.5)
        and tr[0].seconds == 1.0
    )
    assert [o.role for o in e.overlays][-1] == "texture" and e.overlays[-1].seconds == 34
    assert e.titles[0].rec_in == 4 and e.titles[0].text == "The Moment"  # right after the quote card
    music = [a for a in e.audio if a.role == "music"]
    assert [round(a.rec_in) for a in music] == [0, 10, 20, 30] and music[-1].src_out == 4
    assert sum(a.src_out - a.src_in for a in music) == 34
    assert [m.name for m in e.markers if m.color == "Yellow"] == ["chapter 1 card", "chapter 1 card"]


def test_edl_roundtrip_and_validation(lib, tmp_path):
    e = build(lib, tmp_path)
    again = edlmod.Edl.load(e.save(tmp_path / "edl.json"))
    assert again.to_dict() == e.to_dict()
    again.clips[2].rec_in += 1
    with pytest.raises(edlmod.EdlError, match="starts at"):
        again.validate()
    bad = edlmod.Edl.load(tmp_path / "edl.json")
    bad.overlays[0].mode = "multiply"
    with pytest.raises(edlmod.EdlError, match="blend"):
        bad.validate()
    bad = edlmod.Edl.load(tmp_path / "edl.json")
    bad.titles[0].rec_in = 33
    with pytest.raises(edlmod.EdlError, match="outside"):
        bad.validate()
    with pytest.raises(edlmod.EdlError):
        edlmod.Edl("x").validate()


def test_cut_style_and_no_music_make_a_minimal_edl(lib, tmp_path):
    e = edlmod.build(
        {"title": "T"},
        segs_for(),
        plan_for(lib, transition={"style": "cut"}, texture={}, title={"enabled": False}),
        silent="/s.mp4",
        voice=None,
        music=None,
        music_seconds=None,
        out_dir=tmp_path,
    )
    assert e.overlays == [] and e.titles == [] and e.audio == []


# --- executor ------------------------------------------------------------------
def test_executor_builds_timeline_and_renders(lib, tmp_path):
    e = build(lib, tmp_path)
    tl = Timeline()
    proj = Project(tl, frames={"grain.mp4": 144, "burn1.mov": 24})
    video, notes = executor.execute(FakeResolve(proj), e, log=lambda *_: None, sleep=lambda s: None)
    assert proj.settings["timelineResolutionWidth"] == "1920" and proj.settings["timelineFrameRate"] == "24"
    v1 = [(r, it) for r, it in tl.placed if r["mediaType"] == 1 and r["trackIndex"] == 1]
    assert len(v1) == 6 and v1[0][0]["recordFrame"] == 86400 and v1[1][0]["startFrame"] == 96  # 4 s * 24
    assert v1[2][0]["endFrame"] == (15 * 24) - 1 and all(it.lut == (1, e.look.lut) for _, it in v1)
    ov = [(r, it) for r, it in tl.placed if r["trackIndex"] == 2 and r["mediaType"] == 1]
    assert ov and all(it.props["CompositeMode"] == executor.COMPOSITE["screen"] for _, it in ov)
    assert any(it.props["Opacity"] == 60.0 for _, it in ov)  # transition overlay
    texture = [r for r, _ in ov if r["endFrame"] == 143]
    assert len(texture) == 5 and texture[1]["recordFrame"] == 86400 + 144  # 34 s of 6 s grain, looped
    assert tl.tracks == {"video": 2, "audio": 2}
    audio = [r for r, _ in tl.placed if r["mediaType"] == 2]
    assert {r["trackIndex"] for r in audio} == {1, 2}
    assert tl.titles and tl.titles[0][0] == "01:00:04:00" and tl.titles[0][2].comp_text == "The Moment"
    assert tl.titles[0][2].comp_path.endswith("Clean Title.setting")
    assert [m[2] for m in tl.markers].count("start") == 1
    assert proj.fc == ("mp4", "H.264") and proj.render_settings["ExportAudio"] is False
    assert proj.render_settings["FormatWidth"] == 1920 and proj.render_settings["FrameRate"] == 24
    assert video == tmp_path / "resolve_picture.mp4" and video.exists() and (tmp_path / "The Moment.drp").exists()


def test_executor_h265_and_project_name_collisions(lib, tmp_path):
    e = build(lib, tmp_path)
    e.render.codec = "h265"
    proj = Project(Timeline(), frames={"grain.mp4": 144, "burn1.mov": 24})
    res = FakeResolve(proj, taken=2)
    executor.execute(res, e, log=lambda *_: None, sleep=lambda s: None)
    assert res.pm.created == ["The Moment", "The Moment 2", "The Moment 3"] and proj.fc[1] == "H.265"


def test_executor_reports_resolve_refusals(lib, tmp_path):
    e = build(lib, tmp_path)

    class Short(Pool):
        def AppendToTimeline(self, rows):
            return []

    proj = Project(Timeline(), frames={"grain.mp4": 144, "burn1.mov": 24})
    proj.pool = Short(proj.tl, {})
    with pytest.raises(executor.ExecError, match="placed 0 of 6"):
        executor.execute(FakeResolve(proj), e, log=lambda *_: None)

    class Fail(Project):
        def GetRenderJobStatus(self, job):
            return {"JobStatus": "Failed", "Error": "disk full"}

    proj = Fail(Timeline(), frames={"grain.mp4": 144, "burn1.mov": 24})
    with pytest.raises(executor.ExecError, match="Failed: disk full"):
        executor.execute(FakeResolve(proj), e, log=lambda *_: None, sleep=lambda s: None)


def test_timecode():
    assert executor.tc(86400 + 96, 24) == "01:00:04:00" and executor.tc(25, 24) == "00:00:01:01"


# --- finisher and the pipeline hook ---------------------------------------------
def make_work(tmp_path, seconds=3):
    work = tmp_path / "w"
    work.mkdir()
    for name, src in (("silent.mp4", f"color=c=0x203040:s=320x180:r=24:d={seconds}"),):
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", src, "-pix_fmt", "yuv420p", str(work / name)],
            check=True,
        )
    return work


def test_unavailable_resolve_keeps_ffmpeg_finisher_and_says_so(tmp_path):
    logs = []

    def down(*a, **k):
        raise connector.ResolveNotRunning("DaVinci Resolve is not running.")

    silent = tmp_path / "silent.mp4"
    out, music = finisher.picture_or_fallback(
        tmp_path, {}, {}, [], silent, None, "bed.wav", logs.append, picture_fn=down
    )
    assert out == silent and music == "bed.wav"
    assert any("Resolve unavailable (ResolveNotRunning" in l for l in logs) and any(
        "keeping the ffmpeg finisher" in l for l in logs
    )


def test_picture_runs_plan_and_hands_back_resolve_output(lib, tmp_path):
    work = make_work(tmp_path)
    segs = [{"kind": "beat", "seconds": 3.0, "start": 0.0, "motion": "still", "narration": "x"}]
    seen = {}

    def fake_execute(resolve, e, log=print, sleep=None):
        seen["edl"] = e
        return tmp_path / "graded.mp4", ["a note"]

    sess = connector.Session(object(), "DaVinci Resolve Studio", "21.2")
    sb = {"title": "T", "edit": {"lut": {"tags": ["cold"]}, "music": {"tags": ["ambient"]}, "reason": "r"}}
    logs = []
    video, music = finisher.picture(
        work,
        {"name": "short_reflection"},
        sb,
        segs,
        work / "silent.mp4",
        None,
        None,
        lib=lib,
        session=sess,
        log=logs.append,
        execute=fake_execute,
    )
    assert video == tmp_path / "graded.mp4" and music.endswith("Song.mp3")
    assert seen["edl"].look.lut.endswith("Cold.cube") and (work / "resolve" / "edl.json").exists()
    assert (work / "resolve" / "music_bed.wav").exists()
    run = json.loads((work / "resolve" / "run.json").read_text())
    assert run["notes"] == ["a note"] and "CompositeMode enum values" in run["unverified"]
    assert any("a note" in l for l in logs)


def test_cli_status_when_resolve_is_down(monkeypatch, capsys):
    from video_studio.animation import cli

    monkeypatch.setattr(connector, "status", lambda: (False, "ResolveNotRunning: DaVinci Resolve is not running."))
    assert cli.main(["resolve", "status"]) == 1
    assert "not ready: ResolveNotRunning" in capsys.readouterr().out


# --- director tool ---------------------------------------------------------------
def test_director_offers_and_validates_plan_edit(lib, tmp_path, monkeypatch):
    monkeypatch.setenv("AU_ASSETS", lib["root"])
    monkeypatch.setattr(openrouter, "generate_image", fake_image)
    monkeypatch.setenv("AU_IMAGE_PROVIDER", "openai")  # fakes the legacy OpenRouter image call
    beat = {"narration": "Hello there.", "image": "beat_01", "motion": "zoom_in"}
    good = {"lut": {"tags": ["warm"]}, "transition": {"style": "cut"}, "reason": "calm"}
    monkeypatch.setattr(
        openrouter,
        "chat",
        scripted_chat(
            [
                [
                    (
                        "generate_images",
                        {"images": [{"name": "key_art", "prompt": "p"}, {"name": "beat_01", "prompt": "p"}]},
                    )
                ],
                [("plan_edit", {"lut": {"tags": ["sepia"]}, "reason": "x"})],  # unknown tag: rejected
                [("plan_edit", good)],
                [("submit_storyboard", {"title": "T", "thumbnail_text": "A B", "beats": [beat]})],
            ]
        ),
    )
    logs = []
    fmt = formats.size(formats.load("short_reflection"))
    d = Director(fmt, tmp_path, 5, log=logs.append, plan_edit=True)
    assert "plan_edit" in [t["function"]["name"] for t in d.tools()] and "EDIT PLAN" in d.system_prompt()
    sb = d.run("topic")
    assert sb["edit"] == good and any("rejected" in str(l) for l in logs)
    plain = Director(fmt, tmp_path, 5)
    assert (
        "plan_edit" not in [t["function"]["name"] for t in plain.tools()] and "EDIT PLAN" not in plain.system_prompt()
    )


# --- whole pipeline, offline ----------------------------------------------------
def produced_folder(tmp_path, monkeypatch):
    from tests.animation.conftest import fake_tts
    from video_studio.animation import cli, media

    monkeypatch.setattr(media, "tts", fake_tts(1.2))
    fmt = formats.size(formats.load("short_reflection"), 1)
    fmt["audio"]["sentence_pause_s"] = 0.3
    fmt["intro_card"]["enabled"] = False
    (tmp_path / "images").mkdir()
    img = tmp_path / "images" / "a.png"
    Image.new("RGB", (640, 360), (40, 60, 90)).save(img)
    beats = [{"narration": f"Beat number {i} is short.", "image": str(img), "motion": "zoom_in"} for i in range(3)]
    sb = {
        "title": "Quiet",
        "thumbnail_text": "A B",
        "description": "d",
        "beats": beats,
        "key_art": str(img),
        "format": fmt["name"],
    }
    (tmp_path / "storyboard.json").write_text(json.dumps(sb))
    return fmt, cli.produce(tmp_path, fmt, "preview", "say", None)


def test_produce_with_resolve_down_still_delivers_via_ffmpeg(tmp_path, monkeypatch, capsys):
    from video_studio.animation import cli, media

    monkeypatch.setattr(connector, "installed", lambda env=None: False)
    monkeypatch.setenv("AU_ASSETS", str(tmp_path / "no-library"))
    fmt, _ = produced_folder(tmp_path, monkeypatch)
    final = cli.produce(tmp_path, fmt, "preview", "say", None, finisher="resolve")
    out = capsys.readouterr().out
    assert "Resolve unavailable (ResolveNotInstalled" in out and "keeping the ffmpeg finisher" in out
    assert final.exists() and media.duration(final) > 3


def test_produce_with_resolve_uses_its_picture_and_music_choice(tmp_path, monkeypatch):
    from video_studio.animation import cli

    fmt, _ = produced_folder(tmp_path, monkeypatch)
    seen = {}

    def fake_picture(work, fmt, sb, segs, silent, voice, music, log=print):
        seen.update(silent=silent, n=len(segs), voice=voice)
        return silent, music

    monkeypatch.setattr(finisher, "picture", fake_picture)
    cli.produce(tmp_path, fmt, "preview", "say", None, finisher="resolve")
    assert seen["silent"] == tmp_path / "silent.mp4" and seen["n"] == 3 and seen["voice"] == tmp_path / "voice.wav"


def test_au_finish_reuses_the_folder_without_reanimating(tmp_path, monkeypatch):
    from video_studio.animation import cli, render

    fmt, first = produced_folder(tmp_path, monkeypatch)
    first.unlink()
    monkeypatch.setattr(render, "preview", lambda *a, **k: pytest.fail("re-animated"))
    monkeypatch.setattr(connector, "installed", lambda env=None: False)
    monkeypatch.setenv("AU_ASSETS", str(tmp_path / "no-library"))
    assert cli.main(["finish", str(tmp_path), "--with", "resolve"]) == 0
    assert (tmp_path / "quiet.mp4").exists() and (tmp_path / "youtube.json").exists()
    assert cli.main(["finish", str(tmp_path / "missing"), "--with", "resolve"]) == 1


# --- pack inventory and install ---------------------------------------------------
@pytest.fixture
def packdir(tmp_path):
    root = tmp_path / "pack"
    files = {
        "LUTS/Warm.cube": "a",
        "LUTS/Cold.cube": "bb",
        "TRANSITIONS/burn.mov": "c" * 10,
        "OVERLAYS/grain.mp4": "d" * 20,
        "MOTION TEMPLATES/Clean Title.setting": "t",
        "DAVINCI RESOLVE/Pack.drfx": "p",
        "FONTS/x.ttf": "f",
        "SFX/whoosh.wav": "w",
        "BG_MUSIC/bed.mp3": "m",
        "Webshare 1 proxy.txt": "SECRET",
        "VIDMATION/.DS_Store": "x",
    }
    for rel, body in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(body)
    return root


def test_inventory_counts_by_type_and_skips_credentials(packdir):
    from video_studio.animation.resolve import pack

    inv = pack.inventory(packdir)
    assert inv["LUTs"]["files"] == 2 and inv["Transitions"]["files"] == 1 and inv["Overlays"]["files"] == 1
    assert inv["Resolve .drfx"]["files"] == 1 and inv["Fusion .setting / .comp"]["files"] == 1
    assert inv["Titles / templates"]["files"] == 2 and inv["SFX"]["files"] == 1 and inv["Music"]["files"] == 1
    assert (
        "Other" not in inv
        and "SECRET" not in pack.markdown(packdir)
        and "proxy" not in pack.markdown(packdir).lower().replace("inventory", "")
    )
    assert "| LUTs | 2 | 3 B |" in pack.markdown(packdir)


def test_install_copies_never_overwrites_and_uninstall_undoes(packdir, tmp_path, monkeypatch):
    from video_studio.animation.resolve import pack

    sup = tmp_path / "Resolve"
    monkeypatch.setattr(pack, "LUT_DIR", sup / "LUT/AnimationUnlimited")
    monkeypatch.setattr(pack, "TEMPLATES", sup / "Fusion/Templates")
    man = sup / "m.json"
    quiet = lambda *_: None
    dry = pack.install(packdir, dry_run=True, manifest=man, log=quiet)
    assert len(dry["planned"]) == 4 and not sup.exists()
    r = pack.install(packdir, manifest=man, log=quiet)
    assert r["copied"] == 4 and (sup / "LUT/AnimationUnlimited/Warm.cube").read_text() == "a"
    assert (sup / "Fusion/Templates/Edit/Titles/AnimationUnlimited/Clean Title.setting").exists()
    assert (sup / "Fusion/Templates/Pack.drfx").exists() and not list(sup.rglob("*roxy*"))
    assert pack.install(packdir, manifest=man, log=quiet)["same"] == 4  # idempotent
    mine = sup / "LUT/AnimationUnlimited/Warm.cube"
    mine.write_text("edited by hand")  # a different file of that name
    r = pack.install(packdir, manifest=man, log=quiet)
    assert len(r["conflict"]) == 1 and mine.read_text() == "edited by hand"
    assert pack.uninstall(man, log=quiet) == 4 + 1 - 1 and mine.read_text() == "edited by hand"
    assert not (sup / "Fusion/Templates/Pack.drfx").exists()
