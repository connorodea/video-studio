"""Tests for the video template catalog (video_studio.templates, VS-04-002).

Exercises only the public API: TEMPLATES, Template, DEFAULT_TEMPLATE,
get_template(), and catalog().
"""

import json
import re

import pytest
from pydantic import ValidationError

from video_studio.templates import (
    DEFAULT_TEMPLATE,
    TEMPLATES,
    Template,
    catalog,
    get_template,
)
from video_studio.timeline import CaptionStyle

EXPECTED_IDS = ("bold", "minimal", "karaoke", "calm", "vintage-film", "vhs", "cinematic", "explainer")
ALLOWED_MOTIONS = frozenset({"zoom_in", "zoom_out", "none"})
SLUG_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")  # lowercase words joined by single hyphens


def test_registry_contains_exactly_the_specified_ids():
    assert isinstance(TEMPLATES, dict)
    assert set(TEMPLATES) == set(EXPECTED_IDS)
    for template_id, template in TEMPLATES.items():
        assert isinstance(template, Template)
        assert template.id == template_id
        assert SLUG_RE.fullmatch(template.id)


def test_default_template_is_bold():
    assert DEFAULT_TEMPLATE == "bold"
    assert DEFAULT_TEMPLATE in TEMPLATES
    assert get_template(DEFAULT_TEMPLATE) == TEMPLATES["bold"]


def test_get_template_returns_each_registered_template():
    for template_id, template in TEMPLATES.items():
        assert get_template(template_id) == template


def test_get_template_unknown_id_raises_keyerror_listing_valid_ids():
    with pytest.raises(KeyError) as excinfo:
        get_template("does-not-exist")
    message = str(excinfo.value)
    for template_id in EXPECTED_IDS:
        assert template_id in message


def test_every_template_revalidates_from_its_dump():
    for template in TEMPLATES.values():
        assert Template.model_validate(template.model_dump()) == template


def test_every_template_field_respects_the_specified_ranges():
    for template in TEMPLATES.values():
        assert 2 <= template.words_per_caption <= 6
        assert 130 <= template.tts_words_per_minute <= 200
        assert 300 <= template.tail_ms <= 1500
        assert 1 <= len(template.motion_pattern) <= 4
        assert set(template.motion_pattern) <= ALLOWED_MOTIONS
        assert isinstance(template.caption_style, CaptionStyle)
        style = template.caption_style
        assert 16 <= style.font_size <= 200
        assert 0 <= style.stroke_width <= 20
        assert 0.2 < style.max_width_ratio <= 1.0
        assert 0.0 <= style.y_ratio <= 1.0


def test_templates_are_pairwise_distinct_and_sensible():
    templates = list(TEMPLATES.values())
    assert len({t.name for t in templates}) == len(templates)
    assert len({t.description for t in templates}) == len(templates)
    styles = {json.dumps(t.caption_style.model_dump(), sort_keys=True) for t in templates}
    assert len(styles) == len(templates)
    for template in templates:
        assert template.name.strip()
        assert template.description.strip()


def test_bold_uses_the_default_caption_style():
    bold = TEMPLATES["bold"]
    style = bold.caption_style
    assert style == CaptionStyle()
    assert style.text_color == "#FFFFFF"
    assert style.stroke_color == "#000000"
    assert style.box_color == "#000000A0"
    assert style.y_ratio == 0.72
    assert bold.words_per_caption == 4
    assert bold.tts_words_per_minute == 165


def test_minimal_is_small_unboxed_with_thin_stroke():
    template = TEMPLATES["minimal"]
    style = template.caption_style
    assert style.font_size < 68  # smaller than the 68 default
    assert style.box_color is None
    assert 0 < style.stroke_width < 6  # thin relative to the 6 default
    assert style.y_ratio == 0.82
    assert template.words_per_caption == 5
    assert template.tts_words_per_minute == 160
    pattern = template.motion_pattern
    assert "none" in pattern
    # "mostly none": at least half of the cycled motions are static.
    assert pattern.count("none") >= len(pattern) - pattern.count("none")


