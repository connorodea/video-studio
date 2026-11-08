import pytest

from video_studio.channel_audit import VideoMetadata, audit_video


def test_missing_values_are_not_claimed_as_missing_features():
    findings = audit_video(VideoMetadata("abc123_-XYZ", "Title", "  ", None, False))
    assert [(f.field, f.state) for f in findings] == [
        ("title", "present"),
        ("description", "missing"),
        ("tags", "unknown"),
        ("end_screen", "missing"),
    ]


@pytest.mark.parametrize(
    "video",
    [
        VideoMetadata("bad", "x", None, None, None),
        VideoMetadata("abc123_-XYZ", "x", None, (1,), None),
        VideoMetadata("abc123_-XYZ", "x", None, (), 1),
    ],
)
def test_invalid_input_is_rejected(video):
    with pytest.raises(ValueError):
        audit_video(video)
