"""The style catalog (UPS-696): models, video types, reference clips and make-like prompts. No database needed."""

import json
import re
from pathlib import Path

import pytest

from video_studio import catalog
from video_studio.config import Settings
from video_studio.templates import TEMPLATES

# Words a first-time user should never meet in text the catalog produces.
JARGON = re.compile(r"\b(render\w*|job|tenant|pipeline|api key|preset|endpoint|wired)\b", re.IGNORECASE)


def _ref(ref_id, model, type_id, **extra):
    base = {
        "id": ref_id,
        "model": model,
        "type": type_id,
        "prompt": "a bee on a flower",
        "cost_usd": 0.05,
        "created_at": "2026-11-01T12:00:00Z",
        "url": "https://example.com/clip.mp4",
    }
    base.update(extra)
    return catalog.Reference.model_validate(base)


# ---------------------------------------------------------------- models


def test_wired_video_models_are_exactly_the_ones_the_providers_call():
    # Replicate and fal are the only AI-video providers; their model ids are the settings defaults.
    fields = Settings.model_fields
    wired_video = {m.id for m in catalog.MODELS if m.kind == "ai-video" and m.wired}
    assert wired_video == {fields["replicate_video_model"].default, fields["fal_video_model"].default}


def test_unwired_models_are_marked_not_wired():
    unwired = {m.id: m for m in catalog.MODELS if not m.wired}
    assert "animationunlimited" in unwired  # private generator, not bundled: cannot run here
    listed = {row["id"]: row for row in catalog.list_models()}
    assert listed["animationunlimited"]["wired"] is False
    assert listed["wan-video/wan-2.2-i2v-fast"]["wired"] is True


def test_model_entries_are_plain_and_complete():
    for model in catalog.list_models():
        assert set(model) == {"id", "name", "vendor", "kind", "wired", "strengths"}
        assert model["kind"] in ("ai-video", "engine")
        assert model["strengths"] and not JARGON.search(model["strengths"]), model["id"]


# ---------------------------------------------------------------- video types


def test_types_come_only_from_real_templates():
    assert catalog.TYPES, "the catalog needs at least one video type"
    for video_type in catalog.TYPES:
        assert video_type.templates, video_type.id
        assert set(video_type.templates) <= set(TEMPLATES), video_type.id


def test_a_type_built_on_a_missing_template_is_dropped_not_invented():
    specs = (
        ("ghost", "Ghost style", "Made from a template that does not exist.", ("no-such-template",)),
        ("plain", "Plain style", "Made from a real template.", ("bold",)),
    )
    kept = catalog.derive_types(specs, TEMPLATES)
    assert [t.id for t in kept] == ["plain"]


def test_type_names_and_descriptions_use_plain_words():
    for video_type in catalog.list_types():
        assert not JARGON.search(video_type["name"] + " " + video_type["description"]), video_type["id"]
        assert video_type["templates"], video_type["id"]
        assert video_type["default_template"] == video_type["templates"][0]


def test_type_templates_list_names_not_only_ids():
    shorts = catalog.type_detail("shorts", ())
    assert shorts["default_template"] == "karaoke"
    assert {"id": "karaoke", "name": "Karaoke"} in shorts["templates"]


def test_unknown_type_is_a_key_error_with_a_plain_message():
    with pytest.raises(KeyError, match="No style called 'nope'"):
        catalog.type_detail("nope", ())


# ---------------------------------------------------------------- reference clips


def test_references_are_empty_by_default_and_never_faked():
    assert catalog.load_references() == ()
    assert json.loads(catalog.REFERENCES_PATH.read_text()) == {"references": []}


def test_reference_needs_a_known_model_type_and_a_file_or_url(tmp_path):
    path = tmp_path / "refs.json"
    good = {
        "id": "r1",
        "model": "fal-ai/ltx-video",
        "type": "shorts",
        "prompt": "a bee",
        "cost_usd": 0.1,
        "created_at": "2026-11-01T12:00:00Z",
        "file": "clips/bee.mp4",
    }
    path.write_text(json.dumps({"references": [good]}))
    assert [r.id for r in catalog.load_references(path)] == ["r1"]

    for bad in (
        {**good, "model": "not-a-model"},
        {**good, "type": "not-a-type"},
        {**good, "file": None},
    ):
        path.write_text(json.dumps({"references": [bad]}))
        with pytest.raises(ValueError):
            catalog.load_references(path)


def test_more_like_this_is_clips_sharing_a_model_with_this_types_clips():
    wan, ltx = "wan-video/wan-2.2-i2v-fast", "fal-ai/ltx-video"
    refs = (
        _ref("a", wan, "shorts"),
        _ref("b", wan, "explainer"),
        _ref("c", ltx, "shorts"),
        _ref("d", ltx, "documentary"),
        _ref("e", ltx, "documentary"),
    )
    detail = catalog.type_detail("shorts", refs)
    assert [r["id"] for r in detail["references"]] == ["a", "c"]
    # "more like this": other clips made with the same models as this type's clips, never the ones already listed.
    assert {r["id"] for r in detail["more_like_this"]} == {"b", "d", "e"}


