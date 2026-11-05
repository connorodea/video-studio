"""The production spec: schema, templates, conversion, pipeline, director. Nothing here calls a paid API."""

import json
import types
from pathlib import Path

import jsonschema
import pytest
from pydantic import ValidationError

from tests.animation.conftest import fake_image, fake_tts, scripted_chat
from video_studio.animation import cli, formats, media, openrouter
from video_studio.animation.spec import convert, models, pipeline, schema, templates
from video_studio.animation.spec.templates import SpecError

ROOT = Path(__file__).resolve().parents[2] / "services" / "animation"
EXAMPLES = sorted((ROOT / "examples").glob("*.episode.json"))
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "formats"


def example(name="short_reflection"):
    return templates.resolve(ROOT / "examples" / f"{name}.episode.json")


def bad(doc, text):
    with pytest.raises(SpecError) as e:
        templates.validate(doc)
    assert text in str(e.value), str(e.value)


# --- schema ------------------------------------------------------------------------------------------
def test_schema_file_is_current_and_is_a_valid_2020_12_schema():
    on_disk = json.loads((ROOT / "schemas" / "production.schema.json").read_text())
    assert on_disk == schema.production_schema(), "run `au spec schema --write`"
    assert on_disk["$schema"].endswith("2020-12/schema")
    jsonschema.Draft202012Validator.check_schema(on_disk)


@pytest.mark.parametrize("path", EXAMPLES, ids=lambda p: p.name)
def test_examples_pass_both_the_json_schema_and_the_models(path):
    doc = templates.resolve(path)
    jsonschema.Draft202012Validator(schema.production_schema()).validate(doc)
    assert isinstance(templates.validate(doc), models.Production)


def test_json_schema_and_models_agree_on_bad_documents():
    s = jsonschema.Draft202012Validator(schema.production_schema())
    for mutate in (
        lambda d: d.update(spec_version="2.0"),
        lambda d: d.update(surprise=1),
        lambda d: d["voice"].update(target_lufs=3),
        lambda d: d["captions"].update(color="white"),
        lambda d: d.update(beats=[]),
    ):
        doc = example()
        mutate(doc)
        assert not s.is_valid(doc)
        with pytest.raises(SpecError):
            templates.validate(doc)


def test_validation_messages_name_the_field():
    doc = example()
    doc["beats"][1]["camera"] = "spin"
    bad(doc, "beats.1.camera")
    doc = example()
    doc["beats"][0]["image"] = {}
    bad(doc, "an image needs a `prompt` or a `path`")
    doc = example()
    del doc["project"]["title"]
    bad(doc, "project.title")


def test_cross_field_rules():
    doc = example()
    doc["style"]["motions"] = ["still"]
    bad(doc, "is not in style.motions")
    doc = example()
    doc["beats"][1]["id"] = "beat_001"
    bad(doc, "beat ids must be unique")
    doc = example()
    doc["beats"][0]["chapter"] = 1
    bad(doc, "only for format.structure 'chapters'")
    doc = example("long_listicle")
    doc["chapters"].pop()
    bad(doc, "format.chapter_plan.count is 2 but chapters has 1")
    doc = example("long_listicle")
    doc["beats"][0]["chapter"] = 9
    bad(doc, "chapter must be 0..3")
    doc = example()
    doc["render"] = {"targets": [{"aspect": "9:16"}]}
    bad(doc, "is not 9:16")


def test_intro_quote_must_be_real_and_attributed_or_null():
    doc = example("long_listicle")
    doc["intro_card"]["quote"]["author"] = "Unknown"
    bad(doc, "named author")
    doc = example("long_listicle")
    doc["intro_card"]["quote"]["text"] = " ".join(["word"] * 40)
    bad(doc, "25 or fewer")
    doc = example("long_listicle")
    doc["intro_card"]["quote"] = None
    assert templates.validate(doc).intro_card.quote is None


def test_beat_seconds_is_auto_or_a_positive_number():
    doc = example()
    assert templates.validate(doc).beats[0].seconds == "auto" and templates.validate(doc).beats[2].seconds == 14
    doc["beats"][0]["seconds"] = 0
    bad(doc, "beats.0.seconds")


