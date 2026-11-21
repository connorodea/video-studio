"""The Telnyx client and webhook check (docs/TELNYX_NUMBERS.md). Every HTTP call is mocked: no test reaches Telnyx."""

import base64
import json
import logging

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from video_studio.providers import telnyx_numbers as telnyx

KEY = "KEY0123456789abcdef_live_do_not_log"
SMS = "G-481516 is your Google verification code."


def keypair() -> tuple[Ed25519PrivateKey, str]:
    private = Ed25519PrivateKey.generate()
    raw = private.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return private, base64.b64encode(raw).decode()


def sign(private: Ed25519PrivateKey, body: bytes, timestamp: int) -> str:
    return base64.b64encode(private.sign(f"{timestamp}|".encode() + body)).decode()


def event(to: str = "+13125550001", text: str = SMS, message_id: str = "msg-1", event_type: str = "message.received"):
    return {
        "data": {
            "event_type": event_type,
            "id": "evt-1",
            "occurred_at": "2026-11-11T10:00:00.000+00:00",
            "record_type": "event",
            "payload": {
                "id": message_id,
                "direction": "inbound",
                "type": "SMS",
                "from": {"phone_number": "22000", "line_type": "short_code"},
                "to": [{"phone_number": to, "line_type": "long_code"}],
                "text": text,
                "received_at": "2026-11-11T10:00:00.000+00:00",
            },
        },
        "meta": {"attempt": 1, "delivered_to": "https://example.test/hook"},
    }


def client(handler) -> telnyx.TelnyxNumbers:
    return telnyx.TelnyxNumbers(KEY, httpx.Client(transport=httpx.MockTransport(handler)))


# --- codes ---


@pytest.mark.parametrize(
    ("text", "code"),
    [
        (SMS, "481516"),
        ("Your code is 9042", "9042"),
        ("12345678 is your code", "12345678"),
        ("Call +13125550001 now", None),  # 11 digits: a phone number, not a code
        ("no digits here", None),
        ("", None),
    ],
)
def test_extract_code(text, code):
    assert telnyx.extract_code(text) == code


def test_mask_shows_only_the_last_two_digits():
    assert telnyx.mask_code("481516") == "••••16"
    assert telnyx.code_tail("481516") == "16"
    assert telnyx.code_tail(None) is None


# --- webhook signature ---


def test_verify_accepts_a_good_signature_over_the_raw_bytes():
    private, public = keypair()
    body = json.dumps(event(), separators=(", ", ": ")).encode()  # spacing a re-serialize would not keep
    got = telnyx.verify_webhook(public, body, sign(private, body, 1000), "1000", now=1010)
    assert telnyx.inbound_sms(got)["text"] == SMS


@pytest.mark.parametrize(
    "case",
    ["no_key", "no_signature", "no_timestamp", "old", "future", "wrong_key", "body_changed", "bad_base64", "bad_time"],
)
def test_verify_refuses(case):
    private, public = keypair()
    body = json.dumps(event()).encode()
    sig, ts, now = sign(private, body, 1000), "1000", 1010.0
    if case == "no_key":
        public = " "
    elif case == "no_signature":
        sig = None
    elif case == "no_timestamp":
        ts = None
    elif case == "old":
        now = 1000 + 301
    elif case == "future":
        now = 1000 - 301
    elif case == "wrong_key":
        public = keypair()[1]
    elif case == "body_changed":
        body = body.replace(b"481516", b"000000")
    elif case == "bad_base64":
        sig = "not base64 !!"
    elif case == "bad_time":
        ts = "soon"
    with pytest.raises(telnyx.WebhookSignatureError) as err:
        telnyx.verify_webhook(public, body, sig, ts, now=now)
    assert "481516" not in str(err.value) and "000000" not in str(err.value)


@pytest.mark.parametrize(
    "change",
    [
        lambda e: e["data"].update(event_type="message.sent"),
        lambda e: e["data"]["payload"].update(direction="outbound"),
        lambda e: e["data"]["payload"].update(text=""),
        lambda e: e["data"]["payload"].pop("id"),
        lambda e: e.update(data="x"),
    ],
)
def test_inbound_sms_ignores_other_events(change):
    e = event()
    change(e)
    assert telnyx.inbound_sms(e) is None