def test_type_with_no_clips_shows_empty_lists():
    detail = catalog.type_detail("faceless", ())
    assert detail["references"] == [] and detail["more_like_this"] == []


# ---------------------------------------------------------------- make-like prompts


def test_make_like_prompt_names_the_type_and_look_in_plain_words():
    out = catalog.make_like("shorts", topic="how bees make honey")
    assert out["type"] == "shorts" and out["template"] == "karaoke"
    assert "Short clip" in out["prompt"]
    assert "Karaoke" in out["prompt"]
    assert "how bees make honey" in out["prompt"]
    assert not JARGON.search(out["prompt"]), out["prompt"]


def test_make_like_without_a_topic_still_reads_as_a_sentence():
    out = catalog.make_like("explainer")
    assert "Explainer" in out["prompt"] and "your subject" in out["prompt"]
    assert not JARGON.search(out["prompt"])


def test_make_like_unknown_type_is_plain():
    with pytest.raises(KeyError, match="No style called"):
        catalog.make_like("nope")


# ---------------------------------------------------------------- reference video reverse-engineering


def _make_ref_video(path) -> "Path":
    """Small 6-second 9:16 reference MP4 with 3 distinct 2-second colour scenes and a sine audio track."""
    import shutil
    import subprocess

    if shutil.which("ffmpeg") is None:
        pytest.skip("needs ffmpeg")
    cmd = [
        "ffmpeg",
        "-y",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        "color=c=red:s=320x568:d=2:r=25",
        "-f",
        "lavfi",
        "-i",
        "color=c=blue:s=320x568:d=2:r=25",
        "-f",
        "lavfi",
        "-i",
        "color=c=green:s=320x568:d=2:r=25",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:duration=6",
        "-filter_complex",
        "[0:v][1:v][2:v]concat=n=3:v=1:a=0,format=yuv420p[v]",
        "-map",
        "[v]",
        "-map",
        "3:a",
        "-c:v",
        "libx264",
        "-c:a",
        "aac",
        "-shortest",
        str(path),
    ]
    subprocess.run(cmd, check=True, capture_output=True)
    return path


@pytest.fixture(scope="module")
def ref_video(tmp_path_factory):
    return _make_ref_video(tmp_path_factory.mktemp("ref") / "reference.mp4")


def test_extract_format_spec_from_generated_reference_video(ref_video):
    spec = catalog.extract_format_spec(ref_video)
    assert spec["duration_s"] == pytest.approx(6.0, abs=0.5)
    assert spec["duration_hhmmss"] == "00:00:06"
    assert spec["length"]["kind"] == "short"
    assert spec["length"]["aspect"] == "9:16"
    assert spec["shot_length"]["scene_count"] == 3
    assert spec["shot_length"]["scene_cuts"] == 2
    assert spec["shot_length"]["avg_s"] == pytest.approx(2.0, abs=0.4)
    assert spec["pacing"]["pace"] == "fast"
    assert 130 <= spec["pacing"]["wpm"] <= 200
    assert spec["pacing"]["cuts_per_minute"] > 0
    assert spec["hook_style"]["kind"] in ("question", "bold-claim", "story", "how-to")
    assert not JARGON.search(spec["hook_style"]["guidance"])
    assert spec["caption_style"]["words_per_caption"] in range(2, 7)
    assert spec["caption_style"]["template"] in TEMPLATES
    assert spec["structure"]["scene_count"] == 3
    assert [s["role"] for s in spec["structure"]["sections"]] == ["hook", "body", "close"]
    assert spec["visual_palette"] and all("hex" in p and "share" in p for p in spec["visual_palette"])
    assert spec["type"] in {t.id for t in catalog.TYPES}
    assert spec["template"] in TEMPLATES


def test_extract_format_spec_from_url_uses_downloader(ref_video):
    import shutil

    def fake_downloader(url, dst_dir):
        dst = dst_dir / "downloaded.mp4"
        shutil.copyfile(ref_video, dst)
        return dst

    url = "https://www.youtube.com/watch?v=_q15g2fEWOs"
    spec = catalog.extract_format_spec(url, downloader=fake_downloader)
    assert spec["video_id"] == "_q15g2fEWOs"
    assert spec["source_url"] == url
    assert spec["shot_length"]["scene_count"] == 3


