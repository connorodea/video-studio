import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from urllib.parse import parse_qs

import pytest

from tests._billing import bind_customer
from tests._billing import hook as _hook
from tests._billing import signed as _signed
from tests._billing import sub_event as _sub_event
from video_studio.billing import StripeClient
from video_studio.db import Tenant, session_scope

pytestmark = pytest.mark.db


def test_checkout_creates_customer_once_and_returns_url(client, make_tenant, billing_env):
    tid, h = make_tenant("bill", plan="free")
    r1 = client.post("/v1/billing/checkout", json={"plan": "pro"}, headers=h)
    r2 = client.post("/v1/billing/checkout", json={"plan": "pro"}, headers=h)
    assert r1.status_code == r2.status_code == 200 and r1.json()["url"].startswith("https://checkout.stripe.test")
    assert sum(1 for c in billing_env if c[1] == "/v1/customers") == 1
    assert sum(1 for c in billing_env if c[0] == "POST" and c[1] == "/v1/checkout/sessions") == 1
    conflict = client.post("/v1/billing/checkout", json={"plan": "business"}, headers=h)
    assert conflict.status_code == 409
    assert "already open" in conflict.json()["detail"]
    with session_scope() as db:
        assert db.get(Tenant, uuid.UUID(tid)).stripe_customer_id.startswith("cus_")
    checkout = next(c for c in billing_env if c[0] == "POST" and c[1] == "/v1/checkout/sessions")
    assert "client_reference_id=" + tid in checkout[3] and "mode=subscription" in checkout[3]
    prices = next(c for c in billing_env if c[1] == "/v1/prices")
    assert "vs_pro_monthly" in prices[2]
    assert client.post("/v1/billing/checkout", json={"plan": "enterprise"}, headers=h).status_code == 422


def test_portal_requires_customer(client, make_tenant, billing_env):
    _, h = make_tenant("portal", plan="free")
    assert client.post("/v1/billing/portal", headers=h).status_code == 409
    client.post("/v1/billing/checkout", json={"plan": "business"}, headers=h)
    assert client.post("/v1/billing/portal", headers=h).json()["url"].startswith("https://portal.stripe.test")


def test_checkout_and_portal_send_the_billing_return_urls(client, make_tenant, billing_env):
    from video_studio.config import get_settings

    s = get_settings()
    # The test env sets VS_PUBLIC_BASE_URL=http://testserver, so the return URLs derive from it (UPS-677).
    assert s.billing_success_url == "http://testserver/?billing=success"
    _, h = make_tenant("urls", plan="free")
    client.post("/v1/billing/checkout", json={"plan": "pro"}, headers=h)
    client.post("/v1/billing/portal", headers=h)
    checkout = parse_qs(next(c for c in billing_env if c[0] == "POST" and c[1] == "/v1/checkout/sessions")[3])
    assert checkout["success_url"] == [s.billing_success_url]
    assert checkout["cancel_url"] == [s.billing_cancel_url]
    portal = parse_qs(next(c for c in billing_env if c[1] == "/v1/billing_portal/sessions")[3])
    assert portal["return_url"] == [s.billing_success_url]


def test_billing_is_isolated_between_tenants(client, make_tenant, billing_env):
    ta, ha = make_tenant("iso-a", plan="free")
    tb, hb = make_tenant("iso-b", plan="free")
    assert client.post("/v1/billing/checkout", json={"plan": "pro"}, headers=ha).status_code == 200
    # Tenant B has no customer yet, so its portal is refused and never reaches Stripe with A's customer.
    assert client.post("/v1/billing/portal", headers=hb).status_code == 409
    assert client.post("/v1/billing/checkout", json={"plan": "pro"}, headers=hb).status_code == 200
    checkouts = [parse_qs(c[3]) for c in billing_env if c[0] == "POST" and c[1] == "/v1/checkout/sessions"]
    assert [c["client_reference_id"] for c in checkouts] == [[ta], [tb]]
    cust_a, cust_b = checkouts[0]["customer"], checkouts[1]["customer"]
    assert cust_a != cust_b
    assert client.post("/v1/billing/portal", headers=ha).status_code == 200
    portal_a = parse_qs(next(c for c in billing_env if c[1] == "/v1/billing_portal/sessions")[3])
    assert portal_a["customer"] == cust_a


