"""Shared CLI helpers (CLI-H1): bounded --limit, typed delete confirmation, script file reading, job tail."""

import argparse

import pytest

from tests.test_cli_more import FakeClient, _job, _out, console, use_client  # noqa: F401  (pytest fixtures)
from video_studio import cli

LIMIT_COMMANDS = [
    ["jobs"],
    ["publications", "list"],
    ["drafts", "list"],
    ["uploads", "list"],
]


@pytest.mark.parametrize("cmd", LIMIT_COMMANDS, ids=lambda c: " ".join(c))
@pytest.mark.parametrize("bad", ["0", "101"])
def test_limit_is_range_checked_on_every_list(cmd, bad, use_client, console, capsys):  # noqa: F811
    c = use_client(FakeClient())
    with pytest.raises(SystemExit) as exc:
        cli.main([*cmd, "--limit", bad])
    assert exc.value.code == 2
    assert "must be a whole number between 1 and 100" in capsys.readouterr().err
    assert c.calls == []


def test_limit_1_100_accepts_bounds_and_rejects_junk():
    assert cli.limit_1_100("1") == 1 and cli.limit_1_100("100") == 100
    for bad in ("0", "101", "-3", "abc", ""):
        with pytest.raises(argparse.ArgumentTypeError, match="1 and 100"):
            cli.limit_1_100(bad)


def test_confirm_delete_yes_does_not_ask(console, monkeypatch):  # noqa: F811
    monkeypatch.setattr("builtins.input", lambda *_: pytest.fail("must not ask"))
    assert cli.confirm_delete(console, "draft abc", True) is True


@pytest.mark.parametrize("answer,ok", [("delete", True), ("  DELETE ", True), ("no", False), ("", False)])
def test_confirm_delete_asks_for_the_typed_word(answer, ok, console, monkeypatch):  # noqa: F811
    prompts = []
    monkeypatch.setattr("builtins.input", lambda prompt="": prompts.append(prompt) or answer)
    assert cli.confirm_delete(console, "draft abc", False) is ok
    assert "draft abc" in prompts[0] and "'delete'" in prompts[0]
    assert ("not deleted" in _out(console)) is (not ok)


def test_read_script_file_returns_text_and_validates(tmp_path):
    good = tmp_path / "g.txt"
    good.write_text("[a] Words here, enough to be valid.", encoding="utf-8")
    assert cli.read_script_file(str(good)) == "[a] Words here, enough to be valid."
    bad = tmp_path / "b.txt"
    bad.write_text("Fine.\n\n[never closed. Oops.", encoding="utf-8")
    with pytest.raises(SystemExit, match=r"script file: scene 2: \[ is never closed"):
        cli.read_script_file(str(bad))
    with pytest.raises(SystemExit, match="cannot read script file"):
        cli.read_script_file(str(tmp_path / "missing.txt"))


def test_finish_job_failed_returns_1(console, use_client):  # noqa: F811
    c = use_client(FakeClient(job=_job(status="failed", error="boom")))
    args = argparse.Namespace(out="x", open=False)
    assert cli.finish_job(c, "11111111-aaaa", args, console) == 1
    out = _out(console)
    assert "failed" in out and "boom" in out
