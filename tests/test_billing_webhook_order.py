"""Stripe webhook events apply once and in order (F3), and cannot be used to take over or mis-bind a tenant."""

import time
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select

from tests._billing import bind_customer
from tests._billing import hook as _hook
from tests._billing import signed as _signed
from tests._billing import sub_event as _sub_event
from video_studio.db import StripeEvent, Tenant, session_scope

pytestmark = pytest.mark.db

BUSINESS = "vs_business_monthly"


def _event(
    kind: str,
    tid: str,
    sub_id: str,
    created: int,
    status: str = "active",
    event_id: str | None = None,
    sub_created: int | None = None,
    lookup: str = "vs_pro_monthly",
):
    """`created` is the event time; `sub_created` is when the subscription itself was created (defaults to the
    event time, which is right for `created` events only)."""
    event = _sub_event(
        kind,
        tid,
        status=status,
        lookup=lookup,
        sub_id=sub_id,
        created=sub_created if sub_created is not None else created,
    )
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


def _bound(make_tenant, name: str, plan: str = "free") -> str:
    tid, _ = make_tenant(name, plan=plan)
    bind_customer(tid)
    return tid


@pytest.mark.usefixtures("billing_env")
def test_late_update_after_delete_keeps_tenant_free(client, make_tenant):
    tid = _bound(make_tenant, "late")
    t0 = int(time.time()) - 100
    assert _send(client, _event("customer.subscription.created", tid, "sub_a", t0)).json()["plan"] == "pro"
    assert _send(client, _event("customer.subscription.deleted", tid, "sub_a", t0 + 20)).json()["plan"] == "free"
    late = _send(client, _event("customer.subscription.updated", tid, "sub_a", t0 + 10))
    assert late.status_code == 200 and late.json()["applied"] is False
    assert _tenant(tid).plan == "free"


@pytest.mark.usefixtures("billing_env")
def test_same_event_id_applies_once(client, make_tenant):
    tid = _bound(make_tenant, "dupe")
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
    tid = _bound(make_tenant, "upgrade")
    t0 = int(time.time()) - 100
    _send(client, _event("customer.subscription.created", tid, "sub_old", t0))
    new = _event("customer.subscription.created", tid, "sub_new", t0 + 10, lookup=BUSINESS)
    assert _send(client, new).json()["plan"] == "business"
    old_gone = _send(client, _event("customer.subscription.deleted", tid, "sub_old", t0 + 20, sub_created=t0))
    assert old_gone.status_code == 200 and old_gone.json()["applied"] is False
    tenant = _tenant(tid)
    assert tenant.plan == "business" and tenant.stripe_subscription_id == "sub_new"


@pytest.mark.usefixtures("billing_env")
def test_old_subscription_update_does_not_take_over_tenant(client, make_tenant):
    tid = _bound(make_tenant, "takeover")
    t0 = int(time.time()) - 100
    _send(client, _event("customer.subscription.created", tid, "sub_old", t0))
    new = _event("customer.subscription.created", tid, "sub_new", t0 + 10, lookup=BUSINESS)
    assert _send(client, new).json()["plan"] == "business"
    # sub_old is still active on Stripe's side and was created before sub_new; its update must not take over.
    late_update = _send(client, _event("customer.subscription.updated", tid, "sub_old", t0 + 20, sub_created=t0))
    assert late_update.status_code == 200 and late_update.json()["applied"] is False
    tenant = _tenant(tid)
    assert tenant.plan == "business" and tenant.stripe_subscription_id == "sub_new"
    # Cancelling sub_old later must not downgrade the business tenant either.
    gone = _send(client, _event("customer.subscription.deleted", tid, "sub_old", t0 + 30, sub_created=t0))
    assert gone.json()["applied"] is False
    tenant = _tenant(tid)
    assert tenant.plan == "business" and tenant.stripe_subscription_id == "sub_new"


@pytest.mark.usefixtures("billing_env")
def test_update_changes_plan_and_stores_ids(client, make_tenant):
    tid = _bound(make_tenant, "normal")
    t0 = int(time.time()) - 100
    r = _send(client, _event("customer.subscription.updated", tid, "sub_n", t0))
    assert r.status_code == 200 and r.json() == {"received": True, "applied": True, "plan": "pro"}
    tenant = _tenant(tid)
    assert tenant.plan == "pro"
    assert tenant.stripe_subscription_id == "sub_n"
    assert tenant.plan_event_created == t0