def test_webhook_switches_plan_and_rejects_bad_signatures(client, make_tenant, billing_env):
    tid, h = make_tenant("hook", plan="free")
    bind_customer(tid)
    payload, sig = _signed(_sub_event("customer.subscription.created", tid, sub_id="sub_api"))
    r = client.post("/v1/billing/webhook", content=payload, headers={"Stripe-Signature": sig})
    assert r.status_code == 200 and r.json()["plan"] == "pro"
    with session_scope() as db:
        assert db.get(Tenant, uuid.UUID(tid)).plan == "pro"
    bad_payload, bad_sig = _signed(_sub_event("customer.subscription.deleted", tid, sub_id="sub_api"), secret="wrong")
    assert _hook(client, bad_payload, bad_sig).status_code == 400
    old_payload, old_sig = _signed(
        _sub_event("customer.subscription.deleted", tid, sub_id="sub_api"), ts=int(time.time()) - 3600
    )
    assert _hook(client, old_payload, old_sig).status_code == 400
    with session_scope() as db:
        assert db.get(Tenant, uuid.UUID(tid)).plan == "pro"
    payload, sig = _signed(_sub_event("customer.subscription.deleted", tid, sub_id="sub_api"))
    assert _hook(client, payload, sig).json()["plan"] == "free"
    unknown, usig = _signed(_sub_event("customer.subscription.created", str(uuid.uuid4())))
    assert _hook(client, unknown, usig).json()["applied"] is False


def test_billing_unconfigured_returns_503(client, make_tenant):
    _, h = make_tenant("nobill")
    assert client.post("/v1/billing/checkout", json={"plan": "pro"}, headers=h).status_code == 503


def test_checkout_stripe_error_text_is_not_echoed(client, make_tenant, billing_env, monkeypatch):
    from video_studio.billing import BillingError

    def refuse(self, tenant_id, name, idempotency_key):
        raise BillingError("stripe error: Invalid name: SEC9-MARKER-do-not-echo-7f3a", status=502)

    monkeypatch.setattr(StripeClient, "create_customer", refuse)
    _, h = make_tenant()
    r = client.post("/v1/billing/checkout", json={"plan": "pro"}, headers=h)
    assert r.status_code == 502
    assert "SEC9-MARKER" not in r.text


def test_checkout_attempt_key_is_stable_and_tenant_scoped(client, make_tenant, billing_env, monkeypatch):
    calls = []
    original = StripeClient.create_receipted_checkout

    def capture(self, customer_id, price_id, success_url, cancel_url, tenant_id, plan, attempt):
        calls.append((tenant_id, attempt, plan))
        return original(self, customer_id, price_id, success_url, cancel_url, tenant_id, plan, attempt)

    monkeypatch.setattr(StripeClient, "create_receipted_checkout", capture)
    attempt = str(uuid.uuid4())
    ta, ha = make_tenant("attempt-a", plan="free")
    tb, hb = make_tenant("attempt-b", plan="free")
    for headers in (ha, ha, hb):
        response = client.post(
            "/v1/billing/checkout", json={"plan": "pro"}, headers={**headers, "Idempotency-Key": attempt}
        )
        assert response.status_code == 200
    assert calls == [(ta, attempt, "pro"), (tb, attempt, "pro")]
    invalid = client.post(
        "/v1/billing/checkout", json={"plan": "pro"}, headers={**ha, "Idempotency-Key": "invalid"}
    )
    assert invalid.status_code == 422
    assert len(calls) == 2


def test_checkout_provider_conflict_does_not_create_another_subscription(client, make_tenant, billing_env, monkeypatch):
    from video_studio.billing import BillingError

    def refuse(self, customer_id, plan):
        raise BillingError("a subscription already exists; manage it in the billing portal", status=409)

    monkeypatch.setattr(StripeClient, "reusable_subscription_checkout", refuse)
    _, h = make_tenant("provider-conflict", plan="free")
    response = client.post("/v1/billing/checkout", json={"plan": "pro"}, headers=h)
    assert response.status_code == 409
    assert "billing portal" in response.json()["detail"]
    assert not any(c[0] == "POST" and c[1] == "/v1/checkout/sessions" for c in billing_env)
    assert client.post("/v1/billing/portal", headers=h).status_code == 200


def test_checkout_respects_verified_subscription_when_provider_inventory_lags(client, make_tenant, billing_env):
    tid, headers = make_tenant("verified-subscription", plan="free")
    bind_customer(tid)
    payload, sig = _signed(_sub_event("customer.subscription.created", tid, sub_id="sub_existing"))
    assert _hook(client, payload, sig).json()["plan"] == "pro"
    response = client.post("/v1/billing/checkout", json={"plan": "business"}, headers=headers)
    assert response.status_code == 409
    assert "billing portal" in response.json()["detail"]
    assert not billing_env
    payload, sig = _signed(_sub_event("customer.subscription.deleted", tid, sub_id="sub_existing"))
    assert _hook(client, payload, sig).json()["plan"] == "free"
    assert client.post("/v1/billing/checkout", json={"plan": "business"}, headers=headers).status_code == 200


