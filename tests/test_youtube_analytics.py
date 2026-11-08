"""Real Google discovery request machinery with a fake HTTP transport; no account or network."""

import json
from datetime import date
from urllib.parse import parse_qs, urlsplit

import httplib2
import pytest
from googleapiclient.discovery import build

from video_studio.youtube_analytics import AnalyticsError, ReportKind, parse_report, query_report, report_parameters

START = date(2026, 1, 1)
END = date(2026, 1, 31)


class Transport:
    def __init__(self, status, data):
        self.status, self.data = status, data
        self.requests = []

    def request(self, uri, method="GET", body=None, headers=None, **_kwargs):
        self.requests.append((method, uri))
        return httplib2.Response({"status": str(self.status), "content-type": "application/json"}), json.dumps(
            self.data
        ).encode()


def service(transport):
    return build("youtubeAnalytics", "v2", http=transport, static_discovery=True, cache_discovery=False)


def payload(columns, rows=None):
    return {"columnHeaders": [{"name": name} for name in columns], "rows": rows or []}


def test_real_google_client_uses_authorized_channel_and_preserves_missing_values():
    columns = ["day", "views", "estimatedMinutesWatched", "averageViewDuration", "subscribersGained"]
    transport = Transport(200, payload(columns, [["2026-01-01", 32, 14.5, None, 2]]))
    report = query_report(service(transport), ReportKind.DAILY, START, END)
    method, uri = transport.requests[0]
    parts, query = urlsplit(uri), parse_qs(urlsplit(uri).query)
    assert method == "GET" and parts.scheme == "https" and parts.hostname == "youtubeanalytics.googleapis.com"
    assert query["ids"] == ["channel==MINE"]
    assert query["startDate"] == ["2026-01-01"] and query["endDate"] == ["2026-01-31"]
    assert query["dimensions"] == ["day"]
    assert report.columns == tuple(columns)
    assert report.rows == (("2026-01-01", 32, 14.5, None, 2),)


def test_report_shapes_respect_youtube_restrictions():
    top = report_parameters(ReportKind.TOP_VIDEOS, START, END)
    assert top["dimensions"] == "video" and top["maxResults"] == 200 and top["sort"] == "-views"
    traffic = report_parameters(ReportKind.TRAFFIC_SOURCES, START, END, "abcdefghijk")
    assert traffic["dimensions"] == "insightTrafficSourceType"
    assert traffic["filters"] == "video==abcdefghijk"
    assert traffic["metrics"] == "views,estimatedMinutesWatched"
    retention = report_parameters(ReportKind.RETENTION, START, END, "abcdefghijk")
    assert retention["dimensions"] == "elapsedVideoTimeRatio" and retention["filters"] == "video==abcdefghijk"


@pytest.mark.parametrize("video_id", ["../secret", "bad;channel==MINE", "abc", "abcdefghijk,abcdefghijk"])
def test_invalid_video_filters_are_rejected(video_id):
    with pytest.raises(ValueError):
        report_parameters(ReportKind.DAILY, START, END, video_id)


def test_invalid_dates_and_missing_retention_video_are_rejected():
    with pytest.raises(ValueError):
        report_parameters(ReportKind.DAILY, END, START)
    with pytest.raises(ValueError):
        report_parameters(ReportKind.RETENTION, START, END)
    with pytest.raises(ValueError):
        report_parameters(ReportKind.TOP_VIDEOS, START, END, "abcdefghijk")


def test_empty_report_is_empty_not_zero_and_rejects_bad_rows():
    headers = ["elapsedVideoTimeRatio", "audienceWatchRatio"]
    assert parse_report(ReportKind.RETENTION, payload(headers)).rows == ()
    for row in [[1.1, 0.8], [0.2, True], [0.2, "0.5"], [0.2], [0.2, float("inf")]]:
        with pytest.raises(AnalyticsError, match="invalid report"):
            parse_report(ReportKind.RETENTION, payload(headers, [row]))
    with pytest.raises(AnalyticsError, match="invalid report"):
        parse_report(ReportKind.RETENTION, payload(list(reversed(headers)), [[0.5, 0.3]]))


@pytest.mark.parametrize(
    ("status", "kind", "retryable"),
    [(403, "access", False), (429, "unavailable", True), (503, "unavailable", True), (400, "rejected", False)],
)
def test_provider_errors_are_classified_without_exposing_response(status, kind, retryable):
    transport = Transport(status, {"error": {"code": status, "message": "secret-provider-content"}})
    with pytest.raises(AnalyticsError) as exc:
        query_report(service(transport), ReportKind.DAILY, START, END)
    assert exc.value.kind == kind and exc.value.retryable is retryable
    assert "secret-provider-content" not in str(exc.value)
