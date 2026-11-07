"""Stripe webhook events apply once and in order (F3)."""

import time
import uuid

import pytest
from sqlalchemy import select

from tests.test_billing_api import _hook, _signed, _sub_event
from tests.test_billing_api import billing_env as _billing_env
from video_studio.db import StripeEvent, Tenant, session_scope

pytestmark = pytest.mark.db
billing_env = _billing_env  # the shared fixture: Stripe mocked, webhook secret set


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


@pytest.mark.usefixtures("billing_env")
def test_late_update_after_delete_keeps_tenant_free(client, make_tenant):
    tid, _ = make_tenant("late", plan="free")
    t0 = int(time.time()) - 100
    assert _send(client, _event("customer.subscription.created", tid, "sub_a", t0)).json()["plan"] == "pro"
    assert _send(client, _event("customer.subscription.deleted", tid, "sub_a", t0 + 20)).json()["plan"] == "free"
    late = _send(client, _event("customer.subscription.updated", tid, "sub_a", t0 + 10))
    assert late.status_code == 200 and late.json()["applied"] is False
    assert _tenant(tid).plan == "free"


@pytest.mark.usefixtures("billing_env")
def test_same_event_id_applies_once(client, make_tenant):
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


@pytest.mark.usefixtures("billing_env")
def test_deleting_old_subscription_after_upgrade_keeps_plan(client, make_tenant):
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


@pytest.mark.usefixtures("billing_env")
def test_update_changes_plan_and_stores_ids(client, make_tenant):
    tid, _ = make_tenant("normal", plan="free")
    t0 = int(time.time()) - 100
    r = _send(client, _event("customer.subscription.updated", tid, "sub_n", t0))
    assert r.status_code == 200 and r.json() == {"received": True, "applied": True, "plan": "pro"}
    tenant = _tenant(tid)
    assert tenant.plan == "pro"
    assert tenant.stripe_subscription_id == "sub_n"
    assert tenant.plan_event_created == t0


@pytest.mark.usefixtures("billing_env")
def test_bad_signature_is_rejected_and_not_recorded(client, make_tenant):
    tid, _ = make_tenant("badsig", plan="free")
    event = _event("customer.subscription.created", tid, "sub_x", int(time.time()))
    payload, sig = _signed(event, secret="wrong")
    assert _hook(client, payload, sig).status_code == 400
    assert _tenant(tid).plan == "free"
    with session_scope() as db:
        assert db.get(StripeEvent, event["id"]) is None


def test_migration_0028_downgrades_and_upgrades_cleanly(database):
    from pathlib import Path

    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine, inspect

    root = Path(__file__).resolve().parents[1]
    cfg = Config(str(root / "alembic.ini"))
    cfg.set_main_option("script_location", str(root / "migrations"))
    engine = create_engine(database)

    def shape() -> tuple[set[str], bool]:
        insp = inspect(engine)
        return {c["name"] for c in insp.get_columns("tenants")}, insp.has_table("stripe_events")

    try:
        command.downgrade(cfg, "0025")
        cols, has_events = shape()
        assert "stripe_subscription_id" not in cols and "plan_event_created" not in cols and not has_events
        command.upgrade(cfg, "head")
        cols, has_events = shape()
        assert {"stripe_subscription_id", "plan_event_created"} <= cols and has_events
        command.check(cfg)
    finally:
        command.upgrade(cfg, "head")
        engine.dispose()