# --- templates ---------------------------------------------------------------------------------------
def test_presets_became_templates_and_the_formats_loader_still_returns_the_old_dicts():
    for name in ("short_reflection", "long_listicle"):
        assert formats.load(name) == json.loads((FIXTURES / f"{name}.json").read_text())
    assert formats.load(str(FIXTURES / "long_listicle.json"))["name"] == "long_listicle"  # legacy file still loads
    with pytest.raises(RuntimeError, match="unknown format 'nope'. Available: .*long_listicle"):
        formats.load("nope")


def test_extends_chain_format_to_template_to_episode(tmp_path):
    (tmp_path / "mine.template.json").write_text(
        json.dumps(
            {"extends": "short_reflection_vertical", "voice": {"voice": "onyx"}, "format": {"seconds_per_image": 8}}
        )
    )
    ep = tmp_path / "ep.json"
    ep.write_text(json.dumps({"extends": "mine.template.json", "project": {"title": "T"}}))
    doc = templates.resolve(ep)
    assert doc["voice"]["voice"] == "onyx" and doc["format"]["seconds_per_image"] == 8  # episode > template
    assert doc["format"]["target_minutes"] == 1.0 and doc["voice"]["instructions"].startswith(
        "Male narrator"
    )  # vertical > format
    assert doc["render"]["targets"][0]["aspect"] == "9:16" and doc["captions"]["words_max"] == 6
    assert doc["captions"]["words_min"] == 3  # objects merge, key by key
    assert "extends" not in doc and "variables" not in doc


def test_lists_and_null_replace_instead_of_merging():
    doc = templates.deep_merge({"a": [1, 2], "b": {"c": 1}, "d": 5}, {"a": [9], "b": {"c": None}, "d": None})
    assert doc == {"a": [9], "b": {"c": None}, "d": None}


def test_variables_default_override_and_type(tmp_path):
    doc = templates.resolve("short_reflection_vertical", {"minutes": "2.5", "voice": "sage"})
    assert doc["format"]["target_minutes"] == 2.5 and doc["voice"]["voice"] == "sage"  # "{{minutes}}" -> number
    doc = templates.resolve("short_reflection_vertical")
    assert doc["format"]["target_minutes"] == 1 and doc["voice"]["voice"] == "ash"
    t = tmp_path / "t.template.json"
    t.write_text(
        json.dumps(
            {
                "variables": {"n": {"type": "integer"}, "label": {"default": "x"}},
                "format": {"name": "{{label}}-{{n}}"},
                "chapters": [{"title": "{{label}}"}],
            }
        )
    )
    assert templates.resolve(t, {"n": "3"})["format"]["name"] == "x-3"


def test_variable_errors_are_all_reported_together(tmp_path):
    t = tmp_path / "t.template.json"
    t.write_text(
        json.dumps({"variables": {"a": {"type": "integer"}, "b": {"description": "needed"}}, "x": "{{ghost}}"})
    )
    with pytest.raises(SpecError) as e:
        templates.resolve(t, {"a": "many", "zzz": 1})
    msg = str(e.value)
    assert "variable 'a' must be integer, got 'many'" in msg and "variable 'b' is required (needed)" in msg
    assert "unknown variable 'zzz'" in msg
    with pytest.raises(SpecError, match="x: undefined variable 'ghost'"):
        templates.resolve(t, {"a": "1", "b": "y"})


def test_extends_cycles_and_unknown_templates_fail_clearly(tmp_path):
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    a.write_text(json.dumps({"extends": "b.json"}))
    b.write_text(json.dumps({"extends": "a.json"}))
    with pytest.raises(SpecError, match="extends cycle"):
        templates.resolve(a)
    a.write_text(json.dumps({"extends": "nosuch"}))
    with pytest.raises(SpecError, match="unknown template 'nosuch'. Available: .*short_reflection"):
        templates.resolve(a)


def test_shipped_templates_validate_as_templates():
    for n in templates.names():
        templates.validate(templates.resolve(n), partial=True)
    with pytest.raises(SpecError, match="unknown section"):
        templates.validate({"nonsense": 1}, partial=True)


# --- conversion --------------------------------------------------------------------------------------
@pytest.mark.parametrize("name", ["short_reflection", "long_listicle"])
def test_format_to_doc_and_back_is_exact(name):
    fmt = json.loads((FIXTURES / f"{name}.json").read_text())
    assert convert.format_from_doc(convert.doc_from_format(fmt)) == fmt


