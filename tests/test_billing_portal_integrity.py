"""Provider response boundary for the customer billing-management journey."""

import json
from urllib.parse import parse_qs

import httpx
import pytest

from video_studio.billing import BillingError, StripeClient

CUSTOMER = "cus_own"
RETURN = "https://aividio.example/settings"
PORTAL = "https://billing.stripe.com/p/session/test"


def _portal(body):
    def handle(request):
        assert request.method == "POST"
        assert request.url.path == "/v1/billing_portal/sessions"
        assert parse_qs(request.content.decode()) == {"customer": [CUSTOMER], "return_url": [RETURN]}
        return httpx.Response(200, content=json.dumps(body).encode())

    with httpx.Client(transport=httpx.MockTransport(handle)) as transport:
        return StripeClient("sk_test_fixture", transport).create_portal_session(CUSTOMER, RETURN)


def test_portal_returns_matching_customer_session():
    assert _portal({"customer": CUSTOMER, "url": PORTAL}) == PORTAL


@pytest.mark.parametrize(
    "body",
    [
        None,
        [],
        {},
        {"url": PORTAL},
        {"customer": "cus_other", "url": PORTAL},
        {"customer": {"id": CUSTOMER}, "url": PORTAL},
    ],
)
def test_portal_rejects_unbound_provider_session(body):
    with pytest.raises(BillingError, match="inconsistent billing portal session") as err:
        _portal(body)
    assert err.value.status == 503


@pytest.mark.parametrize(
    "url",
    [
        None,
        123,
        "",
        "http://billing.stripe.com/p/session/test",
        "https://",
        "https://user@billing.stripe.com/p",
        "https://billing.stripe.com:bad/p",
        "https://billing.stripe.com:444/p",
        "https://billing.stripe.com/p#fragment",
        "https://billing.stripe.com/space here",
        "https://billing.stripe.com/\x00p",
        "https://billing.stripe.com\\@another.example/p",
        "javascript:alert(1)",
    ],
)
def test_portal_rejects_invalid_redirect(url):
    with pytest.raises(BillingError, match="invalid billing portal URL") as err:
        _portal({"customer": CUSTOMER, "url": url})
    assert err.value.status == 503