# --- client ---


def test_every_call_sends_the_key_as_bearer_and_never_in_the_url():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"data": [], "meta": {"total_pages": 1}})

    client(handler).list_numbers("+13125550001")
    (request,) = seen
    assert request.headers["authorization"] == f"Bearer {KEY}"
    assert KEY not in str(request.url)
    assert request.url.path == "/v2/phone_numbers"
    # Telnyx returns nothing for a filter with a non-digit, so the "+" must not be sent.
    assert request.url.params["filter[phone_number]"] == "13125550001"


def test_list_numbers_follows_pages():
    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page[number]"])
        return httpx.Response(200, json={"data": [{"phone_number": f"+1312555000{page}"}], "meta": {"total_pages": 3}})

    assert [n["phone_number"] for n in client(handler).list_numbers()] == [
        "+13125550001",
        "+13125550002",
        "+13125550003",
    ]


def test_endpoints_match_the_documented_paths():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path, json.loads(request.content) if request.content else None))
        if request.url.path.endswith("/activation_code"):
            return httpx.Response(200, json={"data": {"activation_code": "LPA:1$example$CODE"}})
        if request.url.path == "/v2/actions/purchase/esims":
            return httpx.Response(202, json={"data": [{"id": "sim-1"}]})
        if request.url.path == "/v2/available_phone_numbers":
            return httpx.Response(200, json={"data": [{"phone_number": "+13125550001"}]})
        return httpx.Response(200, json={"data": {"id": "x"}, "meta": {"total_pages": 1}})

    c = client(handler)
    c.search_available(limit=1)
    c.order_numbers(["+13125550001"], messaging_profile_id="mp-1")
    c.create_messaging_profile("vs-codes", "https://hooks.example.test/v1/telnyx/webhooks/messaging")
    c.set_messaging_profile("123", "mp-1")
    c.get_message("msg-1")
    assert c.purchase_esims(1) == [{"id": "sim-1"}]
    c.enable_sim_card("sim-1")
    assert c.esim_activation_code("sim-1") == "LPA:1$example$CODE"
    assert [(m, p) for m, p, _ in calls] == [
        ("GET", "/v2/available_phone_numbers"),
        ("POST", "/v2/number_orders"),
        ("POST", "/v2/messaging_profiles"),
        ("PATCH", "/v2/phone_numbers/123/messaging"),
        ("GET", "/v2/messages/msg-1"),
        ("POST", "/v2/actions/purchase/esims"),
        ("POST", "/v2/sim_cards/sim-1/actions/enable"),
        ("GET", "/v2/sim_cards/sim-1/activation_code"),
    ]
    assert calls[1][2] == {"phone_numbers": [{"phone_number": "+13125550001"}], "messaging_profile_id": "mp-1"}
    assert calls[5][2] == {"amount": 1}


def test_bad_input_is_refused_before_any_call():
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no call expected")

    c = client(handler)
    for call in (
        lambda: c.order_numbers(["3125550001"]),
        lambda: c.order_numbers([]),
        lambda: c.purchase_esims(0),
        lambda: c.get_message("../phone_numbers"),
        lambda: c.create_messaging_profile("x", "http://plain.example.test/hook"),
    ):
        with pytest.raises(ValueError):
            call()


def test_errors_hold_no_key_and_no_response_text(caplog):
    def refused(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"errors": [{"code": "10009", "title": f"bad key {KEY}", "detail": SMS}]})

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.url} with {KEY}")

    with caplog.at_level(logging.DEBUG):
        for handler, status in ((refused, 401), (down, None)):
            with pytest.raises(telnyx.TelnyxError) as err:
                client(handler).get_message("msg-1")
            assert err.value.status == status
            assert KEY not in str(err.value) and "481516" not in str(err.value)
            assert err.value.__cause__ is None  # the transport error's text can hold the URL
    assert "code 10009" in str(err.value) or err.value.status is None
    assert KEY not in caplog.text and KEY not in repr(client(refused))


def test_an_empty_key_is_refused():
    with pytest.raises(telnyx.TelnyxError):
        telnyx.TelnyxNumbers("  ")