@pytest.mark.usefixtures("billing_env")
def test_bad_signature_is_rejected_and_not_recorded(client, make_tenant):
    tid = _bound(make_tenant, "badsig")
    event = _event("customer.subscription.created", tid, "sub_x", int(time.time()))
    payload, sig = _signed(event, secret="wrong")
    assert _hook(client, payload, sig).status_code == 400
    assert _tenant(tid).plan == "free"
    with session_scope() as db:
        assert db.get(StripeEvent, event["id"]) is None


# --- cold-review findings (UPS-663) ---------------------------------------------------------------------------


@pytest.mark.usefixtures("billing_env")
def test_subscription_activated_after_3ds_takes_over(client, make_tenant):
    """F2: a replacement that starts `incomplete` (3DS/SCA) only reaches the tenant through `updated`."""
    tid = _bound(make_tenant, "sca")
    t0 = int(time.time()) - 100
    _send(client, _event("customer.subscription.created", tid, "sub_old", t0, sub_created=t0))
    pending = _event("customer.subscription.created", tid, "sub_new", t0 + 10, status="incomplete", lookup=BUSINESS)
    assert _send(client, pending).json()["applied"] is False
    paid = _send(
        client, _event("customer.subscription.updated", tid, "sub_new", t0 + 30, lookup=BUSINESS, sub_created=t0 + 10)
    )
    assert paid.json() == {"received": True, "applied": True, "plan": "business"}
    tenant = _tenant(tid)
    assert tenant.plan == "business" and tenant.stripe_subscription_id == "sub_new"


@pytest.mark.usefixtures("billing_env")
def test_update_delivered_before_created_for_new_subscription_is_not_lost(client, make_tenant):
    """F2: the newer subscription's update arrives first; the older `created` event must not roll it back."""
    tid = _bound(make_tenant, "ooo")
    t0 = int(time.time()) - 100
    _send(client, _event("customer.subscription.created", tid, "sub_old", t0, sub_created=t0))
    update = _event("customer.subscription.updated", tid, "sub_new", t0 + 105, lookup=BUSINESS, sub_created=t0 + 100)
    assert _send(client, update).json()["applied"] is True
    late_created = _event("customer.subscription.created", tid, "sub_new", t0 + 100, sub_created=t0 + 100)
    assert _send(client, late_created).json()["applied"] is False
    tenant = _tenant(tid)
    assert tenant.plan == "business" and tenant.stripe_subscription_id == "sub_new"


@pytest.mark.usefixtures("billing_env")
def test_event_without_subscription_created_time_is_not_applied(client, make_tenant):
    """F2: a takeover needs proof that the subscription is newer; without `created` there is none."""
    tid = _bound(make_tenant, "nocreated")
    t0 = int(time.time()) - 100
    _send(client, _event("customer.subscription.created", tid, "sub_old", t0, sub_created=t0))
    event = _event("customer.subscription.updated", tid, "sub_new", t0 + 10, lookup=BUSINESS)
    del event["data"]["object"]["created"]
    assert _send(client, event).json()["applied"] is False
    assert _tenant(tid).stripe_subscription_id == "sub_old"


@pytest.mark.usefixtures("billing_env")
def test_same_second_cancel_then_create_does_not_resurrect(client, make_tenant):
    """F3: deleted and created for the same subscription in the same second must not bring it back."""
    tid = _bound(make_tenant, "samesec")
    t0 = int(time.time()) - 100
    assert _send(client, _event("customer.subscription.deleted", tid, "sub_a", t0)).json()["plan"] == "free"
    late = _send(client, _event("customer.subscription.created", tid, "sub_a", t0))
    assert late.json()["applied"] is False
    assert _tenant(tid).plan == "free"


@pytest.mark.usefixtures("billing_env")
def test_paid_event_without_subscription_id_is_ignored(client, make_tenant):
    """F3: a paid event with no subscription id must not overwrite the plan set by a real subscription."""
    tid = _bound(make_tenant, "noid")
    t0 = int(time.time()) - 100
    _send(client, _event("customer.subscription.created", tid, "sub_a", t0))
    anonymous = _event("customer.subscription.updated", tid, "sub_x", t0 + 10, lookup=BUSINESS)
    del anonymous["data"]["object"]["id"]
    assert _send(client, anonymous).json()["applied"] is False
    tenant = _tenant(tid)
    assert tenant.plan == "pro" and tenant.stripe_subscription_id == "sub_a"


