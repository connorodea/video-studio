"""The number register, the code route and the Telnyx webhook (docs/TELNYX_NUMBERS.md). Telnyx is mocked."""

import json
import logging
import secrets
import time

import httpx
import pytest
from sqlalchemy import select

from tests.test_telnyx_numbers import KEY, SMS, event, keypair, sign
from video_studio.config import get_settings
from video_studio.db import InboundSms, PhoneNumber, session_scope
from video_studio.providers import telnyx_numbers as telnyx

HOOK = "/v1/telnyx/webhooks/messaging"


@pytest.fixture
def setup(client, make_tenant, monkeypatch):
    """Tenant A is the Telnyx tenant; B is another tenant. The fake Telnyx account owns `owned`."""
    a_id, a = make_tenant("numbers-a")
    _b_id, b = make_tenant("numbers-b")
    private, public = keypair()
    monkeypatch.setenv("VS_TELNYX_API_KEY", KEY)
    monkeypatch.setenv("VS_TELNYX_PUBLIC_KEY", public)
    monkeypatch.setenv("VS_TELNYX_TENANT_ID", a_id)
    get_settings.cache_clear()
    suffix = f"{secrets.randbelow(10**7):07d}"
    owned = [f"+1312{suffix}", f"+1773{suffix}"]
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        wanted = request.url.params.get("filter[phone_number]")
        assert wanted is None or wanted.isdigit()  # real Telnyx returns nothing for a filter with a "+"
        rows = [
            {"id": f"id-{n[-4:]}", "phone_number": n, "status": "active", "messaging_profile_id": "mp-1"}
            for n in owned
            if wanted is None or wanted in n
        ]
        return httpx.Response(200, json={"data": rows, "meta": {"total_pages": 1}})

    from video_studio import numbers_api  # after `client`: importing it before video_studio.api is a cycle

    real_client = numbers_api._client
    monkeypatch.setattr(
        "video_studio.numbers_api._client",
        lambda: telnyx.TelnyxNumbers(KEY, httpx.Client(transport=httpx.MockTransport(handler))),
    )

    def deliver(body: dict | bytes, *, signed: bool = True, timestamp: int | None = None, key=private):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        ts = int(time.time()) if timestamp is None else timestamp
        headers = {"content-type": "application/json"}
        if signed:
            headers |= {telnyx.SIGNATURE_HEADER: sign(key, raw, ts), telnyx.TIMESTAMP_HEADER: str(ts)}
        return client.post(HOOK, content=raw, headers=headers)

    return type(
        "S",
        (),
        {
            "c": client,
            "a": a,
            "b": b,
            "a_id": a_id,
            "owned": owned,
            "calls": calls,
            "deliver": deliver,
            "real_client": real_client,
        },
    )


def _stored(number: str) -> list[InboundSms]:
    with session_scope() as db:
        return list(db.execute(select(InboundSms).where(InboundSms.phone_number == number)).scalars())


def test_assign_list_and_code_flow(setup):
    s, n = setup, setup.owned[0]
    r = s.c.put(f"/v1/numbers/{n}", json={"channel_label": "Operator Daily"}, headers=s.a)
    assert r.status_code == 200, r.text
    assert r.json()["channel_label"] == "Operator Daily" and r.json()["last_sms_at"] is None
    assert s.c.get(f"/v1/numbers/{n}/code", headers=s.a).status_code == 404  # no SMS yet

    assert s.deliver(event(to=n, message_id=f"m-{n}")).json() == {"status": "stored"}
    listed = s.c.get("/v1/numbers", headers=s.a).json()
    assert [x["phone_number"] for x in listed] == [n] and listed[0]["last_sms_at"]

    masked = s.c.get(f"/v1/numbers/{n}/code", headers=s.a).json()
    assert masked["code"] == "••••16" and masked["masked"] is True and masked["text"] is None
    assert "481516" not in json.dumps(masked)
    assert masked["sender"] == "22000" and masked["channel_label"] == "Operator Daily"
    shown = s.c.get(f"/v1/numbers/{n}/code", params={"reveal": "true"}, headers=s.a).json()
    assert shown["code"] == "481516" and shown["masked"] is False and shown["text"] is None

    # A second assign changes the label and makes no Telnyx call.
    before = len(s.calls)
    r = s.c.put(f"/v1/numbers/{n}", json={"channel_label": "Second"}, headers=s.a)
    assert r.json()["channel_label"] == "Second" and len(s.calls) == before

    account = {x["phone_number"]: x for x in s.c.get("/v1/numbers/account", headers=s.a).json()}
    assert account[n]["channel_label"] == "Second" and account[s.owned[1]]["channel_label"] is None


