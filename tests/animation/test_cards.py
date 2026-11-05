import json
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from tests.animation.conftest import fake_image, fake_tts, scripted_chat
from video_studio.animation import cards, cli, formats, media, openrouter, render, timeline
from video_studio.animation.director import Director

Q = {"text": "The only way out is through.", "author": "Robert Frost", "source": "A Servant to Servants"}


@pytest.mark.parametrize(
    "q,ok",
    [
        (Q, True),
        ({"text": "Be kind.", "author": "Anonymous"}, False),
        ({"text": "Be kind.", "author": ""}, False),
        ({"text": "", "author": "Seneca"}, False),
        ({"text": " ".join(["word"] * 26), "author": "Seneca"}, False),
        ({"text": " ".join(["word"] * 25), "author": "Seneca"}, True),
        (None, False),
        ("a string", False),
    ],
)
def test_valid_quote(q, ok):
    assert cards.valid_quote(q) is ok


def test_quote_card_is_black_with_centered_text(tmp_path):
    st = formats.load("short_reflection")["intro_card"]
    img = Image.open(cards.quote_card(Q, st, tmp_path / "q.png")).convert("L")
    assert img.size == (1920, 1080) and img.getpixel((5, 5)) == 0
    box = img.point(lambda v: 255 if v > 60 else 0).getbbox()
    assert abs((box[0] + box[2]) / 2 - 960) < 20 and abs((box[1] + box[3]) / 2 - 540) < 40
    assert img.getextrema()[1] > 200  # white quote text
    attribution = img.crop((0, int(box[3] - 60), 1920, box[3] + 2))
    assert 60 < attribution.getextrema()[1] < 190  # attribution is dimmer than the quote


def test_chapter_card_text_and_layout(tmp_path):
    st = formats.load("long_listicle")["chapters"]
    assert cards.chapter_title(3, "You notice what others miss") == "3. YOU NOTICE WHAT OTHERS MISS"
    img = Image.open(cards.chapter_card(3, "You notice what others miss", st, tmp_path / "c.png")).convert("L")
    assert img.getpixel((5, 5)) == 0 and img.getextrema()[1] > 200
    box = img.point(lambda v: 255 if v > 60 else 0).getbbox()
    assert box[2] - box[0] < 1920 * 0.6 and abs((box[1] + box[3]) / 2 - 540) < 60


def test_stamp_and_key_moments():
    assert cards.stamp(0) == "00:00" and cards.stamp(75) == "01:15" and cards.stamp(3725) == "1:02:05"
    assert cards.key_moments([(0, "INTRO"), (130, "1. X")]) == "KEY MOMENTS\n00:00 INTRO\n02:10 1. X"


def _sb(chapters=True, quote=Q):
    beats = [
        {"narration": f"Beat {i}.", "image": "x", "motion": "none", "chapter": c} for i, c in enumerate([0, 1, 1, 2, 3])
    ]
    sb = {"title": "T", "beats": beats, "quote": quote}
    if chapters:
        sb["chapters"] = ["First sign", "Second sign"]
    return sb


def test_timeline_inserts_intro_and_chapter_cards(tmp_path):
    fmt = formats.size(formats.load("long_listicle"), chapters=2)
    segs = timeline.build(_sb(), fmt, tmp_path)
    assert [s["kind"] for s in segs] == ["intro", "beat", "chapter", "beat", "beat", "chapter", "beat", "beat"]
    assert segs[0]["seconds"] == 9 and segs[2]["seconds"] == 7.5 and segs[2]["chapter"] == 1
    for s in segs:
        s["seconds"] = s["seconds"] if s["kind"] != "beat" else 4.0
    timeline.starts(segs)
    rows = timeline.moments(segs, _sb())
    assert rows[0] == (0.0, "INTRO") and rows[1] == (9 + 4 + 0.0, "1. FIRST SIGN")
    assert rows[2][1] == "2. SECOND SIGN" and rows[3][1] == "CONCLUSION"
    assert rows[3][0] == segs[-1]["start"]


