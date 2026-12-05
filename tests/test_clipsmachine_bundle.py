"""The bundled clipsmachine engine meets the contract the ClippingPro bridge relies on.

tests/test_clippingpro.py fakes the engine process; these tests check the real
engine: the script is installed where the bridge looks, it accepts the exact
flags the bridge passes, and the moments and captions it produces satisfy the
checks in ``clippingpro._collect``.
"""

from pathlib import Path

from clipsmachine import cli as engine_cli
from clipsmachine import highlights, subtitles
from clipsmachine.transcribe import Segment, Transcript, Word
from video_studio import clippingpro


def _transcript() -> Transcript:
    sentences = [
        "Welcome back to the show today.",
        "Why do most new creators quit so early?",
        "Because the first ninety days give you no feedback at all!",
        "So how do you beat it every single day?",
        "You pick one format and you repeat it without exception.",
        "The secret is boring consistency that nobody sees.",
        "Let me give you a real example from my channel.",
        "One clip changed everything for me overnight.",
    ]
    segments, t = [], 0.0
    for text in sentences:
        words = []
        for token in text.split():
            words.append(Word(t, t + 0.4, " " + token))
            t += 0.45
        segments.append(Segment(words[0].start, words[-1].end, text, words))
        t += 0.3
    return Transcript(segments=segments, language="en", duration=t)


def test_bundled_script_is_where_the_bridge_looks():
    command = Path(clippingpro._command())
    assert command.name.startswith("clipsmachine")
    assert command.is_file()


def test_engine_accepts_the_bridge_flags(tmp_path):
    argv = [
        "--output", str(tmp_path), "--num-clips", "3",
        "--min-duration", "8", "--max-duration", "18",
        "--model", "tiny", "--picker", "heuristic", "--", "https://example.org/a.mp4",
    ]  # fmt: skip
    args = engine_cli.build_parser().parse_args(argv)
    assert (args.output, args.num_clips, args.model, args.picker) == (str(tmp_path), 3, "tiny", "heuristic")
    assert (args.min_duration, args.max_duration) == (8, 18)
    assert args.source == "https://example.org/a.mp4"


def test_heuristic_picks_non_overlapping_clips_in_range():
    clips = highlights.pick_heuristic(_transcript(), n=3, min_dur=5, max_dur=12)
    assert clips
    for clip in clips:
        assert 5 <= clip.end - clip.start <= 12
    for left, right in zip(clips, clips[1:], strict=False):
        assert left.end <= right.start


def test_caption_cues_pass_the_bridge_checks():
    tx = _transcript()
    for clip in highlights.pick_heuristic(tx, n=3, min_dur=5, max_dur=12):
        cues = subtitles.clip_cues(tx.segments, clip.start, clip.end)
        assert cues
        # The bridge compares whole milliseconds, so check at that precision.
        length_ms = round((clip.end - clip.start) * 1000)
        ms = [(round(s * 1000), round(e * 1000), text) for s, e, text in cues]
        assert all(text.strip() and 0 <= s < e <= length_ms for s, e, text in ms)
        assert all(left[1] <= right[0] for left, right in zip(ms, ms[1:], strict=False))


def test_srt_round_trips_through_the_bridge_parser(tmp_path):
    tx = _transcript()
    clip = highlights.pick_heuristic(tx, n=1, min_dur=5, max_dur=12)[0]
    srt = tmp_path / "clip.srt"
    count = subtitles.write_srt(subtitles.clip_cues(tx.segments, clip.start, clip.end), str(srt))
    parsed = clippingpro.parse_srt(srt.read_text(encoding="utf-8-sig"))
    assert len(parsed) == count > 0
    assert all(c.start_ms < c.end_ms and c.text.strip() for c in parsed)


# Regression tests for the independent review of this bundle (agy, 2026-12-05).


def test_srt_never_prints_a_thousand_milliseconds():
    assert subtitles._fmt(1.9996) == "00:00:02,000"
    assert subtitles._fmt(3599.9999) == "01:00:00,000"
    cues = clippingpro.parse_srt("1\n00:00:00,000 --> " + subtitles._fmt(1.9996) + "\nHi.\n")
    assert cues[0].end_ms == 2000


def test_cues_are_strictly_ordered_at_millisecond_precision():
    raw = [(0.0, 1.0004, "a"), (1.0001, 1.0004, "zero length"), (0.9, 2.0, "overlaps"), (2.5, 2.4, "backwards")]
    cues = subtitles.normalize_cues(raw, 0.0, 10.0)
    assert [c[2] for c in cues] == ["a", "overlaps"]
    ms = [(round(s * 1000), round(e * 1000)) for s, e, _ in cues]
    assert all(s < e for s, e in ms)
    assert all(left[1] <= right[0] for left, right in zip(ms, ms[1:], strict=False))


def test_clip_without_words_falls_back_to_segment_captions():
    worded = Segment(0.0, 2.0, "Has words.", [Word(0.0, 1.0, " Has"), Word(1.0, 2.0, " words.")])
    bare = Segment(10.0, 14.0, "No word timings here.", [])
    cues = subtitles.clip_cues([worded, bare], 10.0, 14.0)
    assert [c[2] for c in cues] == ["No word timings here."]


def test_llm_clips_never_exceed_max_duration():
    raw = [{"start": 0, "end": 85, "title": "long"}, {"start": 100, "end": 120, "title": "ok"}]
    clips = highlights._validate_llm_clips(raw, duration=300, min_dur=10, max_dur=60, n=5)
    assert clips and all(c.end - c.start <= 60 for c in clips)


def test_source_ids_cannot_escape_the_output_folder():
    from clipsmachine import download

    assert download.safe_id("../escape") == "escape"
    assert "/" not in download.safe_id("foo/bar") and ".." not in download.safe_id("../../x")


def test_llm_endpoint_defaults_to_localhost(monkeypatch):
    monkeypatch.delenv("CLIPS_LLM_BASE_URL", raising=False)
    args = engine_cli.build_parser().parse_args(["clip.mp4"])
    assert args.llm_base_url == "http://localhost:11434/v1"


def test_playback_window_matches_the_bridge_arithmetic(monkeypatch):
    from types import SimpleNamespace

    from clipsmachine import media

    probe = {
        "format": {"start_time": "0.000000"},
        "streams": [
            {"codec_type": "video", "start_time": "0.000000", "duration": "12.800000", "avg_frame_rate": "30/1"},
            {"codec_type": "audio", "start_time": "0.023220", "duration": "12.700000", "sample_rate": "44100"},
        ],
    }
    monkeypatch.setattr(media, "_run", lambda cmd: SimpleNamespace(stdout=__import__("json").dumps(probe)))
    first, last = media.playback_window("clip.mp4")
    assert first == 0.0
    assert last == round(0.02322 + 12.7 + 0.033, 6) or abs(last - (0.02322 + 12.7 + 0.033)) < 1e-6
