"""Mounted compatibility search against real PostgreSQL projects, cuts, and uploads."""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest

from video_studio.db import StudioProject, Upload, UploadStatus, session_scope
from video_studio.edit_ops import Edl, Segment

PATH = "/v1/descript/search"
DAY = datetime(2026, 8, 1, tzinfo=UTC)
END = DAY + timedelta(days=1, microseconds=-1)


def test_served_search_contract(client):
    spec = client.get("/openapi.json").json()
    operation = spec["paths"][PATH]["get"]
    assert operation["operationId"] == "search"
    assert set(operation["responses"]) == {"200", "400", "401", "403", "429"}
    assert {p["name"] for p in operation["parameters"] if p["in"] == "query"} == {
        "query",
        "updated_after",
        "updated_before",
        "owner",
        "type",
        "match",
        "sort",
        "limit",
    }
    schemas = spec["components"]["schemas"]
    assert set(schemas["ProjectHit"]["required"]) == {"type", "project_id", "name", "updated_at", "url"}
    assert {"type", "asset_id", "location", "name", "updated_at", "url"} <= set(schemas["MediaHit"]["required"])
    assert schemas["MediaHit"]["properties"]["url"]["format"] == "uri"


def project(owner, name, updated=DAY, **fields):
    project_id = uuid4()
    with session_scope() as db:
        db.add(StudioProject(id=project_id, tenant_id=UUID(owner), name=name, updated_at=updated, **fields))
    return str(project_id)


def upload(owner, name, status=UploadStatus.READY, completed=DAY, **fields):
    asset_id = uuid4()
    with session_scope() as db:
        db.add(
            Upload(
                id=asset_id,
                tenant_id=UUID(owner),
                filename=name,
                status=status,
                size_bytes=100,
                created_at=DAY,
                completed_at=completed,
                **fields,
            )
        )
    return asset_id