def test_timeline_skips_quote_card_without_a_real_quote(tmp_path):
    fmt = formats.size(formats.load("long_listicle"), chapters=2)
    segs = timeline.build(_sb(quote={"text": "x", "author": "Anonymous"}), fmt, tmp_path)
    assert segs[0]["kind"] == "beat"
    short = timeline.build(
        {"title": "T", "beats": [{"narration": "a", "image": "x", "motion": "zoom_in"}]},
        formats.load("short_reflection"),
        tmp_path,
    )
    assert [s["kind"] for s in short] == ["beat"]  # no quote -> no card, no chapter cards


def test_short_format_gets_intro_card_only(tmp_path):
    sb = {"title": "T", "quote": Q, "beats": [{"narration": "a", "image": "x", "motion": "zoom_in"}]}
    segs = timeline.build(sb, formats.load("short_reflection"), tmp_path)
    assert [s["kind"] for s in segs] == ["intro", "beat"] and segs[0]["seconds"] == 10
    assert timeline.moments(segs, sb) == []


def _gray_video(path: Path, secs=14):
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"color=c=0x808080:s=1920x1080:r=24:d={secs}",
            "-pix_fmt",
            "yuv420p",
            str(path),
        ],
        check=True,
    )


def _level(video: Path, t: float, tmp: Path) -> float:
    png = tmp / f"f{t}.png"
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-ss", str(t), "-i", str(video), "-frames:v", "1", str(png)], check=True
    )
    return Image.open(png).convert("L").getpixel((100, 100))


def test_chapter_card_dips_through_black(tmp_path):
    silent, voice = tmp_path / "s.mp4", tmp_path / "v.wav"
    _gray_video(silent)
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=f=200:d=14", str(voice)], check=True
    )
    out = render.mux(silent, voice, tmp_path / "o.mp4", None, None, None, 0.1, tmp_path, [(5.0, 9.0)], (0.6, 0.7))
    lv = {t: _level(out, t, tmp_path) for t in (3.0, 4.7, 5.0, 7.0, 9.0, 9.35, 11.0)}
    assert lv[3.0] > 115 and lv[11.0] > 115  # normal picture before and after
    assert 20 < lv[4.7] < 100  # dimming into the card
    assert lv[5.0] < 12 and lv[9.0] < 12  # black at the card edges
    assert lv[7.0] > 115 and lv[9.35] > 20  # card body full, picture rising after


def test_director_drops_invalid_quote_and_keeps_valid(tmp_path, monkeypatch):
    monkeypatch.setattr(openrouter, "generate_image", fake_image)
    monkeypatch.setenv("AU_IMAGE_PROVIDER", "openai")  # fakes the legacy OpenRouter image call
    beat = {"narration": "Hello there.", "image": "beat_01", "motion": "zoom_in"}
    for quote, kept in ((Q, True), ({"text": "Nice.", "author": "unknown"}, False)):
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
                    [("submit_storyboard", {"title": "T", "thumbnail_text": "A B", "beats": [beat], "quote": quote})],
                ]
            ),
        )
        d = Director(formats.size(formats.load("short_reflection")), tmp_path / str(kept), 5, log=lambda *_: None)
        sb = d.run("topic")
        assert ("quote" in sb) is kept


def test_director_chapter_flow_requires_plan_and_every_chapter(tmp_path, monkeypatch):
    monkeypatch.setattr(openrouter, "generate_image", fake_image)
    monkeypatch.setenv("AU_IMAGE_PROVIDER", "openai")  # fakes the legacy OpenRouter image call
    fmt = formats.size(formats.load("long_listicle"), chapters=2)
    names = [f"beat_{i:03}" for i in range(1, 5)]
    ch = lambda c, n: (
        "submit_chapter",
        {"chapter": c, "beats": [{"narration": f"Number {c}.", "image": n, "motion": "none"}]},
    )
    final = ("submit_storyboard", {"title": "T", "thumbnail_text": "A B", "quote": Q})
    monkeypatch.setattr(
        openrouter,
        "chat",
        scripted_chat(
            [
                [("generate_images", {"images": [{"name": n, "prompt": "p"} for n in ["key_art"] + names]})],
                [ch(0, names[0])],  # before planning: rejected
                [("plan_chapters", {"chapters": [{"title": "Only one"}]})],  # wrong count: rejected
                [("plan_chapters", {"chapters": [{"title": "One", "concept": "a"}, {"title": "Two", "concept": "b"}]})],
                [ch(0, names[0]), ch(1, names[1]), ch(2, names[2])],
                [final],  # conclusion missing: rejected
                [ch(3, names[3])],
                [final],
            ]
        ),
    )
    logs = []
    sb = Director(fmt, tmp_path, 9, log=logs.append).run("topic")
    assert [b["chapter"] for b in sb["beats"]] == [0, 1, 2, 3]
    assert sb["chapters"] == ["One", "Two"] and sb["quote"]["author"] == "Robert Frost"
    assert any("rejected" in str(l) for l in logs)


