import subprocess
from pathlib import Path

import pytest
from PIL import Image

from video_studio.animation import captions, formats, render

TEXT = (
    "Most people imagine that being done is loud, a grand moment with a clear before and after. "
    "But the accurate version is often quieter. You don't force it. You simply notice that the "
    "waiting has stopped, and that something inside you has settled into place. Everything changes."
)


@pytest.mark.parametrize("lo,hi", [(3, 9), (3, 7)])
def test_phrases_respect_word_range_and_lose_nothing(lo, hi):
    ps = captions.phrases(TEXT, lo, hi)
    assert " ".join(ps).split() == TEXT.split()
    short = [p for p in ps if len(p.split()) < lo]
    assert all(len(p.split()) <= hi for p in ps)
    assert short == ["Everything changes."]  # a whole short sentence may stay short


def test_phrases_prefer_sentence_and_clause_breaks():
    ps = captions.phrases(
        "Not because your circumstances have improved, but because something within you has settled.", 3, 9
    )
    assert ps[0].endswith("improved,")
    assert all(p[0].isupper() or p[0].islower() for p in ps)


def test_long_clause_is_split_evenly():
    ps = captions.phrases("one two three four five six seven eight nine ten eleven twelve thirteen fourteen", 3, 9)
    assert [len(p.split()) for p in ps] == [7, 7]


def test_cues_time_by_word_share():
    segs = [{"start": 10.0, "voiced": 8.0, "narration": "One two three four. Five six."}]
    rows = captions.cues(segs, 3, 9)
    assert [r[2] for r in rows] == ["One two three four.", "Five six."]
    assert rows[0][0] == 10.0 and abs(rows[0][1] - (10 + 8 * 4 / 6)) < 1e-9
    assert abs(rows[-1][1] - 18.0) < 1e-9 and rows[0][1] == rows[1][0]


def test_srt_applies_case(tmp_path):
    out = captions.srt([(0.0, 1.5, "hello there you")], tmp_path / "a.srt", "upper")
    assert "00:00:00,000 --> 00:00:01,500" in out.read_text() and "HELLO THERE YOU" in out.read_text()


def _text_rows(img: Image.Image):
    a = img.getchannel("A").point(lambda v: 255 if v > 40 else 0)
    box = a.getbbox()
    return box


def test_caption_position_follows_the_format():
    for name in ("short_reflection", "long_listicle"):
        st = formats.load(name)["captions"]
        box = _text_rows(captions.caption_image("A quiet line of text", st))
        mid = (box[1] + box[3]) / 2 / captions.H * 100
        assert abs(mid - st["y_pct"]) < 3, (name, mid)
        assert abs((box[0] + box[2]) / 2 - captions.W / 2) < 8
        assert box[2] - box[0] < captions.W * 0.7


def test_caption_alpha_scales():
    st = formats.load("short_reflection")["captions"]
    full = captions.caption_image("hello world", st).getchannel("A").getextrema()[1]
    half = captions.caption_image("hello world", st, 0.5).getchannel("A").getextrema()[1]
    assert full == 255 and 120 <= half <= 135


def test_overlay_list_covers_total_and_is_gapless(tmp_path):
    st = formats.load("short_reflection")["captions"]
    lst = captions.overlay_list([(1.0, 3.0, "first phrase"), (3.0, 4.0, "second")], 6.0, st, tmp_path)
    durs = [float(l.split()[1]) for l in lst.read_text().splitlines() if l.startswith("duration")]
    assert abs(sum(durs) - 6.0) < 1e-3


def _frame(video: Path, t: float, out: Path) -> Image.Image:
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-ss", str(t), "-i", str(video), "-frames:v", "1", str(out)], check=True
    )
    return Image.open(out).convert("RGB")


def test_mux_burns_phrase_captions_only_while_spoken(tmp_path):
    silent = tmp_path / "s.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=0x202020:s=1920x1080:r=24:d=4",
            "-pix_fmt",
            "yuv420p",
            str(silent),
        ],
        check=True,
    )
    voice = tmp_path / "v.wav"
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=f=200:d=4", str(voice)], check=True
    )
    st = formats.load("long_listicle")["captions"]
    out = render.mux(silent, voice, tmp_path / "o.mp4", [(1.0, 3.0, "caption here")], st, None, 0.2, tmp_path)
    on, off = _frame(out, 2.0, tmp_path / "on.png"), _frame(out, 3.6, tmp_path / "off.png")

    def bright(im):
        w, h = im.size
        box = im.crop((int(w * 0.25), int(h * 0.42), int(w * 0.75), int(h * 0.58))).convert("L")
        return box.point(lambda v: 255 if v > 200 else 0).histogram()[255]

    assert bright(on) > 500 and bright(off) == 0
