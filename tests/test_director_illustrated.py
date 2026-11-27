"""Illustrated jobs go from a scripted outline to a landscape timeline and playable MP4."""

import json
import shutil

import pytest
from defusedxml import ElementTree as ET
from PIL import Image, ImageColor

from tests import director_fixtures as fx
from video_studio.audio import wav_duration_ms
from video_studio.director import assemble, runner
from video_studio.director.models import FinalQA
from video_studio.director.runner import run_director
from video_studio.illustrate import provider
from video_studio.metadata import write_bundle
from video_studio.providers.offline import EspeakTTS
from video_studio.render import probe
from video_studio.templates import DOODLE_STYLE, get_template
from video_studio.timeline import Timeline

needs_narration = pytest.mark.skipif(
    not all(shutil.which(tool) for tool in ("espeak-ng", "ffmpeg", "ffprobe")), reason="needs espeak-ng and ffmpeg"
)


def _replies():
    replies = [r for r in fx.scripted() if not r["step"].startswith(("shots", "vision:"))]
    by_step = {r["step"]: r["reply"] for r in replies}
    by_step["brief"]["length_s"] = 21
    chapters = ["Arms That Think", "", "Signals & Suckers", ""]
    by_step["outline"]["beats"] = [
        {
            "id": f"b{i + 1}",
            "role": role,
            "purpose": purpose,
            "duration_s": duration,
            "start_s": 0,
            "chapter_title": chapter,
        }
        for i, (role, purpose, duration, chapter) in enumerate(
            zip(
                ("hook", "point", "turn", "close"),
                ("the thinking arm", "suckers and sensing", "signals inside the arm", "independent exploration"),
                (3, 6, 6, 6),
                chapters,
                strict=True,
            )
        )
    ]
    lines = [
        ("b1", fx.LINES[0][1]),
        ("b2", "Why does each octopus arm need a brain?"),
        ("b2", "Its soft suckers can taste and feel things in the water."),
        ("b3", "However, those signals travel through the arm before the rest of the octopus moves."),
        ("b4", "Each arm can explore a crack while the octopus searches somewhere else."),
    ]
    by_step["script"]["lines"] = [{"beat": beat, "text": text} for beat, text in lines]
    by_step["verify:facts"]["lines"] = [{"index": i, "verdict": "ok", "reason": ""} for i in range(len(lines))]
    return replies


def _run(tmp_path, *, until=None):
    deps, chat = fx.deps(_replies())
    deps.tts = lambda _voice, speed: EspeakTTS(words_per_minute=round(172 * speed))
    settings = fx.settings(tmp_path, metadata_llm="off", tts_provider="espeak", director_align="off")
    job = tmp_path / "job"
    summary = run_director(
        "How octopus arms work",
        job,
        deps,
        settings,
        template=get_template("illustrated-explainer"),
        max_duration_ms=25_000,
        config=fx.config(),
        until=until,
    )
    assert not any(step.startswith(("shots", "scene:", "vision:")) for step in chat.calls)
    return job, settings, summary


def _assert_timeline(job):
    timeline = Timeline.model_validate_json((job / "timeline.json").read_text())
    assert (timeline.width, timeline.height) == (1920, 1080)
    visuals = timeline.visuals()
    assert [clip.motion for clip in visuals] == ["push_in", "pull_out", "parallax", "push_in"]
    assert len(timeline.captions()) >= 8
    assert not timeline.cards()
    assert {asset.provenance.source for asset in timeline.assets if asset.kind == "image"} == {"doodle-kit"}
    narration = json.loads((job / "director" / "11_voice.json").read_text())
    assert narration["engine"] == "espeak"
    assert [clip.start_ms for clip in visuals] == [narration["lines"][i]["start_ms"] for i in (0, 1, 3, 4)]
    assert visuals[-1].start_ms + visuals[-1].duration_ms == timeline.duration_ms
    return timeline


@needs_narration
def test_director_builds_four_illustrated_beats_with_offline_providers(tmp_path, monkeypatch):
    svgs = []

    def fake_raster(svg, path, *, width, height, timeout_s):
        svgs.append(ET.fromstring(svg))
        color = ImageColor.getrgb(svgs[-1][1].attrib["fill"])
        Image.new("RGB", (width, height), color).save(path)

    def fake_render(timeline, asset_root, work_dir, out_path, **kwargs):
        out_path.write_bytes(b"mp4")

    monkeypatch.setattr(provider, "rasterize_svg", fake_raster)
    monkeypatch.setattr(assemble, "render", fake_render)
    monkeypatch.setattr(assemble, "verify_output", lambda *_args: {})
    label, model, _, gate = runner.STAGES["final_qa"]
    monkeypatch.setitem(runner.STAGES, "final_qa", (label, model, lambda *_args: FinalQA(media={}), gate))
    job, _, summary = _run(tmp_path, until="assembly")
    assert summary["failed"] is None
    assert [svg[1].attrib["fill"] for svg in svgs] == list(DOODLE_STYLE.backgrounds[:4])
    ns = {"svg": "http://www.w3.org/2000/svg"}
    assert svgs[2].find("svg:g/svg:text", ns).text == "Signals & Suckers"
    assert any(use.attrib["href"] == "#prop-brain" for use in svgs[1].findall("svg:g//svg:use", ns))
    _assert_timeline(job)


@needs_narration
@pytest.mark.render
def test_director_renders_real_offline_illustrated_mp4(tmp_path, chromium):
    job, settings, summary = _run(tmp_path)
    timeline = _assert_timeline(job)
    output = job / "output.mp4"
    info = probe(output)
    video, audio = info["streams"]
    assert (video["width"], video["height"], video["codec_name"], video["pix_fmt"]) == (1920, 1080, "h264", "yuv420p")
    assert audio["codec_type"] == "audio" and audio["codec_name"] == "aac"
    narration_ms = wav_duration_ms(job / "audio" / "narration.wav")
    assert 17_000 <= narration_ms <= 24_000
    assert abs(round(float(info["format"]["duration"]) * 1000) - narration_ms) <= 150
    assert summary["captions"] == len(timeline.captions())
    assert "Octopus arms can think" in (job / "captions.srt").read_text()
    write_bundle(job, settings)
    assert json.loads((job / "metadata.json").read_text())["chapters"] == [
        {"start_ms": 0, "title": "Arms That Think"},
        {"start_ms": timeline.visuals()[2].start_ms, "title": "Signals & Suckers"},
    ]