def test_spec_to_pipeline_inputs():
    spec = templates.validate(example())
    fmt, sb = convert.spec_to_pipeline(spec)
    assert fmt == {**formats.load("short_reflection"), "intro_card": fmt["intro_card"], "thumbnail": fmt["thumbnail"]}
    assert sb["title"].startswith("The Moment You Stop") and sb["thumbnail_text"] == "STOP the REPLAY"
    assert [(b["motion"], b.get("recipe"), b.get("hold")) for b in sb["beats"]] == [
        ("zoom_out", "calm", None),
        ("pan_left", "breathe", None),
        ("drift_up", "drift", 14),
    ]
    assert "quote" not in sb and "chapters" not in sb
    _, lsb = convert.spec_to_pipeline(templates.validate(example("long_listicle")))
    assert lsb["quote"]["author"] == "Epictetus" and lsb["chapters"][0].startswith("You can sit")
    assert [b["chapter"] for b in lsb["beats"]] == [0, 1, 2, 3]


def test_storyboard_round_trip_through_the_spec(tmp_path):
    img = tmp_path / "a.png"
    fake_image("", img)
    sb = {
        "title": "T",
        "description": "d",
        "tags": ["x"],
        "thumbnail_text": "A B",
        "format": "short_reflection",
        "key_art": str(img),
        "image_generation": {"replicate/none": 2},
        "beats": [
            {"narration": "One.", "image": str(img), "motion": "zoom_in", "recipe": "calm"},
            {"narration": "Two.", "image": str(img), "motion": "still", "hold": 9},
        ],
    }
    spec = convert.storyboard_to_spec(sb, topic="topic", source="test")
    assert spec.provenance.image_generation == {"replicate/none": 2} and spec.project.topic == "topic"
    fmt, back = convert.spec_to_pipeline(spec)
    assert back["beats"] == sb["beats"] and back["key_art"] == sb["key_art"] and back["title"] == "T"
    assert fmt["name"] == "short_reflection"


def test_old_storyboards_migrate(tmp_path):
    """A storyboard from before the spec: no `format`, a motion the format does not list, chapters, a bad quote."""
    img = tmp_path / "i.png"
    fake_image("", img)
    old = {
        "title": "Old",
        "thumbnail_text": "X",
        "key_art": str(img),
        "chapters": ["First", "Second"],
        "quote": {"text": "Words", "author": "Unknown"},
        "beats": [
            {"narration": "Hook.", "image": str(img), "motion": "zoom_in", "chapter": 0},
            {"narration": "A.", "image": str(img), "motion": "none", "chapter": 1},
            {"narration": "B.", "image": str(img), "motion": "none", "chapter": 2},
            {"narration": "End.", "image": str(img), "motion": "none", "chapter": 3},
        ],
    }
    spec = convert.storyboard_to_spec(old, formats.load("long_listicle"), source="migrated")
    assert spec.format.chapter_plan.count == 2 and [c.title for c in spec.chapters] == ["First", "Second"]
    assert "zoom_in" in spec.style.motions  # a move the storyboard used is allowed
    assert spec.intro_card.quote is None  # the unattributed quote is dropped, not kept
    assert spec.provenance.source == "migrated"
    flat = {
        "title": "Flat",
        "thumbnail_text": "X",
        "beats": [{"narration": "N.", "image": str(img), "motion": "still"}],
    }
    assert convert.storyboard_to_spec(flat, formats.load("short_reflection")).format.structure == "single"
    out = tmp_path / "spec.json"
    assert (
        cli.main(["spec", "migrate", str(tmp_path / "sb.json"), "-o", str(out)]) == 1
    )  # no such file: error, not a crash
    (tmp_path / "sb.json").write_text(json.dumps(flat))
    assert cli.main(["spec", "migrate", str(tmp_path / "sb.json"), "--format", "short_reflection", "-o", str(out)]) == 0
    assert templates.validate(json.loads(out.read_text())).project.title == "Flat"


