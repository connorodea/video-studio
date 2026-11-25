import httpx
import pytest

from video_studio.billing import BillingError, StripeClient

CUSTOMER = "cus_test"


def inventory(rows=(), *, has_more=False):
    return {"data": list(rows), "has_more": has_more}


def sub(status):
    return {"customer": CUSTOMER, "status": status}


def session(plan="pro", **changes):
    return {
        "customer": CUSTOMER,
        "status": "open",
        "mode": "subscription",
        "metadata": {"vs_plan": plan},
        "url": "https://checkout.stripe.test/session",
        **changes,
    }


def client_for(subscriptions, sessions):
    calls = []

    def response(payload):
        return httpx.Response(200, content=b"null") if payload is None else httpx.Response(200, json=payload)

    def handler(request):
        calls.append(request.url.path)
        assert request.method == "GET"
        assert request.url.params["customer"] == CUSTOMER
        assert request.url.params["limit"] == "100"
        if request.url.path == "/v1/subscriptions":
            assert request.url.params["status"] == "all"
            return response(subscriptions)
        assert request.url.path == "/v1/checkout/sessions"
        assert request.url.params["status"] == "open"
        return response(sessions)

    return StripeClient("sk_test_mock", client=httpx.Client(transport=httpx.MockTransport(handler))), calls


@pytest.mark.parametrize(
    "status", ["active", "trialing", "past_due", "unpaid", "incomplete", "paused", "unknown", None]
)
def test_nonterminal_subscription_blocks_checkout_even_before_webhook(status):
    stripe, calls = client_for(inventory([sub(status)]), inventory())
    with pytest.raises(BillingError) as exc:
        stripe.reusable_subscription_checkout(CUSTOMER, "pro")
    assert exc.value.status == 409
    assert calls == ["/v1/checkout/sessions", "/v1/subscriptions"]


def test_no_live_subscription_or_pending_checkout_allows_new_attempt():
    stripe, calls = client_for(inventory([sub("canceled"), sub("incomplete_expired")]), inventory())
    assert stripe.reusable_subscription_checkout(CUSTOMER, "pro") is None
    assert calls == ["/v1/checkout/sessions", "/v1/subscriptions"]


def test_same_plan_reuses_known_open_session():
    stripe, _ = client_for(inventory(), inventory([session()]))
    assert stripe.reusable_subscription_checkout(CUSTOMER, "pro") == "https://checkout.stripe.test/session"


def test_existing_subscription_blocks_even_same_plan_pending_session():
    stripe, _ = client_for(inventory([sub("active")]), inventory([session()]))
    with pytest.raises(BillingError) as exc:
        stripe.reusable_subscription_checkout(CUSTOMER, "pro")
    assert exc.value.status == 409


@pytest.mark.parametrize(
    "rows",
    [
        [session("business")],
        [session(metadata={})],
        [session(url=None)],
        [session(url="http://bad")],
        [session(), session()],
    ],
)
def test_ambiguous_or_conflicting_open_subscription_checkout_blocks(rows):
    stripe, _ = client_for(inventory(), inventory(rows))
    with pytest.raises(BillingError) as exc:
        stripe.reusable_subscription_checkout(CUSTOMER, "pro")
    assert exc.value.status == 409


def test_open_non_subscription_session_does_not_block():
    stripe, _ = client_for(inventory(), inventory([session(mode="payment"), session(mode="setup")]))
    assert stripe.reusable_subscription_checkout(CUSTOMER, "pro") is None


@pytest.mark.parametrize(
    "bad",
    [
        None,
        {},
        {"data": []},
        inventory(has_more=True),
        inventory([{"customer": "cus_other"}]),
        inventory([None]),
        {"data": "bad", "has_more": False},
    ],
)
@pytest.mark.parametrize("stage", ["subscriptions", "sessions"])
def test_incomplete_or_malformed_provider_inventory_fails_closed(bad, stage):
    stripe, _ = client_for(
        bad if stage == "subscriptions" else inventory(), bad if stage == "sessions" else inventory()
    )
    with pytest.raises(BillingError) as exc:
        stripe.reusable_subscription_checkout(CUSTOMER, "pro")
    assert exc.value.status == 503


@pytest.mark.parametrize("row", [session(status="complete"), session(mode="unknown")])
def test_inconsistent_open_session_inventory_fails_closed(row):
    stripe, _ = client_for(inventory(), inventory([row]))
    with pytest.raises(BillingError) as exc:
        stripe.reusable_subscription_checkout(CUSTOMER, "pro")
    assert exc.value.status == 503


def test_checkout_creation_records_plan_metadata_and_attempt_key():
    def handler(request):
        assert request.headers["idempotency-key"] == "checkout-tenant-attempt"
        assert b"metadata%5Bvs_plan%5D=pro" in request.content
        return httpx.Response(200, json={"url": "https://checkout.stripe.test/session"})

    stripe = StripeClient("sk_test_mock", client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert stripe.create_checkout_session(
        CUSTOMER, "price_pro", "https://s", "https://c", "tenant", "checkout-tenant-attempt", plan="pro"
    ) == "https://checkout.stripe.test/session"


@pytest.mark.parametrize("body", [b"null", b"[]", b'{"error": null}', b'{"error": {"message": []}}'])
def test_malformed_provider_error_is_a_billing_error(body):
    def handler(_request):
        return httpx.Response(400, content=body)

    stripe = StripeClient("sk_test_mock", client=httpx.Client(transport=httpx.MockTransport(handler)))
    with pytest.raises(BillingError) as exc:
        stripe.reusable_subscription_checkout(CUSTOMER, "pro")
    assert exc.value.status == 502
    assert str(exc.value) == "stripe error: stripe request failed"


def test_empty_provider_response_is_a_billing_error():
    stripe = StripeClient(
        "sk_test_mock", client=httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200)))
    )
    with pytest.raises(BillingError) as exc:
        stripe.reusable_subscription_checkout(CUSTOMER, "pro")
    assert exc.value.status == 502
