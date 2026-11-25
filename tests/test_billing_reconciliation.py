"""Test-mode checkout reconciliation with real local transactions and mocked Stripe GETs."""

import argparse
import time
import uuid
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from video_studio.billing import BillingError, StripeClient, _checkout_inventory
from video_studio.checkout_receipts import REPLAY_SECONDS, reconcile_checkout_attempt
from video_studio.db import Base, CheckoutAttempt, CheckoutAttemptAlias, Tenant


@pytest.fixture
def case(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'reconcile.db'}")
    Base.metadata.create_all(
        engine, tables=[Tenant.__table__, CheckoutAttempt.__table__, CheckoutAttemptAlias.__table__]
    )
    tenant_id, attempt_id, alias_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    with Session(engine) as db:
        db.add(Tenant(id=tenant_id, name="test", stripe_customer_id="cus_test"))
        db.add(
            CheckoutAttempt(
                tenant_id=tenant_id,
                attempt_id=attempt_id,
                customer_id="cus_test",
                plan="pro",
                price_id="price_test",
                success_url="https://return.test/s",
                cancel_url="https://return.test/c",
                created_at_s=int(time.time()) - REPLAY_SECONDS - 1,
            )
        )
        db.add(CheckoutAttemptAlias(tenant_id=tenant_id, request_id=alias_id, attempt_id=attempt_id))
        db.commit()
    yield engine, tenant_id, attempt_id, alias_id
    engine.dispose()


def session_row(case, *, session_id="cs_test_1", state="expired", subscription=None, matches=True):
    return {
        "id": session_id,
        "customer": "cus_test",
        "mode": "subscription",
        "status": state,
        "metadata": {"vs_plan": "pro", "vs_attempt": str(case[2]) if matches else str(uuid.uuid4())},
        "url": "https://checkout.stripe.test/secret-session-url" if state == "open" else None,
        "subscription": subscription,
    }


class Provider:
    def __init__(self, pages=None):
        self.pages = pages or {None: ([], False)}
        self.sessions = {row["id"]: row for rows, _ in self.pages.values() for row in rows}
        self.subscriptions = {}
        self.requests = []
        self.stripe = StripeClient("sk_test_mock", client=httpx.Client(transport=httpx.MockTransport(self.handle)))

    def handle(self, request):
        self.requests.append((request.method, request.url.path, request.url.params.get("starting_after")))
        assert request.method == "GET"
        path = request.url.path
        if path == "/v1/checkout/sessions":
            assert request.url.params["customer"] == "cus_test"
            assert "status" not in request.url.params
            rows, more = self.pages[request.url.params.get("starting_after")]
            return httpx.Response(200, json={"data": rows, "has_more": more})
        if path.startswith("/v1/checkout/sessions/"):
            row = self.sessions.get(path.rsplit("/", 1)[1])
        else:
            assert path.startswith("/v1/subscriptions/")
            row = self.subscriptions.get(path.rsplit("/", 1)[1])
        return httpx.Response(200, json=row) if row else httpx.Response(404, json={"error": {}})


def run(case, provider, *, apply=False, attempt_id=None, tenant_id=None):
    with Session(case[0]) as db:
        result = reconcile_checkout_attempt(db, provider.stripe, tenant_id or case[1], attempt_id, apply=apply)
        db.commit()
        return result


def stored(case):
    with Session(case[0]) as db:
        receipt = db.get(CheckoutAttempt, (case[1], case[2]))
        assert db.get(Tenant, case[1]).plan == "free"
        assert db.get(CheckoutAttemptAlias, (case[1], case[3])).attempt_id == case[2]
        return receipt.session_id, receipt.retired_at_s


def test_aged_missing_attempt_never_retires_or_posts(case):
    provider = Provider()
    result = run(case, provider, apply=True)
    assert result["state"] == "unresolved" and not result["changed"] and not result["replay_window_open"]
    assert stored(case) == (None, None)
    assert len(provider.requests) == 1


def test_later_page_terminal_preview_then_apply_and_replay(case):
    other = session_row(case, session_id="cs_test_other", matches=False)
    exact = session_row(case)
    provider = Provider({None: ([other], True), other["id"]: ([exact], False)})
    preview = run(case, provider)
    assert preview["state"] == "terminal" and not preview["retired"] and not preview["changed"]
    assert preview["provider_session_id"] == exact["id"] and stored(case) == (None, None)
    result = run(case, provider, apply=True)
    assert result["retired"] and result["changed"] and not result["replay_window_open"]
    assert stored(case)[0] == exact["id"] and stored(case)[1] is not None
    before = len(provider.requests)
    assert run(case, provider, attempt_id=case[2], apply=True)["state"] == "retired"
    assert len(provider.requests) == before == 6


