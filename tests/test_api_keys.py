"""API key self-service (PR-02): list, create, revoke and rotate a tenant's keys over /v1/keys."""

import io
import json
import logging
import uuid

import pytest
from sqlalchemy import select

from video_studio.db import ApiKey, hash_key, session_scope

pytestmark = pytest.mark.db


@pytest.fixture
def audit_log():
    from video_studio import observability as obs

    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(obs.JsonFormatter())
    logger = logging.getLogger("video_studio.audit")
    saved = logger.handlers, logger.propagate, logger.level
    logger.handlers, logger.propagate, logger.level = [handler], False, logging.INFO
    yield lambda: [json.loads(line) for line in stream.getvalue().splitlines()]
    logger.handlers, logger.propagate, logger.level = saved


def _bearer(raw: str) -> dict:
    return {"Authorization": f"Bearer {raw}"}


def _new_key(client, headers) -> dict:
    r = client.post("/v1/keys", headers=headers)
    assert r.status_code == 201, r.text
    return r.json()


def test_list_shows_the_tenants_keys_and_never_a_secret(client, make_tenant):
    tenant_id, headers = make_tenant()
    raw = headers["Authorization"][7:]
    r = client.get("/v1/keys", headers=headers)
    assert r.status_code == 200
    (key,) = r.json()
    assert set(key) == {"id", "created_at", "revoked_at", "active", "current"}
    assert key["active"] is True and key["current"] is True and key["revoked_at"] is None
    with session_scope() as db:
        stored = db.execute(select(ApiKey).where(ApiKey.tenant_id == uuid.UUID(tenant_id))).scalar_one()
        assert key["id"] == str(stored.id)
        digest = stored.key_hash
    assert raw not in r.text and digest not in r.text and digest[:8] not in r.text


def test_list_is_scoped_to_the_tenant(client, make_tenant):
    _, mine = make_tenant("mine")
    _, theirs = make_tenant("theirs")
    _new_key(client, theirs)
    assert len(client.get("/v1/keys", headers=mine).json()) == 1
    assert len(client.get("/v1/keys", headers=theirs).json()) == 2


def test_create_returns_the_raw_key_once_and_it_works(client, make_tenant):
    _, headers = make_tenant()
    made = _new_key(client, headers)
    raw = made["api_key"]
    assert raw.startswith("vs_") and made["active"] is True and made["current"] is False
    with session_scope() as db:
        stored = db.get(ApiKey, uuid.UUID(made["id"]))
        assert stored.key_hash == hash_key(raw)  # only the hash is kept
    listed = client.get("/v1/keys", headers=_bearer(raw)).json()
    assert raw not in json.dumps(listed)
    assert {k["id"] for k in listed if k["current"]} == {made["id"]}


def test_revoke_then_the_revoked_key_gets_401(client, make_tenant):
    _, headers = make_tenant()
    new = _new_key(client, headers)
    old_id = next(k["id"] for k in client.get("/v1/keys", headers=headers).json() if k["current"])
    r = client.post(f"/v1/keys/{old_id}/revoke", headers=_bearer(new["api_key"]))
    assert r.status_code == 200, r.text
    assert r.json()["active"] is False and r.json()["revoked_at"]
    assert client.get("/v1/keys", headers=headers).status_code == 401
    assert client.get("/v1/keys", headers=_bearer(new["api_key"])).status_code == 200


def test_revoking_an_already_revoked_key_changes_nothing(client, make_tenant):
    _, headers = make_tenant()
    new = _new_key(client, headers)
    other = _new_key(client, headers)
    first = client.post(f"/v1/keys/{other['id']}/revoke", headers=_bearer(new["api_key"])).json()
    again = client.post(f"/v1/keys/{other['id']}/revoke", headers=_bearer(new["api_key"]))
    assert again.status_code == 200 and again.json()["revoked_at"] == first["revoked_at"]


