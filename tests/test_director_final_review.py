"""Final visual review covers the timeline and cannot silently omit a sampled frame."""

from types import SimpleNamespace

import pytest

from video_studio.director import assemble, shots
from video_studio.director.llm import CapReached
from video_studio.director.measure import MediaReport, Stretch
from video_studio.director.models import FinalReview
from video_studio.providers.base import ProviderError
from video_studio.timeline import Asset, AudioClip, Provenance, Timeline, VisualClip


def _clips(count):
    return [VisualClip(asset_id="v", start_ms=i * 2000, duration_ms=2000) for i in range(count)]


@pytest.mark.parametrize("count", [1, 3, 8, 9, 15, 16, 17, 31, 200])
def test_qa_sampling_includes_first_and_last_shots(count):
    times = assemble._qa_sample_times(_clips(count))
    assert len(times) == min(count, assemble.QA_FRAMES)
    assert times == sorted(set(times))
    assert times[0] == 1.0
    assert times[-1] == 2 * count - 1
    assert all(t % 2 == 1 for t in times)


def test_no_visuals_fails_before_the_judge():
    with pytest.raises(ProviderError, match="no visual shots") as exc:
        assemble._qa_sample_times([])
    assert not exc.value.retryable


def _review(indices):
    return FinalReview.model_validate(
        {
            "frames": [{"index": i, "visual": 8, "caption_legible": True, "matches_narration": 8} for i in indices],
            "total": 9,
        }
    )


@pytest.mark.parametrize("indices", [[], [0], [0, 1], [0, 0, 2], [-1, 0, 1], [0, 1, 3], [0, 1, 2, 3]])
def test_incomplete_duplicate_or_unknown_review_indices_fail(indices):
    with pytest.raises(ProviderError, match="every sampled frame exactly once") as exc:
        assemble._validate_frame_review(_review(indices), 3)
    assert not exc.value.retryable


@pytest.mark.parametrize("indices", [[0, 1, 2], [2, 0, 1]])
def test_complete_review_is_order_independent(indices):
    assemble._validate_frame_review(_review(indices), 3)


@pytest.mark.parametrize("mode", ["complete", "incomplete", "cap", "silence"])
def test_final_qa_checks_coverage_at_the_actual_review_boundary(tmp_path, monkeypatch, mode):
    tl = Timeline(
        duration_ms=30_000,
        assets=[
            Asset(
                id="v",
                kind="image",
                path="fixture.jpg",
                sha256="0" * 64,
                provenance=Provenance(source="test", license="generated"),
            ),
            Asset(
                id="narration",
                kind="audio",
                path="fixture.wav",
                sha256="0" * 64,
                provenance=Provenance(source="test", license="generated"),
            ),
        ],
        items=[*_clips(15), AudioClip(asset_id="narration", start_ms=0, duration_ms=28_000)],
    )
    (tmp_path / "timeline.json").write_text(tl.model_dump_json())
    seen = []

    def sample(_out, times, dest):
        seen.extend(times)
        dest.mkdir(parents=True)
        frames = []
        for i in range(len(times)):
            frame = dest / f"frame_{i}.jpg"
            frame.write_bytes(b"fixture")
            frames.append(frame)
        return frames

    def ask(_step, _role, _system, user, _schema, _temperature, images):
        assert len(images) == 8
        assert "at 29.0s" in user
        if mode == "cap":
            raise CapReached("fixture cap")
        return _review(list(range(8 if mode == "complete" else 7)))

    ctx = SimpleNamespace(
        job_dir=tmp_path,
        topic="fixture",
        artifacts={"assembly": SimpleNamespace(output="output.mp4", timeline="timeline.json")},
        note=lambda *_: None,
        director=SimpleNamespace(can_afford=lambda _: True, ask=ask),
    )
    silence = [Stretch(10, 14)] if mode == "silence" else []
    monkeypatch.setattr(assemble, "measure", lambda _: MediaReport(duration_s=30, loudness_lufs=-16, silent=silence))
    monkeypatch.setattr(assemble, "_transcript", lambda *_: None)
    monkeypatch.setattr(assemble, "sample_frames", sample)
    monkeypatch.setattr(shots, "final_script", lambda _: SimpleNamespace(lines=[]))
    if mode == "incomplete":
        with pytest.raises(ProviderError, match="every sampled frame exactly once"):
            assemble.run_final_qa(ctx, "")
    else:
        qa = assemble.run_final_qa(ctx, "")
        assert (qa.review is None) == (mode == "cap")
        assert qa.media["problems"] == (["silent mix during narration (4.000s at 10.000s)"] if silence else [])
    assert len(seen) == 8 and seen[0] == 1 and seen[-1] == 29
