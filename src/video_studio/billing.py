"""Stripe subscription billing core via the Stripe REST API (httpx, no SDK).

Webhook verification follows Stripe's v1 signing scheme: the timestamp and
each candidate signature are HMAC-SHA256'd over "{t}.{payload}"; a signature
mismatch and timestamp skew are handled separately (constant-time compare).
"""

import hashlib
import hmac
import json
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx

STRIPE_VERSION: str = "2024-06-20"
DEFAULT_BASE: str = "https://api.stripe.com/v1"

# Stripe price lookup_key -> internal plan name.
PLAN_LOOKUP_KEYS: dict[str, str] = {
    "vs_pro_monthly": "pro",
    "vs_business_monthly": "business",
}


def dashboard_billing_mode(secret_key: str, webhook_secret: str) -> str:
    """Report dashboard availability without exposing keys or enabling live billing."""
    if not secret_key.strip() or not webhook_secret.strip():
        return "disabled"
    return "test" if secret_key.strip().startswith(("sk_test_", "rk_test_")) else "held"


class BillingError(Exception):
    """A billing failure; `status` is the HTTP status to surface to callers."""

    def __init__(self, message: str, status: int) -> None:
        super().__init__(message)
        self.status = status


def _form_encode(data: Mapping[str, Any], prefix: str = "") -> list[tuple[str, str]]:
    """Flatten a nested mapping into Stripe's form-encoded bracket syntax."""
    pairs: list[tuple[str, str]] = []
    for key, value in data.items():
        name = f"{prefix}[{key}]" if prefix else str(key)
        if isinstance(value, Mapping):
            pairs.extend(_form_encode(value, name))
        elif isinstance(value, (list, tuple)):
            for index, item in enumerate(value):
                item_name = f"{name}[{index}]"
                if isinstance(item, Mapping):
                    pairs.extend(_form_encode(item, item_name))
                else:
                    pairs.append((item_name, str(item)))
        else:
            pairs.append((name, str(value)))
    return pairs


@dataclass(frozen=True)
class CheckoutSessionReceipt:
    id: str
    status: str
    url: str | None
    subscription_id: str | None

    def open_url(self) -> str:
        if self.status != "open" or self.url is None:
            raise BillingError("checkout is not open", status=409)
        return self.url


def _provider_id(value: Any, prefix: str) -> bool:
    return (
        isinstance(value, str)
        and len(value) <= 255
        and re.fullmatch(re.escape(prefix) + r"[A-Za-z0-9_]+", value) is not None
    )


def _checkout_url(value: Any) -> str:
    """Validate a provider redirect without altering its opaque checkout fragment."""
    if not isinstance(value, str) or not value.startswith("https://") or any(
        c.isspace() or ord(c) < 32 or ord(c) == 127 or c == "\\" for c in value
    ):
        raise BillingError("stripe returned an invalid checkout URL", status=503)
    try:
        parsed = urlsplit(value)
        if (
            not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.port not in (None, 443)
        ):
            raise ValueError("invalid checkout URL")
    except ValueError as exc:
        raise BillingError("stripe returned an invalid checkout URL", status=503) from exc
    return value


def _receipt_snapshot(
    body: Any, customer_id: str, plan: str, attempt: str, *, expected_id: str | None = None
) -> CheckoutSessionReceipt:
    if not isinstance(body, Mapping):
        raise BillingError("stripe returned an invalid checkout session", status=503)
    metadata = _as_map(body.get("metadata"))
    session_id = body.get("id")
    status = body.get("status")
    if (
        not _provider_id(session_id, "cs_")
        or (expected_id is not None and session_id != expected_id)
        or body.get("customer") != customer_id
        or body.get("mode") != "subscription"
        or metadata.get("vs_plan") != plan
        or metadata.get("vs_attempt") != attempt
        or status not in ("open", "complete", "expired")
    ):
        raise BillingError("stripe returned an inconsistent checkout receipt", status=503)
    url = _checkout_url(body.get("url")) if status == "open" else None
    subscription = body.get("subscription")
    if subscription is not None and not _provider_id(subscription, "sub_"):
        raise BillingError("stripe returned an invalid checkout subscription", status=503)
    # An expired session with a linked subscription is inconsistent; never release it.
    if status == "expired" and subscription is not None:
        raise BillingError("stripe returned an inconsistent expired checkout", status=503)
    return CheckoutSessionReceipt(session_id, status, url, subscription)


