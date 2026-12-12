"""End-to-end backend tests for self-serve signup, login, sessions, password reset, Stripe webhooks, and 402 gating."""

import logging
import re
import time
import uuid
from urllib.parse import parse_qs

import pytest

from tests._billing import hook as _hook
from tests._billing import signed as _signed
from tests._billing import sub_event as _sub_event
from video_studio.auth import SESSION_COOKIE_NAME
from video_studio.db import Tenant, session_scope

pytestmark = pytest.mark.db


def _unique_email(prefix: str = "user") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}@example.com"


def _checkout_completed_event(
    tenant_id: str,
    customer: str,
    *,
    plan: str = "pro",
    subscription: str = "sub_chk_1",
    event_id: str | None = None,
) -> dict:
    return {
        "id": event_id or f"evt_{uuid.uuid4().hex[:8]}",
        "created": int(time.time()),
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "id": f"cs_test_{uuid.uuid4().hex[:8]}",
                "object": "checkout.session",
                "mode": "subscription",
                "payment_status": "paid",
                "client_reference_id": tenant_id,
                "customer": customer,
                "subscription": subscription,
                "metadata": {"tenant_id": tenant_id, "plan": plan},
            }
        },
    }


def _invoice_failed_event(
    tenant_id: str,
    customer: str,
    *,
    subscription: str | None = None,
    event_id: str | None = None,
) -> dict:
    obj: dict = {
        "id": f"in_test_{uuid.uuid4().hex[:8]}",
        "object": "invoice",
        "customer": customer,
        "subscription_details": {"metadata": {"tenant_id": tenant_id}},
    }
    if subscription is not None:
        obj["subscription"] = subscription
    return {
        "id": event_id or f"evt_{uuid.uuid4().hex[:8]}",
        "created": int(time.time()),
        "type": "invoice.payment_failed",
        "data": {"object": obj},
    }


def test_signup_creates_pending_payment_tenant_sets_cookie_and_logs_verification(client, caplog):
    email = _unique_email("signup")
    with caplog.at_level(logging.INFO, logger="video_studio.auth"):
        r = client.post(
            "/v1/auth/signup",
            json={"email": email, "password": "correct-horse-battery", "name": "Studio One", "mint_api_key": True},
        )
    assert r.status_code == 201
    data = r.json()
    assert data["email"] == email
    assert data["name"] == "Studio One"
    assert data["plan"] == "free"
    assert data["billing_status"] == "pending_payment"
    assert data["status"] == "pending_payment"
    assert data["active"] is False
    assert data["email_verified"] is False
    assert data["api_key"].startswith("vs_")
    assert data["pricing_url"].endswith("/pricing")
    assert SESSION_COOKIE_NAME in r.cookies

    # Verification link was logged and works once.
    match = re.search(r"verify-email\?token=([A-Za-z0-9_-]+)", caplog.text)
    assert match, f"expected verification link in logs, got: {caplog.text}"
    token = match.group(1)

    vr = client.post("/v1/auth/verify-email", json={"token": token})
    assert vr.status_code == 200 and vr.json() == {"verified": True, "email": email}
    # Reusing token fails.
    assert client.post("/v1/auth/verify-email", json={"token": token}).status_code == 400

    # Duplicate signup returns 409.
    dup = client.post("/v1/auth/signup", json={"email": email.upper(), "password": "another-password-1"})
    assert dup.status_code == 409