def results(client, headers, term, **params):
    response = client.get(PATH, params={"query": term, **params}, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["results"]


def test_rank_current_content_and_scope(client, make_tenant):
    owner, headers = make_tenant()
    outsider, other = make_tenant()
    exact = project(owner, "Cut")
    prefix = project(owner, "Cut list")
    interior = project(owner, "First cut")
    words = {"words": [["Outtake", 0, 100], ["Cut", 200, 300], ["together.", 300, 450]], "model": "private-marker"}
    content = project(owner, "Transcript", transcript=words, edl=Edl(500, (Segment(200, 500, 0),), ()).to_json())
    foreign = project(outsider, "Cut")
    project(owner, "Cut removed", deleted_at=DAY)
    assert [r["project_id"] for r in results(client, headers, "cuT")] == [exact, prefix, interior, content]
    assert [r["project_id"] for r in results(client, other, "cut")] == [foreign]
    assert results(client, headers, "CUT together", match="content") == [
        {
            "type": "project",
            "project_id": content,
            "name": "Transcript",
            "updated_at": "2026-08-01T00:00:00Z",
            "url": f"http://testserver/projects/{content}",
        }
    ]
    for word in ("outtake", "private-marker", "words", "450"):
        assert results(client, headers, word, match="content") == []
    assert [r["project_id"] for r in results(client, headers, "cut", match=["name", "content"], limit=2)] == [
        exact,
        prefix,
    ]
    assert client.get(PATH, params={"query": "cut"}).status_code == 401


def test_ready_attached_source_ids_dates_and_mixed_media_filters(client, make_tenant):
    owner, headers = make_tenant()
    outsider, _ = make_tenant()
    assets = [
        upload(owner, "Day-audio.WAV", completed=END, duration_ms=1250),
        upload(owner, "Day-video.mp4", completed=None, duration_ms=4000),
        upload(owner, "Day-still.jpg", duration_ms=0),
    ]
    ids = [project(owner, "Takes", updated=END + timedelta(days=2), upload_id=a) for a in assets]
    project(owner, "Unready", upload_id=upload(owner, "Day-pending.wav", status=UploadStatus.PENDING))
    project(owner, "Removed source", upload_id=upload(owner, "Day-deleted.wav", deleted_at=DAY))
    project(owner, "Foreign source", upload_id=upload(outsider, "Day-foreign.wav"))
    project(outsider, "Foreign project", upload_id=assets[0])
    project(owner, "Removed project", upload_id=assets[0], deleted_at=DAY)
    upload(owner, "Day-unattached.wav")
    hit = results(client, headers, "Day", type="audio", updated_after="2026-08-01", updated_before="2026-08-01")
    assert hit == [
        {
            "type": "audio",
            "asset_id": str(assets[0]),
            "project_id": ids[0],
            "name": "Day-audio.WAV",
            "location": "project",
            "duration": 1.25,
            "updated_at": "2026-08-01T23:59:59.999999Z",
            "url": f"http://testserver/projects/{ids[0]}?asset={assets[0]}",
        }
    ]
    mixed = results(client, headers, "Day", type=["image", "video", "video"], match="name")
    assert {r["asset_id"] for r in mixed} == {str(assets[1]), str(assets[2])}
    assert "duration" not in next(r for r in mixed if r["type"] == "image")
    assert len(results(client, headers, "Day")) == 3


def test_inclusive_utc_dates_sort_limit_and_ties(client, make_tenant):
    owner, headers = make_tenant()
    before = project(owner, "Episode", updated=DAY - timedelta(microseconds=1))
    ties = sorted(project(owner, "Episode", updated=DAY) for _ in range(2))
    end = project(owner, "Episode", updated=END)
    after = project(owner, "Episode", updated=END + timedelta(microseconds=1))
    window = {"updated_after": "2026-08-01", "updated_before": "2026-08-01"}
    assert [r["project_id"] for r in results(client, headers, "Episode", **window, sort="oldest")] == [*ties, end]
    assert [r["project_id"] for r in results(client, headers, "Episode", sort="newest")] == [after, end, *ties, before]
    for stamp in ("2026-08-01T00:00:00", "2026-07-31T19:00:00-05:00", "2026-08-01T00:00:00Z"):
        hits = results(client, headers, "Episode", updated_after=stamp, updated_before=stamp, limit=1)
        assert [r["project_id"] for r in hits] == ties[:1]
    with session_scope() as db:
        db.add_all(StudioProject(tenant_id=UUID(owner), name="Bulk hit") for _ in range(105))
    assert len(results(client, headers, "Bulk hit")) == 30
    assert len(results(client, headers, "Bulk hit", limit=100)) == 100


def test_literal_characters_and_different_match_kinds(client, make_tenant):
    owner, headers = make_tenant()
    project(owner, "50%_off")
    project(owner, "50XXoff", transcript={"words": [["50%_off", 0, 100], [r"A\B", 110, 200]]})
    for kind in ("name", "content"):
        assert len(results(client, headers, "%_", match=kind)) == 1
    assert len(results(client, headers, r"A\B", match="content")) == 1
    assert results(client, headers, "missing") == []


@pytest.mark.parametrize(
    ("params", "code"),
    [
        ({}, 400),
        ({"query": "   "}, 400),
        ({"query": "a\0"}, 400),
        ({"type": "project_folder"}, 400),
        ({"type": "media_library_folder"}, 400),
        ({"type": "layout_pack"}, 400),
        ({"owner": [str(uuid4()), str(uuid4())]}, 400),
        ({"owner": "bad-id"}, 400),
        ({"match": "visual"}, 403),
        ({"match": ["name", "visual"]}, 400),
        ({"type": ["audio", "video"], "match": "content"}, 400),
        ({"updated_before": "2026-02-30"}, 400),
        ({"updated_after": "2026-08-01X10:00:00"}, 400),
        ({"updated_after": "2026-08-02", "updated_before": "2026-08-01"}, 400),
        ({"updated_after": "0001-01-01T00:00:00+01:00"}, 400),
        ({"limit": 101}, 400),
        ({"limit": 0}, 400),
        ({"type": "other"}, 400),
        ({"sort": "unknown"}, 400),
    ],
)
def test_bad_or_unavailable_filters(client, make_tenant, params, code):
    _, headers = make_tenant()
    response = client.get(PATH, params={"query": "x", **params} if params else {}, headers=headers)
    assert response.status_code == code
    assert response.json()["error"] == ("forbidden" if code == 403 else "invalid_input")