def test_karaoke_is_large_yellow_heavy_stroke_and_centred():
    template = TEMPLATES["karaoke"]
    style = template.caption_style
    assert style.font_size > 68
    assert style.text_color == "#FFE600"
    assert style.stroke_color == "#000000"
    assert style.stroke_width > 6  # thick relative to the 6 default
    assert style.box_color is None
    assert style.y_ratio == 0.5
    assert template.words_per_caption == 2
    assert template.tts_words_per_minute == 170


def test_calm_is_soft_offwhite_translucent_with_alternating_zoom():
    template = TEMPLATES["calm"]
    style = template.caption_style
    assert style.text_color == "#F5F5F0"
    assert style.box_color == "#00000066"
    assert style.y_ratio == 0.78
    assert template.words_per_caption == 5
    assert template.tts_words_per_minute == 145
    pattern = template.motion_pattern
    assert "none" not in pattern
    assert {"zoom_in", "zoom_out"} <= set(pattern)
    # alternating: no two consecutive scenes share the same motion
    assert all(a != b for a, b in zip(pattern, pattern[1:], strict=False))


def test_explainer_has_six_structured_headings_and_plans_text_cards():
    from video_studio.pipeline import plan_timeline
    from video_studio.providers.offline import DeterministicScriptProvider
    from video_studio.templates import EXPLAINER_HEADINGS

    template = TEMPLATES["explainer"]
    assert EXPLAINER_HEADINGS == ("Hook", "Step 1", "Step 2", "Step 3", "Recap", "Call to action")
    assert template.headings == EXPLAINER_HEADINGS
    assert template.voice == "bf_emma"
    assert TEMPLATES["bold"].headings == ()

    script = DeterministicScriptProvider().generate("how bees make honey")
    assert len(script.sentences) == len(EXPLAINER_HEADINGS) == 6
    media = [
        {
            "path": f"media/scene_{i:02d}.png",
            "kind": "image",
            "sha256": "0" * 64,
            "provenance": {"source": "test", "license": "generated"},
        }
        for i in range(len(script.sentences))
    ]
    spans = [(i * 2500, 2300) for i in range(len(script.sentences))]
    tl = plan_timeline(script, media, "audio/narration.wav", "0" * 64, spans, template=template)
    cards = [c for c in tl.cards() if c.role == "text"]
    visuals = tl.visuals()
    assert [c.heading for c in cards] == list(EXPLAINER_HEADINGS)
    assert [(c.start_ms, c.duration_ms) for c in cards] == [(v.start_ms, v.duration_ms) for v in visuals]

    plain_tl = plan_timeline(script, media, "audio/narration.wav", "0" * 64, spans, template=TEMPLATES["bold"])
    assert [c for c in plain_tl.cards() if c.role == "text"] == []


def _assert_plain_one_sentence(message: str) -> None:
    forbidden = ("job", "render", "tenant", "api key", "template", "pipeline")
    lower = message.lower()
    for word in forbidden:
        assert word not in lower, f"jargon {word!r} in user-facing error: {message!r}"
    # Exactly one plain sentence ending with a period.
    sentences = [s for s in re.split(r"[.!?]+", message.strip()) if s.strip()]
    assert len(sentences) == 1, f"expected one sentence, got {len(sentences)}: {message!r}"


