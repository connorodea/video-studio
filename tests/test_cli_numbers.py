"""`video-studio numbers list | assign | code` (docs/TELNYX_NUMBERS.md)."""

import httpx

from tests.test_cli_more import _out, console, use_client  # noqa: F401  (pytest fixtures)
from video_studio import cli
from video_studio.client import Client, ClientConfig

N = "+13125550001"


def _http_client(handler) -> Client:
    http = httpx.Client(base_url="http://api", transport=httpx.MockTransport(handler))
    return Client(ClientConfig(url="http://api", api_key="vs_test"), http)


def test_list_assign_and_code(console, use_client):  # noqa: F811
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.raw_path.decode(), request.content.decode()))
        path = request.url.path
        if path == "/v1/numbers":
            return httpx.Response(
                200, json=[{"phone_number": N, "channel_label": "Operator Daily", "last_sms_at": None}]
            )
        if path == "/v1/numbers/account":
            row = {"phone_number": N, "status": "active", "messaging_profile_id": None, "channel_label": None}
            return httpx.Response(200, json=[row])
        if request.method == "PUT":
            return httpx.Response(200, json={"phone_number": N, "channel_label": "Operator Daily"})
        reveal = request.url.params.get("reveal") == "true"
        code = {"phone_number": N, "channel_label": "Operator Daily", "sender": "22000", "age_s": 12, "text": None}
        return httpx.Response(200, json=code | {"code": "481516" if reveal else "••••16", "masked": not reveal})

    use_client(_http_client(handler))
    assert cli.main(["numbers", "list"]) == 0
    assert cli.main(["numbers", "list", "--account"]) == 0
    assert cli.main(["numbers", "assign", N, "Operator Daily"]) == 0
    assert cli.main(["numbers", "code", N]) == 0
    out = _out(console)
    assert "••••16" in out and "481516" not in out and "--reveal" in out
    assert cli.main(["numbers", "code", N, "--reveal"]) == 0
    assert "481516" in _out(console)
    assert [(m, p) for m, p, _ in seen] == [
        ("GET", "/v1/numbers"),
        ("GET", "/v1/numbers/account"),
        ("PUT", "/v1/numbers/%2B13125550001"),
        ("GET", "/v1/numbers/%2B13125550001/code"),
        ("GET", "/v1/numbers/%2B13125550001/code?reveal=true"),
    ]
    assert seen[2][2] == '{"channel_label":"Operator Daily"}'


def test_empty_register_and_an_sms_with_no_code(console, use_client):  # noqa: F811
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/numbers":
            return httpx.Response(200, json=[])
        code = {"phone_number": N, "channel_label": "x", "sender": "", "age_s": 3, "code": None, "masked": True}
        reveal = request.url.params.get("reveal") == "true"
        return httpx.Response(200, json=code | {"text": "Welcome [bold]you[/]" if reveal else None})

    use_client(_http_client(handler))
    assert cli.main(["numbers", "list"]) == 0
    assert cli.main(["numbers", "code", N]) == 0
    assert cli.main(["numbers", "code", N, "--reveal"]) == 0
    out = _out(console)
    assert "numbers assign" in out and "has no code" in out and "Welcome [bold]you[/]" in out
