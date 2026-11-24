"""Local receipt state-machine tests with real SQLAlchemy commits and a mocked Stripe REST transport."""

import time
import uuid
from urllib.parse import parse_qs

import httpx
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from video_studio.billing import BillingError, StripeClient
from video_studio.checkout_receipts import REPLAY_SECONDS, checkout_with_receipt
from video_studio.db import Base, CheckoutAttempt, CheckoutAttemptAlias, StripeSubscription, Tenant


class Provider:
    def __init__(self, engine):
        self.engine = engine
        self.sessions = {}
        self.subscriptions = {}
        self.cached = {}
        self.posts = []
        self.gets = []
        self.price = "price_pro"
        self.fail_next = None
        self.hide_inventory = False
        self.truncated = False
        self.stripe = StripeClient("sk_test_mock", client=httpx.Client(transport=httpx.MockTransport(self.handle)))

    def handle(self, request):
        path = request.url.path
        if request.method == "GET":
            self.gets.append(path)
            if path == "/v1/prices":
                return httpx.Response(200, json={"data": [{"id": self.price}]})
            if path == "/v1/subscriptions":
                rows = [s for s in self.subscriptions.values() if s["customer"] == request.url.params["customer"]]
                return httpx.Response(200, json={"data": rows, "has_more": False})
            if path.startswith("/v1/subscriptions/"):
                return httpx.Response(200, json=self.subscriptions[path.rsplit("/", 1)[1]])
            if path == "/v1/checkout/sessions":
                rows = [s for s in self.sessions.values() if s["customer"] == request.url.params["customer"]]
                if request.url.params.get("status") == "open":
                    rows = [s for s in rows if s["status"] == "open"]
                return httpx.Response(
                    200, json={"data": [] if self.hide_inventory else rows, "has_more": self.truncated}
                )
            if path.startswith("/v1/checkout/sessions/"):
                row = self.sessions.get(path.rsplit("/", 1)[1])
                return httpx.Response(200, json=row) if row else httpx.Response(404, json={"error": {}})
        assert path == "/v1/checkout/sessions" and request.method == "POST"
        form = parse_qs(request.content.decode())
        attempt = uuid.UUID(form["metadata[vs_attempt]"][0])
        tenant_id = uuid.UUID(form["client_reference_id"][0])
        with Session(self.engine) as observer:
            # Separate session: the provider must never see an uncommitted admission.
            receipt = observer.get(CheckoutAttempt, (tenant_id, attempt))
            assert receipt is not None and receipt.retired_at_s is None
            assert receipt.price_id == form["line_items[0][price]"][0]
            assert receipt.success_url == form["success_url"][0]
            assert receipt.cancel_url == form["cancel_url"][0]
            assert receipt.customer_id == form["customer"][0]
        key = request.headers["Idempotency-Key"]
        self.posts.append((key, form))
        failure, self.fail_next = self.fail_next, None
        if failure == "before":
            raise httpx.ReadTimeout("request lost", request=request)
        if key not in self.cached:
            session_id = f"cs_test_{len(self.sessions) + 1}"
            self.sessions[session_id] = {
                "id": session_id,
                "customer": form["customer"][0],
                "status": "open",
                "mode": "subscription",
                "metadata": {"vs_plan": form["metadata[vs_plan]"][0], "vs_attempt": str(attempt)},
                "url": f"https://checkout.stripe.test/{session_id}",
                "subscription": None,
            }
            self.cached[key] = (form, self.sessions[session_id].copy())
        saved_form, response = self.cached[key]
        assert form == saved_form
        if failure == "after":
            raise httpx.ReadTimeout("response lost", request=request)
        return httpx.Response(200, json=response)


@pytest.fixture
def harness(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'receipts.db'}")
    Base.metadata.create_all(
        engine,
        tables=[Tenant.__table__, StripeSubscription.__table__, CheckoutAttempt.__table__, CheckoutAttemptAlias.__table__],
    )
    tenant_id = uuid.uuid4()
    with Session(engine) as db:
        db.add(Tenant(id=tenant_id, name="test", stripe_customer_id="cus_test"))
        db.commit()
    yield engine, Provider(engine), tenant_id
    engine.dispose()


