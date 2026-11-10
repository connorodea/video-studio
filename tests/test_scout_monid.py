"""The Monid CLI runner used by scout's deep research (UPS-692). No network: the runner is a fake."""

import json

import pytest

from video_studio.scout import monid


def _ok(output) -> str:
    return json.dumps({"status": "COMPLETED", "output": output})


def test_build_argv_bounds_the_wait_and_asks_for_json():
    argv = monid.build_argv("tikhub", "/api/v1/x", query={"q": "a"}, wait_s=45, binary="monid")
    assert argv[:5] == ["monid", "run", "-p", "tikhub", "-e"]
    assert argv[argv.index("-w") + 1] == "45"
    assert argv[-1] == "-j"
    assert json.loads(argv[argv.index("--query") + 1]) == {"q": "a"}


def test_build_argv_sends_a_body_only_when_given():
    argv = monid.build_argv("apify", "/run", body={"maxComments": 5}, binary="monid")
    assert json.loads(argv[argv.index("-i") + 1]) == {"maxComments": 5}
    assert "--query" not in argv


def test_nonzero_exit_is_a_plain_monid_error():
    with pytest.raises(monid.MonidError, match="monid exited 2: bad flag"):
        monid.parse_result(2, "", "usage\nbad flag")


def test_a_run_that_did_not_complete_is_rejected():
    with pytest.raises(monid.MonidError, match="status 'FAILED'"):
        monid.parse_result(0, json.dumps({"status": "FAILED"}), "")


def test_completed_run_with_a_provider_rate_limit_is_rejected():
    body = {
        "status": "COMPLETED",
        "providerResponse": {"httpStatus": 429, "error": {"detail": {"message": "rate limited"}}},
        "output": None,
    }
    with pytest.raises(monid.MonidError, match="provider returned HTTP 429: rate limited"):
        monid.parse_result(0, json.dumps(body), "")


def test_null_output_is_not_mistaken_for_an_empty_result():
    with pytest.raises(monid.MonidError, match="carried no output"):
        monid.parse_result(0, json.dumps({"status": "COMPLETED", "output": None}), "")


def test_non_json_stdout_is_rejected():
    with pytest.raises(monid.MonidError, match="not JSON"):
        monid.parse_result(0, "<html>", "")


def test_call_returns_the_output_from_the_runner():
    seen = {}

    def runner(argv, timeout):
        seen["timeout"] = timeout
        return 0, _ok([{"video_id": "abc"}]), ""

    out = monid.call("tikhub", "/api/v1/x", query={"q": "a"}, wait_s=30, runner=runner, binary="monid")
    assert out == [{"video_id": "abc"}]
    assert seen["timeout"] > 30  # the process timeout always leaves room beyond the monid wait


def test_missing_cli_is_reported_in_plain_words():
    def runner(argv, timeout):
        raise monid.MonidError("monid CLI not found: no such file")

    with pytest.raises(monid.MonidError, match="CLI not found"):
        monid.call("tikhub", "/x", runner=runner, binary="monid")


def test_binary_comes_from_the_setting_when_not_given(monkeypatch):
    from video_studio.config import get_settings

    get_settings.cache_clear()
    monkeypatch.setenv("VS_MONID_BIN", "/opt/bin/monid")
    try:
        assert monid.configured_binary() == "/opt/bin/monid"
    finally:
        get_settings.cache_clear()
    monkeypatch.delenv("VS_MONID_BIN", raising=False)
    get_settings.cache_clear()
    try:
        assert monid.configured_binary() == "monid"
    finally:
        get_settings.cache_clear()
