"""Telnyx client for phone numbers that receive SMS verification codes (docs/TELNYX_NUMBERS.md).

Only endpoints found in the Telnyx docs or OpenAPI spec are here. A person does every account signup and types the
code; nothing in this module talks to Google, YouTube or any other platform.

Secrets: the API key goes only into the Authorization header. No error message or log line holds the key or an SMS
body. `code_tail` is the most that may be logged about a code: its last two digits.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
import time
from typing import Any

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

API_BASE = "https://api.telnyx.com/v2"
E164 = re.compile(r"^\+[1-9]\d{6,14}$")
SIGNATURE_HEADER = "telnyx-signature-ed25519"
TIMESTAMP_HEADER = "telnyx-timestamp"
# Telnyx: "reject webhooks where telnyx-timestamp is more than 5 minutes old."
DEFAULT_TOLERANCE_S = 300
_MAX_PAGES = 20
# A verification code: 4 to 8 digits that are not part of a longer number. "G-123456" (Google) matches.
_CODE = re.compile(r"(?<!\d)(\d{4,8})(?!\d)")


class TelnyxError(RuntimeError):
    """A Telnyx call failed. The message holds the HTTP status and Telnyx's error code only."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class WebhookSignatureError(ValueError):
    """A webhook is unsigned, badly signed, or outside the time window. The message never holds the body."""


def extract_code(text: str) -> str | None:
    """The first 4 to 8 digit code in an SMS, or None."""
    m = _CODE.search(text or "")
    return m.group(1) if m else None


def mask_code(code: str) -> str:
    """All but the last two digits hidden: "123456" -> "••••56"."""
    return "•" * max(0, len(code) - 2) + code[-2:]


def code_tail(code: str | None) -> str | None:
    """The last two digits: the most that may be logged about a code."""
    return code[-2:] if code else None


def number_tail(phone_number: str) -> str:
    """The last four digits of a number, for logs."""
    return phone_number[-4:]


def verify_webhook(
    public_key_b64: str,
    raw_body: bytes,
    signature_b64: str | None,
    timestamp: str | None,
    tolerance_s: int = DEFAULT_TOLERANCE_S,
    now: float | None = None,
) -> dict[str, Any]:
    """Check a Telnyx webhook and return its JSON object.

    Telnyx signs the bytes `{timestamp}|{raw body}` with Ed25519 and sends the base64 signature in
    telnyx-signature-ed25519 and the unix time in telnyx-timestamp. The raw bytes are checked, never re-serialized
    JSON. A missing key, header or a timestamp outside the window (old or in the future) is refused.
    """
    if not public_key_b64.strip():
        raise WebhookSignatureError("the Telnyx public key is not configured")
    if not signature_b64 or not timestamp:
        raise WebhookSignatureError("missing signature headers")
    try:
        sent_at = int(timestamp.strip())
    except ValueError:
        raise WebhookSignatureError("bad timestamp") from None
    if abs((time.time() if now is None else now) - sent_at) > tolerance_s:
        raise WebhookSignatureError("timestamp outside the allowed window")
    try:
        key = Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key_b64.strip(), validate=True))
        signature = base64.b64decode(signature_b64.strip(), validate=True)
    except (binascii.Error, ValueError):
        raise WebhookSignatureError("bad signature encoding") from None
    try:
        key.verify(signature, timestamp.strip().encode("ascii") + b"|" + raw_body)
    except InvalidSignature:
        raise WebhookSignatureError("signature does not match") from None
    try:
        event = json.loads(raw_body)
    except (UnicodeDecodeError, ValueError):
        raise WebhookSignatureError("body is not JSON") from None
    if not isinstance(event, dict):
        raise WebhookSignatureError("body is not a JSON object")
    return event