def submit(harness, key=None, plan="pro", success_url="https://return.test/s", cancel_url="https://return.test/c"):
    engine, provider, tenant_id = harness
    with Session(engine, expire_on_commit=False) as db:
        return checkout_with_receipt(
            db, provider.stripe, tenant_id, plan, key, f"vs_{plan}_monthly", success_url, cancel_url, db.expire_all
        )


def attempts(harness):
    with Session(harness[0]) as db:
        return list(db.scalars(select(CheckoutAttempt).where(CheckoutAttempt.tenant_id == harness[2])))


def test_lost_request_retries_frozen_parameters_across_new_client_key(harness):
    _, provider, _ = harness
    key = uuid.uuid4()
    provider.fail_next = "before"
    with pytest.raises(BillingError) as exc:
        submit(harness, key)
    assert exc.value.status == 503
    [receipt] = attempts(harness)
    assert receipt.attempt_id == key and receipt.session_id is None
    provider.price = "price_replaced"
    url, reused = submit(harness, uuid.uuid4(), success_url="https://new.test/s", cancel_url="https://new.test/c")
    assert reused and url.endswith("cs_test_1")
    assert provider.posts[0] == provider.posts[1]
    [receipt] = attempts(harness)
    assert receipt.price_id == "price_pro" and receipt.session_id == "cs_test_1"


@pytest.mark.parametrize("hide", [False, True])
def test_lost_response_recovers_one_provider_session_even_with_visibility_gap(harness, hide):
    _, provider, _ = harness
    provider.fail_next = "after"
    with pytest.raises(BillingError):
        submit(harness, uuid.uuid4())
    provider.hide_inventory = hide
    url, reused = submit(harness, uuid.uuid4())
    assert reused and url.endswith("cs_test_1")
    assert len(provider.posts) == (2 if hide else 1)
    assert len(provider.sessions) == len(attempts(harness)) == 1
    # Once known, recover directly by provider ID, even with an empty list.
    provider.hide_inventory = True
    assert submit(harness, uuid.uuid4()) == (url, True)
    assert len(provider.posts) == (2 if hide else 1)
    assert "/v1/checkout/sessions/cs_test_1" in provider.gets


def test_conflicting_plan_cannot_replace_unresolved_receipt(harness):
    _, provider, _ = harness
    provider.fail_next = "before"
    with pytest.raises(BillingError):
        submit(harness, uuid.uuid4())
    with pytest.raises(BillingError) as exc:
        submit(harness, uuid.uuid4(), "business")
    assert exc.value.status == 409
    assert len(provider.posts) == len(attempts(harness)) == 1


def test_expired_session_retires_receipt_and_refuses_old_key(harness):
    _, provider, _ = harness
    key = uuid.uuid4()
    assert submit(harness, key)[1] is False
    provider.sessions["cs_test_1"].update(status="expired", url=None)
    with pytest.raises(BillingError) as exc:
        submit(harness, key)
    assert exc.value.status == 409
    assert attempts(harness)[0].retired_at_s is not None
    assert submit(harness, uuid.uuid4(), "business")[0].endswith("cs_test_2")
    assert len(provider.posts) == 2
    assert sum(row.retired_at_s is None for row in attempts(harness)) == 1


def test_complete_checkout_blocks_until_subscription_terminal(harness):
    _, provider, _ = harness
    key = uuid.uuid4()
    submit(harness, key)
    provider.sessions["cs_test_1"].update(
        status="complete", url=None, subscription="sub_pending", payment_status="unpaid"
    )
    provider.subscriptions["sub_pending"] = {"id": "sub_pending", "customer": "cus_test", "status": "incomplete"}
    with pytest.raises(BillingError) as exc:
        submit(harness, uuid.uuid4())
    assert exc.value.status == 409 and len(provider.posts) == 1
    assert attempts(harness)[0].retired_at_s is None
    provider.subscriptions["sub_pending"]["status"] = "incomplete_expired"
    with pytest.raises(BillingError) as exc:
        submit(harness, key)
    assert exc.value.status == 409
    assert submit(harness, uuid.uuid4())[0].endswith("cs_test_2")