# --- pipeline ----------------------------------------------------------------------------------------
def test_spec_render_runs_the_pipeline_offline(tmp_path, monkeypatch):
    from video_studio.animation import providers

    made = []
    monkeypatch.setattr(
        providers, "generate_image", lambda p, out, refs=(): made.append((p, list(refs))) or fake_image(p, out)
    )
    monkeypatch.setattr(media, "tts", fake_tts(1.0))
    doc = example()
    doc["format"]["name"] = "t"
    doc["captions"]["enabled"] = False
    doc["voice"]["sentence_pause_s"] = 0.2
    spec = templates.validate(doc)
    final = pipeline.render(
        spec, tmp_path, backend="preview", tts="say", generate=True, max_images=4, log=lambda *_: None
    )
    assert final.exists() and len(made) == 4  # key art + 3 beats
    assert all("Style:" in p for p, _ in made[:1]) and made[1][1] == []  # FLUX: no reference, style in the prompt
    assert json.loads((tmp_path / "production.json").read_text())["spec_version"] == "1.0"
    sb = json.loads((tmp_path / "storyboard.json").read_text())
    assert all(Path(b["image"]).exists() for b in sb["beats"])
    assert abs(media.duration(final) - (1.2 + 1.2 + 14)) < 0.4  # beat 3 holds its 14 s, not just its voice


def test_spec_render_guards(tmp_path, monkeypatch):
    spec = templates.validate(example())
    with pytest.raises(SpecError, match="--max-images is 2"):
        pipeline.fill_images(spec, tmp_path, 2)
    vertical = templates.validate(
        {**example(), "render": {"targets": [{"aspect": "9:16", "width": 1080, "height": 1920, "fps": 24}]}}
    )
    with pytest.raises(SpecError, match="16:9 1920x1080 at 24 fps only"):
        pipeline.render(vertical, tmp_path)


# --- the director ------------------------------------------------------------------------------------
def test_director_tool_schema_comes_from_the_spec_model():
    from video_studio.animation import director

    params = director._submit_tool(True)["function"]["parameters"]
    assert set(params["properties"]) == set(models.DirectorSubmission.model_fields)
    beat = params["properties"]["beats"]["items"]
    assert beat["properties"]["motion"]["enum"] == list(models.mo.MOTIONS) and "$ref" not in json.dumps(params)
    assert "beats" not in director._submit_tool(False)["function"]["parameters"]["properties"]
    assert director.BEAT == schema.beat_schema()
    with pytest.raises(ValidationError):
        models.DirectorSubmission.model_validate(
            {"title": "T", "thumbnail_text": "x", "beats": [{"narration": "n", "image": "i", "motion": "spin"}]}
        )


def test_director_output_becomes_a_valid_spec_next_to_the_storyboard(tmp_path, monkeypatch):
    monkeypatch.setattr(openrouter, "generate_image", fake_image)
    monkeypatch.setenv("AU_IMAGE_PROVIDER", "openai")
    names = ["key_art", "beat_001", "beat_002"]
    beats = [
        {"narration": "You wait.", "image": "beat_001", "motion": "zoom_in", "seconds": 5},
        {"narration": "You stop.", "image": "beat_002", "motion": "still", "recipe": "calm"},
    ]
    monkeypatch.setattr(
        openrouter,
        "chat",
        scripted_chat(
            [
                [("generate_images", {"images": [{"name": n, "prompt": "p"} for n in names]})],
                [
                    ("submit_storyboard", {"title": "T", "thumbnail_text": "", "beats": beats})
                ],  # empty thumbnail text: rejected
                [("submit_storyboard", {"title": "T", "thumbnail_text": "A B", "tags": ["a"], "beats": beats})],
            ]
        ),
    )
    a = types.SimpleNamespace(out=str(tmp_path), max_images=5, script=None, finisher="ffmpeg")
    fmt = formats.size(formats.load("short_reflection"), 1)
    work = cli.plan(a, fmt, "A topic")
    spec = templates.validate(json.loads((work / "production.json").read_text()))
    assert [b.camera for b in spec.beats] == ["zoom_in", "still"] and spec.beats[0].seconds == 5
    assert spec.provenance.source == "director" and {m.role for m in spec.provenance.models} >= {"director", "image"}
    assert json.loads((work / "storyboard.json").read_text())["title"] == "T"


