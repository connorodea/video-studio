import uuid
from datetime import date

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from tests._youtube_research import VIDEO_ID, YOUTUBE_KEY
from tests._youtube_research import install_youtube as install_youtube
from video_studio.api import app
from video_studio.config import get_settings
from video_studio.db import ApiKey, Base, Tenant, create_tenant, get_session

OUTLIERS = "/v1/intel/outliers"
REFERENCE = "/v1/intel/reference"
QUOTA = "/v1/intel/quota"
KEY = "/v1/intel/youtube-key"


@pytest.fixture
def research_api(tmp_path, monkeypatch):
    monkeypatch.setenv("VS_YOUTUBE_DATA_API_KEY", YOUTUBE_KEY)
    monkeypatch.setenv("VS_DATA_DIR", str(tmp_path / "data"))
    get_settings.cache_clear()
    engine = create_engine(f"sqlite:///{tmp_path / 'research.sqlite'}")
    Base.metadata.create_all(engine, tables=[Tenant.__table__, ApiKey.__table__])

    def request_db():
        with Session(engine) as db:
            yield db

    def tenant():
        with Session(engine) as db:
            row, api_key = create_tenant(db, "Research", "free")
            tenant_id = row.id
            db.commit()
        return tenant_id, {"Authorization": f"Bearer {api_key}"}

    monkeypatch.setitem(app.dependency_overrides, get_session, request_db)
    with TestClient(app) as client:
        yield client, engine, tenant
    engine.dispose()


def test_research_routes_and_tenant_isolation(research_api, install_youtube):
    client, _, tenant = research_api
    _, headers = tenant()
    _, other_headers = tenant()
    youtube = install_youtube()
    created = client.post(OUTLIERS, headers=headers, json={"queries": ["workshop"], "per_query": 2})
    assert created.status_code == 201, created.text
    report = created.json()
    assert report["quota_units_used"] == 104 and len(report["candidates"]) == 2
    assert report["candidates"][0]["outlier_score"] == 500
    listed = client.get(OUTLIERS, headers=headers)
    assert listed.status_code == 200
    assert listed.json() == [
        {
            "id": report["id"],
            "created_at": report["created_at"],
            "queries": ["workshop"],
            "candidate_count": 2,
            "quota_units_used": 104,
        }
    ]
    url = f"{OUTLIERS}/{report['id']}"
    assert client.get(url, headers=headers).json() == report
    assert client.get(url, headers=other_headers).status_code == 404
    assert client.get(OUTLIERS, headers=other_headers).json() == []
    reference = client.get(REFERENCE, params={"url": f"https://www.youtube.com/watch?v={VIDEO_ID}"}, headers=headers)
    assert reference.status_code == 200, reference.text
    assert reference.json()["chapters"] == [{"start_s": 0, "title": "Intro"}, {"start_s": 754, "title": "Tools"}]
    assert reference.json()["quota_units_used"] == 2
    quota = client.get(QUOTA, headers=headers)
    assert quota.status_code == 200
    usage = quota.json()
    date.fromisoformat(usage.pop("utc_day"))
    assert usage == {
        "key_source": "server",
        "units_used": 106,
        "units_reserved": 0,
        "units_left": 194,
        "daily_limit": 300,
    }
    assert client.get(QUOTA, headers=other_headers).json()["units_left"] == 300
    assert len(youtube.calls) == 7
    assert all(YOUTUBE_KEY not in r.text for r in (created, listed, reference, quota))


def test_validation_authentication_and_not_configured(research_api, install_youtube, monkeypatch):
    client, _, tenant = research_api
    _, headers = tenant()
    monkeypatch.setenv("VS_YOUTUBE_DATA_API_KEY", "")
    get_settings.cache_clear()
    for method, path in [
        ("POST", OUTLIERS),
        ("GET", OUTLIERS),
        ("GET", f"{OUTLIERS}/{uuid.uuid4()}"),
        ("GET", REFERENCE),
        ("GET", QUOTA),
        ("PUT", KEY),
    ]:
        assert client.request(method, path).status_code == 401
    for body in (
        {},
        {"queries": []},
        {"queries": [" "]},
        {"queries": ["x"] * 6},
        {"queries": ["x" * 201]},
        {"queries": ["x"], "per_query": 0},
        {"queries": ["x"], "per_query": 51},
        {"queries": ["x"], "min_views": -1},
        {"queries": ["x"], "shorts": "all"},
        {"queries": ["x"], "tenant_id": "other"},
    ):
        assert client.post(OUTLIERS, headers=headers, json=body).status_code == 422
    assert client.get(f"{OUTLIERS}/invalid", headers=headers).status_code == 422
    assert client.get(REFERENCE, headers=headers).status_code == 422
    invalid_url = client.get(REFERENCE, headers=headers, params={"url": f"https://example.test/{VIDEO_ID}"})
    assert invalid_url.status_code == 422
    assert "example.test" not in invalid_url.text
    for response in (
        client.post(OUTLIERS, headers=headers, json={"queries": ["workshop"]}),
        client.get(REFERENCE, headers=headers, params={"url": VIDEO_ID}),
    ):
        assert response.status_code == 503 and "not configured" in response.json()["detail"]


def test_tenant_key_settings_quota_and_redaction(research_api, install_youtube, monkeypatch, caplog):
    client, engine, tenant = research_api
    tenant_id, headers = tenant()
    _, other_headers = tenant()
    tenant_key = "tenant-owned-secret-youtube-key"
    monkeypatch.setenv("VS_YOUTUBE_DAILY_QUOTA_FREE", "1")
    get_settings.cache_clear()
    youtube = install_youtube()
    invalid = client.put(KEY, headers=headers, json={"api_key": f"{tenant_key}!"})
    assert invalid.status_code == 422 and tenant_key not in invalid.text
    too_large = client.get(REFERENCE, headers=headers, params={"url": VIDEO_ID})
    assert too_large.status_code == 429 and int(too_large.headers["Retry-After"]) > 0
    assert not youtube.calls
    with caplog.at_level("DEBUG"):
        saved = client.put(KEY, headers=headers, json={"api_key": tenant_key})
        assert saved.status_code == 204 and saved.content == b""
        with Session(engine) as db:
            sealed = db.get(Tenant, tenant_id).youtube_data_api_key_sealed
            assert sealed.startswith("v1:") and tenant_key not in sealed
        ref = client.get(REFERENCE, headers=headers, params={"url": VIDEO_ID})
        assert ref.status_code == 200 and tenant_key not in ref.text
        assert youtube.calls == [("videos", tenant_key), ("channels", tenant_key)]
        assert client.get(QUOTA, headers=headers).json()["units_left"] is None
        assert client.get(QUOTA, headers=other_headers).json()["key_source"] == "server"
        install_youtube(lambda _req: httpx.Response(400, json={"error": {"message": tenant_key}}))
        failed = client.get(REFERENCE, headers=headers, params={"url": VIDEO_ID})
        assert failed.status_code == 503 and tenant_key not in failed.text
        assert client.put(KEY, headers=headers, json={"api_key": None}).status_code == 204
    assert tenant_key not in caplog.text and YOUTUBE_KEY not in caplog.text
    assert client.get(QUOTA, headers=headers).json()["key_source"] == "server"