def test_unresolved_attempt_past_replay_window_is_not_resubmitted(harness):
    engine, provider, tenant_id = harness
    key = uuid.uuid4()
    provider.fail_next = "before"
    with pytest.raises(BillingError):
        submit(harness, key)
    with Session(engine) as db:
        db.get(CheckoutAttempt, (tenant_id, key)).created_at_s = int(time.time()) - REPLAY_SECONDS
        db.commit()
    with pytest.raises(BillingError) as exc:
        submit(harness, uuid.uuid4())
    assert exc.value.status == 409 and "reconciliation" in str(exc.value)
    assert len(provider.posts) == len(attempts(harness)) == 1


def test_expired_replay_window_still_allows_exact_provider_reconciliation(harness):
    engine, provider, tenant_id = harness
    key = uuid.uuid4()
    provider.fail_next = "after"
    with pytest.raises(BillingError):
        submit(harness, key)
    with Session(engine) as db:
        db.get(CheckoutAttempt, (tenant_id, key)).created_at_s = int(time.time()) - REPLAY_SECONDS
        db.commit()
    assert submit(harness, uuid.uuid4())[0].endswith("cs_test_1")
    assert len(provider.posts) == 1


@pytest.mark.parametrize(
    "change",
    [
        {"customer": "cus_other"},
        {"id": "cs_wrong"},
        {"metadata": {"vs_plan": "pro", "vs_attempt": "foreign"}},
        {"url": "https://user@evil.test"},
        {"status": "unknown"},
        {"status": "expired", "subscription": "sub_pending"},
    ],
)
def test_malformed_or_foreign_provider_receipt_fails_closed(harness, change):
    _, provider, _ = harness
    submit(harness, uuid.uuid4())
    provider.sessions["cs_test_1"].update(change)
    with pytest.raises(BillingError) as exc:
        submit(harness, uuid.uuid4())
    assert exc.value.status == 503
    assert len(provider.posts) == 1 and attempts(harness)[0].retired_at_s is None


def test_missing_known_session_never_creates_fresh_checkout(harness):
    _, provider, _ = harness
    submit(harness, uuid.uuid4())
    provider.sessions.clear()
    with pytest.raises(BillingError):
        submit(harness, uuid.uuid4())
    assert len(provider.posts) == 1 and attempts(harness)[0].retired_at_s is None


def test_local_verified_subscription_still_wins(harness):
    engine, provider, tenant_id = harness
    submit(harness, uuid.uuid4())
    with Session(engine) as db:
        tenant = db.get(Tenant, tenant_id)
        tenant.stripe_subscription_id = "sub_verified"
        db.add(StripeSubscription(tenant_id=tenant_id, id="sub_verified", last_event_created=1, terminal=False))
        db.commit()
    before = len(provider.gets)
    with pytest.raises(BillingError) as exc:
        submit(harness, uuid.uuid4())
    assert exc.value.status == 409 and len(provider.gets) == before
    assert len(provider.posts) == 1


def test_attempt_key_is_tenant_scoped_and_active_receipt_unique(harness):
    engine, provider, first = harness
    second = uuid.uuid4()
    with Session(engine) as db:
        db.add(Tenant(id=second, name="second", stripe_customer_id="cus_second"))
        db.commit()
    key = uuid.uuid4()
    submit(harness, key)
    submit((engine, provider, second), key)
    assert provider.posts[0][0] == f"checkout-receipt-{first}-{key}"
    assert provider.posts[1][0] == f"checkout-receipt-{second}-{key}"
    with Session(engine) as db:
        db.add(
            CheckoutAttempt(
                tenant_id=first,
                attempt_id=uuid.uuid4(),
                customer_id="cus_test",
                plan="pro",
                price_id="price_pro",
                success_url="https://s.test",
                cancel_url="https://c.test",
                created_at_s=int(time.time()),
            )
        )
        with pytest.raises(IntegrityError):
            db.commit()