def test_the_body_is_stored_sealed(setup):
    s, n = setup, setup.owned[0]
    s.c.put(f"/v1/numbers/{n}", json={"channel_label": "x"}, headers=s.a)
    s.deliver(event(to=n, message_id=f"m-{n}"))
    (row,) = _stored(n)
    assert row.text_sealed.startswith("v1:") and "481516" not in row.text_sealed and str(row.tenant_id) == s.a_id


def test_an_sms_with_no_code_shows_its_text_only_on_reveal(setup):
    s, n = setup, setup.owned[0]
    s.c.put(f"/v1/numbers/{n}", json={"channel_label": "x"}, headers=s.a)
    s.deliver(event(to=n, message_id=f"m-{n}", text="Welcome to the service"))
    masked = s.c.get(f"/v1/numbers/{n}/code", headers=s.a).json()
    assert masked["code"] is None and masked["text"] is None
    assert s.c.get(f"/v1/numbers/{n}/code?reveal=true", headers=s.a).json()["text"] == "Welcome to the service"


def test_another_tenant_cannot_assign_list_or_read(setup):
    s, n = setup, setup.owned[0]
    s.c.put(f"/v1/numbers/{n}", json={"channel_label": "x"}, headers=s.a)
    s.deliver(event(to=n, message_id=f"m-{n}"))
    for r in (
        s.c.get("/v1/numbers", headers=s.b),
        s.c.get("/v1/numbers/account", headers=s.b),
        s.c.put(f"/v1/numbers/{n}", json={"channel_label": "mine"}, headers=s.b),
        s.c.put(f"/v1/numbers/{s.owned[1]}", json={"channel_label": "mine"}, headers=s.b),
        s.c.get(f"/v1/numbers/{n}/code", headers=s.b),
        s.c.get(f"/v1/numbers/{n}/code?reveal=true", headers=s.b),
    ):
        assert r.status_code == 404 and "481516" not in r.text, r.text
    with session_scope() as db:
        assert db.get(PhoneNumber, n).channel_label == "x" and db.get(PhoneNumber, s.owned[1]) is None
    assert s.c.get("/v1/numbers").status_code == 401  # no API key


def test_a_number_bound_to_another_tenant_is_a_conflict_even_for_the_telnyx_tenant(setup, make_tenant, monkeypatch):
    s, n = setup, setup.owned[0]
    s.c.put(f"/v1/numbers/{n}", json={"channel_label": "x"}, headers=s.a)
    c_id, c = make_tenant("numbers-c")
    monkeypatch.setenv("VS_TELNYX_TENANT_ID", c_id)  # the operator moved the feature to tenant C
    get_settings.cache_clear()
    assert s.c.put(f"/v1/numbers/{n}", json={"channel_label": "y"}, headers=c).status_code == 409
    assert s.c.get(f"/v1/numbers/{n}/code", headers=c).status_code == 404
    assert s.c.get("/v1/numbers", headers=c).json() == []


def test_assign_refuses_a_number_the_account_does_not_own_and_bad_input(setup):
    s = setup
    assert s.c.put("/v1/numbers/+14155550199", json={"channel_label": "x"}, headers=s.a).status_code == 404
    assert s.c.put("/v1/numbers/3125550001", json={"channel_label": "x"}, headers=s.a).status_code == 422
    assert s.c.put(f"/v1/numbers/{s.owned[0]}", json={"channel_label": ""}, headers=s.a).status_code == 422
    assert s.c.get("/v1/numbers", headers=s.a).json() == []


def test_the_feature_is_off_without_a_tenant_or_a_key(setup, monkeypatch):
    s, n = setup, setup.owned[0]
    monkeypatch.setenv("VS_TELNYX_TENANT_ID", "")
    get_settings.cache_clear()
    assert s.c.get("/v1/numbers", headers=s.a).status_code == 404
    monkeypatch.setenv("VS_TELNYX_TENANT_ID", s.a_id)
    monkeypatch.setenv("VS_TELNYX_API_KEY", "")
    monkeypatch.setattr("video_studio.numbers_api._client", s.real_client)
    get_settings.cache_clear()
    assert s.c.put(f"/v1/numbers/{n}", json={"channel_label": "x"}, headers=s.a).status_code == 503
    assert s.c.get("/v1/numbers/account", headers=s.a).status_code == 503
    assert s.c.get("/v1/numbers", headers=s.a).json() == []


