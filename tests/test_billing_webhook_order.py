"""Stripe webhook events apply once and in order (F3)."""

import time
import uuid

import pytest
from sqlalchemy import select

from tests.test_billing_api import _hook, _signed, _sub_event
from video_studio.db import StripeEvent, Tenant, session_scope

pytestmark = pytest.mark.db


def _event(kind: str, tid: str, sub_id: str, created: int, status: str = "active", event_id: str | None = None):
    event = _sub_event(kind, tid, status=status)
    event["data"]["object"]["id"] = sub_id
    event["created"] = created
    if event_id:
        event["id"] = event_id
    return event


def _send(client, event: dict):
    payload, sig = _signed(event)
    return _hook(client, payload, sig)


def _tenant(tid: str) -> Tenant:
    with session_scope() as db:
        tenant = db.get(Tenant, uuid.UUID(tid))
        db.expunge(tenant)
        return tenant


def test_late_update_after_delete_keeps_tenant_free(client, make_tenant, billing_env):
    tid, _ = make_tenant("late", plan="free")
    t0 = int(time.time()) - 100
    assert _send(client, _event("customer.subscription.created", tid, "sub_a", t0)).json()["plan"] == "pro"
    assert _send(client, _event("customer.subscription.deleted", tid, "sub_a", t0 + 20)).json()["plan"] == "free"
    late = _send(client, _event("customer.subscription.updated", tid, "sub_a", t0 + 10))
    assert late.status_code == 200 and late.json()["applied"] is False
    assert _tenant(tid).plan == "free"


def test_same_event_id_applies_once(client, make_tenant, billing_env):
    tid, _ = make_tenant("dupe", plan="free")
    t0 = int(time.time()) - 100
    evt_id = f"evt_{uuid.uuid4().hex}"
    first = _send(client, _event("customer.subscription.created", tid, "sub_b", t0, event_id=evt_id))
    assert first.json()["applied"] is True
    # Someone moves the plan by other means; a replay of the same event must not overwrite it.
    with session_scope() as db:
        db.get(Tenant, uuid.UUID(tid)).plan = "business"
    replay = _send(client, _event("customer.subscription.created", tid, "sub_b", t0, event_id=evt_id))
    assert replay.status_code == 200 and replay.json()["applied"] is False
    assert _tenant(tid).plan == "business"
    with session_scope() as db:
        assert db.execute(select(StripeEvent).where(StripeEvent.id == evt_id)).scalars().all() != []


def test_deleting_old_subscription_after_upgrade_keeps_plan(client, make_tenant, billing_env):
    tid, _ = make_tenant("upgrade", plan="free")
    t0 = int(time.time()) - 100
    _send(client, _event("customer.subscription.created", tid, "sub_old", t0))
    new = _event("customer.subscription.created", tid, "sub_new", t0 + 10)
    new["data"]["object"]["items"]["data"][0]["price"]["lookup_key"] = "vs_business_monthly"
    assert _send(client, new).json()["plan"] == "business"
    old_gone = _send(client, _event("customer.subscription.deleted", tid, "sub_old", t0 + 20))
    assert old_gone.status_code == 200 and old_gone.json()["applied"] is False
    tenant = _tenant(tid)
    assert tenant.plan == "business" and tenant.stripe_subscription_id == "sub_new"


def test_update_changes_plan_and_stores_ids(client, make_tenant, billing_env):
    tid, _ = make_tenant("normal", plan="free")
    t0 = int(time.time()) - 100
    r = _send(client, _event("customer.subscription.updated", tid, "sub_n", t0))
    assert r.status_code == 200 and r.json() == {"received": True, "applied": True, "plan": "pro"}
    tenant = _tenant(tid)
    assert tenant.plan == "pro"
    assert tenant.stripe_subscription_id == "sub_n"
    assert tenant.plan_event_created == t0


def test_bad_signature_is_rejected_and_not_recorded(client, make_tenant, billing_env):
    tid, _ = make_tenant("badsig", plan="free")
    event = _event("customer.subscription.created", tid, "sub_x", int(time.time()))
    payload, sig = _signed(event, secret="wrong")
    assert _hook(client, payload, sig).status_code == 400
    assert _tenant(tid).plan == "free"
    with session_scope() as db:
        assert db.get(StripeEvent, event["id"]) is None
