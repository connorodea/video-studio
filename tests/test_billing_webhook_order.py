"""Stripe webhook events apply once and in order (F3)."""

import time
import uuid

import pytest
from sqlalchemy import select

from tests._billing import hook as _hook
from tests._billing import signed as _signed
from tests._billing import sub_event as _sub_event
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
def test_old_subscription_update_does_not_take_over_tenant(client, make_tenant):
    tid, _ = make_tenant("takeover", plan="free")
    t0 = int(time.time()) - 100
    _send(client, _event("customer.subscription.created", tid, "sub_old", t0))
    new = _event("customer.subscription.created", tid, "sub_new", t0 + 10)
    new["data"]["object"]["items"]["data"][0]["price"]["lookup_key"] = "vs_business_monthly"
    assert _send(client, new).json()["plan"] == "business"
    # sub_old is still active on Stripe's side; its update must not move the tenant off sub_new.
    late_update = _send(client, _event("customer.subscription.updated", tid, "sub_old", t0 + 20))
    assert late_update.status_code == 200 and late_update.json()["applied"] is False
    tenant = _tenant(tid)
    assert tenant.plan == "business" and tenant.stripe_subscription_id == "sub_new"
    # Cancelling sub_old later must not downgrade the business tenant either.
    assert _send(client, _event("customer.subscription.deleted", tid, "sub_old", t0 + 30)).json()["applied"] is False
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
    """Runs against a throwaway database so the shared test DB is never downgraded."""
    import os
    import uuid
    from pathlib import Path

    from alembic import command
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    from sqlalchemy import create_engine, inspect, text
    from sqlalchemy.engine import make_url

    from video_studio.config import get_settings
    from video_studio.db import get_engine

    url = make_url(database)
    scratch = f"vs_mig_0028_{uuid.uuid4().hex[:10]}"
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text(f'CREATE DATABASE "{scratch}"'))
    admin.dispose()

    root = Path(__file__).resolve().parents[1]
    cfg = Config(str(root / "alembic.ini"))
    cfg.set_main_option("script_location", str(root / "migrations"))
    step_back = ScriptDirectory.from_config(cfg).get_revision("0028").down_revision

    previous = os.environ.get("VS_DATABASE_URL")
    os.environ["VS_DATABASE_URL"] = url.set(database=scratch).render_as_string(hide_password=False)
    get_settings.cache_clear()
    get_engine.cache_clear()
    engine = get_engine()

    def shape() -> tuple[set[str], bool]:
        insp = inspect(engine)
        return {c["name"] for c in insp.get_columns("tenants")}, insp.has_table("stripe_events")

    try:
        command.upgrade(cfg, "head")
        command.downgrade(cfg, step_back)
        cols, has_events = shape()
        assert "stripe_subscription_id" not in cols and "plan_event_created" not in cols and not has_events
        command.upgrade(cfg, "head")
        cols, has_events = shape()
        assert {"stripe_subscription_id", "plan_event_created"} <= cols and has_events
        command.check(cfg)
    finally:
        engine.dispose()
        get_engine.cache_clear()
        if previous is None:
            os.environ.pop("VS_DATABASE_URL", None)
        else:
            os.environ["VS_DATABASE_URL"] = previous
        get_settings.cache_clear()
        admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
        with admin.connect() as c:
            c.execute(text(f'DROP DATABASE IF EXISTS "{scratch}" WITH (FORCE)'))
        admin.dispose()
