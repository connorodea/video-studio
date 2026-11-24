"""Server-side checkout receipt recovery; no customer payment or provider writes."""

import argparse
import json
import sys
import uuid


def _run(args: argparse.Namespace) -> int:
    from video_studio.billing import BillingError, StripeClient
    from video_studio.checkout_receipts import reconcile_checkout_attempt
    from video_studio.config import get_settings
    from video_studio.db import session_scope

    key = get_settings().stripe_secret_key
    if not key.startswith(("sk_test_", "rk_test_")):
        print("error: checkout reconciliation requires a configured Stripe test-mode key", file=sys.stderr)
        return 2
    try:
        with session_scope() as db:
            result = reconcile_checkout_attempt(
                db, StripeClient(key), args.tenant_id, args.attempt_id, apply=args.apply
            )
    except BillingError as exc:
        print(f"error: checkout reconciliation failed (HTTP {exc.status}); no local change committed", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return int(result["state"] == "unresolved")


def register(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("billing-reconcile-checkout", help="[server, test mode] Inspect or reconcile a checkout receipt")
    p.add_argument("tenant_id", type=uuid.UUID)
    p.add_argument("--attempt-id", type=uuid.UUID, help="inspect a specific attempt; default is the active receipt")
    p.add_argument("--apply", action="store_true", help="persist exact provider evidence; default is read-only")
    p.set_defaults(func=_run)
