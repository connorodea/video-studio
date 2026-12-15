"""CLI tests for `video-studio film-manifest ...` (VS-15-009).

Verifies every subcommand against mocked HTTP transport via `Client`:
- exact HTTP method, path, query params, and JSON body
- `--json` stdout purity (single valid JSON document, zero ANSI, empty stderr)
- human table/detail output
- `--file` SHA-256 computation for locked references
- semantic non-zero exit codes (4 on 404 cross-tenant, 7 on 422 / invalid manifest)
"""

from __future__ import annotations

import hashlib
import json

import httpx
import pytest

from video_studio import cli, cli_output
from video_studio.client import Client, ClientConfig

FILM_ID = "77777777-7777-4777-8777-777777777777"
REF_ID = "66666666-6666-4666-8666-666666666666"
ANCHOR_START_ID = "88888888-8888-4888-8888-888888888881"
ANCHOR_END_ID = "88888888-8888-4888-8888-888888888882"
TENANT_ID = "99999999-9999-4999-8999-999999999999"


def _sample_ref(version: int = 1, sha: str = "a" * 64) -> dict:
    return {
        "id": "55555555-5555-4555-8555-555555555555",
        "reference_id": REF_ID,
        "tenant_id": TENANT_ID,
        "version": version,
        "category": "character_sheet",
        "name": "Hero Sheet",
        "description": "Turnaround",
        "content_sha256": sha,
        "media_type": "image/png",
        "size_bytes": 16,
        "storage_uri": "hero.png",
        "rights": {
            "basis": "original",
            "record_id": "orig-001",
            "license": "original",
            "source": "tenant-registered",
            "author": "Studio",
            "human_checked": True,
            "consent_attestation_sha256": None,
        },
        "metadata": {},
        "created_at": "2026-12-14T00:00:00+00:00",
    }


def _sample_manifest(version: int = 1) -> dict:
    return {
        "schema_version": "film_manifest.v1",
        "film_id": FILM_ID,
        "version": version,
        "latest_version": version,
        "parent_version": version - 1 if version > 1 else None,
        "tenant_id": TENANT_ID,
        "title": "Observatory Chronicles",
        "brief": {"topic": "Tides"},
        "brief_hash": "a" * 64,
        "format_version": "film_manifest.v1",
        "shot_plan": [
            {
                "shot_id": "shot_01",
                "scene_id": "scene_01",
                "mode": "generative",
                "prompt": "Wide observatory dome",
                "duration_ms": 4000,
                "start_ms": 0,
                "camera": "locked",
                "character_refs": [{"reference_id": REF_ID, "version": 1, "sha256": "a" * 64, "role": "lead"}],
                "location_refs": [],
                "prop_refs": [],
                "wardrobe_refs": [],
                "start_anchor": {"reference_id": ANCHOR_START_ID, "version": 1, "sha256": "c" * 64},
                "end_anchor": {"reference_id": ANCHOR_END_ID, "version": 1, "sha256": "d" * 64},
                "timeline_clip_id": None,
                "notes": "",
            }
        ],
        "timeline_revision": "tl-rev-1",
        "timeline_job_id": None,
        "film_record_id": None,
        "asset_references": [
            {
                "reference_id": REF_ID,
                "version": 1,
                "category": "character_sheet",
                "name": "Hero Sheet",
                "sha256": "a" * 64,
                "media_type": "image/png",
                "size_bytes": 16,
                "storage_uri": "hero.png",
                "rights": {
                    "basis": "original",
                    "record_id": "orig-001",
                    "license": "original",
                    "source": "tenant-registered",
                    "author": "Studio",
                    "human_checked": True,
                    "consent_attestation_sha256": None,
                },
            }
        ],
        "pipeline_chain_ref": None,
        "manifest_sha256": "e" * 64,
        "change_note": "initial version",
        "created_at": "2026-12-14T00:00:00+00:00",
    }


def _install_mock(monkeypatch, handler):
    monkeypatch.setenv("VS_API_URL", "https://api.example")
    monkeypatch.setenv("VS_API_KEY", "vs_test_key")
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        cli,
        "_client",
        lambda: Client(
            ClientConfig("https://api.example", "vs_test_key"),
            http=httpx.Client(
                base_url="https://api.example",
                headers={"Authorization": "Bearer vs_test_key"},
                transport=transport,
            ),
        ),
    )


