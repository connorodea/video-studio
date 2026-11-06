"""The command-group seam (CLI-00): groups in video_studio/cli_<name>.py, named in cli.GROUP_MODULES, add their own
sub-commands through register(sub) and are dispatched like built-in commands. `fonts show` (CLI-08) is the first."""

import sys
import types

import pytest

from tests.test_cli_more import FakeClient, _out, console, use_client  # noqa: F401  (pytest fixtures)
from video_studio import cli
from video_studio.client import ClientError

FONT = {
    "id": "5b0c1d2e-0000-4000-8000-000000000001",
    "name": "Brand Sans",
    "filename": "brand.ttf",
    "format": "ttf",
    "family": "Brand Sans",
    "size_bytes": 48_000,
    "sha256": "ab" * 32,
    "license_attestation": "We bought a desktop + video license",
    "created_at": "2026-11-06T10:00:00",
}


def test_group_module_is_registered_and_dispatched(monkeypatch, console):  # noqa: F811
    ran = []

    def _hello(args):
        ran.append(args.name)
        cli._console().print(f"hello {args.name}")
        return 7

    def register(sub):
        p = sub.add_parser("hello", help="say hello")
        p.add_argument("name")
        p.set_defaults(func=_hello)

    monkeypatch.setitem(sys.modules, "video_studio.cli_fakegroup", types.SimpleNamespace(register=register))
    monkeypatch.setattr(cli, "GROUP_MODULES", ("fakegroup",))
    assert cli.main(["hello", "bees"]) == 7
    assert ran == ["bees"]
    assert "hello bees" in _out(console)


def test_fonts_is_a_listed_group():
    assert "fonts" in cli.GROUP_MODULES


def test_fonts_show_prints_one_font(console, use_client):  # noqa: F811
    c = use_client(FakeClient(get_font=FONT))
    assert cli.main(["fonts", "show", FONT["id"]]) == 0
    assert c.calls == [("get_font", (FONT["id"],), {})]
    out = _out(console)
    for text in (FONT["id"], "Brand Sans", "brand.ttf", "ttf", "48000", "ab" * 32, "desktop + video license"):
        assert text in out


def test_fonts_show_unknown_id_is_an_error(console, use_client, capsys):  # noqa: F811
    use_client(FakeClient(get_font=ClientError("HTTP 404: caption font not found", status=404)))
    assert cli.main(["fonts", "show", "nope"]) == 1
    assert "HTTP 404: caption font not found" in capsys.readouterr().err


def test_existing_fonts_subcommands_still_work(console, use_client):  # noqa: F811
    c = use_client(FakeClient(caption_fonts=[FONT]))
    assert cli.main(["fonts", "list"]) == 0
    assert c.calls == [("caption_fonts", (), {})]


def test_existing_commands_still_parse():
    with pytest.raises(SystemExit) as exc:
        cli.main(["make", "--help"])
    assert exc.value.code == 0