def test_incomplete_provider_inventory_refuses_unresolved_retry(harness):
    _, provider, _ = harness
    provider.fail_next = "before"
    with pytest.raises(BillingError):
        submit(harness, uuid.uuid4())
    provider.truncated = True
    with pytest.raises(BillingError) as exc:
        submit(harness, uuid.uuid4())
    assert exc.value.status == 503 and len(provider.posts) == 1


def test_known_receipt_does_not_ignore_other_open_subscription(harness):
    _, provider, _ = harness
    submit(harness, uuid.uuid4())
    provider.sessions["cs_other"] = {
        **provider.sessions["cs_test_1"], "id": "cs_other", "metadata": {"vs_plan": "pro"}
    }
    with pytest.raises(BillingError) as exc:
        submit(harness, uuid.uuid4())
    assert exc.value.status == 409 and len(provider.posts) == 1


def test_multiple_matches_to_unknown_receipt_fail_closed(harness):
    _, provider, _ = harness
    provider.fail_next = "after"
    with pytest.raises(BillingError):
        submit(harness, uuid.uuid4())
    provider.sessions["cs_other"] = {**provider.sessions["cs_test_1"], "id": "cs_other"}
    with pytest.raises(BillingError) as exc:
        submit(harness, uuid.uuid4())
    assert exc.value.status == 503 and len(provider.posts) == 1


@pytest.mark.parametrize("state", ["expired", "complete"])
def test_cached_post_response_cannot_return_stale_open_url(harness, state):
    _, provider, _ = harness
    key = uuid.uuid4()
    provider.fail_next = "after"
    with pytest.raises(BillingError):
        submit(harness, key)
    # Stripe's idempotency response can still say open even after the real session
    # has expired or completed. Hide list visibility to exercise the replay path.
    provider.hide_inventory = True
    provider.sessions["cs_test_1"].update(status=state, url=None)
    with pytest.raises(BillingError) as exc:
        submit(harness, uuid.uuid4())
    assert exc.value.status == 409
    [receipt] = attempts(harness)
    assert receipt.session_id == "cs_test_1"
    assert (receipt.retired_at_s is not None) == (state == "expired")
    assert len(provider.posts) == 2 and len(provider.sessions) == 1
    assert "/v1/checkout/sessions/cs_test_1" in provider.gets


def test_provider_read_failure_after_post_keeps_identity_for_retry(harness, monkeypatch):
    _, provider, _ = harness
    key = uuid.uuid4()
    original = provider.stripe.reconcile_receipted_checkout

    def interrupted(customer, plan, attempt, session_id):
        if session_id is not None:
            # The ID must be durable before attempting this provider read.
            assert attempts(harness)[0].session_id == session_id
            raise BillingError("stripe unreachable", status=503)
        return original(customer, plan, attempt, session_id)

    monkeypatch.setattr(provider.stripe, "reconcile_receipted_checkout", interrupted)
    with pytest.raises(BillingError) as exc:
        submit(harness, key)
    assert exc.value.status == 503
    assert len(provider.posts) == 1
    assert attempts(harness)[0].session_id == "cs_test_1"
    monkeypatch.setattr(provider.stripe, "reconcile_receipted_checkout", original)
    provider.hide_inventory = True
    assert submit(harness, uuid.uuid4()) == ("https://checkout.stripe.test/cs_test_1", True)
    assert len(provider.posts) == 1


def test_first_checkout_rechecks_conflicting_provider_inventory(harness, monkeypatch):
    _, provider, _ = harness
    original = provider.stripe.create_receipted_checkout

    def competing_checkout(*args):
        snapshot = original(*args)
        provider.sessions["cs_conflict"] = {
            **provider.sessions[snapshot.id], "id": "cs_conflict", "metadata": {"vs_plan": "pro"}
        }
        return snapshot

    monkeypatch.setattr(provider.stripe, "create_receipted_checkout", competing_checkout)
    with pytest.raises(BillingError) as exc:
        submit(harness, uuid.uuid4())
    assert exc.value.status == 409
    assert len(provider.posts) == 1
    [receipt] = attempts(harness)
    assert receipt.session_id == "cs_test_1" and receipt.retired_at_s is None


