"""Real E2E CLI tests for read-only discovery, diagnostics, catalog, creative remote, and auth failures."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.e2e_cli.conftest import E2EServer

pytestmark = pytest.mark.e2e


def test_version_and_help(e2e_server: E2EServer) -> None:
    res = e2e_server.run_cli("--version").assert_ok("video-studio --version")
    assert "video-studio" in res.stdout

    help_res = e2e_server.run_cli("--help").assert_ok("video-studio --help")
    for cmd in ("make", "jobs", "keys", "assets", "uploads", "drafts", "channels", "publications", "webhooks"):
        assert cmd in help_res.stdout


def test_account_table_and_json(e2e_server: E2EServer) -> None:
    table_res = e2e_server.run_cli("account").assert_ok("account")
    assert "business" in table_res.stdout
    assert e2e_server.tenant_id in table_res.stdout

    json_res = e2e_server.run_cli("account", "--json").assert_ok("account --json")
    data = json_res.json()
    assert data["tenant_id"] == e2e_server.tenant_id
    assert data["plan"] == "business"
    assert "limits" in data and "usage" in data
    assert data["limits"]["max_concurrent_jobs"] >= 1


def test_doctor_against_live_server(e2e_server: E2EServer) -> None:
    res = e2e_server.run_cli("doctor")
    if e2e_server.redis_available:
        res.assert_ok("doctor with postgres + redis up")
        assert "PASS" in res.stdout
        assert "FAIL" not in res.stdout
    else:
        # Without Redis, /ready reports degraded; doctor still checks /health, API key, ffmpeg/ffprobe.
        assert "PASS" in res.stdout


def test_templates_transitions_voices_visuals(e2e_server: E2EServer) -> None:
    tpl = e2e_server.run_cli("templates").assert_ok("templates")
    for name in ("bold", "minimal", "cinematic"):
        assert name in tpl.stdout

    tr = e2e_server.run_cli("transitions").assert_ok("transitions")
    for name in ("auto", "none", "fade"):
        assert name in tr.stdout

    voices = e2e_server.run_cli("voices").assert_ok("voices")
    # Under offline espeak provider, voices returns an empty list with a clear hint and exits 0.
    assert voices.stdout.strip() != ""

    vis = e2e_server.run_cli("visuals").assert_ok("visuals")
    assert "stock" in vis.stdout
    assert "ai" in vis.stdout


def test_caption_styles_and_preview(e2e_server: E2EServer, tmp_path: Path) -> None:
    res = e2e_server.run_cli("caption-styles").assert_ok("caption-styles")
    assert "pop" in res.stdout

    prev = e2e_server.run_cli("caption-styles", "--preview", "pop", "--out", str(tmp_path)).assert_ok(
        "caption-styles --preview"
    )
    png = tmp_path / "caption-style-pop.png"
    assert png.is_file(), f"preview file missing; stdout={prev.stdout}"
    assert png.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


def test_stats_and_recommend(e2e_server: E2EServer) -> None:
    stats = e2e_server.run_cli("stats", "--days", "7").assert_ok("stats --days 7")
    assert "Last 7 days" in stats.stdout
    assert "jobs" in stats.stdout

    rec = e2e_server.run_cli("recommend").assert_ok("recommend")
    assert "Recommended template:" in rec.stdout


def test_styles_catalog(e2e_server: E2EServer) -> None:
    ls = e2e_server.run_cli("styles").assert_ok("styles")
    assert "Video styles" in ls.stdout
    assert "shorts" in ls.stdout

    show = e2e_server.run_cli("styles", "show", "shorts").assert_ok("styles show shorts")
    assert "shorts" in show.stdout
    assert "Looks:" in show.stdout

    make_like = e2e_server.run_cli("styles", "make-like", "shorts", "--topic", "How tides work").assert_ok(
        "styles make-like"
    )
    assert "How tides work" in make_like.stdout
    assert "video-studio make" in make_like.stdout


def test_creative_remote_read_only(e2e_server: E2EServer) -> None:
    elements = e2e_server.run_cli("creative", "remote", "elements").assert_ok("creative remote elements")
    assert isinstance(elements.json(), list)

    batches = e2e_server.run_cli("creative", "remote", "batches").assert_ok("creative remote batches")
    assert isinstance(batches.json(), list)


def test_auth_errors_return_nonzero(e2e_server: E2EServer) -> None:
    missing = e2e_server.run_cli("account", "--json", api_key=None)
    assert missing.returncode != 0

    invalid = e2e_server.run_cli("account", "--json", api_key="vs_invalid_e2e_key")
    assert invalid.returncode != 0
    assert "401" in invalid.combined or "invalid" in invalid.combined.lower()


def test_login_saves_config_and_authenticates(e2e_server: E2EServer, tmp_path: Path) -> None:
    cfg_path = tmp_path / "saved-config.json"

    # Bad key fails cleanly without writing the config file.
    bad = e2e_server.run_cli(
        "login",
        "--url",
        e2e_server.base_url,
        "--key",
        "vs_bad_login_key",
        api_key=None,
        api_url=None,
        cli_config=cfg_path,
    )
    assert bad.returncode != 0
    assert not cfg_path.exists()

    # Valid key saves config (mode 0600) and authenticates subsequent commands without env vars.
    ok = e2e_server.run_cli(
        "login",
        "--url",
        e2e_server.base_url,
        "--key",
        e2e_server.api_key,
        api_key=None,
        api_url=None,
        cli_config=cfg_path,
    ).assert_ok("login")
    assert "logged in" in ok.stdout
    assert cfg_path.is_file()
    assert (cfg_path.stat().st_mode & 0o777) == 0o600

    acct = e2e_server.run_cli(
        "account",
        "--json",
        api_key=None,
        api_url=None,
        cli_config=cfg_path,
    ).assert_ok("account via saved login config")
    assert acct.json()["tenant_id"] == e2e_server.tenant_id
