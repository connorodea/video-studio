"""Real E2E CLI tests for `channels` and `commissioning` commands against the live server."""

from __future__ import annotations

import json
import re
import uuid
from pathlib import Path

import pytest

from tests.e2e_cli.conftest import E2EServer

pytestmark = pytest.mark.e2e

_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def test_channels_create_list_show_edit_version(e2e_server: E2EServer, tmp_path: Path) -> None:
    _, api_key = e2e_server.create_tenant("e2e-channels")

    e2e_server.run_cli("channels", "list", api_key=api_key).assert_ok("channels list empty")

    created = e2e_server.run_cli(
        "channels",
        "create",
        "e2e-ocean-lab",
        "--name",
        "Ocean Lab",
        api_key=api_key,
    ).assert_ok("channels create")
    ids = _UUID_RE.findall(created.stdout)
    assert ids, f"expected channel UUID in stdout: {created.stdout}"
    profile_id = ids[0]
    assert "version 1" in created.stdout

    ls = e2e_server.run_cli("channels", "list", api_key=api_key).assert_ok("channels list")
    assert profile_id in ls.stdout
    assert "e2e-ocean-lab" in ls.stdout

    show = e2e_server.run_cli("channels", "show", profile_id, api_key=api_key).assert_ok("channels show")
    ch_data = show.json()
    assert ch_data["id"] == profile_id
    assert ch_data["slug"] == "e2e-ocean-lab"
    assert ch_data["version"] == 1

    cfg_file = tmp_path / "channel_config.json"
    cfg_file.write_text(
        json.dumps(
            {
                "audience": "curious science viewers",
                "niche": "marine science",
                "tone": "clear and concise",
                "template": "minimal",
                "timezone": "UTC",
            }
        ),
        encoding="utf-8",
    )
    edited = e2e_server.run_cli(
        "channels",
        "edit",
        profile_id,
        "--name",
        "Ocean Lab v2",
        "--config",
        str(cfg_file),
        api_key=api_key,
    ).assert_ok("channels edit")
    assert "version 2" in edited.stdout

    v1 = e2e_server.run_cli("channels", "version", profile_id, "1", api_key=api_key).assert_ok("channels version 1")
    v1_data = v1.json()
    assert v1_data["version"] == 1

    v2 = e2e_server.run_cli("channels", "version", profile_id, "2", api_key=api_key).assert_ok("channels version 2")
    v2_data = v2.json()
    assert v2_data["version"] == 2
    assert v2_data["config"]["template"] == "minimal"


def test_commissioning_synthetic_lifecycle(e2e_server: E2EServer) -> None:
    _, api_key = e2e_server.create_tenant("e2e-commissioning")

    ch_res = e2e_server.run_cli(
        "channels",
        "create",
        "e2e-comm-ch",
        "--name",
        "Commission Channel",
        api_key=api_key,
    ).assert_ok("channels create for commissioning")
    channel_id = _UUID_RE.findall(ch_res.stdout)[0]

    run_res = e2e_server.run_cli(
        "commissioning",
        "run",
        "--channel",
        channel_id,
        "--fixture",
        "synthetic-sufficient",
        "--count",
        "2",
        api_key=api_key,
    ).assert_ok("commissioning run")
    run_data = run_res.json()
    commissions = run_data.get("commissions") or []
    assert len(commissions) >= 1, f"expected commissions in run output: {run_data}"
    commission_id = commissions[0]["commission_id"]

    ls = e2e_server.run_cli("commissioning", "list", api_key=api_key).assert_ok("commissioning list")
    assert commission_id in ls.stdout

    show = e2e_server.run_cli("commissioning", "show", commission_id, api_key=api_key).assert_ok("commissioning show")
    detail = show.json()
    latest_rev = detail["revisions"][-1]
    rev_num = str(latest_rev["revision"])
    rev_hash = latest_rev["content_hash"]

    approved = e2e_server.run_cli(
        "commissioning",
        "approve",
        commission_id,
        "--revision",
        rev_num,
        "--hash",
        rev_hash,
        "--notes",
        "e2e harness approved",
        api_key=api_key,
    ).assert_ok("commissioning approve")
    assert approved.json()["decision"] == "approve"

    brief = e2e_server.run_cli("commissioning", "brief", commission_id, api_key=api_key).assert_ok(
        "commissioning brief"
    )
    brief_data = brief.json()
    brief_hash = brief_data["brief_hash"]
    assert brief_hash

    dispatched = e2e_server.run_cli(
        "commissioning",
        "dispatch",
        commission_id,
        "--brief-hash",
        brief_hash,
        "--producer",
        "dry_run",
        "--idempotency-key",
        f"e2e-dispatch-{uuid.uuid4().hex}",
        api_key=api_key,
    ).assert_ok("commissioning dispatch")
    receipt_id = dispatched.json()["receipt_id"]
    assert receipt_id

    receipt = e2e_server.run_cli("commissioning", "receipt", receipt_id, api_key=api_key).assert_ok(
        "commissioning receipt"
    )
    assert receipt.json()["receipt_id"] == receipt_id
