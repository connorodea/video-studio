"""The audit preview accepts bounded supplied data and requires tenant authentication."""

import uuid

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from video_studio.api import app
from video_studio.db import ApiKey, Base, Tenant, get_session, hash_key


def test_preview_requires_auth_and_reports_only_supplied_facts(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    tenant = uuid.uuid4()
    with sessions.begin() as db:
        db.add(Tenant(id=tenant, name="test"))
        db.add(ApiKey(tenant_id=tenant, key_hash=hash_key("synthetic-test-key")))

    def session_override():
        with sessions() as db:
            yield db

    app.dependency_overrides[get_session] = session_override
    monkeypatch.setattr("video_studio.api._limiter", lambda: None)
    payload = {"videos": [{"video_id": "abc123_-XYZ", "title": "A title", "description": "", "tags": None}]}
    try:
        with TestClient(app) as client:
            path = "/v1/channel-audits/preview"
            assert client.post(path, json=payload).status_code == 401
            headers = {"Authorization": "Bearer synthetic-test-key"}
            result = client.post(path, json=payload, headers=headers)
            assert result.status_code == 200
            assert result.headers["cache-control"] == "no-store"
            assert [(x["field"], x["state"]) for x in result.json()] == [
                ("title", "present"),
                ("description", "missing"),
                ("tags", "unknown"),
                ("end_screen", "unknown"),
            ]
            assert "A title" not in result.text
            assert client.post(path, json={"videos": payload["videos"] * 26}, headers=headers).status_code == 422
            assert (
                client.post(
                    path, json={"videos": [{"video_id": "abc123_-XYZ", "tags": ["x" * 501]}]}, headers=headers
                ).status_code
                == 422
            )
    finally:
        app.dependency_overrides.pop(get_session, None)
        engine.dispose()
