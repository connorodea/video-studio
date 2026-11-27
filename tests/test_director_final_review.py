"""Final visual review covers the timeline and cannot silently omit a sampled frame."""

import pytest

from video_studio.director import assemble
from video_studio.director.models import FinalReview
from video_studio.providers.base import ProviderError
from video_studio.timeline import VisualClip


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
            "frames": [
                {"index": i, "visual": 8, "caption_legible": True, "matches_narration": 8}
                for i in indices
            ],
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
