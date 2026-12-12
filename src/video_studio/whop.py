"""Whop billing channel & OAuth 2.1 + PKCE core helpers (httpx + stdlib crypto, no SDK).

Webhook verification follows Whop's Standard Webhooks signing scheme:
- Headers: `webhook-id`, `webhook-timestamp`, `webhook-signature`
- Signed content: `{webhook-id}.{webhook-timestamp}.{raw_body_bytes}`
- Key: Whop secrets (`ws_...`) are used directly as UTF-8 bytes (not base64-decoded);
  generic Standard Webhooks secrets prefixed with `whsec_` are base64-decoded after the prefix.
- Signature format: space-separated `<version>,<base64_hmac_sha256>` entries (e.g. `v1,<b64>`).
"""

import base64
import hashlib
import hmac
import json
import secrets
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import urlencode

import httpx

DEFAULT_WHOP_OAUTH_BASE = "https://api.whop.com/oauth"
DEFAULT_WHOP_SCOPES = "openid profile email"


class WhopError(Exception):
    """A Whop billing or OAuth failure; `status` is the HTTP status to surface."""

    def __init__(self, message: str, status: int) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class VerifiedWhopWebhook:
    """A cryptographically verified Whop webhook delivery."""

    webhook_id: str
    timestamp: int
    payload: dict[str, Any]


@dataclass(frozen=True)
class WhopTransition:
    """Normalized entitlement transition extracted from a verified Whop event."""

    event_type: str
    event_ts: int
    target_billing_status: str
    target_plan: str | None
    terminal: bool
    allow_provision_tenant: bool
    whop_user_id: str | None
    membership_id: str | None
    tenant_id: str | None
    account_id: str | None
    display_name: str | None


def _secret_key_bytes(secret: str) -> bytes:
    """Return raw HMAC key bytes for a Whop (`ws_...`) or generic (`whsec_...`) webhook secret."""
    raw = secret.strip()
    if raw.startswith("whsec_"):
        try:
            return base64.b64decode(raw[len("whsec_") :], validate=True)
        except ValueError as exc:
            raise WhopError("malformed webhook secret", status=500) from exc
    return raw.encode("utf-8")


def sign_whop_webhook(
    payload: bytes,
    secret: str,
    *,
    webhook_id: str,
    timestamp: int,
) -> dict[str, str]:
    """Generate Standard Webhooks headers for a Whop webhook payload (useful for tests/fixtures)."""
    signed = f"{webhook_id}.{timestamp}.".encode() + payload
    digest = hmac.new(_secret_key_bytes(secret), signed, hashlib.sha256).digest()
    sig = base64.b64encode(digest).decode("ascii")
    return {
        "webhook-id": webhook_id,
        "webhook-timestamp": str(timestamp),
        "webhook-signature": f"v1,{sig}",
    }


def _header_ci(headers: Mapping[str, str], name: str) -> str:
    lower = name.lower()
    for k, v in headers.items():
        if k.lower() == lower:
            return v.strip()
    return ""


def _parse_v1_signatures(sig_header: str) -> list[str]:
    sigs: list[str] = []
    for token in sig_header.split():
        version, sep, value = token.partition(",")
        if sep and version == "v1" and value:
            sigs.append(value)
    return sigs


