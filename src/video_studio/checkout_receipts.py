"""Durable admission for the existing Stripe subscription checkout.

A receipt is committed before the first session POST. The tenant lock serializes
admission and binds a single unresolved attempt even when clients send new keys.
Only verified terminal provider state releases that attempt; a missing session
is not evidence that no checkout was created.
"""

import time
import uuid
from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from video_studio.billing import BillingError, CheckoutSessionReceipt, StripeClient
from video_studio.db import CheckoutAttempt, CheckoutAttemptAlias, StripeSubscription, Tenant

# Stripe v1 can prune idempotency keys after 24 hours. Leave a safety margin;
# never submit an unresolved receipt again outside this bounded window.
REPLAY_SECONDS = 23 * 60 * 60


def _assert_no_local_subscription(db: Session, tenant: Tenant) -> None:
    if tenant.stripe_subscription_id:
        recorded = db.get(StripeSubscription, (tenant.id, tenant.stripe_subscription_id))
        if recorded is None or not recorded.terminal:
            raise BillingError("a subscription already exists; manage it in the billing portal", status=409)


def _session_is_terminal(stripe: StripeClient, receipt: CheckoutAttempt, session: CheckoutSessionReceipt) -> bool:
    return session.status == "expired" or (
        session.status == "complete"
        and session.subscription_id is not None
        and stripe.subscription_is_terminal(receipt.customer_id, session.subscription_id)
    )


def _resolve_session(stripe: StripeClient, receipt: CheckoutAttempt, session: CheckoutSessionReceipt) -> bool:
    """Persist the exact provider identity and retire only a proven terminal attempt."""
    terminal = _session_is_terminal(stripe, receipt, session)
    receipt.session_id = session.id
    if terminal:
        receipt.retired_at_s = int(time.time())
    return terminal


def reconcile_checkout_attempt(
    db: Session,
    stripe: StripeClient,
    tenant_id: uuid.UUID,
    attempt_id: uuid.UUID | None = None,
    *,
    apply: bool = False,
) -> dict:
    """Inspect or persist exact test-mode evidence; never submit a checkout or grant a plan.

    The caller commits on success. Missing, incomplete or inconsistent provider evidence
    never retires an attempt. The tenant lock serializes this with customer admission.
    """
    tenant = db.scalar(
        select(Tenant).where(Tenant.id == tenant_id).with_for_update().execution_options(populate_existing=True)
    )
    if tenant is None:
        raise BillingError("tenant not found", status=404)
    query = select(CheckoutAttempt).where(CheckoutAttempt.tenant_id == tenant_id)
    if attempt_id is None:
        query = query.where(CheckoutAttempt.retired_at_s.is_(None))
    else:
        query = query.where(CheckoutAttempt.attempt_id == attempt_id)
    receipt = db.execute(query.execution_options(populate_existing=True)).scalar_one_or_none()
    if receipt is None:
        raise BillingError("checkout attempt not found", status=404)
    if receipt.customer_id != tenant.stripe_customer_id:
        raise BillingError("checkout customer changed; billing reconciliation is required", status=409)
    if receipt.session_id is not None and not receipt.session_id.startswith("cs_test_"):
        raise BillingError("operator reconciliation is limited to test-mode checkout sessions", status=409)
    now = int(time.time())
    retired = receipt.retired_at_s is not None
    result = {
        "tenant_id": str(tenant.id),
        "attempt_id": str(receipt.attempt_id),
        "plan": receipt.plan,
        "state": "retired" if retired else "unresolved",
        "stored_session_id": receipt.session_id,
        "provider_session_id": None,
        "provider_status": None,
        "replay_window_open": not retired and 0 <= now - receipt.created_at_s < REPLAY_SECONDS,
        "retired": retired,
        "changed": False,
    }
    if retired:
        return result
    session = stripe.reconcile_receipted_checkout(
        receipt.customer_id, receipt.plan, str(receipt.attempt_id), receipt.session_id
    )
    if session is None:
        return result
    if not session.id.startswith("cs_test_"):
        raise BillingError("operator reconciliation is limited to test-mode checkout sessions", status=409)
    terminal = _session_is_terminal(stripe, receipt, session)
    if apply:
        result["changed"] = receipt.session_id != session.id or terminal
        receipt.session_id = session.id
        if terminal:
            receipt.retired_at_s = now
    result.update(
        state="terminal" if terminal else ("open" if session.status == "open" else "awaiting_confirmation"),
        stored_session_id=receipt.session_id,
        provider_session_id=session.id,
        provider_status=session.status,
        retired=receipt.retired_at_s is not None,
    )
    if result["retired"]:
        result["replay_window_open"] = False
    return result