# --- CLI ---------------------------------------------------------------------------------------------
def test_cli_new_validate_and_errors(tmp_path, capsys):
    out = tmp_path / "ep.json"
    assert cli.main(["spec", "new", "--template", "long_listicle", "--var", "topic=Signs X", "-o", str(out)]) == 0
    doc = json.loads(out.read_text())
    assert doc["project"] == {"thumbnail": doc["project"]["thumbnail"], "topic": "Signs X", "title": "Signs X"}
    assert doc["beats"] == [] and doc["$schema"].endswith("production.schema.json")
    assert cli.main(["spec", "validate", str(out)]) == 1 and "beats" in capsys.readouterr().err
    assert cli.main(["spec", "validate", str(out), "--partial"]) == 0
    assert cli.main(["spec", "validate", str(ROOT / "examples" / "short_reflection.episode.json")]) == 0
    assert "ok: " in capsys.readouterr().out
    assert cli.main(["spec", "new", "--template", "nosuch"]) == 1
    assert cli.main(["spec", "validate", str(ROOT / "examples" / "short_reflection.episode.json"), "--var", "x=1"]) == 1
    assert cli.main(["spec", "export", str(out)]) == 1  # no format chosen
    assert cli.main(["spec", "templates"]) == 0 and "short_reflection_vertical" in capsys.readouterr().out
    assert cli.main(["spec", "schema"]) == 0 and '"$id"' in capsys.readouterr().out


def test_resolve_import_uses_the_media_pool(tmp_path):
    from video_studio.animation.spec import resolve_import

    calls = []
    pool = types.SimpleNamespace(ImportTimelineFromFile=lambda p, o: calls.append((p, o)) or object())
    proj = types.SimpleNamespace(GetMediaPool=lambda: pool)
    pm = types.SimpleNamespace(GetCurrentProject=lambda: proj)
    session = types.SimpleNamespace(resolve=types.SimpleNamespace(GetProjectManager=lambda: pm))
    resolve_import.import_timeline(tmp_path / "x.otio", "Title", session)
    assert calls == [(str(tmp_path / "x.otio"), {"timelineName": "Title", "importSourceClips": True})]
    pool.ImportTimelineFromFile = lambda p, o: None
    with pytest.raises(Exception, match="refused"):
        resolve_import.import_timeline(tmp_path / "x.otio", "Title", session)


# --- exports -----------------------------------------------------------------------------------------
@pytest.fixture
def rendered(tmp_path, monkeypatch):
    """A work folder that looks like a finished render of the 3-beat example: images, cards, voice files."""
    work = tmp_path / "work"
    (work / "audio").mkdir(parents=True)
    (work / "images").mkdir()
    doc = example()
    for i, b in enumerate(doc["beats"], 1):
        b["image"] = {"name": b["id"], "path": str(work / "images" / f"{b['id']}.png")}
        fake_image("", work / "images" / f"{b['id']}.png")
        fake_tts(1.0 + i / 10)("", work / "audio" / f"vo_{i:02}.wav", {})
    doc["format"]["name"] = "t"
    return templates.validate(doc), work


def test_otio_export_three_beats(rendered, tmp_path):
    import opentimelineio as otio

    from video_studio.animation.spec import export_otio, timing

    spec, work = rendered
    out = export_otio.export(spec, tmp_path / "e.otio", work)
    tl = otio.adapters.read_from_file(str(out))
    v1, a1 = tl.tracks[0], tl.tracks[1]
    assert [c.name for c in v1] == ["beat_001", "beat_002", "beat_003"] and len(a1) == 3
    segs = timing.segments(spec, work)
    assert all(s["measured"] for s in segs) and abs(segs[0]["voiced"] - 1.1) < 0.05
    fps = spec.render.targets[0].fps
    assert v1.duration().rate == fps and v1.duration().value == round(timing.total(segs) * fps)
    assert v1.duration() == a1.duration()
    assert [c.range_in_parent().start_time.value for c in v1][1:] == [round(s["start"] * fps) for s in segs[1:]]
    assert isinstance(v1[0].media_reference, otio.schema.ExternalReference)
    assert v1[2].metadata["au"]["camera"] == "drift_up" and v1[2].metadata["au"]["layers"] == "drift"
    assert tl.metadata["au"]["voice_measured"] is True and tl.metadata["au"]["spec_version"] == "1.0"
    assert v1[2].duration().value >= 14 * fps - 1  # the 14 s hold survives into the edit


def test_otio_export_without_a_render_estimates_timings_and_marks_media_missing(tmp_path):
    import opentimelineio as otio

    from video_studio.animation.spec import export_otio

    spec = templates.validate(example("long_listicle"))
    tl = export_otio.build(spec)
    names = [c.name for c in tl.tracks[0]]
    assert names[0] == "Quote card" and names[1] == "beat_001" and names[2].startswith("1. YOU CAN SIT")
    assert any(isinstance(c.media_reference, otio.schema.MissingReference) for c in tl.tracks[0])
    assert tl.metadata["au"]["voice_measured"] is False
    assert sum(len(c.markers) for c in tl.tracks[0]) == 3  # quote card + 2 chapter cards
    assert len(tl.tracks[0]) == 7 and len(tl.tracks[1]) == 7