def _checkout_parameters(
    customer_id: str, price_id: str, success_url: str, cancel_url: str, tenant_id: str, plan: str | None
) -> dict[str, Any]:
    return {
        "mode": "subscription",
        "customer": customer_id,
        "line_items[0][price]": price_id,
        "success_url": success_url,
        "cancel_url": cancel_url,
        "client_reference_id": tenant_id,
        "subscription_data[metadata][tenant_id]": tenant_id,
        **({"metadata[vs_plan]": plan} if plan is not None else {}),
    }


class StripeClient:
    """Thin REST client for the subset of Stripe endpoints video_studio needs."""

    def __init__(
        self,
        api_key: str,
        client: httpx.Client | None = None,
        base: str = DEFAULT_BASE,
    ) -> None:
        self._api_key = api_key
        self._base = base
        self._client = client if client is not None else httpx.Client()

    def _request(
        self,
        method: str,
        path: str,
        data: Mapping[str, Any] | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Stripe-Version": STRIPE_VERSION,
        }
        if idempotency_key is not None:
            headers["Idempotency-Key"] = idempotency_key
        kwargs: dict[str, Any] = {"headers": headers}
        if data is not None:
            pairs = _form_encode(data)
            if method == "GET":
                kwargs["params"] = pairs  # Stripe reads GET parameters from the query string
            else:
                headers["Content-Type"] = "application/x-www-form-urlencoded"
                kwargs["content"] = urlencode(pairs).encode()
        try:
            response = self._client.request(
                method,
                f"{self._base}{path}",
                **kwargs,
            )
        except httpx.HTTPError as exc:
            raise BillingError(f"stripe unreachable: {exc}", status=503) from exc
        if response.status_code >= 500:
            raise BillingError(f"stripe server error: {response.status_code}", status=503)
        try:
            body = response.json()
        except ValueError as exc:
            raise BillingError(f"stripe returned non-JSON ({response.status_code})", status=502) from exc
        if response.status_code >= 400:
            message = _as_map(_as_map(body).get("error")).get("message")
            if not isinstance(message, str) or not message:
                message = "stripe request failed"
            raise BillingError(f"stripe error: {message}", status=502)
        return body

    def price_for_lookup_key(self, key: str) -> str:
        """Resolve an active price by lookup_key; raises BillingError(500) if none."""
        body = self._request("GET", "/prices", data={"lookup_keys[]": key, "active": "true"})
        prices = body.get("data", [])
        if not prices:
            raise BillingError(f"no active price for lookup_key {key!r}", status=500)
        return str(prices[0]["id"])

    def create_customer(self, tenant_id: str, name: str, idempotency_key: str) -> str:
        body = self._request(
            "POST",
            "/customers",
            data={"metadata[tenant_id]": tenant_id, "name": name},
            idempotency_key=idempotency_key,
        )
        return str(body["id"])

    def reusable_subscription_checkout(self, customer_id: str, plan: str) -> str | None:
        """Refuse another subscription or reuse one known open checkout for this plan.

        The caller serializes admission per tenant. Provider inventory also covers
        subscriptions whose webhooks have not yet reached our database. If the
        inventory is incomplete or malformed, fail closed instead of charging again.
        """
        # Read open sessions first: a session completing between the two reads
        # must not disappear from both inventories in the normal transition.
        pending = self._open_subscription_checkouts(customer_id)
        self.ensure_no_subscription(customer_id)

        if not pending:
            return None
        if len(pending) == 1:
            session = pending[0]
            if _as_map(session.get("metadata")).get("vs_plan") == plan:
                try:
                    return _checkout_url(session.get("url"))
                except BillingError:
                    # An invalid existing redirect is still an open checkout conflict.
                    pass
        raise BillingError("a subscription checkout is already open; complete it or let it expire", status=409)

    def _open_subscription_checkouts(self, customer_id: str) -> list[Mapping[str, Any]]:
        sessions = self._request(
            "GET", "/checkout/sessions", data={"customer": customer_id, "status": "open", "limit": 100}
        )
        pending = []
        for session in _checkout_inventory(sessions, customer_id):
            if session.get("status") != "open" or session.get("mode") not in ("subscription", "payment", "setup"):
                raise BillingError("stripe returned inconsistent checkout inventory", status=503)
            if session["mode"] == "subscription":
                pending.append(session)
        return pending

    def assert_only_open_checkout(self, customer_id: str, session_id: str) -> None:
        # An exact receipt can be visible before the list catches up, but a
        # different visible open subscription session is a conflict.
        pending = self._open_subscription_checkouts(customer_id)
        if len(pending) > 1 or any(row.get("id") != session_id for row in pending):
            raise BillingError(
                "a conflicting subscription checkout is open; billing reconciliation is required", status=409
            )
        self.ensure_no_subscription(customer_id)

    def ensure_no_subscription(self, customer_id: str) -> None:
        subscriptions = self._request(
            "GET", "/subscriptions", data={"customer": customer_id, "status": "all", "limit": 100}
        )
        for sub in _checkout_inventory(subscriptions, customer_id):
            if sub.get("status") not in ("canceled", "incomplete_expired"):
                raise BillingError("a subscription already exists; manage it in the billing portal", status=409)

    def reconcile_receipted_checkout(
        self, customer_id: str, plan: str, attempt: str, session_id: str | None
    ) -> CheckoutSessionReceipt | None:
        if session_id is not None:
            if not _provider_id(session_id, "cs_"):
                raise BillingError("invalid stored checkout identity", status=503)
            body = self._request("GET", f"/checkout/sessions/{session_id}")
            return _receipt_snapshot(body, customer_id, plan, attempt, expected_id=session_id)
        # Scan all statuses: a lost POST response may already have completed or expired.
        # A match on an early page is not enough: a second match is ambiguous.
        matches = []
        seen = set()
        params = {"customer": customer_id, "limit": 100}
        for _ in range(10):
            body = self._request("GET", "/checkout/sessions", data=params)
            rows = _checkout_inventory(body, customer_id, allow_more=True)
            for row in rows:
                row_id = row.get("id")
                if not _provider_id(row_id, "cs_") or row_id in seen:
                    raise BillingError("stripe returned inconsistent checkout pagination", status=503)
                seen.add(row_id)
                if _as_map(row.get("metadata")).get("vs_attempt") == attempt:
                    matches.append(row)
                    if len(matches) > 1:
                        raise BillingError("multiple sessions match the checkout receipt", status=503)
            if not body["has_more"]:
                break
            if not rows:
                raise BillingError("stripe checkout inventory is incomplete", status=503)
            params["starting_after"] = rows[-1]["id"]
        else:
            raise BillingError("stripe checkout inventory exceeds the bounded reconciliation scan", status=503)
        if not matches:
            return None
        # The list can contain an older snapshot. Resolve the unique identity, then
        # read current state before returning a payment URL or terminal evidence.
        match = _receipt_snapshot(matches[0], customer_id, plan, attempt)
        body = self._request("GET", f"/checkout/sessions/{match.id}")
        return _receipt_snapshot(body, customer_id, plan, attempt, expected_id=match.id)

    def subscription_is_terminal(self, customer_id: str, subscription_id: str) -> bool:
        if not _provider_id(subscription_id, "sub_"):
            raise BillingError("invalid checkout subscription identity", status=503)
        body = self._request("GET", f"/subscriptions/{subscription_id}")
        if not isinstance(body, Mapping) or body.get("customer") != customer_id or body.get("id") != subscription_id:
            raise BillingError("stripe returned an inconsistent subscription", status=503)
        return body.get("status") in ("canceled", "incomplete_expired")

    def create_receipted_checkout(
        self,
        customer_id: str,
        price_id: str,
        success_url: str,
        cancel_url: str,
        tenant_id: str,
        plan: str,
        attempt: str,
    ) -> CheckoutSessionReceipt:
        body = self._request(
            "POST",
            "/checkout/sessions",
            data=_checkout_parameters(customer_id, price_id, success_url, cancel_url, tenant_id, plan)
            | {"metadata[vs_attempt]": attempt},
            # Separate namespace from legacy non-receipted checkouts.
            idempotency_key=f"checkout-receipt-{tenant_id}-{attempt}",
        )
        return _receipt_snapshot(body, customer_id, plan, attempt)

    def create_checkout_session(
        self,
        customer_id: str,
        price_id: str,
        success_url: str,
        cancel_url: str,
        tenant_id: str,
        idempotency_key: str,
        *,
        plan: str | None = None,
    ) -> str:
        body = self._request(
            "POST",
            "/checkout/sessions",
            data=_checkout_parameters(customer_id, price_id, success_url, cancel_url, tenant_id, plan),
            idempotency_key=idempotency_key,
        )
        return _checkout_url(_as_map(body).get("url"))

    def create_portal_session(self, customer_id: str, return_url: str) -> str:
        body = self._request(
            "POST",
            "/billing_portal/sessions",
            data={"customer": customer_id, "return_url": return_url},
        )
        if not isinstance(body, Mapping) or body.get("customer") != customer_id:
            raise BillingError("stripe returned an inconsistent billing portal session", status=503)
        url = body.get("url")
        if not isinstance(url, str) or not url.startswith("https://") or any(
            c.isspace() or ord(c) < 32 or ord(c) == 127 or c == "\\" for c in url
        ):
            raise BillingError("stripe returned an invalid billing portal URL", status=503)
        try:
            parsed = urlsplit(url)
            if (
                not parsed.hostname
                or parsed.username is not None
                or parsed.password is not None
                or parsed.port not in (None, 443)
                or parsed.fragment
            ):
                raise ValueError("invalid billing portal URL")
        except ValueError as exc:
            raise BillingError("stripe returned an invalid billing portal URL", status=503) from exc
        return url