def test_chapter_director_prompt_names_n_and_budgets(tmp_path):
    p = Director(formats.size(formats.load("long_listicle"), chapters=5), tmp_path, 5, log=print).system_prompt()
    assert "N = 5" in p and "plan_chapters" in p and "submit_chapter" in p and "chapter 6 is the" in p
    assert "certain these are the real words" in p


def test_produce_end_to_end_offline(tmp_path, monkeypatch):
    """Whole post-director pipeline, preview backend, fake voice: cards, dips, captions, timestamps."""
    monkeypatch.setattr(media, "tts", fake_tts(1.2))
    fmt = formats.size(formats.load("long_listicle"), chapters=2)
    fmt["chapters"].update(card_seconds=2.0, fade_in_s=0.3, fade_out_s=0.3)
    fmt["intro_card"]["seconds"] = 1.5
    fmt["audio"]["sentence_pause_s"] = 0.3
    (tmp_path / "images").mkdir()
    img = tmp_path / "images" / "a.png"
    Image.new("RGB", (640, 360), (40, 60, 90)).save(img)
    sb = _sb()
    for b in sb["beats"]:
        b["image"] = str(img)
        b["narration"] = "Nothing in these moments guarantees that you are right about it."
    sb["key_art"] = str(img)
    sb.update(thumbnail_text="A B", description="Six sentences.")
    (tmp_path / "storyboard.json").write_text(json.dumps(sb))
    final = cli.produce(tmp_path, fmt, "preview", "say", None)
    total = 1.5 + 2 * 2.0 + 5 * (1.2 + 0.3)
    assert abs(media.duration(final) - total) < 0.3
    yt = json.loads((tmp_path / "youtube.json").read_text())
    assert "KEY MOMENTS\n00:00 INTRO\n00:03 1. FIRST SIGN" in yt["description"]
    assert yt["description"].rstrip().endswith("CONCLUSION") or "CONCLUSION" in yt["description"]
    assert (tmp_path / "captions.srt").read_text().count("-->") >= 5


def test_director_rejects_a_beat_over_twice_the_target_length_then_accepts_split_beats(tmp_path, monkeypatch):
    monkeypatch.setattr(openrouter, "generate_image", fake_image)
    monkeypatch.setenv("AU_IMAGE_PROVIDER", "openai")  # fakes the legacy OpenRouter image call
    fmt = formats.size(formats.load("short_reflection"))
    assert fmt["seconds_per_image"] == 12
    d = Director(fmt, tmp_path, 5, log=lambda *_: None)
    assert round(d.beat_words()) == 28 and d.max_beat_words() == 55
    long = {"narration": " ".join(["word"] * 125), "image": "beat_01", "motion": "zoom_in"}
    ok = {"narration": " ".join(["word"] * 30), "image": "beat_01", "motion": "zoom_in"}
    d.images["beat_01"] = tmp_path / "x.png"
    assert any("125 words" in p for p in d.check({"beats": [long]}))
    assert d.check({"beats": [ok]}) == []
    d.images["beat_02"] = tmp_path / "y.png"
    assert d.check({"beats": [dict(ok, narration=" ".join(["w"] * 55))]}) == []  # at the limit


def test_director_prompt_states_words_per_beat(tmp_path):
    p = Director(formats.size(formats.load("short_reflection"), 3), tmp_path, 18, log=print).system_prompt()
    flat = " ".join(p.split())
    assert "about 12 seconds" in flat and "about 28 words per beat" in flat and "over 55 words is rejected" in flat