def test_explainer_plan_timeline_with_4_6_and_8_sentence_scripts():
    from video_studio.pipeline import plan_timeline
    from video_studio.providers.base import ProviderError, Script
    from video_studio.templates import EXPLAINER_HEADINGS

    template = TEMPLATES["explainer"]

    def make_inputs(n: int):
        s = Script(title="How bees make honey", sentences=[f"Sentence {i + 1} about honey." for i in range(n)])
        media = [
            {
                "path": f"media/scene_{i:02d}.png",
                "kind": "image",
                "sha256": "0" * 64,
                "provenance": {"source": "test", "license": "generated"},
            }
            for i in range(n)
        ]
        spans = [(i * 2500, 2300) for i in range(n)]
        return s, media, spans

    # 4-sentence script: refused with one plain sentence, never silently drops Recap / Call to action.
    s4, m4, sp4 = make_inputs(4)
    with pytest.raises(ProviderError) as exc4:
        plan_timeline(s4, m4, "audio/narration.wav", "0" * 64, sp4, template=template)
    assert exc4.value.retryable is False
    _assert_plain_one_sentence(str(exc4.value))

    # 6-sentence script: 1-to-1 match, Call to action on the last part.
    s6, m6, sp6 = make_inputs(6)
    tl6 = plan_timeline(s6, m6, "audio/narration.wav", "0" * 64, sp6, template=template)
    cards6 = [c for c in tl6.cards() if c.role == "text"]
    assert [c.heading for c in cards6] == list(EXPLAINER_HEADINGS)
    assert cards6[-1].heading == "Call to action"
    assert cards6[-1].start_ms == sp6[-1][0]
    assert cards6[-1].start_ms + cards6[-1].duration_ms == tl6.duration_ms

    # 8-sentence script: fixed into 6 contiguous parts; Call to action lands on the last part.
    s8, m8, sp8 = make_inputs(8)
    tl8 = plan_timeline(s8, m8, "audio/narration.wav", "0" * 64, sp8, template=template)
    cards8 = [c for c in tl8.cards() if c.role == "text"]
    assert [c.heading for c in cards8] == list(EXPLAINER_HEADINGS)
    assert cards8[0].start_ms == 0
    for prev, nxt in zip(cards8, cards8[1:], strict=False):
        assert prev.duration_ms > 0
        assert prev.start_ms + prev.duration_ms == nxt.start_ms
    assert cards8[-1].heading == "Call to action"
    assert cards8[-1].start_ms == sp8[-1][0]
    assert cards8[-1].start_ms + cards8[-1].duration_ms == tl8.duration_ms


