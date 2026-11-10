"""Competitor mining for scout: what is working in the niche right now, ranked by views per day (UPS-692).

No network: the search source is a fake.
"""

import pytest

from video_studio.scout import competitors as cm
from video_studio.scout.monid import MonidError


def _v(video_id: str, views_per_day: float, *, age: float = 5.0, duration: int | None = 600) -> dict:
    return {
        "video_id": video_id,
        "title": f"Video {video_id}",
        "author": "Chan",
        "channel_id": None,
        "views": int(views_per_day * age),
        "age_days": age,
        "duration_s": duration,
        "views_per_day": views_per_day,
    }


def test_relative_age_reads_youtube_prose():
    assert cm.parse_relative_age("a day ago") == 1.0
    assert cm.parse_relative_age("Streamed 3 days ago") == 3.0
    assert cm.parse_relative_age("2 months ago") == pytest.approx(60.88)
    assert cm.parse_relative_age("soon") is None
    assert cm.parse_relative_age(None) is None


def test_duration_and_views_parse_both_formats():
    assert cm.parse_duration("10:42") == 642
    assert cm.parse_duration("1:02:03") == 3723
    assert cm.parse_duration("live") is None
    assert cm.parse_views("1,234") == 1234
    assert cm.parse_views(55) == 55
    assert cm.parse_views(True) is None


def test_normalize_accepts_both_endpoint_spellings():
    search = {
        "video_id": "a",
        "title": "T",
        "number_of_views": 900,
        "published_time": "3 days ago",
        "video_length": "44:51",
        "author": "X",
    }
    listing = {
        "videoId": "b",
        "title": "U",
        "view_count": "615 views",
        "published": "4 days ago",
        "duration": "10:42",
        "channel_name": "Y",
    }
    first = cm.normalize_video(search)
    second = cm.normalize_video(listing)
    assert first["views_per_day"] == 300.0 and first["duration_s"] == 2691
    assert second["video_id"] == "b" and second["views"] == 615 and second["author"] == "Y"


def test_a_record_without_a_readable_age_is_unusable_not_guessed():
    assert cm.normalize_video({"video_id": "a", "number_of_views": 5, "published_time": "eventually"}) is None


def test_normalize_all_counts_what_it_dropped():
    raw = [
        {"video_id": "a", "number_of_views": 5, "published_time": "1 day ago"},
        {"video_id": "b", "number_of_views": 5, "published_time": "nope"},
    ]
    usable, dropped = cm.normalize_all(raw)
    assert [v["video_id"] for v in usable] == ["a"] and dropped == 1


def test_shorts_and_stale_videos_are_filtered_but_unknown_length_is_kept():
    assert not cm.keep_video(_v("s", 10, duration=45), min_duration_s=120, max_age_days=180)
    assert not cm.keep_video(_v("o", 10, age=400), min_duration_s=120, max_age_days=180)
    assert cm.keep_video(_v("u", 10, duration=None), min_duration_s=120, max_age_days=180)


def test_only_the_top_of_an_age_band_is_an_outlier():
    videos = [_v(str(i), float(10 + i)) for i in range(9)] + [_v("hit", 1000.0)]
    ranked, _ = cm.rank_videos(videos, threshold=90.0)
    outliers = [v["video_id"] for v in ranked if v["is_outlier"]]
    assert outliers == ["hit"]
    top = ranked[0]
    assert top["multiple_of_median"] > 10 and top["baseline_scope"] == "age-matched"


def test_a_small_cohort_flags_nothing():
    ranked, _ = cm.rank_videos([_v("a", 1.0), _v("b", 500.0), _v("c", 2.0)], threshold=90.0)
    assert not any(v["is_outlier"] for v in ranked)


def test_a_flat_band_has_no_winner():
    ranked, _ = cm.rank_videos([_v(str(i), 10.0) for i in range(8)], threshold=90.0)
    assert not any(v["is_outlier"] for v in ranked)


def test_mine_skips_a_failing_query_and_keeps_the_rest():
    def search(query, **_):
        if query == "broken":
            raise MonidError("provider returned HTTP 500")
        return [
            {
                "video_id": f"v{i}",
                "number_of_views": 1000 * (i + 1),
                "published_time": "2 days ago",
                "video_length": "12:00",
                "title": f"T{i}",
            }
            for i in range(6)
        ]

    result = cm.mine(["broken", "good"], search_provider=search)
    assert result["cohort_size"] == 6
    assert result["errors"] == ["search 'broken': provider returned HTTP 500"]


def test_mine_says_so_when_records_arrive_but_none_are_usable():
    def search(query, **_):
        return [{"video_id": "x", "number_of_views": 1, "published_time": "??"}]

    result = cm.mine(["topic"], search_provider=search)
    assert result["videos"] == []
    assert any("payload shape may have changed" in e for e in result["errors"])


def test_outlier_titles_feed_the_next_step_as_proven_angles():
    videos = [_v(str(i), float(10 + i)) for i in range(9)] + [_v("hit", 1000.0)]
    ranked, _ = cm.rank_videos(videos, threshold=90.0)
    assert cm.outlier_seeds(ranked) == ["Video hit"]
