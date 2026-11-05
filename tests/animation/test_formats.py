import pytest

from video_studio.animation import formats
from video_studio.animation import motion as mo

REQUIRED = [
    "name",
    "structure",
    "target_minutes",
    "words_per_minute",
    "seconds_per_image",
    "director_prompt",
    "style_bible",
    "motions",
    "captions",
    "tts_voice",
    "tts_instructions",
    "audio",
    "thumbnail",
    "particles",
    "intro_card",
]


def test_default_format_is_short_reflection():
    assert formats.DEFAULT == "short_reflection"
    assert formats.load()["name"] == "short_reflection"


@pytest.mark.parametrize("name", ["short_reflection", "long_listicle"])
def test_presets_have_every_key_and_known_motions(name):
    f = formats.load(name)
    assert [k for k in REQUIRED if k not in f] == []
    assert set(f["motions"]) <= set(mo.MOTIONS)


def test_contemplative_ink_is_gone():
    with pytest.raises(RuntimeError):
        formats.load("contemplative_ink")


def test_short_matches_measured_v1():
    f = formats.load("short_reflection")
    assert f["tts_voice"] == "ash" and f["audio"]["target_lufs"] == -16
    assert f["captions"]["case"] == "sentence" and (f["captions"]["words_min"], f["captions"]["words_max"]) == (3, 9)
    assert f["captions"]["y_pct"] == 55 and f["intro_card"]["seconds"] == 10 and f["chapters"] is None
    assert f["seconds_per_image"] == 12  # Connor, 2026-11-05: faster than v1's measured 42 s so short cuts stay lively


def test_long_matches_measured_v2():
    f = formats.load("long_listicle")
    assert f["tts_voice"] == "onyx" and f["audio"]["target_lufs"] == -20
    assert f["captions"]["case"] == "upper" and f["captions"]["y_pct"] == 50 and f["motions"] == ["none"]
    assert f["chapters"]["card_seconds"] == 7.5 and f["seconds_per_image"] == 11


def test_director_prompt_text_lives_in_the_format():
    s, l = formats.load("short_reflection"), formats.load("long_listicle")
    assert "FORMAT short_reflection" in s["director_prompt"] and "FORMAT long_listicle" not in s["director_prompt"]
    assert "FORMAT long_listicle" in l["director_prompt"] and "DON'T SKIP" in l["director_prompt"]
    for f in (s, l):
        assert "HARD RULES" in f["director_prompt"] and "Never promise health" in f["director_prompt"]


def test_size_short_override_minutes():
    f = formats.size(formats.load("short_reflection"), minutes=2)
    assert f["target_minutes"] == 2 and f["words"] == round(2 * 138)


def test_size_long_n_is_a_parameter():
    f = formats.size(formats.load("long_listicle"), chapters=14)
    assert f["chapters"]["count"] == 14
    assert f["words"] == 260 + 14 * 1300 + 250  # the v2 length, about 2 h 23 min
    assert 140 < f["target_minutes"] < 145
    p = formats.director_prompt(f)
    assert "N = 14" in p and "about 1300 words" in p and "{chapter_words}" not in p


def test_size_long_minutes_scales_every_part():
    f = formats.size(formats.load("long_listicle"), chapters=3, minutes=10)
    assert abs(f["target_minutes"] - 10) < 0.2
    assert f["chapters"]["chapter_words"] < 1300


def test_director_system_prompt_uses_the_format_brief(tmp_path):
    from video_studio.animation.director import Director

    for name, marker in (("short_reflection", "FORMAT short_reflection"), ("long_listicle", "DON'T SKIP")):
        d = Director(formats.size(formats.load(name)), tmp_path, 3, log=lambda *_: None)
        sp = d.system_prompt()
        assert marker in sp and "HARD RULES" in sp and "submit_storyboard" in sp