def fcp(spec, work, tmp_path, **kw):
    import xml.etree.ElementTree as ET

    from video_studio.animation.spec import export_fcpxml

    out = export_fcpxml.export(spec, tmp_path / "e.fcpxml", work, **kw)
    return out, ET.parse(out).getroot()


def frames(value: str, fps: int) -> int:
    value = value.rstrip("s")
    n, _, d = value.partition("/")
    return round(int(n) * fps / int(d or 1))


def test_fcpxml_structure_three_beats(rendered, tmp_path):
    from video_studio.animation.spec import timing

    spec, work = rendered
    music = tmp_path / "bed.wav"
    fake_tts(30)("", music, {})
    out, root = fcp(spec, work, tmp_path, music=str(music))
    assert out.read_text().startswith('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>')
    assert root.tag == "fcpxml" and root.get("version") == "1.10"
    res = {e.get("id"): e for e in root.find("resources")}
    assert (
        res["r1"].tag == "format"
        and res["r1"].get("frameDuration") == "1/24s"
        and res["r1"].get("name") == "FFVideoFormat1080p24"
    )
    for ref in root.iter("asset-clip"):
        assert ref.get("ref") in res and res[ref.get("ref")].find("media-rep").get("src").startswith("file:///")
    seq = root.find("./library/event/project/sequence")
    spine = seq.find("spine")
    clips = list(spine)
    assert [c.tag for c in clips] == ["asset-clip"] * 3
    t = 0
    for c in clips:  # contiguous, frame-aligned
        assert frames(c.get("offset"), 24) == t
        t += frames(c.get("duration"), 24)
    assert frames(seq.get("duration"), 24) == t == round(timing.total(timing.segments(spec, work)) * 24)
    lanes = [(c.get("lane"), c.get("name")) for c in root.iter("asset-clip") if c.get("lane")]
    assert lanes == [("-1", "vo beat_001"), ("-2", "bed.wav"), ("-1", "vo beat_002"), ("-1", "vo beat_003")]
    assert "camera=drift_up layers=drift" in clips[2].find("note").text


def test_fcpxml_cards_chapter_markers_and_ntsc_rate(tmp_path):
    from video_studio.animation.spec import export_fcpxml

    spec = templates.validate(example("long_listicle"))
    _, root = fcp(spec, None, tmp_path)
    spine = root.find(".//spine")
    assert [c.tag for c in spine][:2] == ["gap", "asset-clip"] or spine[0].tag == "gap"  # no card image yet: a gap
    marks = [m.get("value") for m in root.iter("chapter-marker")]
    assert marks[0] == "Quote card" and marks[1].startswith("1. YOU CAN SIT") and len(marks) == 3
    assert export_fcpxml.frame_duration(23.976) == (1001, 24000) and export_fcpxml.t(48, (1001, 24000)) == "1001/500s"
    with pytest.raises(ValueError):
        export_fcpxml.frame_duration(24.5)


def test_fcpxml_validates_against_apples_dtd_when_it_is_available(rendered, tmp_path):
    import os

    dtd = os.environ.get("AU_FCPXML_DTD")
    if not dtd or not Path(dtd).exists():
        pytest.skip("set AU_FCPXML_DTD to Apple's FCPXMLv1_10.dtd to validate")
    from lxml import etree

    spec, work = rendered
    music = tmp_path / "bed.wav"
    fake_tts(30)("", music, {})
    out, _ = fcp(spec, work, tmp_path, music=str(music))
    parser = etree.XMLParser(dtd_validation=False)
    doc = etree.parse(str(out), parser)
    assert etree.DTD(dtd).validate(doc), etree.DTD(dtd).error_log


def test_cli_export_writes_both_formats(rendered, tmp_path, capsys):
    spec, work = rendered
    src = tmp_path / "ep.json"
    src.write_text(spec.model_dump_json(by_alias=True, exclude_none=True))
    assert cli.main(["spec", "export", str(src), "--otio", "--fcpxml", "--work", str(work)]) == 0
    assert (tmp_path / "ep.otio").exists() and (tmp_path / "ep.fcpxml").exists()
    assert "measured voice timings" in capsys.readouterr().out
