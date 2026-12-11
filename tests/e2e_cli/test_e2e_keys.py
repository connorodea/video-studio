"""Real E2E CLI tests for `video-studio keys list | create | revoke | rotate`."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from tests.e2e_cli.conftest import E2EServer

pytestmark = pytest.mark.e2e

_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def test_keys_list_create_revoke_lifecycle(e2e_server: E2EServer) -> None:
    tenant_id, primary_key = e2e_server.create_tenant("e2e-keys-lifecycle")

    ls1 = e2e_server.run_cli("keys", "list", api_key=primary_key).assert_ok("keys list")
    assert "(in use)" in ls1.stdout
    assert "active" in ls1.stdout

    created = e2e_server.run_cli("keys", "create", api_key=primary_key).assert_ok("keys create")
    ids = _UUID_RE.findall(created.stdout)
    assert ids, f"expected key UUID in output: {created.stdout}"
    new_key_id = ids[0]

    # The raw key is printed on its own line after the header line.
    raw_lines = [line.strip() for line in created.stdout.splitlines() if line.strip().startswith("vs_")]
    assert raw_lines, f"expected raw vs_ API key in output: {created.stdout}"
    new_raw_key = raw_lines[-1]

    # Prove the newly created key actually authenticates against the live API.
    acct = e2e_server.run_cli("account", "--json", api_key=new_raw_key).assert_ok("account with new key")
    assert acct.json()["tenant_id"] == tenant_id

    ls2 = e2e_server.run_cli("keys", "list", api_key=primary_key).assert_ok("keys list after create")
    assert new_key_id in ls2.stdout

    rev = e2e_server.run_cli("keys", "revoke", new_key_id, "--yes", api_key=primary_key).assert_ok("keys revoke")
    assert new_key_id in rev.stdout
    assert "revoked" in rev.stdout

    # Revoked key must immediately fail against the real server.
    rejected = e2e_server.run_cli("account", "--json", api_key=new_raw_key)
    assert rejected.returncode != 0
    assert "401" in rejected.combined or "invalid" in rejected.combined.lower()


def test_keys_rotate_updates_config_and_revokes_old(e2e_server: E2EServer, tmp_path: Path) -> None:
    tenant_id, old_key = e2e_server.create_tenant("e2e-keys-rotate")
    cfg_path = tmp_path / "cli-config.json"
    cfg_path.write_text(json.dumps({"url": e2e_server.base_url, "api_key": old_key}), encoding="utf-8")
    cfg_path.chmod(0o600)

    # First verify that setting VS_API_KEY makes `keys rotate` refuse safely.
    refused = e2e_server.run_cli("keys", "rotate", "--yes", api_key=old_key, cli_config=cfg_path)
    assert refused.returncode != 0
    assert "VS_API_KEY" in refused.combined

    # Now unset VS_API_KEY / VS_API_URL so `keys rotate` uses VS_CLI_CONFIG.
    rotated = e2e_server.run_cli(
        "keys",
        "rotate",
        "--yes",
        api_key=None,
        api_url=None,
        cli_config=cfg_path,
    ).assert_ok("keys rotate --yes")
    assert "new key" in rotated.stdout
    assert "revoked" in rotated.stdout

    saved = json.loads(cfg_path.read_text(encoding="utf-8"))
    new_key = saved["api_key"]
    assert new_key != old_key

    # New key works; old key is revoked.
    ok_acct = e2e_server.run_cli("account", "--json", api_key=new_key).assert_ok("account with rotated key")
    assert ok_acct.json()["tenant_id"] == tenant_id

    old_acct = e2e_server.run_cli("account", "--json", api_key=old_key)
    assert old_acct.returncode != 0