def verify_whop_webhook(
    payload: bytes,
    headers: Mapping[str, str],
    secret: str,
    *,
    tolerance_s: int = 300,
    now: float | None = None,
) -> VerifiedWhopWebhook:
    """Verify Whop Standard Webhooks headers + HMAC-SHA256 signature and parse JSON body."""
    if not secret or not secret.strip():
        raise WhopError("whop webhook secret is not configured", status=503)
    webhook_id = _header_ci(headers, "webhook-id")
    ts_raw = _header_ci(headers, "webhook-timestamp")
    sig_header = _header_ci(headers, "webhook-signature")
    if not webhook_id or not ts_raw or not sig_header:
        raise WhopError("missing webhook signature headers", status=400)
    try:
        timestamp = int(ts_raw)
    except ValueError as exc:
        raise WhopError("malformed webhook-timestamp header", status=400) from exc
    if now is None:
        now = time.time()
    try:
        skew = abs(now - timestamp)
    except OverflowError as exc:
        raise WhopError("webhook timestamp outside tolerance", status=400) from exc
    if skew > tolerance_s:
        raise WhopError("webhook timestamp outside tolerance", status=400)

    signatures = _parse_v1_signatures(sig_header)
    if not signatures:
        raise WhopError("missing v1 webhook signature", status=400)

    signed = f"{webhook_id}.{timestamp}.".encode() + payload
    expected = base64.b64encode(hmac.new(_secret_key_bytes(secret), signed, hashlib.sha256).digest()).decode("ascii")
    expected_bytes = expected.encode("ascii")
    if not any(hmac.compare_digest(expected_bytes, sig.encode("utf-8", "surrogatepass")) for sig in signatures):
        raise WhopError("webhook signature mismatch", status=400)

    try:
        parsed = json.loads(payload)
    except (json.JSONDecodeError, UnicodeDecodeError, RecursionError) as exc:
        raise WhopError("invalid webhook JSON payload", status=400) from exc
    if not isinstance(parsed, dict):
        raise WhopError("webhook payload must be a JSON object", status=400)
    return VerifiedWhopWebhook(webhook_id=webhook_id, timestamp=timestamp, payload=parsed)