def test_another_tenants_key_is_404(client, make_tenant):
    _, mine = make_tenant("mine")
    _, theirs = make_tenant("theirs")
    _new_key(client, theirs)  # theirs has a spare key, so only tenancy can refuse the call
    their_id = client.get("/v1/keys", headers=theirs).json()[0]["id"]
    assert client.post(f"/v1/keys/{their_id}/revoke", headers=mine).status_code == 404
    assert client.post(f"/v1/keys/{uuid.uuid4()}/revoke", headers=mine).status_code == 404
    assert client.get("/v1/keys", headers=theirs).status_code == 200


def test_revoking_the_key_in_use_needs_confirm_self(client, make_tenant):
    _, headers = make_tenant()
    _new_key(client, headers)  # a spare, so the last-key rule does not apply
    mine = next(k["id"] for k in client.get("/v1/keys", headers=headers).json() if k["current"])
    r = client.post(f"/v1/keys/{mine}/revoke", headers=headers)
    assert r.status_code == 409 and "confirm_self" in r.json()["detail"]
    assert client.get("/v1/keys", headers=headers).status_code == 200  # still valid
    r = client.post(f"/v1/keys/{mine}/revoke", params={"confirm_self": "true"}, headers=headers)
    assert r.status_code == 200
    assert client.get("/v1/keys", headers=headers).status_code == 401


def test_the_last_active_key_cannot_be_revoked(client, make_tenant):
    _, headers = make_tenant()
    mine = client.get("/v1/keys", headers=headers).json()[0]["id"]
    r = client.post(f"/v1/keys/{mine}/revoke", params={"confirm_self": "true"}, headers=headers)
    assert r.status_code == 409 and "last active key" in r.json()["detail"]
    assert client.get("/v1/keys", headers=headers).status_code == 200


def test_active_keys_are_capped(client, make_tenant, monkeypatch):
    from video_studio import api

    monkeypatch.setattr(api, "MAX_ACTIVE_KEYS", 2)
    _, headers = make_tenant()
    _new_key(client, headers)
    r = client.post("/v1/keys", headers=headers)
    assert r.status_code == 409 and "revoke one" in r.json()["detail"]


def test_create_and_revoke_write_audit_events_without_secrets(client, make_tenant, audit_log):
    _, headers = make_tenant()
    new = _new_key(client, headers)
    client.post(f"/v1/keys/{new['id']}/revoke", headers=headers)
    events = {e["msg"]: e for e in audit_log() if e["msg"].startswith("api_key.")}
    assert events["api_key.created"]["credential_id"] == new["id"]
    assert events["api_key.revoked"]["credential_id"] == new["id"]
    assert events["api_key.revoked"]["self_revoke"] is False
    assert new["api_key"] not in json.dumps(audit_log())


def test_operator_revoke_key_command(make_tenant, capsys):
    from video_studio import cli

    tenant_id, headers = make_tenant()
    with session_scope() as db:
        key_id = str(db.execute(select(ApiKey.id).where(ApiKey.tenant_id == uuid.UUID(tenant_id))).scalar_one())
    assert cli.main(["revoke-key", key_id]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["id"] == key_id and out["tenant_id"] == tenant_id and out["revoked_at"]
    assert out["active_keys_left"] == 0
    with session_scope() as db:
        assert db.get(ApiKey, uuid.UUID(key_id)).revoked_at is not None
    assert cli.main(["revoke-key", str(uuid.uuid4())]) == 1
    assert cli.main(["revoke-key", "not-a-uuid"]) == 2


def test_operator_create_key_command(client, make_tenant, capsys, audit_log):
    from video_studio import cli

    tenant_id, _ = make_tenant()
    assert cli.main(["create-key", tenant_id]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["tenant_id"] == tenant_id and out["api_key"].startswith("vs_")
    (event,) = [e for e in audit_log() if e["msg"] == "api_key.created"]
    assert event["credential_id"] == out["id"] and event["via"] == "operator" and event["tenant"] == tenant_id
    assert out["api_key"] not in json.dumps(audit_log())
    assert client.get("/v1/keys", headers=_bearer(out["api_key"])).status_code == 200
    assert cli.main(["create-key", str(uuid.uuid4())]) == 1