def inbound_sms(event: dict[str, Any]) -> dict[str, Any] | None:
    """The fields of a `message.received` event, or None for any other event.

    Returns {message_id, sender, to: [numbers], text, received_at}.
    """
    data = event.get("data")
    if not isinstance(data, dict) or data.get("event_type") != "message.received":
        return None
    payload = data.get("payload")
    if not isinstance(payload, dict) or payload.get("direction") != "inbound":
        return None
    message_id, text = payload.get("id"), payload.get("text")
    if not isinstance(message_id, str) or not message_id or not isinstance(text, str) or not text:
        return None
    sender = payload.get("from")
    recipients = payload.get("to")
    to = [
        r["phone_number"]
        for r in (recipients if isinstance(recipients, list) else [])
        if isinstance(r, dict) and isinstance(r.get("phone_number"), str)
    ]
    received_at = payload.get("received_at")
    return {
        "message_id": message_id,
        "sender": str(sender.get("phone_number") or "") if isinstance(sender, dict) else "",
        "to": to,
        "text": text,
        "received_at": received_at if isinstance(received_at, str) else None,
    }


class TelnyxNumbers:
    """A small client for the Telnyx v2 API. Methods marked SPENDS MONEY create a charge on the Telnyx account."""

    def __init__(self, api_key: str, http: httpx.Client | None = None) -> None:
        if not api_key.strip():
            raise TelnyxError("VS_TELNYX_API_KEY is not set")
        self._http = http or httpx.Client(timeout=httpx.Timeout(20.0, connect=5.0))
        self._headers = {"Authorization": f"Bearer {api_key.strip()}", "Accept": "application/json"}

    def __repr__(self) -> str:  # the default repr is safe, but keep the key out of any future one
        return "TelnyxNumbers()"

    def _call(self, method: str, path: str, *, params: dict | None = None, body: dict | None = None) -> dict[str, Any]:
        try:
            r = self._http.request(method, API_BASE + path, headers=self._headers, params=params, json=body)
        except httpx.HTTPError as exc:
            # Only the exception class: its text can hold the request URL, and a number is in some URLs.
            raise TelnyxError(f"Telnyx is not reachable ({type(exc).__name__})") from None
        if r.is_error:
            raise TelnyxError(f"Telnyx answered HTTP {r.status_code}{_error_code(r)}", status=r.status_code)
        try:
            data = r.json()
        except ValueError:
            raise TelnyxError("Telnyx answered with a body that is not JSON", status=r.status_code) from None
        if not isinstance(data, dict):
            raise TelnyxError("Telnyx answered with an unexpected body", status=r.status_code)
        return data

    def _pages(self, path: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for page in range(1, _MAX_PAGES + 1):
            data = self._call("GET", path, params={**params, "page[number]": page, "page[size]": 250})
            rows = data.get("data")
            out.extend(r for r in (rows if isinstance(rows, list) else []) if isinstance(r, dict))
            meta = data.get("meta")
            if not isinstance(meta, dict) or page >= int(meta.get("total_pages") or 1):
                break
        return out

    # --- long-code phone numbers (these receive SMS today) ---

    def search_available(
        self, country_code: str = "US", number_type: str = "local", limit: int = 5, locality: str | None = None
    ) -> list[dict[str, Any]]:
        """GET /available_phone_numbers: numbers that can be ordered, SMS-capable only. No charge."""
        params: dict[str, Any] = {
            "filter[country_code]": country_code,
            "filter[phone_number_type]": number_type,
            "filter[features]": "sms",
            "filter[limit]": limit,
        }
        if locality:
            params["filter[locality]"] = locality
        rows = self._call("GET", "/available_phone_numbers", params=params).get("data")
        return [r for r in (rows if isinstance(rows, list) else []) if isinstance(r, dict)]

    def order_numbers(self, phone_numbers: list[str], messaging_profile_id: str | None = None) -> dict[str, Any]:
        """POST /number_orders. SPENDS MONEY (a monthly charge per number). The order status is pending, success or
        failure."""
        if not phone_numbers or any(not E164.match(n) for n in phone_numbers):
            raise ValueError("phone_numbers must be E.164 numbers such as +13125550001")
        body: dict[str, Any] = {"phone_numbers": [{"phone_number": n} for n in phone_numbers]}
        if messaging_profile_id:
            body["messaging_profile_id"] = messaging_profile_id
        return _data(self._call("POST", "/number_orders", body=body))

    def list_numbers(self, phone_number: str | None = None) -> list[dict[str, Any]]:
        """GET /phone_numbers: numbers the account owns. With `phone_number`, only numbers that contain its digits:
        Telnyx's filter is a partial match on digits, so the caller must still compare the whole number."""
        if phone_number is None:
            return self._pages("/phone_numbers", {})
        # Telnyx: "Non-numerical characters will result in no values being returned", so the "+" is not sent.
        digits = re.sub(r"\D", "", phone_number)
        if len(digits) < 3:
            raise ValueError("phone_number needs at least three digits")
        return self._pages("/phone_numbers", {"filter[phone_number]": digits})

    def create_messaging_profile(self, name: str, webhook_url: str) -> dict[str, Any]:
        """POST /messaging_profiles with the webhook that receives `message.received` events."""
        if not webhook_url.startswith("https://"):
            raise ValueError("webhook_url must be an https URL")
        body = {
            "name": name,
            "webhook_url": webhook_url,
            "webhook_api_version": "2",
            "whitelisted_destinations": ["US"],
        }
        return _data(self._call("POST", "/messaging_profiles", body=body))

    def set_messaging_profile(self, number_id: str, messaging_profile_id: str) -> dict[str, Any]:
        """PATCH /phone_numbers/{id}/messaging: put a number on a messaging profile, so its SMS reach the webhook."""
        body = {"messaging_profile_id": messaging_profile_id}
        return _data(self._call("PATCH", f"/phone_numbers/{_segment(number_id)}/messaging", body=body))

    def get_message(self, message_id: str) -> dict[str, Any]:
        """GET /messages/{id}: one message with its text. Telnyx keeps it for 10 days. No documented endpoint
        lists inbound messages with their text; the id comes from the webhook. The return value holds the SMS body:
        do not log it."""
        return _data(self._call("GET", f"/messages/{_segment(message_id)}"))

    # --- eSIMs (the Telnyx docs say SMS on SIM numbers is "coming soon": these do not receive codes today) ---

    def purchase_esims(self, amount: int, sim_card_group_id: str | None = None) -> list[dict[str, Any]]:
        """POST /actions/purchase/esims. SPENDS MONEY (a fee per eSIM, then a monthly charge)."""
        if amount < 1:
            raise ValueError("amount must be 1 or more")
        body: dict[str, Any] = {"amount": amount}
        if sim_card_group_id:
            body["sim_card_group_id"] = sim_card_group_id
        rows = self._call("POST", "/actions/purchase/esims", body=body).get("data")
        return [r for r in (rows if isinstance(rows, list) else []) if isinstance(r, dict)]

    def list_sim_cards(self) -> list[dict[str, Any]]:
        """GET /sim_cards."""
        return self._pages("/sim_cards", {})

    def enable_sim_card(self, sim_card_id: str) -> dict[str, Any]:
        """POST /sim_cards/{id}/actions/enable. The SIM must be in a SIM card group. Returns an action to poll."""
        return _data(self._call("POST", f"/sim_cards/{_segment(sim_card_id)}/actions/enable"))

    def esim_activation_code(self, sim_card_id: str) -> str:
        """GET /sim_cards/{id}/activation_code: the contents of the eSIM's QR code. It is one-time use; treat it as
        a secret and do not log it."""
        code = _data(self._call("GET", f"/sim_cards/{_segment(sim_card_id)}/activation_code")).get("activation_code")
        if not isinstance(code, str) or not code:
            raise TelnyxError("Telnyx returned no activation code")
        return code

    def list_mobile_numbers(self) -> list[dict[str, Any]]:
        """GET /mobile_phone_numbers: numbers attached to SIMs (present only after voice is enabled; beta)."""
        return self._pages("/mobile_phone_numbers", {})


def _data(body: dict[str, Any]) -> dict[str, Any]:
    data = body.get("data")
    if not isinstance(data, dict):
        raise TelnyxError("Telnyx answered with an unexpected body")
    return data


def _segment(value: str) -> str:
    """A caller-supplied id used as one URL path segment."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value or ""):
        raise ValueError("not a valid Telnyx id")
    return value


def _error_code(r: httpx.Response) -> str:
    """Telnyx's own error code, when the body has one. Never the title or detail text: they can echo the request."""
    try:
        errors = r.json().get("errors")
        code = errors[0].get("code") if isinstance(errors, list) and errors else None
    except (ValueError, AttributeError, IndexError):
        return ""
    return f" (code {code})" if isinstance(code, str | int) and re.fullmatch(r"[\w-]{1,32}", str(code)) else ""