def test_fresh_provider_url_is_used_after_post(harness, monkeypatch):
    _, provider, _ = harness
    original = provider.stripe.create_receipted_checkout

    def changed_url(*args):
        snapshot = original(*args)
        provider.sessions[snapshot.id]["url"] = "https://checkout.stripe.test/current"
        return snapshot

    monkeypatch.setattr(provider.stripe, "create_receipted_checkout", changed_url)
    assert submit(harness, uuid.uuid4()) == ("https://checkout.stripe.test/current", False)
    assert len(provider.posts) == 1


def test_joined_key_cannot_start_new_checkout_after_expiration(harness):
    _, provider, _ = harness
    original, joined = uuid.uuid4(), uuid.uuid4()
    url, _ = submit(harness, original)
    assert submit(harness, joined) == (url, True)
    provider.sessions["cs_test_1"].update(status="expired", url=None)
    with pytest.raises(BillingError) as exc:
        submit(harness, joined)
    assert exc.value.status == 409
    assert attempts(harness)[0].retired_at_s is not None
    assert len(provider.posts) == 1
    assert submit(harness, uuid.uuid4())[0].endswith("cs_test_2")
    with pytest.raises(BillingError) as exc:
        submit(harness, joined)
    assert exc.value.status == 409 and len(provider.posts) == 2


def test_ambiguous_joined_key_is_bound_before_provider_retry(harness, monkeypatch):
    engine, provider, tenant_id = harness
    original, joined = uuid.uuid4(), uuid.uuid4()
    provider.fail_next = "before"
    with pytest.raises(BillingError):
        submit(harness, original)
    real_post = provider.stripe.create_receipted_checkout

    def observed_post(*args):
        with Session(engine) as observer:
            alias = observer.get(CheckoutAttemptAlias, (tenant_id, joined))
            assert alias is not None and alias.attempt_id == original
        return real_post(*args)

    monkeypatch.setattr(provider.stripe, "create_receipted_checkout", observed_post)
    provider.fail_next = "after"
    with pytest.raises(BillingError) as exc:
        submit(harness, joined)
    assert exc.value.status == 503
    monkeypatch.setattr(provider.stripe, "create_receipted_checkout", real_post)
    provider.sessions["cs_test_1"].update(status="expired", url=None)
    with pytest.raises(BillingError):
        submit(harness, original)
    with pytest.raises(BillingError) as exc:
        submit(harness, joined)
    assert exc.value.status == 409 and len(provider.posts) == 2


def test_conflicting_plan_key_is_not_bound_to_existing_attempt(harness):
    engine, provider, tenant_id = harness
    original, fresh = uuid.uuid4(), uuid.uuid4()
    submit(harness, original)
    with pytest.raises(BillingError) as exc:
        submit(harness, fresh, "business")
    assert exc.value.status == 409
    with Session(engine) as db:
        assert db.get(CheckoutAttemptAlias, (tenant_id, fresh)) is None
    provider.sessions["cs_test_1"].update(status="expired", url=None)
    assert submit(harness, fresh, "business")[0].endswith("cs_test_2")


def test_joined_keys_are_tenant_scoped(harness):
    engine, provider, first = harness
    second = uuid.uuid4()
    with Session(engine) as db:
        db.add(Tenant(id=second, name="second", stripe_customer_id="cus_second"))
        db.commit()
    original, other, joined = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    submit(harness, original)
    submit(harness, joined)
    submit((engine, provider, second), other)
    submit((engine, provider, second), joined)
    with Session(engine) as db:
        assert db.get(CheckoutAttemptAlias, (first, joined)).attempt_id == original
        assert db.get(CheckoutAttemptAlias, (second, joined)).attempt_id == other
    provider.sessions["cs_test_1"].update(status="expired", url=None)
    with pytest.raises(BillingError):
        submit(harness, joined)
    assert submit((engine, provider, second), joined)[0].endswith("cs_test_2")