def test_webhook_refuses_unsigned_bad_and_stale_calls(setup, monkeypatch):
    s, n = setup, setup.owned[0]
    s.c.put(f"/v1/numbers/{n}", json={"channel_label": "x"}, headers=s.a)
    body = event(to=n, message_id=f"m-{n}")
    assert s.deliver(body, signed=False).status_code == 401
    assert s.deliver(body, key=keypair()[0]).status_code == 401
    assert s.deliver(body, timestamp=int(time.time()) - 301).status_code == 401
    assert s.deliver(body, timestamp=int(time.time()) + 301).status_code == 401
    raw = json.dumps(body).encode()
    ts = int(time.time())
    private = keypair()[0]
    tampered = s.c.post(
        HOOK,
        content=raw.replace(b"481516", b"000000"),
        headers={telnyx.SIGNATURE_HEADER: sign(private, raw, ts), telnyx.TIMESTAMP_HEADER: str(ts)},
    )
    assert tampered.status_code == 401 and "000000" not in tampered.text
    assert s.deliver(b"x" * 70_000).status_code == 413
    assert _stored(n) == []

    monkeypatch.setenv("VS_TELNYX_PUBLIC_KEY", "")  # no key: every call is refused, signed or not
    get_settings.cache_clear()
    assert s.deliver(body).status_code == 503
    assert _stored(n) == []


def test_webhook_ignores_unknown_numbers_and_other_events_and_dedupes(setup):
    s, n = setup, setup.owned[0]
    s.c.put(f"/v1/numbers/{n}", json={"channel_label": "x"}, headers=s.a)
    assert s.deliver(event(to=s.owned[1], message_id="m-unknown")).json() == {"status": "ignored"}
    assert s.deliver(event(to=n, message_id="m-sent", event_type="message.finalized")).json() == {"status": "ignored"}
    assert s.deliver({"data": "x"}).json() == {"status": "ignored"}
    assert _stored(n) == [] and _stored(s.owned[1]) == []
    first = event(to=n, message_id=f"m-{n}")
    assert s.deliver(first).json() == {"status": "stored"}
    assert s.deliver(first).json() == {"status": "duplicate"}
    assert len(_stored(n)) == 1


def test_an_old_sms_is_deleted_when_a_newer_one_arrives(setup, monkeypatch):
    s, n = setup, setup.owned[0]
    s.c.put(f"/v1/numbers/{n}", json={"channel_label": "x"}, headers=s.a)
    old = event(to=n, message_id=f"old-{n}", text="Your code is 1111")
    old["data"]["payload"]["received_at"] = "2026-01-01T00:00:00+00:00"
    s.deliver(old)
    assert len(_stored(n)) == 1
    s.deliver(event(to=n, message_id=f"new-{n}", text="Your code is 2222"))
    new = event(to=n, message_id=f"newer-{n}", text="Your code is 3333")
    new["data"]["payload"]["received_at"] = None  # stored as "now"
    s.deliver(new)
    assert {r.provider_message_id for r in _stored(n)} >= {f"newer-{n}"}
    assert f"old-{n}" not in {r.provider_message_id for r in _stored(n)}
    assert s.c.get(f"/v1/numbers/{n}/code?reveal=true", headers=s.a).json()["code"] == "3333"


def test_logs_hold_no_key_no_body_and_at_most_two_digits_of_a_code(setup, caplog):
    s, n = setup, setup.owned[0]
    with caplog.at_level(logging.DEBUG):
        s.c.put(f"/v1/numbers/{n}", json={"channel_label": "x"}, headers=s.a)
        s.deliver(event(to=n, message_id=f"m-{n}"))
        s.deliver(event(to=n, message_id=f"m-{n}"), signed=False)
        s.c.get(f"/v1/numbers/{n}/code", headers=s.a)
        s.c.get(f"/v1/numbers/{n}/code?reveal=true", headers=s.a)
    logged = caplog.text + " ".join(json.dumps(r.__dict__, default=str) for r in caplog.records)
    assert KEY not in logged and SMS not in logged and "481516" not in logged and "verification code" not in logged
    received = [r for r in caplog.records if r.getMessage() == "telnyx.sms_received"]
    assert len(received) == 1 and received[0].code_tail == "16" and received[0].number_tail == n[-4:]
    assert [r.code_tail for r in caplog.records if r.getMessage() == "telnyx.code_revealed"] == ["16"]


def test_a_storage_failure_is_answered_not_raised_and_holds_no_sms_text(setup, monkeypatch, caplog):
    """An exception that leaves the handler would reach Sentry with frame locals, which hold the SMS text."""
    s, n = setup, setup.owned[0]
    s.c.put(f"/v1/numbers/{n}", json={"channel_label": "x"}, headers=s.a)

    def broken(*_args):
        raise RuntimeError(f"disk full while sealing {SMS}")

    monkeypatch.setattr("video_studio.numbers_api.seal", broken)
    with caplog.at_level(logging.DEBUG):
        r = s.deliver(event(to=n, message_id=f"m-{n}"))  # TestClient re-raises an exception that leaves the app
    assert r.status_code == 503 and "481516" not in r.text
    assert "481516" not in caplog.text and "telnyx webhook failed (RuntimeError)" in caplog.text
    assert _stored(n) == []