def test_login_logout_and_password_reset_flow(client, caplog):
    email = _unique_email("login")
    r = client.post("/v1/auth/signup", json={"email": email, "password": "initial-password-1"})
    assert r.status_code == 201

    # Wrong password -> 401
    bad = client.post("/v1/auth/login", json={"email": email, "password": "wrong-password"})
    assert bad.status_code == 401

    # Login mints API key and sets session cookie
    ok = client.post("/v1/auth/login", json={"email": email, "password": "initial-password-1", "mint_api_key": True})
    assert ok.status_code == 200
    body = ok.json()
    assert body["api_key"].startswith("vs_")
    assert body["billing_status"] == "pending_payment"
    session_cookie = ok.cookies.get(SESSION_COOKIE_NAME)
    assert session_cookie

    # Cookie authenticates /v1/auth/me
    me = client.get("/v1/auth/me", cookies={SESSION_COOKIE_NAME: session_cookie})
    assert me.status_code == 200 and me.json()["email"] == email and me.json()["auth_method"] == "session"

    # Logout revokes session
    lo = client.post("/v1/auth/logout", cookies={SESSION_COOKIE_NAME: session_cookie})
    assert lo.status_code == 200
    assert client.get("/v1/auth/me", cookies={SESSION_COOKIE_NAME: session_cookie}).status_code == 401

    # Log in again so we have a live session that password reset must revoke
    ok2 = client.post("/v1/auth/login", json={"email": email, "password": "initial-password-1"})
    sess2 = ok2.cookies.get(SESSION_COOKIE_NAME)
    assert sess2

    # Unknown email reset returns generic 200
    assert client.post("/v1/auth/password-reset/request", json={"email": "nobody@example.com"}).status_code == 200

    # Known email logs reset link
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="video_studio.auth"):
        rr = client.post("/v1/auth/password-reset/request", json={"email": email})
    assert rr.status_code == 200
    match = re.search(r"reset-password\?token=([A-Za-z0-9_-]+)", caplog.text)
    assert match
    reset_token = match.group(1)

    rc = client.post(
        "/v1/auth/password-reset/confirm",
        json={"token": reset_token, "new_password": "new-secure-password-2"},
    )
    assert rc.status_code == 200 and rc.json() == {"ok": True}
    # Existing session was revoked by password reset
    assert client.get("/v1/auth/me", cookies={SESSION_COOKIE_NAME: sess2}).status_code == 401
    # Old password fails; new password succeeds
    assert client.post("/v1/auth/login", json={"email": email, "password": "initial-password-1"}).status_code == 401
    assert client.post("/v1/auth/login", json={"email": email, "password": "new-secure-password-2"}).status_code == 200