NULL_NESTED = {
    "data": lambda e: e.__setitem__("data", None),
    "data.object": lambda e: e["data"].__setitem__("object", None),
    "object.metadata": lambda e: e["data"]["object"].__setitem__("metadata", None),
    "object.items": lambda e: e["data"]["object"].__setitem__("items", None),
    "items.data": lambda e: e["data"]["object"]["items"].__setitem__("data", None),
    "items.data[0]": lambda e: e["data"]["object"]["items"]["data"].__setitem__(0, None),
    "price": lambda e: e["data"]["object"]["items"]["data"][0].__setitem__("price", None),
    "lookup_key": lambda e: e["data"]["object"]["items"]["data"][0]["price"].__setitem__("lookup_key", None),
}


@pytest.mark.usefixtures("billing_env")
@pytest.mark.parametrize("field", sorted(NULL_NESTED))
def test_explicit_null_in_signed_payload_is_ignored_not_500(client, make_tenant, field):
    """F4: a signed event with JSON null where an object is expected is unprocessable, not a server error."""
    tid = _bound(make_tenant, f"null-{field.replace('.', '-').replace('[', '').replace(']', '')}")
    event = _event("customer.subscription.created", tid, "sub_null", int(time.time()) - 100)
    NULL_NESTED[field](event)
    r = _send(client, event)
    assert r.status_code == 200 and r.json() == {"received": True, "applied": False}
    assert _tenant(tid).plan == "free"


@pytest.mark.usefixtures("billing_env")
def test_event_from_foreign_stripe_customer_cannot_change_tenant(client, make_tenant):
    """F5: metadata.tenant_id alone is not proof of ownership; the customer must be the tenant's own."""
    tid = _bound(make_tenant, "owner")
    t0 = int(time.time()) - 100
    foreign = _event("customer.subscription.created", tid, "sub_foreign", t0, lookup=BUSINESS)
    foreign["data"]["object"]["customer"] = "cus_someone_else"
    assert _send(client, foreign).json()["applied"] is False
    tenant = _tenant(tid)
    assert tenant.plan == "free" and tenant.stripe_subscription_id is None


@pytest.mark.usefixtures("billing_env")
def test_event_for_tenant_without_bound_customer_is_ignored(client, make_tenant):
    """F5: until checkout binds a Stripe customer to the tenant, subscription events cannot change its plan."""
    tid, _ = make_tenant("unbound", plan="free")
    assert (
        _send(client, _event("customer.subscription.created", tid, "sub_u", int(time.time()) - 100)).json()["applied"]
        is False
    )
    assert _tenant(tid).plan == "free"


def test_migration_chains_after_main_head_with_one_head():
    """F1: exactly one head, chained after origin/main's head (0029); the revision id must be unique."""
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    root = Path(__file__).resolve().parents[1]
    cfg = Config(str(root / "alembic.ini"))
    cfg.set_main_option("script_location", str(root / "migrations"))
    script = ScriptDirectory.from_config(cfg)
    assert script.get_heads() == ["0030"]
    assert script.get_revision("0030").down_revision == "0029"


def test_migration_0030_downgrades_and_upgrades_cleanly(database):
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
    scratch = f"vs_mig_0030_{uuid.uuid4().hex[:10]}"
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text(f'CREATE DATABASE "{scratch}"'))
    admin.dispose()

    root = Path(__file__).resolve().parents[1]
    cfg = Config(str(root / "alembic.ini"))
    cfg.set_main_option("script_location", str(root / "migrations"))
    step_back = ScriptDirectory.from_config(cfg).get_revision("0030").down_revision

    previous = os.environ.get("VS_DATABASE_URL")
    os.environ["VS_DATABASE_URL"] = url.set(database=scratch).render_as_string(hide_password=False)
    get_settings.cache_clear()
    get_engine.cache_clear()
    engine = get_engine()

    def shape() -> tuple[set[str], bool]:
        insp = inspect(engine)
        return {c["name"] for c in insp.get_columns("tenants")}, insp.has_table("stripe_events")

    billing_cols = {"stripe_subscription_id", "plan_event_created", "stripe_subscription_created"}
    try:
        command.upgrade(cfg, "head")
        command.downgrade(cfg, step_back)
        cols, has_events = shape()
        assert not (billing_cols & cols) and not has_events
        command.upgrade(cfg, "head")
        cols, has_events = shape()
        assert billing_cols <= cols and has_events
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
