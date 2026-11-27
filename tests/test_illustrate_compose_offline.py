"""Procedural scenes use the same safe SVG kit and character lock as other doodle media."""

import pytest
from defusedxml import ElementTree as ET

from video_studio.illustrate.build import _doodle_kit
from video_studio.illustrate.character import CharacterSheet, default_sheet, lock_episode
from video_studio.illustrate.compose_offline import SceneBeat, compose_offline
from video_studio.illustrate.sanitize import sanitize_fragment
from video_studio.templates import DOODLE_STYLE

CUES = (
    "Why does this happen?",
    "However, it changes over time.",
    "In 1970, the researcher counted 12 examples.",
    "The brain can think.",
    "Look in the mirror.",
    "Love and the heart.",
    "A new idea.",
    "Consider 8 examples.",
    "An ordinary scene.",
    "The clock keeps time over the years.",
)


def test_fifty_scenes_are_deterministic_sanitized_and_episode_locked():
    sheet = default_sheet()
    suffixes = ("", " Keep watching.", " Look closely.", " The picture changes.", " The story continues.")
    texts = [cue + suffix for suffix in suffixes for cue in CUES]
    beats = [SceneBeat(text, i, "A New Chapter" if i in (4, 23) else "") for i, text in enumerate(texts)]
    scenes = {str(b.index): compose_offline(b, sheet) for b in beats}
    assert scenes == {str(b.index): compose_offline(b, sheet) for b in beats}
    safe = {k: sanitize_fragment(v, kit=_doodle_kit()[1]) for k, v in scenes.items()}
    assert lock_episode(safe, sheet).passed
    backgrounds = [ET.fromstring(f"<svg>{fragment}</svg>")[0].attrib["fill"] for fragment in safe.values()]
    assert set(backgrounds) == set(DOODLE_STYLE.backgrounds)
    assert all(a != b for a, b in zip(backgrounds, backgrounds[1:], strict=False))
    assert sum("scale(2.6)" in fragment for fragment in scenes.values()) == 11


@pytest.mark.parametrize(
    ("cue", "elements"),
    [
        (CUES[0], ["#head-curious", "#body-shrug", "#prop-question"]),
        (CUES[1], ["#head-thinking", "#body-think", "#prop-clock"]),
        (CUES[2], [">1970</text>"]),
        (CUES[3], ["#prop-brain"]),
        (CUES[4], ["#prop-mirror"]),
        (CUES[5], ["#prop-heart"]),
        (CUES[6], ["#prop-bulb"]),
        (CUES[7], [">8</text>"]),
        (CUES[8], ["#head-neutral", "#body-present"]),
    ],
)
def test_cue_selects_expression_pose_props_and_stamp(cue, elements):
    fragment = compose_offline(SceneBeat(cue, 0), default_sheet())
    assert all(element in fragment for element in elements)


def test_chapter_start_is_a_plain_hand_lettered_card_with_escaped_text():
    beat = SceneBeat("Would this brain think in 1970?", 3, "Time & <Memory>\x00")
    fragment = compose_offline(beat, default_sheet())
    card = ET.fromstring(f"<svg>{sanitize_fragment(fragment, kit=_doodle_kit()[1])}</svg>")
    assert [node.tag for node in card.iter()] == ["svg", "rect", "g", "text"]
    text = card.find(".//text")
    assert text.text == "Time & <Memory>"
    assert text.attrib["font-family"] == DOODLE_STYLE.font_family


def test_sheet_with_limited_components_and_custom_stroke_still_locks():
    sheet = CharacterSheet.model_validate(
        {
            **default_sheet().model_dump(),
            "heads": ("head-sad",),
            "bodies": ("body-stand",),
            "props": (),
            "shirt_fills": ("#9fbf9a",),
            "stroke": "#000000",
            "stroke_width": {"min": 9, "max": 9.5},
        }
    )
    scenes = {str(i): compose_offline(SceneBeat("What about the brain?", i), sheet) for i in range(4)}
    assert lock_episode(scenes, sheet).passed
    assert all("#head-sad" in scene and "#prop-" not in scene for scene in scenes.values())


def test_section_title_with_url_like_text_passes_the_sanitizer():
    fragment = compose_offline(SceneBeat("Opening", 0, "HTTPS: & url(example)"), default_sheet())
    assert "HTTPS：" in sanitize_fragment(fragment, kit=_doodle_kit()[1])
