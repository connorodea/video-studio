"""Real E2E CLI tests for `drafts` and `webhooks` commands against the live server."""

from __future__ import annotations

import re
import uuid
from pathlib import Path

import pytest

from tests.e2e_cli.conftest import E2EServer

pytestmark = pytest.mark.e2e

_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def test_drafts_create_list_show_edit_delete(e2e_server: E2EServer, tmp_path: Path) -> None:
    _, api_key = e2e_server.create_tenant("e2e-drafts")

    empty = e2e_server.run_cli("drafts", "list", api_key=api_key).assert_ok("drafts list empty")
    assert "no drafts yet" in empty.stdout

    # 1. Server-generated draft using the offline deterministic script provider.
    created = e2e_server.run_cli(
        "drafts",
        "create",
        "How ocean tides work",
        "--style",
        "how-to",
        api_key=api_key,
    ).assert_ok("drafts create --style how-to")
    draft_ids = _UUID_RE.findall(created.stdout)
    assert draft_ids, f"expected draft UUID in stdout: {created.stdout}"
    draft_id = draft_ids[0]
    assert "deterministic" in created.stdout

    ls = e2e_server.run_cli("drafts", "list", "--limit", "10", api_key=api_key).assert_ok("drafts list")
    assert draft_id in ls.stdout

    show = e2e_server.run_cli("drafts", "show", draft_id, api_key=api_key).assert_ok("drafts show")
    assert draft_id in show.stdout
    assert "How ocean tides work" in show.stdout

    # 2. Edit title and script via --script-file.
    edited_script = tmp_path / "edited.txt"
    edited_script.write_text(
        "[ocean waves] The moon pulls on the ocean.\n\n[beach tide] That pull creates two daily tides.\n",
        encoding="utf-8",
    )
    e2e_server.run_cli(
        "drafts",
        "edit",
        draft_id,
        "--title",
        "Ocean Tides Explained Simply",
        "--script-file",
        str(edited_script),
        api_key=api_key,
    ).assert_ok("drafts edit")

    show2 = e2e_server.run_cli("drafts", "show", draft_id, api_key=api_key).assert_ok("drafts show after edit")
    assert "Ocean Tides Explained Simply" in show2.stdout
    assert "The moon pulls on the ocean." in show2.stdout

    # 3. Create a custom-script draft directly.
    custom_created = e2e_server.run_cli(
        "drafts",
        "create",
        "Custom tide script",
        "--script-file",
        str(edited_script),
        api_key=api_key,
    ).assert_ok("drafts create --script-file")
    custom_id = _UUID_RE.findall(custom_created.stdout)[0]
    assert "custom" in custom_created.stdout

    # 4. Delete both drafts and confirm 404 afterwards.
    e2e_server.run_cli("drafts", "delete", draft_id, "--yes", api_key=api_key).assert_ok("drafts delete")
    e2e_server.run_cli("drafts", "delete", custom_id, "--yes", api_key=api_key).assert_ok("drafts delete custom")

    missing = e2e_server.run_cli("drafts", "show", draft_id, api_key=api_key)
    assert missing.returncode != 0


def test_webhooks_secret_lifecycle_and_status(e2e_server: E2EServer) -> None:
    _, api_key = e2e_server.create_tenant("e2e-webhooks")

    before = e2e_server.run_cli("webhooks", "secret", "show", api_key=api_key).assert_ok("webhooks secret show before")
    assert "no webhook secret yet" in before.stdout

    created = e2e_server.run_cli("webhooks", "secret", "create", "--yes", api_key=api_key).assert_ok(
        "webhooks secret create"
    )
    assert "signing secret:" in created.stdout
    secret_line = next(line for line in created.stdout.splitlines() if "signing secret:" in line)
    first_secret = secret_line.split("signing secret:", 1)[1].strip()
    assert len(first_secret) >= 16

    after = e2e_server.run_cli("webhooks", "secret", "show", api_key=api_key).assert_ok("webhooks secret show after")
    assert "a webhook secret is set" in after.stdout

    # Rotating with --yes must succeed non-interactively and issue a distinct secret.
    rotated = e2e_server.run_cli("webhooks", "secret", "create", "--yes", api_key=api_key).assert_ok(
        "webhooks secret rotate --yes"
    )
    rot_line = next(line for line in rotated.stdout.splitlines() if "signing secret:" in line)
    second_secret = rot_line.split("signing secret:", 1)[1].strip()
    assert second_secret != first_secret

    # Unknown job id returns a clean non-zero error.
    missing_status = e2e_server.run_cli("webhooks", "status", str(uuid.uuid4()), "--json", api_key=api_key)
    assert missing_status.returncode != 0
