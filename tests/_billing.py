"""Stripe webhook test helpers shared by the billing test modules."""

import hashlib
import hmac
import json
import time
import uuid

SECRET = "whsec_test_secret"


def hook(client, payload: bytes, sig: str):
    return client.post("/v1/billing/webhook", content=payload, headers={"Stripe-Signature": sig})


def signed(event: dict, secret: str = SECRET, ts: int | None = None) -> tuple[bytes, str]:
    payload = json.dumps(event).encode()
    t = ts or int(time.time())
    sig = hmac.new(secret.encode(), f"{t}.".encode() + payload, hashlib.sha256).hexdigest()
    return payload, f"t={t},v1={sig}"


def sub_event(kind: str, tenant_id: str, status: str = "active", lookup: str = "vs_pro_monthly") -> dict:
    return {
        "id": f"evt_{uuid.uuid4().hex[:8]}",
        "type": kind,
        "data": {
            "object": {
                "object": "subscription",
                "status": status,
                "metadata": {"tenant_id": tenant_id},
                "items": {"data": [{"price": {"lookup_key": lookup}}]},
            }
        },
    }
