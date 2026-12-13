"""Tests for `video-studio sources` CLI commands over mocked HTTP (VS-12-005)."""

from __future__ import annotations

import json

import httpx
from rich.console import Console

from video_studio import cli, cli_output
from video_studio.client import Client, ClientConfig

SOURCE_UUID = "11111111-2222-4333-8444-555555555555"
CHANNEL_UUID = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
SHA = "b" * 64

SOURCE_ITEM = {
    "id": SOURCE_UUID,
    "source_id": "web:reuters-1",
    "channel_profile_id": CHANNEL_UUID,
    "kind": "web_page",
    "url": "https://reuters.com/energy/solar-2026",
    "title": "Solar Grid Storage Report",
    "content_sha256": SHA,
    "fetched_at": "2026-12-13T10:00:00Z",
    "published_at": None,
    "body_length": 78,
    "created_at": "2026-12-13T10:00:00Z",
}
SOURCE_DETAIL = {
    **SOURCE_ITEM,
    "body": "Grid battery capacity grew by 82 percent in 2025 across North America.",
}
CLAIM_AUDIT_OK = {
    "passed": True,
    "verified_count": 1,
    "rejected_count": 0,
    "verified_links": [
        {
            "claim_text": "Battery capacity grew 82% in 2025.",
            "source_id": "web:reuters-1",
            "url": "https://reuters.com/energy/solar-2026",
            "excerpt": "Grid battery capacity grew by 82 percent in 2025",
            "content_sha256": SHA,
            "retrieved_at": "2026-12-13T10:00:00Z",
        }
    ],
    "rejected_claims": [],
}
ORIGINALITY_FAIL = {
    "passed": False,
    "max_script_similarity": 0.85,
    "max_title_similarity": 0.90,
    "max_hook_similarity": 0.75,
    "max_source_containment": 0.20,
    "overlapping_claims": ["Battery capacity grew 82% in 2025."],
    "matched_video_ids": ["vid-001"],
    "reasons": ["Near-duplicate title with vid-001 (similarity 0.90 > 0.65)"],
    "history_checked_count": 3,
    "sources_checked_count": 1,
}


def _install_http_client(monkeypatch, handler):
    seen: list[tuple[str, str, bytes]] = []

    def _dispatch(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, str(request.url), request.content))
        return handler(request)

    http = httpx.Client(
        base_url="http://testserver",
        headers={"Authorization": "Bearer vs_test"},
        transport=httpx.MockTransport(_dispatch),
    )
    client = Client(ClientConfig("http://testserver", "vs_test"), http=http)
    console = Console(width=140, color_system=None, force_terminal=False)
    monkeypatch.setattr(cli, "_client", lambda: client)
    monkeypatch.setattr(cli, "_console", lambda: console)
    return seen


def test_sources_fetch_human_and_json(monkeypatch, capsys):
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.method == "POST"
        assert req.url.path == "/v1/research/sources/fetch"
        body = json.loads(req.content)
        assert body["url"] == "https://reuters.com/energy/solar-2026"
        assert body["allowed_domains"] == ["reuters.com"]
        assert body["max_bytes"] == 50000
        return httpx.Response(201, json={"kind": "web_page", "count": 1, "sources": [SOURCE_ITEM]})

    _install_http_client(monkeypatch, handler)

    assert (
        cli.main(
            [
                "sources",
                "fetch",
                "https://reuters.com/energy/solar-2026",
                "--allow-domain",
                "reuters.com",
                "--max-bytes",
                "50000",
            ]
        )
        == 0
    )
    assert "web:reuters-1" in capsys.readouterr().out

    assert (
        cli.main(
            [
                "sources",
                "fetch",
                "https://reuters.com/energy/solar-2026",
                "--allow-domain",
                "reuters.com",
                "--max-bytes",
                "50000",
                "--json",
            ]
        )
        == 0
    )
    out = capsys.readouterr().out
    doc = json.loads(out)
    assert doc["count"] == 1
    assert doc["sources"][0]["content_sha256"] == SHA