def test_make_like_from_reference_never_copies_words_footage_or_audio_and_renders_mp4(ref_video, tmp_path):
    import shutil

    if shutil.which("espeak-ng") is None:
        pytest.skip("needs espeak-ng")
    secret_transcript = [
        {"start": 0.0, "duration": 2.0, "text": "Why does zephyr_secret_hook happen?"},
        {"start": 2.0, "duration": 2.0, "text": "Because quasar_secret_body explains it."},
        {"start": 4.5, "duration": 1.5, "text": "Remember nebula_secret_close forever."},
    ]
    spec = catalog.extract_format_spec(ref_video, transcript=secret_transcript)
    spec_blob = json.dumps(spec)
    for forbidden in ("zephyr_secret_hook", "quasar_secret_body", "nebula_secret_close"):
        assert forbidden not in spec_blob

    out_dir = tmp_path / "new_video"
    out = catalog.make_like(from_ref=spec, topic="how bees make honey", out_dir=out_dir)
    assert out["type"] in {t.id for t in catalog.TYPES}
    assert out["template"] in TEMPLATES
    assert "how bees make honey" in out["prompt"]
    assert not JARGON.search(out["prompt"]), out["prompt"]
    for forbidden in ("zephyr_secret_hook", "quasar_secret_body", "nebula_secret_close"):
        assert forbidden not in out["prompt"]

    mp4 = out_dir / "output.mp4"
    assert mp4.is_file() and out["video_path"] == str(mp4)
    summary = out["summary"]
    assert (summary["width"], summary["height"]) == (1080, 1920)
    assert summary["video_codec"] == "h264"
    assert summary["audio_codec"] == "aac"
    assert summary["captions"] > 0
    assert summary["duration_ms"] > 1000
    assert summary["sha256"] != catalog._sha256_file(ref_video)
    srt_text = (out_dir / "captions.srt").read_text()
    for forbidden in ("zephyr_secret_hook", "quasar_secret_body", "nebula_secret_close"):
        assert forbidden not in srt_text
    tl = json.loads((out_dir / "timeline.json").read_text())
    for asset in tl["assets"]:
        assert asset["provenance"]["source"] in ("procedural", "tts")


def test_ported_analysis_helpers_cohort_benchmarks_and_storyboard(ref_video, tmp_path):
    from PIL import Image

    assert catalog.quantize_color((100, 130, 200), step=32) == (96, 128, 192)
    red = tmp_path / "red.png"
    Image.new("RGB", (64, 36), (255, 0, 0)).save(red)
    pal = catalog.dominant_palette([red], k=3)
    assert pal[0]["hex"] == "#e00000" and pal[0]["share"] == 1.0

    transcript = [
        {"start": 0.0, "duration": 2.0, "text": "one two"},
        {"start": 5.0, "duration": 2.0, "text": "three four"},
    ]
    cad = catalog.compute_cadence(transcript)
    assert cad["long_pauses"] == 1 and cad["p90_gap_s"] == 3.0
    beats = catalog.detect_chapter_beats(transcript, [4.8], min_gap=2.0)
    assert len(beats) == 1 and beats[0]["near_scene_cut"] is True
    assert catalog.hhmmss(65) == "00:01:05"
    assert catalog.extract_video_id("https://youtu.be/dQw4w9WgXcQ") == "dQw4w9WgXcQ"

    # Cohort aggregation & prompt block
    m1 = catalog.video_metrics(
        {"video_id": "v1", "title": "First — Topic", "duration_seconds": 60, "transcript": transcript * 10}
    )
    m2 = catalog.video_metrics(
        {"video_id": "v2", "title": "Second — Topic", "duration_seconds": 62, "transcript": transcript * 10}
    )
    assert m1 is not None and m2 is not None
    cohort = catalog.build_cohort([m1, m2])
    assert cohort["cohort_size"] == 2
    assert cohort["wpm"]["strictness"] == "strict"
    assert cohort["title_convention"]["separator"] == "—"
    block = catalog.cohort_prompt_block(cohort)
    assert "narration pace" in block and "aim for" in block

    # Age-matched benchmarks
    cohort_vids = [
        {"video_id": f"c{i}", "age_days": 2.0, "views_per_day": r} for i, r in enumerate((100.0, 200.0, 300.0))
    ]
    ours = [{"video_id": "ours", "title": "Our Clip", "age_days": 2.0, "views_per_day": 400.0}]
    base = catalog.cohort_baseline(cohort_vids)
    assert base["0-3d"]["median"] == 200.0 and base["0-3d"]["reliable"] is True
    rows = catalog.compare_benchmarks(ours, cohort_vids)
    assert rows[0]["vs_cohort"] == pytest.approx(2.0) and rows[0]["percentile"] == 100.0
    summary = catalog.summarize_benchmarks(rows, base, slug="chan", cohort_size=3)
    assert summary["median_vs_cohort"] == pytest.approx(2.0)

    # Storyboard PDF from reference video
    frames, scenes = catalog.build_frame_timeline(ref_video, 6.0, 2.0, 0.25, tmp_path / "frames")
    assert frames and scenes
    pdf_path = tmp_path / "storyboard.pdf"
    spec = catalog.extract_format_spec(ref_video)
    catalog.build_storyboard_pdf(spec, frames, pdf_path)
    assert pdf_path.is_file() and pdf_path.read_bytes().startswith(b"%PDF-")


def test_extract_format_spec_invalid_inputs_are_one_plain_sentence(tmp_path):
    bad = tmp_path / "notes.txt"
    bad.write_text("not a video", encoding="utf-8")
    for source in (tmp_path / "missing.mp4", bad, "ftp://example.com/clip.mp4"):
        with pytest.raises(catalog.ReferenceSpecError) as exc:
            catalog.extract_format_spec(source)
        msg = str(exc.value)
        assert "\n" not in msg and msg.endswith(".")
        assert not JARGON.search(msg), msg