def checkout_with_receipt(
    db: Session,
    stripe: StripeClient,
    tenant_id: uuid.UUID,
    plan: str,
    requested_key: uuid.UUID | None,
    lookup: str,
    success_url: str,
    cancel_url: str,
    lock_tenant: Callable[[], None],
) -> tuple[str, bool]:
    """Return a checkout URL and whether an existing attempt was reused.

    The caller has already created/bound the Stripe customer. The lock callback
    refreshes tenant/key state after each deliberate commit. No entitlement is
    granted here; subscription webhooks still own plan changes.
    """
    created_here = None
    submitted_here = None
    for _ in range(4):
        lock_tenant()
        tenant = db.get(Tenant, tenant_id)
        if tenant is None or not tenant.stripe_customer_id:
            raise BillingError("billing customer is unavailable", status=503)
        customer = tenant.stripe_customer_id
        _assert_no_local_subscription(db, tenant)
        previous = None
        if requested_key is not None:
            previous = db.get(CheckoutAttempt, (tenant_id, requested_key))
            alias = db.get(CheckoutAttemptAlias, (tenant_id, requested_key))
            if alias is not None:
                if previous is not None:
                    raise BillingError(
                        "checkout retry identity is inconsistent; reconciliation is required", status=409
                    )
                previous = db.get(CheckoutAttempt, (tenant_id, alias.attempt_id))
                if previous is None:
                    raise BillingError("checkout retry identity is unresolved; reconciliation is required", status=409)
            if previous is not None and previous.retired_at_s is not None:
                raise BillingError("this checkout attempt has ended; start a new checkout", status=409)

        receipt = db.execute(
            select(CheckoutAttempt).where(
                CheckoutAttempt.tenant_id == tenant_id, CheckoutAttempt.retired_at_s.is_(None)
            )
        ).scalar_one_or_none()
        if submitted_here is not None and (receipt is None or receipt.attempt_id != submitted_here):
            raise BillingError("checkout state changed; retry later", status=409)
        if previous is not None and (receipt is None or receipt.attempt_id != previous.attempt_id):
            raise BillingError("checkout retry identity changed; reconciliation is required", status=409)
        if receipt is None:
            # Preserve legacy open sessions, but never create another one when
            # the provider sees a subscription or a conflicting checkout.
            url = stripe.reusable_subscription_checkout(customer, plan)
            if url is not None:
                db.commit()
                return url, True
            created_here = requested_key or uuid.uuid4()
            receipt = CheckoutAttempt(
                tenant_id=tenant_id,
                attempt_id=created_here,
                customer_id=customer,
                plan=plan,
                price_id=stripe.price_for_lookup_key(lookup),
                success_url=success_url,
                cancel_url=cancel_url,
                created_at_s=int(time.time()),
            )
            db.add(receipt)
            # Critical boundary: never make a provider POST before this commit.
            db.commit()
            continue

        if receipt.customer_id != customer:
            raise BillingError("checkout customer changed; billing reconciliation is required", status=409)
        attempt = str(receipt.attempt_id)
        session = stripe.reconcile_receipted_checkout(customer, receipt.plan, attempt, receipt.session_id)
        if session is not None:
            if _resolve_session(stripe, receipt, session):
                just_submitted = submitted_here == receipt.attempt_id
                db.commit()
                if just_submitted:
                    raise BillingError("this checkout attempt has ended; start a new checkout", status=409)
                continue
            # A complete checkout can still be awaiting asynchronous payment.
            # Keep its identity even if no subscription webhook has arrived.
            if session.status != "open":
                db.commit()
                raise BillingError("checkout is awaiting subscription confirmation; use the billing portal", status=409)
            if receipt.plan != plan:
                db.commit()
                raise BillingError("a subscription checkout is already open; complete it or let it expire", status=409)
            stripe.assert_only_open_checkout(customer, session.id)
            reused = created_here != receipt.attempt_id
            if requested_key is not None and previous is None:
                db.add(
                    CheckoutAttemptAlias(tenant_id=tenant_id, request_id=requested_key, attempt_id=receipt.attempt_id)
                )
            db.commit()
            return session.open_url(), reused

        if receipt.session_id is not None:
            raise BillingError("checkout outcome is unresolved; retry later", status=409)
        if receipt.plan != plan:
            raise BillingError(
                "a subscription checkout is already open or unresolved; retry the original plan", status=409
            )
        age = int(time.time()) - receipt.created_at_s
        if not 0 <= age < REPLAY_SECONDS:
            raise BillingError(
                "checkout outcome is unresolved; billing reconciliation is required before retrying", status=409
            )
        # A different checkout becoming visible while the exact receipt is
        # missing is ambiguous. Do not adopt it or mint a fresh provider key.
        if stripe.reusable_subscription_checkout(customer, plan) is not None:
            raise BillingError("checkout inventory is unresolved; retry later", status=409)
        if requested_key is not None and previous is None:
            # A joined key must survive even a lost provider response. Re-lock
            # and revalidate the receipt before sending the original frozen POST.
            db.add(CheckoutAttemptAlias(tenant_id=tenant_id, request_id=requested_key, attempt_id=receipt.attempt_id))
            db.commit()
            continue
        session = stripe.create_receipted_checkout(
            customer,
            receipt.price_id,
            receipt.success_url,
            receipt.cancel_url,
            str(tenant_id),
            receipt.plan,
            attempt,
        )
        # An idempotent POST can return its original, now-stale response. Persist
        # only the bound session identity, then re-lock and read current provider
        # state before returning a URL or retiring the attempt. If that GET fails,
        # the next request can recover directly without another POST.
        submitted_here = receipt.attempt_id
        receipt.session_id = session.id
        db.commit()

    raise BillingError("checkout state changed; retry later", status=409)
