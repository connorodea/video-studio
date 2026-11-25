"""Provider checkout redirects must be valid before the customer leaves our dashboard."""

import httpx
import pytest

from video_studio.billing import BillingError, StripeClient

CUSTOMER = "cus_fixture"
ATTEMPT = "attempt_fixture"
VALID_URL = "https://checkout.stripe.com/c/pay/cs_test_fixture#fidkdWx"


def _session(url, *, status="open"):
    return {
        "id": "cs_test_fixture",
        "customer": CUSTOMER,
        "mode": "subscription",
        "status": status,
        "metadata": {"vs_plan": "pro", "vs_attempt": ATTEMPT},
        "subscription": None,
        "url": url,
    }


def _checkout(path, url, *, status="open"):
    def handler(request):
        if request.url.path == "/v1/subscriptions":
            return httpx.Response(200, json={"data": [], "has_more": False})
        assert request.url.path == "/v1/checkout/sessions"
        body = _session(url, status=status)
        if request.method == "GET":
            body = {"data": [body], "has_more": False}
        return httpx.Response(200, json=body)

    with httpx.Client(transport=httpx.MockTransport(handler)) as transport:
        stripe = StripeClient("sk_test_fixture", transport)
        if path == "reusable":
            return stripe.reusable_subscription_checkout(CUSTOMER, "pro")
        if path == "legacy":
            return stripe.create_checkout_session(CUSTOMER, "price_fixture", "https://s", "https://c", "tenant", "key")
        return stripe.create_receipted_checkout(
            CUSTOMER, "price_fixture", "https://s", "https://c", "tenant", "pro", ATTEMPT
        )


@pytest.mark.parametrize("path", ["receipt", "reusable", "legacy"])
@pytest.mark.parametrize("url", [VALID_URL, "https://pay.example.com:443/checkout?session=abc#token"])
def test_checkout_preserves_valid_redirect_including_fragment(path, url):
    result = _checkout(path, url)
    assert (result.open_url() if path == "receipt" else result) == url


@pytest.mark.parametrize("path", ["receipt", "reusable", "legacy"])
@pytest.mark.parametrize(
    "url",
    [
        None,
        42,
        "http://checkout.stripe.com/pay",
        "https://",
        "https://user@checkout.stripe.com/pay",
        "https://checkout.stripe.com:bad/pay",
        "https://checkout.stripe.com:444/pay",
        "https://checkout.stripe.com/pay with space",
        "https://checkout.stripe.com/\x00pay",
        "https://checkout.stripe.com/\x7fpay",
        "https://checkout.stripe.com\\@other.example/pay",
    ],
)
def test_checkout_rejects_invalid_redirect(path, url):
    with pytest.raises(BillingError) as err:
        _checkout(path, url)
    # Legacy inventory remains a conflict: do not create a replacement session.
    assert err.value.status == (409 if path == "reusable" else 503)
    if path != "reusable":
        assert "invalid checkout URL" in str(err.value)


@pytest.mark.parametrize("status", ["complete", "expired"])
def test_terminal_receipt_does_not_require_a_redirect(status):
    receipt = _checkout("receipt", None, status=status)
    assert receipt.status == status
    assert receipt.url is None
    with pytest.raises(BillingError) as err:
        receipt.open_url()
    assert err.value.status == 409
