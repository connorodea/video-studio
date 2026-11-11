"""Security regression tests for Fish Agent preview loopback/origin isolation and webhook auth."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from starlette.requests import Request

from video_studio import api as _api_init
from video_studio import fish_agent_api as fa_api_mod
from video_studio.api import app, current_tenant, get_session
from video_studio.config import Settings, get_settings
from video_studio.fish_agent import clear_seen_events, sign_fish_webhook

del _api_init

_PREVIEW_KEY_ENV = "_".join(("VS", "LOCAL_PREVIEW_KEY_FILE"))


class _DummySession:
    def rollback(self) -> None:
        pass


@pytest.fixture
def api_client(monkeypatch):
    """FastAPI TestClient with tenant & session overrides so route tests run without Postgres."""
    tenant_id = uuid.uuid4()
    app.dependency_overrides[current_tenant] = lambda: tenant_id
    app.dependency_overrides[get_session] = lambda: _DummySession()
    monkeypatch.setattr(fa_api_mod, "spend_llm_call", lambda *args, **kwargs: None)
    monkeypatch.setattr(fa_api_mod, "list_jobs", lambda **_: [])
    monkeypatch.setattr(fa_api_mod, "list_drafts", lambda **_: [])
    clear_seen_events()
    try:
        with TestClient(app) as client:
            client.test_tenant_id = tenant_id  # type: ignore[attr-defined]
            yield client
    finally:
        app.dependency_overrides.pop(current_tenant, None)
        app.dependency_overrides.pop(get_session, None)
        clear_seen_events()


def _make_production_settings(**overrides) -> Settings:
    params = {
        "_env_file": None,
        "vs_env": "production",
        "signing_secret": "s" * 32,
        "public_base_url": "https://studio.example.com",
        "metrics_token": "metrics-check-token",
    }
    params.update(overrides)
    return Settings(**params)


def test_preview_disabled_in_production_even_on_loopback_or_bearer(api_client, monkeypatch, tmp_path: Path):
    """Fix 1: Preview HTML, session, feed, and local key loader must refuse to operate in production."""
    key_file = tmp_path / "api-key"
    key_file.write_text("vs_local_preview_demo_111\n", encoding="utf-8")
    monkeypatch.setenv(_PREVIEW_KEY_ENV, str(key_file))

    tenant_calls = 0

    def _spy_tenant(*_args, **_kwargs):
        nonlocal tenant_calls
        tenant_calls += 1
        return api_client.test_tenant_id

    monkeypatch.setattr(fa_api_mod, "current_tenant", _spy_tenant)

    prod_settings = _make_production_settings(fish_api_key="fk_demo", fish_agent_id="ag_demo")
    stub_env_settings = SimpleNamespace(
        env="production",
        vs_env="development",
        data_dir=tmp_path,
        database_url="postgresql+psycopg://u:p@localhost:5432/db",
        fish_api_key="fk_demo",
        fish_agent_id="ag_demo",
        fish_webhook_secret="",
    )

    for settings_obj in (prod_settings, stub_env_settings):
        monkeypatch.setattr(fa_api_mod, "get_settings", lambda s=settings_obj: s)
        assert fa_api_mod._load_local_preview_api_key() is None

        assert api_client.get("/fish-agent/preview").status_code == 404
        assert (
            api_client.post(
                "/fish-agent/preview/session",
                json={"client_timezone": "UTC"},
                headers={"Authorization": "Bearer vs_override_demo_222"},
            ).status_code
            == 404
        )
        assert (
            api_client.get(
                "/fish-agent/preview/feed",
                headers={"Authorization": "Bearer vs_override_demo_222"},
            ).status_code
            == 404
        )

    assert tenant_calls == 0


@pytest.mark.parametrize(
    "bad_headers",
    [
        {"Cf-Ray": "8a000000-DEN"},
        {"Cf-Connecting-Ip": "203.0.113.10"},
        {"X-Forwarded-For": "203.0.113.10"},
        {"X-Forwarded-Host": "fish-preview.example.com"},
        {"X-Forwarded-Proto": "https"},
        {"Forwarded": "for=203.0.113.10;proto=https"},
        {"True-Client-Ip": "203.0.113.10"},
        {"X-Real-Ip": "203.0.113.10"},
        {"Host": "fish-preview.example.com"},
    ],
)
def test_preview_bearer_cannot_bypass_tunnel_or_host_guards(api_client, monkeypatch, bad_headers):
    """Fix 2a: Tunneled or non-loopback Host requests carrying Bearer auth must 404 before current_tenant."""
    tenant_calls = 0

    def _spy_tenant(*_args, **_kwargs):
        nonlocal tenant_calls
        tenant_calls += 1
        return api_client.test_tenant_id

    monkeypatch.setattr(fa_api_mod, "current_tenant", _spy_tenant)

    headers = {**bad_headers, "Authorization": "Bearer vs_override_demo_222"}
    assert (
        api_client.post("/fish-agent/preview/session", json={"client_timezone": "UTC"}, headers=headers).status_code
        == 404
    )
    assert api_client.get("/fish-agent/preview/feed", headers=headers).status_code == 404
    assert tenant_calls == 0


def test_preview_bearer_cannot_bypass_remote_client_ip_guard(monkeypatch):
    """Fix 2b: Non-loopback client socket addresses carrying Bearer auth must 404 before current_tenant."""
    tenant_calls = 0

    def _spy_tenant(*_args, **_kwargs):
        nonlocal tenant_calls
        tenant_calls += 1
        return uuid.uuid4()

    app.dependency_overrides[get_session] = lambda: _DummySession()
    monkeypatch.setattr(fa_api_mod, "current_tenant", _spy_tenant)
    try:
        with TestClient(app, client=("203.0.113.99", 50123)) as remote_client:
            headers = {"Authorization": "Bearer vs_override_demo_222"}
            assert (
                remote_client.post(
                    "/fish-agent/preview/session", json={"client_timezone": "UTC"}, headers=headers
                ).status_code
                == 404
            )
            assert remote_client.get("/fish-agent/preview/feed", headers=headers).status_code == 404
    finally:
        app.dependency_overrides.pop(get_session, None)

    assert tenant_calls == 0


@pytest.mark.parametrize(
    "cross_headers",
    [
        {"Origin": "https://evil.example"},
        {"Origin": "null"},
        {"Sec-Fetch-Site": "cross-site"},
        {"Referer": "https://evil.example/attack"},
        {"Referer": "//evil.example/attack"},
        {"Referer": "javascript:alert(1)"},
        {"Referer": "not-a-url"},
        {"Referer": "http://[::1:bad/path"},
    ],
)
def test_preview_same_origin_and_referer_enforced_before_bearer(api_client, monkeypatch, cross_headers):
    """Fix 2c: Cross-origin Origin, Sec-Fetch-Site, and invalid/external Referer must 403 even with Bearer auth."""
    tenant_calls = 0

    def _spy_tenant(*_args, **_kwargs):
        nonlocal tenant_calls
        tenant_calls += 1
        return api_client.test_tenant_id

    monkeypatch.setattr(fa_api_mod, "current_tenant", _spy_tenant)

    headers = {**cross_headers, "Authorization": "Bearer vs_override_demo_222"}
    r_sess = api_client.post("/fish-agent/preview/session", json={"client_timezone": "UTC"}, headers=headers)
    assert r_sess.status_code == 403
    assert "cross-origin" in r_sess.json()["detail"]

    r_feed = api_client.get("/fish-agent/preview/feed", headers=headers)
    assert r_feed.status_code == 403
    assert "cross-origin" in r_feed.json()["detail"]
    assert tenant_calls == 0


def test_preview_allows_loopback_referer_when_origin_absent(api_client, monkeypatch):
    """Fix 2d: Valid loopback Referer headers pass same-origin validation when Origin is omitted."""
    tenant_calls = 0

    def _spy_tenant(*_args, **_kwargs):
        nonlocal tenant_calls
        tenant_calls += 1
        return api_client.test_tenant_id

    monkeypatch.setattr(fa_api_mod, "current_tenant", _spy_tenant)

    for good_referer in (
        "http://127.0.0.1:8000/fish-agent/preview",
        "http://localhost:3100/fish-agent/preview",
        "http://testserver/fish-agent/preview",
    ):
        r_feed = api_client.get(
            "/fish-agent/preview/feed",
            headers={
                "Authorization": "Bearer vs_override_demo_222",
                "Referer": good_referer,
            },
        )
        assert r_feed.status_code == 200
        assert r_feed.json() == {"mode": "override", "jobs": [], "drafts": []}

    assert tenant_calls == 3


def test_load_local_preview_api_key_refuses_symlinks(monkeypatch, tmp_path: Path):
    """Fix 3: Symlinked key files and symlinked data_dir paths must never be read."""
    target_secret = tmp_path / "outside-secret.txt"
    target_secret.write_text("vs_symlink_target_key_333\n", encoding="utf-8")

    # 1. Explicit env path is a symlink -> refused; regular file -> accepted
    symlink_explicit = tmp_path / "explicit-link"
    symlink_explicit.symlink_to(target_secret)
    monkeypatch.setenv(_PREVIEW_KEY_ENV, str(symlink_explicit))
    assert fa_api_mod._load_local_preview_api_key() is None

    monkeypatch.setenv(_PREVIEW_KEY_ENV, str(target_secret))
    assert fa_api_mod._load_local_preview_api_key() == "vs_symlink_target_key_333"
    monkeypatch.delenv(_PREVIEW_KEY_ENV, raising=False)

    # 2. Candidate `<data_dir.parent>/api-key` is a symlink -> refused
    preview_root = tmp_path / "preview-root"
    real_data_dir = preview_root / "data"
    real_data_dir.mkdir(parents=True)
    (preview_root / "api-key").symlink_to(target_secret)

    stub_settings = SimpleNamespace(
        vs_env="development",
        data_dir=real_data_dir,
        database_url="postgresql+psycopg://u:p@localhost:5432/db",
    )
    monkeypatch.setattr(fa_api_mod, "get_settings", lambda: stub_settings)
    assert fa_api_mod._load_local_preview_api_key() is None

    # 3. `data_dir` itself is a symlink whose target parent contains a real `api-key` -> refused
    decoy_parent = tmp_path / "decoy-parent"
    decoy_data = decoy_parent / "data"
    decoy_data.mkdir(parents=True)
    (decoy_parent / "api-key").write_text("vs_decoy_parent_key_444\n", encoding="utf-8")
    symlink_data_dir = tmp_path / "symlink-data-dir"
    symlink_data_dir.symlink_to(decoy_data)

    stub_symlink_dir = SimpleNamespace(
        vs_env="development",
        data_dir=symlink_data_dir,
        database_url="postgresql+psycopg://u:p@localhost:5432/db",
    )
    monkeypatch.setattr(fa_api_mod, "get_settings", lambda: stub_symlink_dir)
    assert fa_api_mod._load_local_preview_api_key() is None


def test_webhook_payload_size_cap_enforced_on_inbound_and_events(api_client, monkeypatch):
    """Fix 4a: Webhook bodies over 262,144 bytes (Content-Length or streamed chunks) must fail with 413."""
    secret = "whsec_cap_check_demo"
    monkeypatch.setattr(get_settings(), "fish_webhook_secret", secret)
    now_ts = int(time.time())

    # Exact 262,144-byte JSON payload succeeds when signed
    prefix = b'{"event_type":"call.ended","event_id":"evt_cap_ok","pad":"'
    suffix = b'"}'
    exact_body = prefix + (b"x" * (262_144 - len(prefix) - len(suffix))) + suffix
    assert len(exact_body) == 262_144
    sig_ok = sign_fish_webhook(secret, now_ts, exact_body)
    r_ok = api_client.post(
        "/v1/fish-agent/webhooks/events",
        content=exact_body,
        headers={"X-Fish-Webhook-Signature": sig_ok, "Content-Type": "application/json"},
    )
    assert r_ok.status_code == 200

    # 262,145-byte body fails with 413 on both webhook routes before HMAC/JSON
    too_big = prefix + (b"x" * (262_145 - len(prefix) - len(suffix))) + suffix
    assert len(too_big) == 262_145
    for route in ("/v1/fish-agent/webhooks/inbound", "/v1/fish-agent/webhooks/events"):
        r_big = api_client.post(
            route,
            content=too_big,
            headers={"Content-Type": "application/json"},
        )
        assert r_big.status_code == 413
        assert "maximum size" in r_big.json()["detail"]

    # Chunked generator without upfront Content-Length returns 413 on HTTP route
    r_stream = api_client.post(
        "/v1/fish-agent/webhooks/inbound",
        content=(b"a" * 65_536 for _ in range(10)),
        headers={"Content-Type": "application/json"},
    )
    assert r_stream.status_code == 413

    # Direct ASGI stream check: _read_webhook_body aborts receive() on chunk 5 without draining chunks 6..10
    receive_calls = 0

    async def _chunked_receive():
        nonlocal receive_calls
        receive_calls += 1
        return {
            "type": "http.request",
            "body": b"a" * 65_536,
            "more_body": receive_calls < 10,
        }

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/v1/fish-agent/webhooks/inbound",
        "headers": [(b"content-type", b"application/json")],
    }
    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(fa_api_mod._read_webhook_body(Request(scope, _chunked_receive)))
    assert exc_info.value.status_code == 413
    assert receive_calls == 5


def test_webhook_missing_secret_fails_closed_in_prod_and_rejects_signature_in_dev(api_client, monkeypatch):
    """Fix 4b: Empty fish_webhook_secret returns 503 in production and 401 in dev when signature header is sent."""
    body = json.dumps(
        {
            "event_type": "call.ended",
            "event_id": "evt_unconfigured_1",
            "session_id": "sess_1",
            "from_number": "+14155550100",
            "channel": "whatsapp",
        }
    ).encode("utf-8")

    # 1. Production with empty fish_webhook_secret -> 503 fail-closed (both unsigned and signed)
    prod_settings = _make_production_settings(fish_webhook_secret="")
    monkeypatch.setattr(fa_api_mod, "get_settings", lambda: prod_settings)
    for route in ("/v1/fish-agent/webhooks/inbound", "/v1/fish-agent/webhooks/events"):
        r_prod_unsigned = api_client.post(route, content=body, headers={"Content-Type": "application/json"})
        assert r_prod_unsigned.status_code == 503
        assert "fish webhook secret is not configured" in r_prod_unsigned.json()["detail"]

        r_prod_signed = api_client.post(
            route,
            content=body,
            headers={
                "Content-Type": "application/json",
                "X-Fish-Webhook-Signature": "t=1760000000,v1=00000000",
            },
        )
        assert r_prod_signed.status_code == 503

    # 2. Development with empty fish_webhook_secret + supplied signature header -> 401
    dev_settings = Settings(_env_file=None, vs_env="development", fish_webhook_secret="")
    monkeypatch.setattr(fa_api_mod, "get_settings", lambda: dev_settings)
    for route in ("/v1/fish-agent/webhooks/inbound", "/v1/fish-agent/webhooks/events"):
        r_dev_sig = api_client.post(
            route,
            content=body,
            headers={
                "Content-Type": "application/json",
                "X-Fish-Webhook-Signature": "t=1760000000,v1=00000000",
            },
        )
        assert r_dev_sig.status_code == 401
        assert "webhook secret is not configured" in r_dev_sig.json()["detail"]

    # 3. Development with empty fish_webhook_secret and NO signature header -> 200 local dev convenience preserved
    for route in ("/v1/fish-agent/webhooks/inbound", "/v1/fish-agent/webhooks/events"):
        r_dev_plain = api_client.post(route, content=body, headers={"Content-Type": "application/json"})
        assert r_dev_plain.status_code == 200