def _checkout_inventory(body: Any, customer_id: str, *, allow_more: bool = False) -> list[Mapping[str, Any]]:
    """Require a complete customer-scoped list, except within a bounded cursor scan."""
    if (
        not isinstance(body, Mapping)
        or not isinstance(body.get("has_more"), bool)
        or (body["has_more"] and not allow_more)
    ):
        raise BillingError("stripe checkout inventory is incomplete", status=503)
    rows = body.get("data")
    if not isinstance(rows, list) or any(
        not isinstance(row, Mapping) or row.get("customer") != customer_id for row in rows
    ):
        raise BillingError("stripe checkout inventory is invalid", status=503)
    return rows


def _parse_sig_header(sig_header: str) -> tuple[int | None, list[str]]:
    timestamp: int | None = None
    signatures: list[str] = []
    for part in sig_header.split(","):
        name, _, value = part.partition("=")
        name, value = name.strip(), value.strip()
        if name == "t":
            try:
                timestamp = int(value)
            except ValueError:
                return None, []
        elif name == "v1":
            signatures.append(value)
    return timestamp, signatures


def verify_webhook(
    payload: bytes,
    sig_header: str,
    secret: str,
    tolerance_s: int = 300,
    now: float | None = None,
) -> dict[str, Any]:
    """Verify a Stripe webhook signature header and return the parsed event."""
    if now is None:
        now = time.time()
    timestamp, signatures = _parse_sig_header(sig_header)
    if timestamp is None:
        raise BillingError("malformed signature header", status=400)
    if not signatures:
        raise BillingError("missing signature", status=400)
    try:
        skew = abs(now - timestamp)
    except OverflowError as exc:
        raise BillingError("signature timestamp outside tolerance", status=400) from exc
    if skew > tolerance_s:
        raise BillingError("signature timestamp outside tolerance", status=400)
    signed = f"{timestamp}.".encode() + payload
    expected = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest().encode("ascii")
    if not any(hmac.compare_digest(expected, sig.encode("utf-8", "surrogatepass")) for sig in signatures):
        raise BillingError("signature mismatch", status=400)
    try:
        return json.loads(payload)
    except (json.JSONDecodeError, UnicodeDecodeError, RecursionError) as exc:
        raise BillingError("invalid payload", status=400) from exc