def test_sources_list_show_and_delete_non_interactive(monkeypatch, capsys):
    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "GET" and req.url.path == "/v1/research/sources":
            return httpx.Response(200, json=[SOURCE_ITEM])
        if req.method == "GET" and req.url.path == "/v1/research/sources/web:reuters-1":
            return httpx.Response(200, json=SOURCE_DETAIL)
        if req.method == "DELETE" and req.url.path == "/v1/research/sources/web:reuters-1":
            return httpx.Response(204)
        return httpx.Response(404, json={"detail": "research source not found"})

    _install_http_client(monkeypatch, handler)

    assert cli.main(["sources", "list", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["source_id"] == "web:reuters-1"

    assert cli.main(["sources", "show", "web:reuters-1", "--json"]) == 0
    detail = json.loads(capsys.readouterr().out)
    assert detail["body"].startswith("Grid battery capacity")

    assert cli.main(["sources", "delete", "web:reuters-1", "--yes", "--json"]) == 0
    deleted = json.loads(capsys.readouterr().out)
    assert deleted == {"deleted": True, "source_ref": "web:reuters-1"}

    # Missing source returns non-zero with structured stderr error and empty stdout
    assert cli.main(["sources", "show", "missing-id", "--json"]) == cli_output.EXIT_NOT_FOUND
    captured = capsys.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err.strip().splitlines()[-1])["status"] == 404


def test_sources_verify_claims_human_json_and_strict(monkeypatch, tmp_path, capsys):
    claims_file = tmp_path / "claims.json"
    claims_file.write_text(
        json.dumps(
            [
                {
                    "claim_text": "Battery capacity grew 82% in 2025.",
                    "source_id": "web:reuters-1",
                    "excerpt": "Grid battery capacity grew by 82 percent in 2025",
                }
            ]
        ),
        encoding="utf-8",
    )

    def handler(req: httpx.Request) -> httpx.Response:
        assert req.method == "POST"
        assert req.url.path == "/v1/research/claims/verify"
        payload = json.loads(req.content)
        if payload.get("strict"):
            return httpx.Response(422, json={"detail": "rejected 1 unsupported claim(s)"})
        return httpx.Response(200, json=CLAIM_AUDIT_OK)

    _install_http_client(monkeypatch, handler)

    assert cli.main(["sources", "verify-claims", "--claims-file", str(claims_file)]) == 0
    assert "PASS" in capsys.readouterr().out

    assert cli.main(["sources", "verify-claims", "--claims-file", str(claims_file), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["verified_count"] == 1

    assert (
        cli.main(["sources", "verify-claims", "--claims-file", str(claims_file), "--strict", "--json"])
        == cli_output.EXIT_VALIDATION
    )
    captured = capsys.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err.strip().splitlines()[-1])["status"] == 422


def test_sources_check_originality_human_json_and_strict(monkeypatch, tmp_path, capsys):
    script_file = tmp_path / "script.txt"
    script_file.write_text("Utility batteries transform the power grid rapidly.", encoding="utf-8")

    def handler(req: httpx.Request) -> httpx.Response:
        assert req.method == "POST"
        assert req.url.path == "/v1/research/originality/check"
        payload = json.loads(req.content)
        assert payload["channel_id"] == CHANNEL_UUID
        assert payload["thresholds"]["max_title_similarity"] == 0.65
        return httpx.Response(200, json=ORIGINALITY_FAIL)

    _install_http_client(monkeypatch, handler)

    assert (
        cli.main(
            [
                "sources",
                "check-originality",
                "--title",
                "Solar Grid Storage",
                "--hook",
                "Batteries are changing everything.",
                "--script-file",
                str(script_file),
                "--channel",
                CHANNEL_UUID,
                "--max-title-similarity",
                "0.65",
            ]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "FAIL" in out
    assert "vid-001" in out

    # Under --strict, a failing report exits EXIT_VALIDATION even if mocked server returned 200
    rc = cli.main(
        [
            "sources",
            "check-originality",
            "--title",
            "Solar Grid Storage",
            "--script-file",
            str(script_file),
            "--channel",
            CHANNEL_UUID,
            "--max-title-similarity",
            "0.65",
            "--strict",
            "--json",
        ]
    )
    assert rc == cli_output.EXIT_VALIDATION
    assert json.loads(capsys.readouterr().out)["passed"] is False