def test_concurrent_checkout_requests_reuse_one_open_session(client, make_tenant, billing_env):
    _, headers = make_tenant("concurrent-checkout", plan="free")
    barrier = Barrier(2)

    def submit():
        barrier.wait(timeout=10)
        return client.post(
            "/v1/billing/checkout",
            json={"plan": "pro"},
            headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(submit)
        second = pool.submit(submit)
        responses = [first.result(timeout=20), second.result(timeout=20)]
    assert [r.status_code for r in responses] == [200, 200], [r.text for r in responses]
    assert responses[0].json()["url"] == responses[1].json()["url"]
    assert sum(1 for c in billing_env if c[0] == "POST" and c[1] == "/v1/customers") == 1
    assert sum(1 for c in billing_env if c[0] == "POST" and c[1] == "/v1/checkout/sessions") == 1


def test_checkout_receipt_survives_lost_provider_response_and_new_client_key(client, make_tenant, billing_env, monkeypatch):
    from video_studio.billing import BillingError
    from video_studio.db import CheckoutAttempt

    tid, headers = make_tenant("lost-response", plan="free")
    key = uuid.uuid4()
    original = StripeClient.create_receipted_checkout

    def lose_response(self, *args, **kwargs):
        original(self, *args, **kwargs)
        raise BillingError("simulated lost provider response", status=503)

    monkeypatch.setattr(StripeClient, "create_receipted_checkout", lose_response)
    first = client.post(
        "/v1/billing/checkout", json={"plan": "pro"}, headers={**headers, "Idempotency-Key": str(key)}
    )
    assert first.status_code == 503
    with session_scope() as db:
        receipt = db.get(CheckoutAttempt, (uuid.UUID(tid), key))
        assert receipt is not None and receipt.session_id is None and receipt.retired_at_s is None

    retry = client.post(
        "/v1/billing/checkout", json={"plan": "pro"}, headers={**headers, "Idempotency-Key": str(uuid.uuid4())}
    )
    assert retry.status_code == 200, retry.text
    assert sum(1 for c in billing_env if c[0] == "POST" and c[1] == "/v1/checkout/sessions") == 1
    with session_scope() as db:
        receipt = db.get(CheckoutAttempt, (uuid.UUID(tid), key))
        assert receipt.session_id.startswith("cs_test_")
        assert db.get(Tenant, uuid.UUID(tid)).plan == "free"


def test_dashboard_billing_requires_test_mode_and_reports_verified_plan(client, make_tenant, billing_env, monkeypatch):
    from video_studio.config import get_settings

    tid, headers = make_tenant("dashboard-billing", plan="free")
    guarded = {**headers, "X-VS-Billing-Test-Only": "1", "Idempotency-Key": str(uuid.uuid4())}
    initial = client.get("/v1/account", headers=headers).json()
    assert initial["plan"] == "free"
    assert initial["billing"] == {"mode": "test", "has_customer": False}
    assert not billing_env
    assert client.post("/v1/billing/checkout", json={"plan": "pro"}, headers=guarded).status_code == 200
    assert client.post("/v1/billing/portal", headers=guarded).status_code == 200
    before_webhook = client.get("/v1/account", headers=headers).json()
    assert before_webhook["plan"] == "free"
    assert before_webhook["billing"] == {"mode": "test", "has_customer": True}
    with session_scope() as db:
        customer = db.get(Tenant, uuid.UUID(tid)).stripe_customer_id
    payload, signature = _signed(
        _sub_event("customer.subscription.created", tid, sub_id="sub_dashboard", customer=customer)
    )
    assert _hook(client, payload, signature).json()["plan"] == "pro"
    assert client.get("/v1/account", headers=headers).json()["plan"] == "pro"
    count = len(billing_env)
    with monkeypatch.context() as m:
        m.setenv("VS_STRIPE_SECRET_KEY", "sk_live_dummy")
        get_settings.cache_clear()
        try:
            held = client.get("/v1/account", headers=headers).json()
            assert held["billing"] == {"mode": "held", "has_customer": True}
            assert client.post("/v1/billing/checkout", json={"plan": "business"}, headers=guarded).status_code == 503
            assert client.post("/v1/billing/portal", headers=guarded).status_code == 503
            assert len(billing_env) == count
        finally:
            get_settings.cache_clear()
    get_settings.cache_clear()
