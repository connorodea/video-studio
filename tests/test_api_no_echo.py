"""SEC-9: an error response never repeats a value the caller sent, so a secret that fails validation is not echoed."""

import pytest

import video_studio.api  # noqa: F401  (loads the app before its routers)
from video_studio import channel_api
from video_studio.youtube import PublishError

pytestmark = pytest.mark.db

CH = "UC" + "a" * 22
MARKER = "SEC9-MARKER-do-not-echo-7f3a"


def _channel(client, headers):
    r = client.post("/v1/channels", json={"slug": "ops", "name": "Ops", "youtube_channel_id": CH}, headers=headers)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_oversize_client_secret_is_not_echoed(client, make_tenant):
    _, h = make_tenant()
    cid = _channel(client, h)
    secret = MARKER + "x" * 600  # over the 512-character limit
    body = {"client_id": "cid.apps.googleusercontent.com", "client_secret": secret, "refresh_token": "rt-1"}
    r = client.put(f"/v1/channels/{cid}/credential", json=body, headers=h)
    assert r.status_code == 422
    assert MARKER not in r.text
    errors = r.json()["detail"]
    assert errors and all(set(e) == {"loc", "msg", "type"} for e in errors)
    assert ["body", "client_secret"] in [e["loc"] for e in errors]


def test_validation_error_keeps_loc_msg_type_and_drops_input(client, make_tenant):
    _, h = make_tenant()
    r = client.post("/v1/jobs", json={"topic": MARKER + "x" * 600, "template": MARKER}, headers=h)
    assert r.status_code == 422
    assert MARKER not in r.text
    errors = r.json()["detail"]
    assert errors and all(set(e) == {"loc", "msg", "type"} for e in errors)
    assert all(e["loc"] and e["msg"] and e["type"] for e in errors)
    assert ["body", "topic"] in [e["loc"] for e in errors]


def test_bad_json_body_is_not_echoed(client, make_tenant):
    _, h = make_tenant()
    raw = '{"topic": "' + MARKER + '", '  # cut short: a JSON decode error
    r = client.post("/v1/jobs", content=raw, headers={**h, "Content-Type": "application/json"})
    assert r.status_code == 422
    assert MARKER not in r.text
    assert all(set(e) == {"loc", "msg", "type"} for e in r.json()["detail"])


def test_youtube_lookup_failure_detail_stays_on_the_server(client, make_tenant, monkeypatch, caplog):
    def fail(_authorized_user):
        raise PublishError(f"lookup failed: {MARKER}")

    monkeypatch.setattr(channel_api, "_lookup", fail)
    _, h = make_tenant()
    cid = _channel(client, h)
    body = {"client_id": "cid.apps.googleusercontent.com", "client_secret": "s", "refresh_token": "rt-1"}
    with caplog.at_level("WARNING", logger="video_studio.channel_api"):
        r = client.put(f"/v1/channels/{cid}/credential", json=body, headers=h)
    assert r.status_code == 502
    assert MARKER not in r.text
    assert r.json()["detail"] == channel_api.YOUTUBE_CHECK_FAILED
    assert MARKER in caplog.text


def test_voicebox_url_with_credentials_is_not_echoed(client, make_tenant):
    _, h = make_tenant()
    body = {"base_url": "https://user:SECRET_VB_TOKEN@vb.example.com"}
    r = client.put("/v1/integrations/voicebox", json=body, headers=h)
    assert r.status_code == 422
    assert "SECRET_VB_TOKEN" not in r.text
    assert all(set(e) == {"loc", "msg", "type"} for e in r.json()["detail"])


def test_voice_problem_does_not_echo_the_voice(client, make_tenant, monkeypatch):
    from video_studio.config import get_settings

    # Kokoro is production's TTS provider; only its branch can refuse a Kokoro-shaped id that is not installed.
    monkeypatch.setattr(get_settings(), "tts_provider", "kokoro")
    _, h = make_tenant()
    voice = "af_sec9marker7f3a"  # passes the VoiceId pattern, so the voice check is what refuses it
    r = client.post("/v1/jobs", json={"topic": "Why cats purr", "voice": voice}, headers=h)
    assert r.status_code == 422
    assert "sec9marker7f3a" not in r.text
    assert "GET /v1/voices lists" in r.text  # the kokoro branch refused it
    assert all(set(e) == {"loc", "msg", "type"} for e in r.json()["detail"])


def test_channel_cadence_time_error_does_not_echo_the_time(client, make_tenant):
    _, h = make_tenant()
    cid = _channel(client, h)
    r = client.patch(f"/v1/channels/{cid}", json={"config": {"cadence": {"times": [MARKER]}}}, headers=h)
    assert r.status_code == 422
    assert MARKER not in r.text
    assert any(e["loc"][-1] == "times" for e in r.json()["detail"])