def test_explainer_default_pipeline_asks_for_headings_and_handles_4_6_and_8_sentences(tmp_path, monkeypatch):
    import wave

    from video_studio import pipeline
    from video_studio.config import Settings
    from video_studio.pipeline import Providers, run_pipeline
    from video_studio.providers.base import MediaResult, ProviderError, Script
    from video_studio.templates import EXPLAINER_HEADINGS
    from video_studio.timeline import Provenance, Timeline

    class TinyMedia:
        name = "tiny-media"

        def fetch(self, query, index, out_dir, width, height):
            out_dir.mkdir(parents=True, exist_ok=True)
            p = out_dir / f"s_{index:02d}.png"
            p.write_bytes(b"png")
            return MediaResult(path=p, kind="image", provenance=Provenance(source="test", license="generated"))

    class TinyTTS:
        name = "tiny-tts"

        def synthesize(self, text, out_path):
            out_path.parent.mkdir(parents=True, exist_ok=True)
            with wave.open(str(out_path), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(24000)
                wf.writeframes(b"\x00\x00" * 24000)
            return out_path

    monkeypatch.setattr(pipeline, "render", lambda tl, job_dir, work_dir, out, **_kw: out.write_bytes(b"mp4"))
    monkeypatch.setattr(
        pipeline,
        "verify_output",
        lambda out, tl: {"duration_ms": tl.duration_ms, "width": tl.width, "height": tl.height, "size_bytes": 3},
    )

    seen_headings: list[tuple[str, ...]] = []

    class FixedCountScript:
        name = "fixed"

        def __init__(self, count: int) -> None:
            self.count = count

        def generate(self, topic: str, style: str | None = None, headings: tuple[str, ...] = ()) -> Script:
            seen_headings.append(tuple(headings))
            return Script(
                title="How bees make honey",
                sentences=[f"Part {i + 1} of the lesson on bees." for i in range(self.count)],
                search_terms=["bees", "honeycomb"],
            )

    template = TEMPLATES["explainer"]

    # 4 sentences: refused before media/narration with one plain sentence.
    job4 = tmp_path / "job4"
    with pytest.raises(ProviderError) as exc4:
        run_pipeline(
            "How bees make honey",
            job4,
            Providers(FixedCountScript(4), TinyMedia(), TinyTTS()),
            Settings(),
            template=template,
        )
    assert exc4.value.retryable is False
    _assert_plain_one_sentence(str(exc4.value))
    assert not (job4 / "media").exists()
    assert seen_headings[-1] == EXPLAINER_HEADINGS

    # 6 sentences: all 6 headings in order, Call to action on the last scene.
    job6 = tmp_path / "job6"
    run_pipeline(
        "How bees make honey",
        job6,
        Providers(FixedCountScript(6), TinyMedia(), TinyTTS()),
        Settings(),
        template=template,
    )
    tl6 = Timeline.model_validate_json((job6 / "timeline.json").read_text())
    cards6 = [c for c in tl6.cards() if c.role == "text"]
    assert [c.heading for c in cards6] == list(EXPLAINER_HEADINGS)
    assert len(tl6.visuals()) == 6
    assert cards6[-1].heading == "Call to action"
    assert cards6[-1].start_ms + cards6[-1].duration_ms == tl6.duration_ms

    # 8 sentences: grouped into 6 scenes, Call to action lands on the last sentence's scene up to duration_ms.
    job8 = tmp_path / "job8"
    run_pipeline(
        "How bees make honey",
        job8,
        Providers(FixedCountScript(8), TinyMedia(), TinyTTS()),
        Settings(),
        template=template,
    )
    tl8 = Timeline.model_validate_json((job8 / "timeline.json").read_text())
    cards8 = [c for c in tl8.cards() if c.role == "text"]
    spans8 = json.loads((job8 / "narration.json").read_text())["spans"]
    assert len(spans8) == 8
    assert len(tl8.visuals()) == 6
    assert [c.heading for c in cards8] == list(EXPLAINER_HEADINGS)
    assert cards8[-1].heading == "Call to action"
    assert cards8[-1].start_ms == spans8[-1][0]
    assert cards8[-1].start_ms + cards8[-1].duration_ms == tl8.duration_ms

    # max_duration_ms cutting below 6 sentences refuses cleanly instead of dropping headings.
    job_short_cap = tmp_path / "job_short_cap"
    with pytest.raises(ProviderError) as exc_cap:
        run_pipeline(
            "How bees make honey",
            job_short_cap,
            Providers(FixedCountScript(6), TinyMedia(), TinyTTS()),
            Settings(),
            template=template,
            max_duration_ms=4000,
        )
    assert exc_cap.value.retryable is False
    _assert_plain_one_sentence(str(exc_cap.value))


def _bold_kwargs():
    return TEMPLATES["bold"].model_dump()


@pytest.mark.parametrize(
    "overrides",
    [
        {"words_per_caption": 1},
        {"words_per_caption": 7},
        {"tts_words_per_minute": 129},
        {"tts_words_per_minute": 201},
        {"tail_ms": 299},
        {"tail_ms": 1501},
        {"motion_pattern": []},
        {"motion_pattern": ["zoom_in"] * 5},
        {"motion_pattern": ["pan_left"]},
    ],
)
def test_template_rejects_out_of_spec_values(overrides):
    with pytest.raises(ValidationError):
        Template(**{**_bold_kwargs(), **overrides})


def test_templates_are_frozen():
    assert Template.model_config.get("frozen") is True
    for template in TEMPLATES.values():
        with pytest.raises((ValidationError, TypeError)):  # pydantic v2 raises a frozen ValidationError
            template.name = "mutation must fail"
        assert template.name != "mutation must fail"


def test_catalog_is_ordered_with_bold_first_and_complete():
    entries = catalog()
    assert isinstance(entries, list)
    assert entries
    assert entries[0]["id"] == DEFAULT_TEMPLATE == "bold"
    ids = [entry["id"] for entry in entries]
    assert set(ids) == set(TEMPLATES)
    assert len(ids) == len(set(ids))


def test_catalog_entries_mirror_their_templates():
    for entry in catalog():
        template = TEMPLATES[entry["id"]]
        assert {"id", "name", "description", "caption_style"} <= set(entry)
        assert entry["name"] == template.name
        assert entry["description"] == template.description
        assert isinstance(entry["caption_style"], dict)
        assert entry["caption_style"] == template.caption_style.model_dump()


def test_catalog_round_trips_through_json():
    entries = catalog()
    # fails if any value is not a JSON-native type
    assert json.loads(json.dumps(entries)) == entries