def test_entitlement_gate_and_full_stripe_webhook_lifecycle(client, billing_env, monkeypatch):
    from video_studio.config import get_settings

    # Configure explicit Stripe price ID via env (no hard-coded prices).
    monkeypatch.setenv("VS_STRIPE_PRICE_PRO", "price_cfg_pro_test")
    get_settings.cache_clear()

    email = _unique_email("paywall")
    signup = client.post(
        "/v1/auth/signup",
        json={"email": email, "password": "paywall-password-1", "mint_api_key": True},
    )
    assert signup.status_code == 201
    body = signup.json()
    tid = body["tenant_id"]
    api_key = body["api_key"]
    headers = {"Authorization": f"Bearer {api_key}"}
    cookie = {SESSION_COOKIE_NAME: signup.cookies.get(SESSION_COOKIE_NAME)}

    # Non-auth/billing/health /v1 routes return 402 payment_required with standard envelope.
    for path in ("/v1/jobs", "/v1/templates", "/v1/account", "/v1/drafts"):
        res_key = client.get(path, headers=headers)
        assert res_key.status_code == 402, f"expected 402 on {path}, got {res_key.status_code}"
        detail = res_key.json()["detail"]
        assert detail["code"] == "payment_required"
        assert detail["billing_status"] == "pending_payment"
        assert detail["pricing_url"].endswith("/pricing")

        res_cookie = client.get(path, cookies=cookie)
        assert res_cookie.status_code == 402 and res_cookie.json()["detail"]["code"] == "payment_required"

    # Exempt routes stay accessible while pending_payment.
    assert client.get("/health").status_code == 200
    assert client.get("/v1/billing/plans").status_code == 200
    st = client.get("/v1/billing/status", headers=headers)
    assert st.status_code == 200 and st.json()["status"] == "pending_payment" and st.json()["active"] is False
    me = client.get("/v1/auth/me", headers=headers)
    assert me.status_code == 200 and me.json()["status"] == "pending_payment"

    # Checkout uses configured explicit price id and validated relative return paths.
    bad_path = client.post(
        "/v1/billing/checkout",
        json={"plan": "pro", "success_path": "//evil.example/steal"},
        headers=headers,
    )
    assert bad_path.status_code == 422

    chk = client.post(
        "/v1/billing/checkout",
        json={"plan": "pro", "success_path": "/billing/success", "cancel_path": "/billing/cancel"},
        headers=headers,
    )
    assert chk.status_code == 200 and chk.json()["url"].startswith("https://checkout.stripe.test")
    checkout_req = parse_qs(next(c for c in billing_env if c[1] == "/v1/checkout/sessions")[3])
    assert checkout_req["line_items[0][price]"] == ["price_cfg_pro_test"]
    assert checkout_req["success_url"][0].endswith("/billing/success")
    assert checkout_req["cancel_url"][0].endswith("/billing/cancel")

    with session_scope() as db:
        customer_id = db.get(Tenant, uuid.UUID(tid)).stripe_customer_id
    assert customer_id and customer_id.startswith("cus_")

    # 1) checkout.session.completed activates tenant (idempotent on replay).
    chk_evt = _checkout_completed_event(tid, customer_id, plan="pro", subscription="sub_life_1")
    payload, sig = _signed(chk_evt)
    w1 = _hook(client, payload, sig)
    assert w1.status_code == 200 and w1.json()["applied"] is True and w1.json()["status"] == "active"
    w1_replay = _hook(client, payload, sig)
    assert w1_replay.status_code == 200 and w1_replay.json()["applied"] is False

    # Now /v1 routes succeed!
    assert client.get("/v1/jobs", headers=headers).status_code == 200
    acct = client.get("/v1/account", headers=headers)
    assert acct.status_code == 200 and acct.json()["plan"] == "pro" and acct.json()["status"] == "active"

    # 2) invoice.payment_failed -> past_due -> 402 again.
    fail_evt = _invoice_failed_event(tid, customer_id, subscription="sub_life_1")
    fp, fsig = _signed(fail_evt)
    wf = _hook(client, fp, fsig)
    assert wf.status_code == 200 and wf.json()["applied"] is True and wf.json()["status"] == "past_due"
    blocked = client.get("/v1/jobs", headers=headers)
    assert blocked.status_code == 402 and blocked.json()["detail"]["billing_status"] == "past_due"

    # 3) customer.subscription.updated (active) -> reactivates tenant.
    t0 = int(time.time())
    sub_active = _sub_event(
        "customer.subscription.updated", tid, status="active", sub_id="sub_life_1", created=t0, customer=customer_id
    )
    sub_active["created"] = t0
    ap, asig = _signed(sub_active)
    wa = _hook(client, ap, asig)
    assert wa.status_code == 200 and wa.json()["applied"] is True
    assert client.get("/v1/jobs", headers=headers).status_code == 200

    # 4) customer.subscription.updated (past_due) -> past_due while keeping plan.
    sub_pd = _sub_event(
        "customer.subscription.updated", tid, status="past_due", sub_id="sub_life_1", created=t0, customer=customer_id
    )
    sub_pd["created"] = t0 + 10
    pdp, pdsig = _signed(sub_pd)
    wpd = _hook(client, pdp, pdsig)
    assert wpd.status_code == 200 and wpd.json()["applied"] is True and wpd.json()["status"] == "past_due"
    assert client.get("/v1/jobs", headers=headers).status_code == 402

    # 5) customer.subscription.deleted -> cancelled + free + 402.
    sub_del = _sub_event(
        "customer.subscription.deleted", tid, status="canceled", sub_id="sub_life_1", created=t0, customer=customer_id
    )
    sub_del["created"] = t0 + 20
    dp, dsig = _signed(sub_del)
    wd = _hook(client, dp, dsig)
    assert wd.status_code == 200 and wd.json()["applied"] is True and wd.json()["plan"] == "free"
    cancelled = client.get("/v1/jobs", headers=headers)
    assert cancelled.status_code == 402 and cancelled.json()["detail"]["billing_status"] == "cancelled"