def _as_map(value: Any) -> Mapping[str, Any]:
    """A signed-but-odd payload can carry JSON null (or a list) where an object belongs; treat it as empty."""
    return value if isinstance(value, Mapping) else {}


def _as_int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def event_object(event: Mapping[str, Any]) -> Mapping[str, Any]:
    return _as_map(_as_map(event.get("data")).get("object"))


def subscription_ref(event: Mapping[str, Any]) -> tuple[str | None, int | None]:
    """Return (subscription id, event `created` unix time) for ordering subscription events."""
    sub_id = event_object(event).get("id")
    return (sub_id if isinstance(sub_id, str) and sub_id else None, _as_int(event.get("created")))


def subscription_created(event: Mapping[str, Any]) -> int | None:
    """When the subscription itself was created (Stripe's object `created`). Decides which subscription is newer."""
    return _as_int(event_object(event).get("created"))


def subscription_customer(event: Mapping[str, Any]) -> str | None:
    """The Stripe customer id on the subscription. Unexpanded only: an expanded object is not trusted."""
    customer = event_object(event).get("customer")
    return customer if isinstance(customer, str) and customer else None


def is_terminal_subscription_event(event: Mapping[str, Any]) -> bool:
    """True when the subscription has reached a permanently dead Stripe state (never `unpaid`)."""
    event_type = event.get("type")
    if event_type == "customer.subscription.deleted":
        return True
    if event_type in ("customer.subscription.created", "customer.subscription.updated"):
        return event_object(event).get("status") in ("canceled", "incomplete_expired")
    return False


def plan_change_from_event(event: Mapping[str, Any]) -> tuple[str | str | None, ...] | None:
    """Map a webhook event to a (tenant_id, plan) change, or None if N/A.

    `past_due` subscriptions keep their current plan (no change returned).
    """
    event_type = event.get("type")
    subscription = event_object(event)
    if not subscription:
        return None
    tenant_id = _as_map(subscription.get("metadata")).get("tenant_id")
    if event_type == "customer.subscription.deleted":
        return (tenant_id, "free")
    if event_type not in ("customer.subscription.created", "customer.subscription.updated"):
        return None
    status = subscription.get("status")
    if status in ("canceled", "unpaid", "incomplete_expired"):
        return (tenant_id, "free")
    if status == "past_due":
        return None
    if status not in ("active", "trialing"):
        return None
    items = _as_map(subscription.get("items")).get("data")
    if not isinstance(items, list) or not items:
        return None
    lookup_key = _as_map(_as_map(items[0]).get("price")).get("lookup_key")
    if not isinstance(lookup_key, str):
        return None
    plan = PLAN_LOOKUP_KEYS.get(lookup_key)
    if plan is None:
        return None
    return (tenant_id, plan)