def test_open_binds_without_returning_payment_url_and_complete_waits(case):
    row = session_row(case, state="open")
    provider = Provider({None: ([row], False)})
    provider.sessions[row["id"]] = row
    result = run(case, provider, apply=True)
    assert result["state"] == "open" and result["changed"] and not result["retired"]
    assert "secret-session-url" not in str(result)
    assert stored(case) == (row["id"], None)
    row.update(status="complete", url=None)
    assert run(case, provider, apply=True)["state"] == "awaiting_confirmation"
    row["subscription"] = "sub_test_1"
    provider.subscriptions["sub_test_1"] = {"id": "sub_test_1", "customer": "cus_test", "status": "incomplete"}
    assert run(case, provider, apply=True)["state"] == "awaiting_confirmation"
    assert stored(case) == (row["id"], None)
    provider.subscriptions["sub_test_1"]["status"] = "incomplete_expired"
    assert run(case, provider, apply=True)["retired"]
    assert stored(case)[1] is not None


@pytest.mark.parametrize("failure", ["duplicate_match", "repeated_cursor", "empty_page", "bad_more", "foreign", "live"])
def test_ambiguous_provider_evidence_fails_closed(case, failure):
    row = session_row(case)
    if failure == "duplicate_match":
        pages = {None: ([row], True), row["id"]: ([{**row, "id": "cs_test_2"}], False)}
    elif failure == "repeated_cursor":
        pages = {None: ([row], True), row["id"]: ([row], True)}
    elif failure == "empty_page":
        pages = {None: ([], True)}
    elif failure == "bad_more":
        pages = {None: ([row], "false")}
    elif failure == "foreign":
        pages = {None: ([{**row, "customer": "cus_other"}], False)}
    else:
        pages = {None: ([{**row, "id": "cs_live_1"}], False)}
    with pytest.raises(BillingError):
        run(case, Provider(pages), apply=True)
    assert stored(case) == (None, None)


def test_scan_budget_is_bounded_even_if_first_page_matches(case):
    first = session_row(case)
    pages = {None: ([first], True)}
    last = first["id"]
    for n in range(1, 11):
        row = session_row(case, session_id=f"cs_test_other_{n}", matches=False)
        pages[last] = ([row], True)
        last = row["id"]
    provider = Provider(pages)
    with pytest.raises(BillingError, match="bounded"):
        run(case, provider, apply=True)
    assert len(provider.requests) == 10 and stored(case) == (None, None)


def test_other_tenant_and_changed_customer_never_query_provider(case):
    provider = Provider()
    with pytest.raises(BillingError) as exc:
        run(case, provider, attempt_id=case[2], tenant_id=uuid.uuid4(), apply=True)
    assert exc.value.status == 404
    with Session(case[0]) as db:
        db.get(Tenant, case[1]).stripe_customer_id = "cus_replaced"
        db.commit()
    with pytest.raises(BillingError, match="customer changed"):
        run(case, provider, apply=True)
    assert not provider.requests and stored(case) == (None, None)


def test_missing_known_identity_never_retires(case):
    with Session(case[0]) as db:
        db.get(CheckoutAttempt, (case[1], case[2])).session_id = "cs_test_missing"
        db.commit()
    with pytest.raises(BillingError):
        run(case, Provider(), apply=True)
    assert stored(case) == ("cs_test_missing", None)


def test_general_checkout_guard_still_requires_complete_inventory():
    with pytest.raises(BillingError, match="incomplete"):
        _checkout_inventory({"data": [], "has_more": True}, "cus_test")


def test_stale_list_snapshot_is_not_terminal_evidence(case):
    row = session_row(case, state="open")
    provider = Provider({None: ([row], False)})
    provider.sessions[row["id"]] = {**row, "status": "complete", "url": None}
    result = run(case, provider, apply=True)
    assert result["state"] == "awaiting_confirmation" and not result["retired"]
    assert stored(case) == (row["id"], None)
    assert [request[1] for request in provider.requests] == [
        "/v1/checkout/sessions",
        "/v1/checkout/sessions/cs_test_1",
    ]


@pytest.mark.parametrize("key", ["", "sk_live_not_a_real_key"])
def test_cli_rejects_non_test_keys_before_database_or_provider(monkeypatch, capsys, key):
    from video_studio import billing, config, db
    from video_studio.cli_billing_reconciliation import _run

    def forbidden(*args, **kwargs):
        pytest.fail("must not contact database or provider")

    monkeypatch.setattr(config, "get_settings", lambda: SimpleNamespace(stripe_secret_key=key))
    monkeypatch.setattr(billing, "StripeClient", forbidden)
    monkeypatch.setattr(db, "session_scope", forbidden)
    assert _run(argparse.Namespace(tenant_id=uuid.uuid4(), attempt_id=None, apply=True)) == 2
    assert "test-mode key" in capsys.readouterr().err