def test_script_bad_break_does_not_echo_the_break(client, make_tenant):
    _, h = make_tenant()
    script = "Hello there, this is a test. <break " + MARKER + ">"
    r = client.post("/v1/jobs", json={"topic": "Why cats purr", "script": script}, headers=h)
    assert r.status_code == 422
    assert MARKER not in r.text
    assert any(e["loc"] == ["body", "script"] for e in r.json()["detail"])


def test_unknown_experiment_template_does_not_echo_the_id(client, make_tenant):
    _, h = make_tenant("exp", plan="business")
    body = {"topic": "Why cats purr", "templates": [MARKER, "bold"]}
    r = client.post("/v1/experiments", json=body, headers=h)
    assert r.status_code == 422
    assert MARKER not in r.text
    assert all(set(e) == {"loc", "msg", "type"} for e in r.json()["detail"])


def test_fish_action_unknown_name_is_not_echoed(client, make_tenant):
    _, h = make_tenant()
    r = client.post("/v1/fish-agent/action", json={"action": MARKER}, headers=h)
    assert r.status_code == 422
    assert MARKER not in r.text
    assert "not a studio action" in r.json()["detail"]


def test_fish_action_inner_validation_is_a_422_not_a_500(client, make_tenant):
    _, h = make_tenant()
    body = {"action": "create_job", "arguments": {"topic": "Why cats purr", "template": MARKER}, "confirm": True}
    r = client.post("/v1/fish-agent/action", json=body, headers=h)
    assert r.status_code == 422, r.text
    assert MARKER not in r.text
    assert all(set(e) == {"loc", "msg", "type"} for e in r.json()["detail"])


def test_fish_session_upstream_refusal_is_not_echoed(client, make_tenant, monkeypatch):
    from video_studio.config import get_settings
    from video_studio.fish_agent import FishAgentClient, FishAgentError

    monkeypatch.setattr(get_settings(), "fish_api_key", "fk_test")

    def refuse(self, *_a, **_k):
        detail = f"Fish Audio API POST /v1/agent/sessions failed (HTTP 422): [{{'input': '{MARKER}'}}]"
        raise FishAgentError(detail, 422)

    monkeypatch.setattr(FishAgentClient, "create_session", refuse)
    _, h = make_tenant()
    r = client.post("/v1/fish-agent/session", json={"agent_id": "agent-sec9"}, headers=h)
    assert r.status_code == 422
    assert MARKER not in r.text and "agent-sec9" not in r.text


def test_fish_research_upstream_failure_is_not_echoed(client, make_tenant, monkeypatch):
    from video_studio import fish_agent_api
    from video_studio.fish_agent import FishAgentError

    def fail(*_a, **_k):
        raise FishAgentError(f"medical research failed: {MARKER}", status_code=502)

    monkeypatch.setattr(fish_agent_api, "run_voice_research", fail)
    _, h = make_tenant()
    topic = {"topic": "Why octopuses have three hearts"}
    r = client.post("/v1/research", json=topic, headers=h)
    assert r.status_code == 502 and MARKER not in r.text
    r = client.post("/v1/fish-agent/action", json={"action": "research_topic", "arguments": topic}, headers=h)
    assert r.status_code == 502 and MARKER not in r.text


def test_manual_broll_layout_is_not_echoed(client, make_tenant):
    _, h = make_tenant()
    cutaway = {"start_ms": 0, "end_ms": 3000, "query": "cats", "layout": MARKER}
    r = client.post("/v1/jobs", json={"topic": "Why cats purr", "captions": {"broll_manual": [cutaway]}}, headers=h)
    assert r.status_code == 422
    assert MARKER not in r.text
    assert all(set(e) == {"loc", "msg", "type"} for e in r.json()["detail"])


def test_voicebox_unresolvable_host_is_not_echoed(client, make_tenant, monkeypatch):
    import socket

    from video_studio.providers import netguard

    def unresolvable(host, port, *_a, **_k):
        raise socket.gaierror("no such host")

    monkeypatch.setattr(netguard, "_resolve", unresolvable)
    _, h = make_tenant()
    r = client.put("/v1/integrations/voicebox", json={"base_url": "https://sec9-unres-host.example.com"}, headers=h)
    assert r.status_code == 422
    assert "sec9-unres" not in r.text
    assert all(set(e) == {"loc", "msg", "type"} for e in r.json()["detail"])


def test_voicebox_private_address_is_not_echoed(client, make_tenant, monkeypatch):
    import socket

    from video_studio.providers import netguard

    def private(host, port, *_a, **_k):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.99.88.77", port))]

    monkeypatch.setattr(netguard, "_resolve", private)
    _, h = make_tenant()
    r = client.put("/v1/integrations/voicebox", json={"base_url": "https://sec9-priv-host.example.com"}, headers=h)
    assert r.status_code == 422
    assert "10.99.88.77" not in r.text and "sec9-priv" not in r.text
    assert "non-public" in r.json()["detail"][0]["msg"]
