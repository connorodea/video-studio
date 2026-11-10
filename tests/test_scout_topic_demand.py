"""Measured search demand and direction for scout topics (UPS-692). The trend source is a fake."""

from video_studio.scout import topic_demand as td
from video_studio.scout.monid import MonidError


def _item(values, partial_last=False):
    series = [{"value": v, "partial": False} for v in values]
    if partial_last:
        series.append({"value": 1, "partial": True})
    return {"series": series, "granularity": "week"}


def test_partial_trailing_bucket_is_dropped_because_it_reads_low():
    assert td.series_values(_item([50, 50, 43], partial_last=True)) == [50.0, 50.0, 43.0]
    assert td.series_values(_item([50], partial_last=True), include_partial=True) == [50.0, 1.0]


def test_demand_is_the_recent_average():
    values = [0.0] * 20 + [40.0] * 8
    assert td.demand_score(values) == 40.0
    assert td.demand_score([]) == 0.0


def test_slope_gives_direction_and_unknown_is_neutral():
    assert td.trend_slope([10, 20, 30, 40, 50, 60]) > 0.5
    assert td.trend_slope([60, 50, 40, 30, 20, 10]) < -0.5
    assert td.trend_slope([30, 30, 30, 30]) == 0.0
    assert td.trend_slope([0, 0, 0]) == 0.0
    assert td.trend_slope([42]) == 0.0


def test_blend_leaves_unmeasured_topics_where_the_free_signal_put_them():
    assert td.blend_score(2.0, None) == 2.0
    assert td.blend_score(2.0, {"demand": 50.0, "slope": 0.0}) > 2.0
    assert td.blend_score(2.0, {"demand": 50.0, "slope": -1.0}) < td.blend_score(2.0, {"demand": 50.0, "slope": 1.0})


def test_measure_leaves_failures_absent_rather_than_zero():
    def provider(topic, **_):
        if topic == "down":
            raise MonidError("provider returned HTTP 503")
        if topic == "empty":
            return {"series": []}
        return _item([10, 20, 30, 40, 50, 60, 70, 80])

    measured, errors = td.measure(["up", "down", "empty"], provider=provider)
    assert set(measured) == {"up"}
    assert measured["up"]["demand"] == 45.0 and measured["up"]["slope"] > 0
    assert errors == ["'down': provider returned HTTP 503", "'empty': trend series was empty"]


def test_first_item_unwraps_the_payload_and_tolerates_junk():
    assert td.first_item({"count": 1, "items": [{"series": []}]}) == {"series": []}
    assert td.first_item("nope") == {}