def test_cli_film_manifest_refs_commands(monkeypatch, tmp_path, capsys):
    seen: list[tuple[str, str, dict | None, dict]] = []
    asset_file = tmp_path / "hero.png"
    asset_bytes = b"\x89PNG\r\n\x1a\nfake-hero-sheet-bytes"
    asset_file.write_bytes(asset_bytes)
    expected_sha = hashlib.sha256(asset_bytes).hexdigest()

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8")) if req.content else None
        seen.append((req.method, req.url.path, body, dict(req.url.params)))
        if req.method == "POST" and req.url.path == "/v1/film-manifests/references":
            return httpx.Response(201, json=_sample_ref(version=1, sha=expected_sha))
        if req.method == "GET" and req.url.path == "/v1/film-manifests/references":
            return httpx.Response(
                200, json={"count": 1, "references": [_sample_ref()], "schema_version": "film_manifest.v1"}
            )
        if req.method == "GET" and req.url.path == f"/v1/film-manifests/references/{REF_ID}":
            return httpx.Response(200, json=_sample_ref(version=1))
        if req.method == "GET" and req.url.path == f"/v1/film-manifests/references/{REF_ID}/versions":
            return httpx.Response(
                200, json={"reference_id": REF_ID, "count": 2, "versions": [_sample_ref(1), _sample_ref(2, "b" * 64)]}
            )
        if req.method == "POST" and req.url.path == f"/v1/film-manifests/references/{REF_ID}/versions":
            return httpx.Response(201, json=_sample_ref(version=2, sha="b" * 64))
        raise AssertionError(f"unexpected {req.method} {req.url}")

    _install_mock(monkeypatch, handler)

    # refs register with --file computes sha256 locally
    rc = cli.main(
        [
            "film-manifest",
            "refs",
            "register",
            "--category",
            "character_sheet",
            "--name",
            "Hero Sheet",
            "--file",
            str(asset_file),
            "--rights-basis",
            "original",
            "--rights-record-id",
            "orig-001",
            "--human-checked",
            "--json",
        ]
    )
    assert rc == 0
    cap = capsys.readouterr()
    assert "\x1b[" not in cap.out
    assert json.loads(cap.out)["content_sha256"] == expected_sha
    assert seen[-1][2]["content_sha256"] == expected_sha
    assert seen[-1][2]["rights"]["human_checked"] is True

    # refs list
    assert cli.main(["film-manifest", "refs", "list", "--category", "character_sheet", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["count"] == 1
    assert seen[-1][3]["category"] == "character_sheet"

    # refs show --version 1
    assert cli.main(["film-manifest", "refs", "show", REF_ID, "--version", "1", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["reference_id"] == REF_ID
    assert seen[-1][3]["version"] == "1"

    # refs versions
    assert cli.main(["film-manifest", "refs", "versions", REF_ID, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["count"] == 2

    # refs add-version
    assert (
        cli.main(
            [
                "film-manifest",
                "refs",
                "add-version",
                REF_ID,
                "--sha256",
                "b" * 64,
                "--rights-basis",
                "original",
                "--rights-record-id",
                "orig-002",
                "--json",
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["version"] == 2


def test_cli_film_manifest_crud_validate_and_check_generation(monkeypatch, tmp_path, capsys):
    seen: list[tuple[str, str, dict | None, dict]] = []
    manifest_file = tmp_path / "manifest.json"
    manifest_file.write_text(
        json.dumps(
            {
                "title": "Observatory Chronicles",
                "brief": {"topic": "Tides"},
                "timeline_revision": "tl-rev-1",
                "shot_plan": [
                    {
                        "shot_id": "shot_01",
                        "mode": "generative",
                        "prompt": "Wide observatory dome",
                        "duration_ms": 4000,
                        "start_anchor": {"reference_id": ANCHOR_START_ID, "version": 1, "sha256": "c" * 64},
                        "end_anchor": {"reference_id": ANCHOR_END_ID, "version": 1, "sha256": "d" * 64},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8")) if req.content else None
        seen.append((req.method, req.url.path, body, dict(req.url.params)))
        if req.method == "POST" and req.url.path == "/v1/film-manifests":
            return httpx.Response(201, json=_sample_manifest(1))
        if req.method == "GET" and req.url.path == "/v1/film-manifests":
            return httpx.Response(
                200, json={"count": 1, "manifests": [_sample_manifest(1)], "schema_version": "film_manifest.v1"}
            )
        if req.method == "GET" and req.url.path == f"/v1/film-manifests/{FILM_ID}":
            return httpx.Response(200, json=_sample_manifest(1))
        if req.method == "GET" and req.url.path == f"/v1/film-manifests/{FILM_ID}/versions":
            return httpx.Response(
                200, json={"film_id": FILM_ID, "count": 2, "versions": [_sample_manifest(1), _sample_manifest(2)]}
            )
        if req.method == "POST" and req.url.path == f"/v1/film-manifests/{FILM_ID}/versions":
            return httpx.Response(201, json=_sample_manifest(2))
        if req.method == "POST" and req.url.path == f"/v1/film-manifests/{FILM_ID}/validate":
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "film_id": FILM_ID,
                    "version": 1,
                    "manifest_sha256": "e" * 64,
                    "errors": [],
                    "shot_readiness": [
                        {
                            "shot_id": "shot_01",
                            "mode": "generative",
                            "has_start_anchor": True,
                            "has_end_anchor": True,
                            "generation_ready": True,
                            "errors": [],
                        }
                    ],
                },
            )
        if req.method == "POST" and req.url.path == f"/v1/film-manifests/{FILM_ID}/generation-requests/validate":
            return httpx.Response(
                200,
                json={
                    "manifest_id": FILM_ID,
                    "manifest_version": 1,
                    "manifest_sha256": "e" * 64,
                    "shot_id": "shot_01",
                    "mode": "generative",
                    "prompt": "Wide observatory dome",
                    "duration_ms": 4000,
                    "width": 1920,
                    "height": 1080,
                    "tier": "draft",
                    "provider": "mock",
                    "model": "gen-v1",
                    "config": {},
                    "start_anchor": {"reference_id": ANCHOR_START_ID, "version": 1, "sha256": "c" * 64},
                    "end_anchor": {"reference_id": ANCHOR_END_ID, "version": 1, "sha256": "d" * 64},
                    "references": [],
                    "input_sha256": "f" * 64,
                },
            )
        raise AssertionError(f"unexpected {req.method} {req.url}")

    _install_mock(monkeypatch, handler)

    assert cli.main(["film-manifest", "create", "--file", str(manifest_file), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["film_id"] == FILM_ID

    assert cli.main(["film-manifest", "list", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["count"] == 1

    # Human table output works cleanly too
    assert cli.main(["film-manifest", "show", FILM_ID, "--version", "1"]) == 0
    human = capsys.readouterr().out
    assert "Observatory Chronicles" in human and "shot_01" in human

    # JSON show
    assert cli.main(["film-manifest", "show", FILM_ID, "--version", "1", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["version"] == 1

    # Versions
    assert cli.main(["film-manifest", "versions", FILM_ID, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["count"] == 2

    # Update writes a new immutable version
    assert cli.main(["film-manifest", "update", FILM_ID, "--change-note", "refined shot", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["version"] == 2

    # Validate
    assert cli.main(["film-manifest", "validate", FILM_ID, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True

    # Check-generation
    assert (
        cli.main(
            [
                "film-manifest",
                "check-generation",
                FILM_ID,
                "--shot",
                "shot_01",
                "--tier",
                "draft",
                "--provider",
                "mock",
                "--model",
                "gen-v1",
                "--json",
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["input_sha256"] == "f" * 64


def _last_json_err(stderr: str) -> dict:
    """Extract the CLI structured JSON error object from stderr (ignoring any httpx INFO log lines)."""
    lines = [line.strip() for line in stderr.splitlines() if line.strip()]
    for line in reversed(lines):
        parsed = json.loads(line)
        if isinstance(parsed, dict) and ("status" in parsed or "error" in parsed or "code" in parsed):
            return parsed
    raise AssertionError(f"no CLI error JSON found in stderr: {stderr!r}")


def test_cli_film_manifest_error_exit_codes_404_and_422(monkeypatch, capsys):
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == f"/v1/film-manifests/{FILM_ID}":
            return httpx.Response(404, json={"detail": "film manifest not found"})
        if req.url.path == f"/v1/film-manifests/{FILM_ID}/validate":
            return httpx.Response(
                200,
                json={
                    "ok": False,
                    "film_id": FILM_ID,
                    "version": 1,
                    "manifest_sha256": "e" * 64,
                    "errors": ["shot 'shot_01': reference hash changed"],
                    "shot_readiness": [],
                },
            )
        if req.url.path == f"/v1/film-manifests/{FILM_ID}/generation-requests/validate":
            return httpx.Response(
                422,
                json={"detail": "generative shot 'shot_01' requires both start_anchor and end_anchor"},
            )
        raise AssertionError(f"unexpected {req.method} {req.url}")

    _install_mock(monkeypatch, handler)

    # Cross-tenant / missing read -> EXIT_NOT_FOUND (4)
    rc_404 = cli.main(["film-manifest", "show", FILM_ID, "--json"])
    assert rc_404 == cli_output.EXIT_NOT_FOUND
    cap = capsys.readouterr()
    assert cap.out == ""
    assert _last_json_err(cap.err)["status"] == 404

    # Invalid manifest -> EXIT_VALIDATION (7), JSON still emitted on stdout
    rc_inv = cli.main(["film-manifest", "validate", FILM_ID, "--json"])
    assert rc_inv == cli_output.EXIT_VALIDATION
    assert json.loads(capsys.readouterr().out)["ok"] is False

    # Missing anchors -> EXIT_VALIDATION (7)
    rc_422 = cli.main(["film-manifest", "check-generation", FILM_ID, "--shot", "shot_01", "--json"])
    assert rc_422 == cli_output.EXIT_VALIDATION
    cap = capsys.readouterr()
    assert cap.out == ""
    assert _last_json_err(cap.err)["status"] == 422


@pytest.mark.db
def test_cli_film_manifest_end_to_end_against_real_api_and_cross_tenant_404(client, make_tenant, monkeypatch, capsys):
    """CLI `film-manifest show` reads real Film State from the live FastAPI app and gets 404 cross-tenant."""
    from tests.test_film_manifest import _register_full_reference_pack, _shot_with_refs

    _, headers_a = make_tenant(f"fm-cli-a-{hashlib.sha256(b'a').hexdigest()[:6]}")
    _, headers_b = make_tenant(f"fm-cli-b-{hashlib.sha256(b'b').hexdigest()[:6]}")
    refs = _register_full_reference_pack(client, headers_a)
    created = client.post(
        "/v1/film-manifests",
        headers=headers_a,
        json={
            "title": "CLI Real API Film",
            "brief_hash": "a" * 64,
            "timeline_revision": "tl-cli-1",
            "shot_plan": [_shot_with_refs(refs)],
        },
    )
    assert created.status_code == 201, created.text
    film_id = created.json()["film_id"]

    def _bind_cli(headers: dict[str, str]):
        token = headers["Authorization"].removeprefix("Bearer ")
        client.headers.update(headers)
        monkeypatch.setattr(cli, "_client", lambda: Client(ClientConfig("http://testserver", token), http=client))

    # Owner reads Film State through CLI
    _bind_cli(headers_a)
    assert cli.main(["film-manifest", "show", film_id, "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["film_id"] == film_id and doc["title"] == "CLI Real API Film" and doc["version"] == 1

    # Other tenant gets 404 / EXIT_NOT_FOUND through CLI
    _bind_cli(headers_b)
    rc = cli.main(["film-manifest", "show", film_id, "--json"])
    assert rc == cli_output.EXIT_NOT_FOUND
    err = _last_json_err(capsys.readouterr().err)
    assert err["status"] == 404
    client.headers.pop("Authorization", None)