def _as_map(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _as_str(value: Any) -> str | None:
    if isinstance(value, str):
        cleaned = value.strip()
        return cleaned if cleaned else None
    return None


def _parse_iso_unix(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip():
        raw = value.strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        try:
            return int(datetime.fromisoformat(raw).timestamp())
        except ValueError:
            return None
    return None


def configured_whop_variants(settings: Any | None = None) -> dict[str, str]:
    """Map explicitly configured Whop variant/plan IDs (`plan_...`) -> internal plan name."""
    if settings is None:
        return {}
    out: dict[str, str] = {}
    pro = getattr(settings, "whop_variant_pro", "").strip()
    biz = getattr(settings, "whop_variant_business", "").strip()
    if pro:
        out[pro] = "pro"
    if biz:
        out[biz] = "business"
    return out


def _resolve_plan(data: Mapping[str, Any], metadata: Mapping[str, Any], settings: Any | None) -> str | None:
    variants = configured_whop_variants(settings)
    for candidate in (
        _as_str(data.get("variant_id")),
        _as_str(data.get("plan_id")),
        _as_str(_as_map(data.get("variant")).get("id")),
        _as_str(_as_map(data.get("plan")).get("id")),
        _as_str(_as_map(data.get("membership")).get("plan_id")),
        _as_str(_as_map(data.get("membership")).get("variant_id")),
    ):
        if candidate and candidate in variants:
            return variants[candidate]
    meta_plan = _as_str(metadata.get("plan"))
    if meta_plan in ("pro", "business"):
        return meta_plan
    return None


def parse_whop_transition(
    verified: VerifiedWhopWebhook,
    *,
    settings: Any | None = None,
) -> WhopTransition | None:
    """Convert a verified Whop webhook into an entitlement transition, or None if irrelevant."""
    payload = verified.payload
    event_type = _as_str(payload.get("type")) or _as_str(payload.get("action"))
    if not event_type:
        return None
    data = _as_map(payload.get("data"))
    if not data:
        return None

    account_id = (
        _as_str(payload.get("account_id"))
        or _as_str(payload.get("company_id"))
        or _as_str(data.get("account_id"))
        or _as_str(data.get("company_id"))
    )

    user_obj = _as_map(data.get("user"))
    member_obj = _as_map(data.get("membership"))
    payment_obj = _as_map(data.get("payment"))
    whop_user_id = (
        _as_str(user_obj.get("id"))
        or _as_str(data.get("user_id"))
        or _as_str(_as_map(member_obj.get("user")).get("id"))
        or _as_str(member_obj.get("user_id"))
        or _as_str(_as_map(payment_obj.get("user")).get("id"))
        or _as_str(payment_obj.get("user_id"))
    )
    display_name = _as_str(user_obj.get("name")) or _as_str(user_obj.get("username"))

    if event_type.startswith("membership."):
        membership_id = _as_str(data.get("id"))
    else:
        membership_id = (
            _as_str(data.get("membership_id"))
            or _as_str(member_obj.get("id"))
            or _as_str(payment_obj.get("membership_id"))
        )

    metadata = _as_map(data.get("metadata"))
    if not metadata:
        metadata = _as_map(member_obj.get("metadata"))
    if not metadata:
        metadata = _as_map(payment_obj.get("metadata"))
    tenant_id = _as_str(metadata.get("tenant_id"))

    event_ts = (
        _parse_iso_unix(payload.get("timestamp"))
        or _parse_iso_unix(data.get("updated_at"))
        or _parse_iso_unix(data.get("created_at"))
        or verified.timestamp
    )
    resolved_plan = _resolve_plan(data, metadata, settings)

    if event_type in ("membership.activated", "membership.went_valid"):
        return WhopTransition(
            event_type=event_type,
            event_ts=event_ts,
            target_billing_status="active",
            target_plan=resolved_plan or "pro",
            terminal=False,
            allow_provision_tenant=True,
            whop_user_id=whop_user_id,
            membership_id=membership_id,
            tenant_id=tenant_id,
            account_id=account_id,
            display_name=display_name,
        )

    if event_type in ("membership.deactivated", "membership.went_invalid"):
        return WhopTransition(
            event_type=event_type,
            event_ts=event_ts,
            target_billing_status="cancelled",
            target_plan="free",
            terminal=True,
            allow_provision_tenant=False,
            whop_user_id=whop_user_id,
            membership_id=membership_id,
            tenant_id=tenant_id,
            account_id=account_id,
            display_name=display_name,
        )

    if event_type == "membership.updated":
        status_str = (_as_str(data.get("status")) or "").lower()
        valid = data.get("valid")
        if status_str == "past_due":
            return WhopTransition(
                event_type=event_type,
                event_ts=event_ts,
                target_billing_status="past_due",
                target_plan=None,
                terminal=False,
                allow_provision_tenant=False,
                whop_user_id=whop_user_id,
                membership_id=membership_id,
                tenant_id=tenant_id,
                account_id=account_id,
                display_name=display_name,
            )
        if status_str in ("canceled", "cancelled", "expired", "revoked") or valid is False:
            return WhopTransition(
                event_type=event_type,
                event_ts=event_ts,
                target_billing_status="cancelled",
                target_plan="free",
                terminal=True,
                allow_provision_tenant=False,
                whop_user_id=whop_user_id,
                membership_id=membership_id,
                tenant_id=tenant_id,
                account_id=account_id,
                display_name=display_name,
            )
        if status_str in ("active", "completed", "trialing") or valid is True:
            return WhopTransition(
                event_type=event_type,
                event_ts=event_ts,
                target_billing_status="active",
                target_plan=resolved_plan,
                terminal=False,
                allow_provision_tenant=True,
                whop_user_id=whop_user_id,
                membership_id=membership_id,
                tenant_id=tenant_id,
                account_id=account_id,
                display_name=display_name,
            )
        return None

    if event_type == "payment.succeeded":
        return WhopTransition(
            event_type=event_type,
            event_ts=event_ts,
            target_billing_status="active",
            target_plan=resolved_plan,
            terminal=False,
            allow_provision_tenant=True,
            whop_user_id=whop_user_id,
            membership_id=membership_id,
            tenant_id=tenant_id,
            account_id=account_id,
            display_name=display_name,
        )

    if event_type == "payment.failed":
        return WhopTransition(
            event_type=event_type,
            event_ts=event_ts,
            target_billing_status="past_due",
            target_plan=None,
            terminal=False,
            allow_provision_tenant=False,
            whop_user_id=whop_user_id,
            membership_id=membership_id,
            tenant_id=tenant_id,
            account_id=account_id,
            display_name=display_name,
        )

    if event_type in ("payment.refunded", "refund.created", "refund.updated"):
        refund_status = (_as_str(data.get("status")) or "").lower()
        if refund_status and refund_status not in ("succeeded", "completed", "refunded", "pending"):
            return None
        return WhopTransition(
            event_type=event_type,
            event_ts=event_ts,
            target_billing_status="cancelled",
            target_plan="free",
            terminal=True,
            allow_provision_tenant=False,
            whop_user_id=whop_user_id,
            membership_id=membership_id,
            tenant_id=tenant_id,
            account_id=account_id,
            display_name=display_name,
        )

    return None


# ---------- Whop OAuth 2.1 + PKCE + OIDC ----------


def generate_pkce_pair() -> tuple[str, str]:
    """Generate a RFC 7636 PKCE (code_verifier, S256 code_challenge) pair."""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def verify_id_token_nonce(id_token: str, expected_nonce: str) -> None:
    """Validate that an OIDC id_token JWT payload carries the expected nonce."""
    parts = id_token.split(".")
    if len(parts) != 3:
        raise WhopError("malformed OIDC id_token from Whop", status=502)
    payload_b64 = parts[1]
    padded = payload_b64 + "=" * (-len(payload_b64) % 4)
    try:
        claims = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise WhopError("malformed OIDC id_token payload from Whop", status=502) from exc
    if not isinstance(claims, dict):
        raise WhopError("malformed OIDC id_token claims from Whop", status=502)
    actual = claims.get("nonce")
    if not isinstance(actual, str) or not hmac.compare_digest(actual, expected_nonce):
        raise WhopError("OIDC nonce mismatch", status=400)


class WhopOAuthClient:
    """Thin OAuth 2.1 + PKCE client for Whop (`https://api.whop.com/oauth`)."""

    def __init__(
        self,
        *,
        client_id: str,
        client_secret: str,
        oauth_base: str = DEFAULT_WHOP_OAUTH_BASE,
        account_id: str = "",
        http: httpx.Client | None = None,
    ) -> None:
        self._client_id = client_id.strip()
        self._client_secret = client_secret.strip()
        self._oauth_base = oauth_base.strip().rstrip("/") or DEFAULT_WHOP_OAUTH_BASE
        self._account_id = account_id.strip()
        self._http = http if http is not None else httpx.Client(timeout=15.0)

    def build_authorize_url(
        self,
        *,
        redirect_uri: str,
        state: str,
        code_challenge: str,
        nonce: str,
        scope: str = DEFAULT_WHOP_SCOPES,
    ) -> str:
        params: dict[str, str] = {
            "client_id": self._client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": scope,
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
            "nonce": nonce,
        }
        if self._account_id:
            params["company_id"] = self._account_id
        return f"{self._oauth_base}/authorize?{urlencode(params)}"

    def exchange_code(self, *, code: str, redirect_uri: str, code_verifier: str) -> dict[str, Any]:
        """Exchange an authorization code + PKCE verifier for tokens (Whop JSON token endpoint)."""
        payload: dict[str, str] = {
            "client_id": self._client_id,
            "code": code,
            "grant_type": "authorization_code",
            "redirect_uri": redirect_uri,
            "code_verifier": code_verifier,
        }
        if self._client_secret:
            payload["client_secret"] = self._client_secret
        try:
            resp = self._http.post(
                f"{self._oauth_base}/token",
                json=payload,
                headers={"Accept": "application/json"},
            )
        except httpx.HTTPError as exc:
            raise WhopError(f"whop oauth unreachable: {type(exc).__name__}", status=503) from exc
        if resp.status_code >= 500:
            raise WhopError(f"whop oauth server error: {resp.status_code}", status=503)
        try:
            body = resp.json()
        except ValueError as exc:
            raise WhopError("whop oauth returned non-JSON", status=502) from exc
        if resp.status_code >= 400 or not isinstance(body, dict) or not body.get("access_token"):
            msg = body.get("error_description") or body.get("error") if isinstance(body, dict) else "token exchange failed"
            raise WhopError(f"whop oauth rejected code: {msg}", status=400 if resp.status_code == 400 else 502)
        return body

    def fetch_userinfo(self, access_token: str) -> dict[str, Any]:
        """Fetch the signed-in Whop user's profile via OIDC /userinfo."""
        try:
            resp = self._http.get(
                f"{self._oauth_base}/userinfo",
                headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
            )
        except httpx.HTTPError as exc:
            raise WhopError(f"whop userinfo unreachable: {type(exc).__name__}", status=503) from exc
        if resp.status_code >= 500:
            raise WhopError(f"whop userinfo server error: {resp.status_code}", status=503)
        try:
            body = resp.json()
        except ValueError as exc:
            raise WhopError("whop userinfo returned non-JSON", status=502) from exc
        if resp.status_code >= 400 or not isinstance(body, dict):
            raise WhopError("whop userinfo request failed", status=502)
        return body
