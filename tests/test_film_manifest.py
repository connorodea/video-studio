"""Comprehensive unit & DB/API integration tests for VS-15-009 FilmManifest & locked references.

Covers every acceptance criterion (positive and negative tests):
1. FilmManifest immutability & versioning (tenant_id, brief hash, format version, shot plan,
   canonical timeline.py revision, asset references with sha256; every change writes a new version
   and never mutates an earlier version; ORM before_update guard blocks in-place mutation).
2. Locked character_sheet, location, prop, and wardrobe references with rights metadata and content
   sha256; shots cite by (reference_id, version) and pin sha256; missing, cross-tenant, wrong-category,
   or changed-hash references fail validation.
3. Each shot stores start_anchor and end_anchor as hashed anchor_frame reference assets;
   ShotGenerationRequestContract rejects any generative (or hybrid) shot without both anchors.
4. Film state readable through REST API and CLI; strict 404 cross-tenant isolation on every route.
5. Docs traceability check for AIVIDIO_CONTENT_ENGINE.md and CONTENT_ENGINE_TRACEABILITY.md.
"""

from __future__ import annotations

import base64
import hashlib
import re
import uuid
from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy import text

from video_studio import film_manifest as fm
from video_studio.db import FilmManifestVersionRow, FilmReferenceAssetRow, session_scope
from video_studio.timeline import Asset, Provenance, Timeline, VisualClip

REPO_ROOT = Path(__file__).resolve().parents[1]


def _rights(record_id: str = "rights-orig-001", **extra) -> dict:
    return {
        "basis": "original",
        "record_id": record_id,
        "license": "original",
        "source": "tenant-registered",
        "author": "Studio Artist",
        "human_checked": True,
        **extra,
    }


def _sample_timeline() -> dict:
    tl = Timeline(
        width=1920,
        height=1080,
        fps=24,
        duration_ms=8000,
        assets=[
            Asset(
                id="a1",
                kind="image",
                path="frames/shot_01.png",
                sha256="1" * 64,
                provenance=Provenance(source="tenant-registered", license="original"),
            )
        ],
        items=[VisualClip(asset_id="a1", start_ms=0, duration_ms=8000, motion="none")],
    )
    return tl.model_dump(mode="json")


def _register_ref(
    client,
    headers: dict[str, str],
    *,
    category: str,
    name: str,
    payload_bytes: bytes,
    record_id: str = "orig-rec-001",
) -> dict:
    resp = client.post(
        "/v1/film-manifests/references",
        headers=headers,
        json={
            "category": category,
            "name": name,
            "rights": _rights(record_id=record_id),
            "content_b64": base64.b64encode(payload_bytes).decode("ascii"),
            "media_type": "image/png",
            "storage_uri": f"refs/{category}/{name.lower().replace(' ', '_')}.png",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _register_full_reference_pack(client, headers: dict[str, str]) -> dict[str, dict]:
    return {
        "character": _register_ref(
            client, headers, category="character_sheet", name="Hero Turnaround", payload_bytes=b"char-sheet-v1"
        ),
        "location": _register_ref(
            client, headers, category="location", name="Observatory Dome", payload_bytes=b"location-dome-v1"
        ),
        "prop": _register_ref(
            client, headers, category="prop", name="Brass Astrolabe", payload_bytes=b"prop-astrolabe-v1"
        ),
        "wardrobe": _register_ref(
            client, headers, category="wardrobe", name="Field Coat", payload_bytes=b"wardrobe-coat-v1"
        ),
        "start_anchor": _register_ref(
            client, headers, category="anchor_frame", name="Shot 1 Start Anchor", payload_bytes=b"anchor-start-v1"
        ),
        "end_anchor": _register_ref(
            client, headers, category="anchor_frame", name="Shot 1 End Anchor", payload_bytes=b"anchor-end-v1"
        ),
    }


def _shot_with_refs(
    refs: dict[str, dict],
    *,
    shot_id: str = "shot_01",
    mode: str = "generative",
    include_start: bool = True,
    include_end: bool = True,
) -> dict:
    shot: dict = {
        "shot_id": shot_id,
        "scene_id": "scene_01",
        "mode": mode,
        "prompt": "Hero inspects the brass astrolabe under the observatory dome",
        "duration_ms": 4000,
        "start_ms": 0,
        "camera": "slow_push_in",
        "character_refs": [
            {
                "reference_id": refs["character"]["reference_id"],
                "version": refs["character"]["version"],
                "sha256": refs["character"]["content_sha256"],
                "role": "lead",
            }
        ],
        "location_refs": [
            {
                "reference_id": refs["location"]["reference_id"],
                "version": refs["location"]["version"],
                "sha256": refs["location"]["content_sha256"],
            }
        ],
        "prop_refs": [
            {
                "reference_id": refs["prop"]["reference_id"],
                "version": refs["prop"]["version"],
                "sha256": refs["prop"]["content_sha256"],
            }
        ],
        "wardrobe_refs": [
            {
                "reference_id": refs["wardrobe"]["reference_id"],
                "version": refs["wardrobe"]["version"],
                "sha256": refs["wardrobe"]["content_sha256"],
            }
        ],
    }
    if include_start:
        shot["start_anchor"] = {
            "reference_id": refs["start_anchor"]["reference_id"],
            "version": refs["start_anchor"]["version"],
            "sha256": refs["start_anchor"]["content_sha256"],
        }
    if include_end:
        shot["end_anchor"] = {
            "reference_id": refs["end_anchor"]["reference_id"],
            "version": refs["end_anchor"]["version"],
            "sha256": refs["end_anchor"]["content_sha256"],
        }
    return shot


# ---------- Pure domain / unit tests (no Postgres required) ----------


def test_film_manifest_domain_model_is_frozen_and_hashes_deterministically():
    tid = uuid.uuid4()
    fid = uuid.uuid4()
    sa_id = uuid.uuid4()
    ea_id = uuid.uuid4()
    sa_sha = "1" * 64
    ea_sha = "2" * 64
    rights = fm.ReferenceRights.model_validate(_rights())
    locked_start = fm.LockedAssetReference(
        reference_id=sa_id, version=1, category="anchor_frame", name="Start", sha256=sa_sha, rights=rights
    )
    locked_end = fm.LockedAssetReference(
        reference_id=ea_id, version=1, category="anchor_frame", name="End", sha256=ea_sha, rights=rights
    )
    shot = fm.ShotPlanItem(
        shot_id="shot_01",
        mode="generative",
        prompt="Wide shot of harbor at dawn",
        duration_ms=4000,
        start_anchor=fm.AnchorFrameRef(reference_id=sa_id, version=1, sha256=sa_sha),
        end_anchor=fm.AnchorFrameRef(reference_id=ea_id, version=1, sha256=ea_sha),
    )
    brief = {"topic": "Harbor dawn", "length_s": 60}
    brief_hash = fm.compute_brief_hash(brief)
    tl_rev = fm.compute_timeline_revision(_sample_timeline())
    m_sha = fm.compute_manifest_sha256(
        tenant_id=tid,
        film_id=fid,
        version=1,
        parent_version=None,
        title="Harbor Dawn",
        brief_hash=brief_hash,
        format_version="film_manifest.v1",
        timeline_revision=tl_rev,
        timeline_job_id=None,
        film_record_id=None,
        shot_plan=(shot,),
        asset_references=(locked_start, locked_end),
        pipeline_chain_ref=None,
    )
    manifest = fm.FilmManifest(
        film_id=fid,
        version=1,
        tenant_id=tid,
        title="Harbor Dawn",
        brief=brief,
        brief_hash=brief_hash,
        format_version="film_manifest.v1",
        shot_plan=(shot,),
        timeline_revision=tl_rev,
        asset_references=(locked_start, locked_end),
        manifest_sha256=m_sha,
        created_at="2026-12-14T00:00:00+00:00",
    )

    # Frozen immutability: mutating any field fails with ValidationError.
    with pytest.raises(ValidationError):
        manifest.title = "Mutated"  # type: ignore[misc]
    with pytest.raises(ValidationError):
        shot.prompt = "Mutated"  # type: ignore[misc]

    # Generation contract passes when both anchors are present & deterministic input_sha256 is computed.
    contract = fm.build_generation_request_contract(manifest, "shot_01", tier="draft", provider="mock", model="m1")
    contract_again = fm.build_generation_request_contract(
        manifest, "shot_01", tier="draft", provider="mock", model="m1"
    )
    assert contract.input_sha256 == contract_again.input_sha256
    assert contract.start_anchor is not None and contract.end_anchor is not None
    assert len(contract.references) == 2


def test_generation_request_contract_rejects_generative_shot_without_both_anchors():
    tid = uuid.uuid4()
    fid = uuid.uuid4()
    sa_id = uuid.uuid4()
    sa_sha = "3" * 64
    rights = fm.ReferenceRights.model_validate(_rights())
    locked_start = fm.LockedAssetReference(
        reference_id=sa_id, version=1, category="anchor_frame", name="Start", sha256=sa_sha, rights=rights
    )

    def _make_manifest(shot: fm.ShotPlanItem, assets: tuple[fm.LockedAssetReference, ...]) -> fm.FilmManifest:
        m_sha = fm.compute_manifest_sha256(
            tenant_id=tid,
            film_id=fid,
            version=1,
            parent_version=None,
            title="Anchor Gate Test",
            brief_hash="a" * 64,
            format_version="film_manifest.v1",
            timeline_revision="tl-rev-1",
            timeline_job_id=None,
            film_record_id=None,
            shot_plan=(shot,),
            asset_references=assets,
            pipeline_chain_ref=None,
        )
        return fm.FilmManifest(
            film_id=fid,
            version=1,
            tenant_id=tid,
            title="Anchor Gate Test",
            brief_hash="a" * 64,
            format_version="film_manifest.v1",
            shot_plan=(shot,),
            timeline_revision="tl-rev-1",
            asset_references=assets,
            manifest_sha256=m_sha,
            created_at="2026-12-14T00:00:00+00:00",
        )

    # Generative shot missing end_anchor -> rejected
    shot_only_start = fm.ShotPlanItem(
        shot_id="shot_only_start",
        mode="generative",
        prompt="Missing end anchor",
        duration_ms=4000,
        start_anchor=fm.AnchorFrameRef(reference_id=sa_id, version=1, sha256=sa_sha),
        end_anchor=None,
    )
    with pytest.raises(fm.FilmManifestValidationError, match="requires both start_anchor and end_anchor"):
        fm.build_generation_request_contract(_make_manifest(shot_only_start, (locked_start,)), "shot_only_start")

    # Generative shot missing both anchors -> rejected
    shot_no_anchors = fm.ShotPlanItem(
        shot_id="shot_none",
        mode="generative",
        prompt="Missing both anchors",
        duration_ms=4000,
    )
    with pytest.raises(fm.FilmManifestValidationError, match="requires both start_anchor and end_anchor"):
        fm.build_generation_request_contract(_make_manifest(shot_no_anchors, ()), "shot_none")

    # Hybrid shot missing start_anchor -> rejected
    shot_hybrid_only_end = fm.ShotPlanItem(
        shot_id="shot_hybrid",
        mode="hybrid",
        prompt="Hybrid missing start anchor",
        duration_ms=4000,
        end_anchor=fm.AnchorFrameRef(reference_id=sa_id, version=1, sha256=sa_sha),
    )
    with pytest.raises(fm.FilmManifestValidationError, match="requires both start_anchor and end_anchor"):
        fm.build_generation_request_contract(_make_manifest(shot_hybrid_only_end, (locked_start,)), "shot_hybrid")

    # Programmatic (Mode A) shot without anchors -> accepted
    shot_prog = fm.ShotPlanItem(
        shot_id="shot_prog",
        mode="programmatic",
        prompt="Deterministic vector chart animation",
        duration_ms=3000,
    )
    prog_contract = fm.build_generation_request_contract(_make_manifest(shot_prog, ()), "shot_prog")
    assert prog_contract.mode == "programmatic" and prog_contract.start_anchor is None


def test_rights_rejects_reference_analysis_only():
    with pytest.raises(ValidationError, match="reference-analysis-only"):
        fm.ReferenceRights(basis="original", record_id="rec-1", license="reference-analysis-only")
    with pytest.raises(ValidationError, match="reference-analysis-only"):
        fm.ReferenceRights(basis="original", record_id="rec-1", license="original", source="reference-analysis-only")


def test_product_docs_and_traceability_updated_for_vs_15_009():
    spec_doc = (REPO_ROOT / "docs" / "product" / "AIVIDIO_CONTENT_ENGINE.md").read_text(encoding="utf-8")
    trace_doc = (REPO_ROOT / "docs" / "product" / "CONTENT_ENGINE_TRACEABILITY.md").read_text(encoding="utf-8")

    assert "VS-15-009" in spec_doc and "FilmManifest" in spec_doc
    assert "film_manifest.py" in trace_doc
    assert "AnchorFrameRef" in trace_doc

    # Verify summary counts match the actual status rows in CONTENT_ENGINE_TRACEABILITY.md.
    counts = {"HAVE": 0, "PARTIAL": 0, "MISSING": 0}
    for line in trace_doc.splitlines():
        m = re.search(r"\|\s*(HAVE|PARTIAL|MISSING)\s*\|$", line)
        if m:
            counts[m.group(1)] += 1
    assert f"| HAVE | {counts['HAVE']} |" in trace_doc
    assert f"| PARTIAL | {counts['PARTIAL']} |" in trace_doc
    assert f"| MISSING | {counts['MISSING']} |" in trace_doc
    assert f"| Total | {sum(counts.values())} |" in trace_doc


# ---------- Postgres + FastAPI integration tests ----------


@pytest.mark.db
def test_film_manifest_immutability_versioning_and_orm_guard(client, make_tenant):
    tenant_id, headers = make_tenant(f"fm-ver-{uuid.uuid4().hex[:8]}")
    refs = _register_full_reference_pack(client, headers)

    brief_v1 = {"topic": "How tides work", "audience": "curious learners", "length_s": 60}
    tl_v1 = _sample_timeline()
    expected_tl_rev = fm.compute_timeline_revision(tl_v1)
    chain_ref = {
        "pipeline_id": "character_explainer",
        "episode_sha256": "9" * 64,
        "validation_ok": True,
    }

    r1 = client.post(
        "/v1/film-manifests",
        headers=headers,
        json={
            "title": "Observatory Chronicles",
            "brief": brief_v1,
            "format_version": "character_explainer.v1",
            "timeline": tl_v1,
            "shot_plan": [_shot_with_refs(refs)],
            "pipeline_chain_ref": chain_ref,
            "change_note": "v1 initial locked cut",
        },
    )
    assert r1.status_code == 201, r1.text
    v1 = r1.json()
    film_id = v1["film_id"]
    assert v1["tenant_id"] == tenant_id
    assert v1["version"] == 1
    assert v1["parent_version"] is None
    assert v1["brief_hash"] == fm.compute_brief_hash(brief_v1)
    assert v1["timeline_revision"] == expected_tl_rev
    assert v1["format_version"] == "character_explainer.v1"
    assert len(v1["asset_references"]) == 6
    assert all(len(a["sha256"]) == 64 for a in v1["asset_references"])
    v1_snapshot_before = dict(v1)

    # Register v2 of the character sheet -> v1 stays unchanged, v2 gets new hash.
    r_char_v2 = client.post(
        f"/v1/film-manifests/references/{refs['character']['reference_id']}/versions",
        headers=headers,
        json={
            "rights": _rights(record_id="orig-char-v2"),
            "content_b64": base64.b64encode(b"char-sheet-v2-refined").decode("ascii"),
            "name": "Hero Turnaround v2",
        },
    )
    assert r_char_v2.status_code == 201, r_char_v2.text
    char_v2 = r_char_v2.json()
    assert char_v2["version"] == 2
    assert char_v2["content_sha256"] != refs["character"]["content_sha256"]

    # Earlier character reference v1 is untouched.
    char_v1_check = client.get(
        f"/v1/film-manifests/references/{refs['character']['reference_id']}",
        params={"version": 1},
        headers=headers,
    )
    assert char_v1_check.status_code == 200
    assert char_v1_check.json()["content_sha256"] == refs["character"]["content_sha256"]

    # Write FilmManifest v2 referencing character v2 and a new brief.
    refs_v2 = {**refs, "character": char_v2}
    brief_v2 = {"topic": "How spring tides work", "audience": "curious learners", "length_s": 75}
    r2 = client.post(
        f"/v1/film-manifests/{film_id}/versions",
        headers=headers,
        json={
            "title": "Observatory Chronicles (Director Cut)",
            "brief": brief_v2,
            "shot_plan": [_shot_with_refs(refs_v2)],
            "change_note": "upgraded character sheet to v2",
        },
    )
    assert r2.status_code == 201, r2.text
    v2 = r2.json()
    assert v2["version"] == 2
    assert v2["parent_version"] == 1
    assert v2["latest_version"] == 2
    assert v2["manifest_sha256"] != v1["manifest_sha256"]

    # Reading v1 proves v1 was NEVER mutated when v2 was written.
    v1_after = client.get(f"/v1/film-manifests/{film_id}", params={"version": 1}, headers=headers)
    assert v1_after.status_code == 200
    v1_after_json = v1_after.json()
    assert v1_after_json["manifest_sha256"] == v1_snapshot_before["manifest_sha256"]
    assert v1_after_json["title"] == v1_snapshot_before["title"]
    assert v1_after_json["brief_hash"] == v1_snapshot_before["brief_hash"]
    assert v1_after_json["shot_plan"] == v1_snapshot_before["shot_plan"]
    assert v1_after_json["asset_references"] == v1_snapshot_before["asset_references"]

    # Versions endpoint lists [v1, v2] in order.
    vers = client.get(f"/v1/film-manifests/{film_id}/versions", headers=headers)
    assert vers.status_code == 200
    assert [v["version"] for v in vers.json()["versions"]] == [1, 2]

    # ORM before_update guard blocks in-place mutation of immutable version rows.
    with pytest.raises(fm.FilmManifestImmutabilityError):
        with session_scope() as db:
            row = db.query(FilmManifestVersionRow).filter_by(film_id=uuid.UUID(film_id), version=1).one()
            row.title = "Illegal In-Place Mutation"
            db.flush()

    with pytest.raises(fm.FilmManifestImmutabilityError):
        with session_scope() as db:
            ref_row = (
                db.query(FilmReferenceAssetRow)
                .filter_by(reference_id=uuid.UUID(refs["character"]["reference_id"]), version=1)
                .one()
            )
            ref_row.name = "Illegal Reference Mutation"
            db.flush()


@pytest.mark.db
def test_reference_citation_validation_missing_wrong_category_and_changed_hash(client, make_tenant):
    _, headers = make_tenant(f"fm-refval-{uuid.uuid4().hex[:8]}")
    refs = _register_full_reference_pack(client, headers)

    # 1. Missing reference ID -> 422
    bad_missing = _shot_with_refs(refs)
    bad_missing["character_refs"] = [{"reference_id": str(uuid.uuid4()), "version": 1}]
    resp = client.post(
        "/v1/film-manifests",
        headers=headers,
        json={
            "title": "Bad Missing Ref",
            "brief_hash": "a" * 64,
            "timeline_revision": "tl-1",
            "shot_plan": [bad_missing],
        },
    )
    assert resp.status_code == 422, resp.text
    assert "missing" in resp.text.lower()

    # 2. Missing reference version -> 422
    bad_ver = _shot_with_refs(refs)
    bad_ver["location_refs"] = [{"reference_id": refs["location"]["reference_id"], "version": 99}]
    resp = client.post(
        "/v1/film-manifests",
        headers=headers,
        json={
            "title": "Bad Missing Version",
            "brief_hash": "a" * 64,
            "timeline_revision": "tl-1",
            "shot_plan": [bad_ver],
        },
    )
    assert resp.status_code == 422, resp.text

    # 3. Wrong category (location cited in prop_refs) -> 422
    bad_cat = _shot_with_refs(refs)
    bad_cat["prop_refs"] = [{"reference_id": refs["location"]["reference_id"], "version": 1}]
    resp = client.post(
        "/v1/film-manifests",
        headers=headers,
        json={
            "title": "Bad Category",
            "brief_hash": "a" * 64,
            "timeline_revision": "tl-1",
            "shot_plan": [bad_cat],
        },
    )
    assert resp.status_code == 422, resp.text
    assert "category" in resp.text.lower()

    # 4. Changed / mismatched sha256 on shot citation -> 422
    bad_hash = _shot_with_refs(refs)
    bad_hash["wardrobe_refs"] = [
        {
            "reference_id": refs["wardrobe"]["reference_id"],
            "version": 1,
            "sha256": "0" * 64,
        }
    ]
    resp = client.post(
        "/v1/film-manifests",
        headers=headers,
        json={
            "title": "Bad Hash",
            "brief_hash": "a" * 64,
            "timeline_revision": "tl-1",
            "shot_plan": [bad_hash],
        },
    )
    assert resp.status_code == 422, resp.text
    assert "hash changed" in resp.text.lower()

    # 5. Valid manifest passes validate; then simulate underlying hash drift in DB -> validate catches it!
    ok_resp = client.post(
        "/v1/film-manifests",
        headers=headers,
        json={
            "title": "Valid Film",
            "brief_hash": "a" * 64,
            "timeline_revision": "tl-1",
            "shot_plan": [_shot_with_refs(refs)],
        },
    )
    assert ok_resp.status_code == 201, ok_resp.text
    film_id = ok_resp.json()["film_id"]

    v_ok = client.post(f"/v1/film-manifests/{film_id}/validate", headers=headers)
    assert v_ok.status_code == 200
    assert v_ok.json()["ok"] is True

    # Simulate tampered/changed reference content hash in storage via raw SQL (bypassing ORM hook).
    with session_scope() as db:
        db.execute(
            text("UPDATE film_reference_assets SET content_sha256 = :new_sha WHERE reference_id = :rid"),
            {"new_sha": "f" * 64, "rid": uuid.UUID(refs["prop"]["reference_id"])},
        )

    v_drift = client.post(f"/v1/film-manifests/{film_id}/validate", headers=headers)
    assert v_drift.status_code == 200
    assert v_drift.json()["ok"] is False
    assert any("sha256 changed" in err for err in v_drift.json()["errors"])

    # Generation contract ALSO rejects a shot whose underlying reference hash drifted!
    gen_drift = client.post(
        f"/v1/film-manifests/{film_id}/generation-requests/validate",
        headers=headers,
        json={"shot_id": "shot_01", "tier": "draft"},
    )
    assert gen_drift.status_code == 422, gen_drift.text


@pytest.mark.db
def test_api_generation_contract_rejects_missing_anchor_and_accepts_both_anchors(client, make_tenant):
    _, headers = make_tenant(f"fm-anchor-{uuid.uuid4().hex[:8]}")
    refs = _register_full_reference_pack(client, headers)

    resp = client.post(
        "/v1/film-manifests",
        headers=headers,
        json={
            "title": "Anchor Contract Film",
            "brief_hash": hashlib.sha256(b"brief").hexdigest(),
            "timeline_revision": "tl-rev-1",
            "shot_plan": [
                _shot_with_refs(refs, shot_id="shot_complete", include_start=True, include_end=True),
                _shot_with_refs(refs, shot_id="shot_no_end", include_start=True, include_end=False),
                _shot_with_refs(refs, shot_id="shot_no_start", include_start=False, include_end=True),
                _shot_with_refs(refs, shot_id="shot_prog", mode="programmatic", include_start=False, include_end=False),
            ],
        },
    )
    assert resp.status_code == 201, resp.text
    film_id = resp.json()["film_id"]

    # Positive: generative shot with both start and end anchors passes.
    ok = client.post(
        f"/v1/film-manifests/{film_id}/generation-requests/validate",
        headers=headers,
        json={"shot_id": "shot_complete", "tier": "final", "provider": "mock", "model": "gen-v1"},
    )
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["start_anchor"]["sha256"] == refs["start_anchor"]["content_sha256"]
    assert body["end_anchor"]["sha256"] == refs["end_anchor"]["content_sha256"]
    assert len(body["input_sha256"]) == 64
    assert len(body["references"]) == 6

    # Negative: missing end_anchor -> 422
    no_end = client.post(
        f"/v1/film-manifests/{film_id}/generation-requests/validate",
        headers=headers,
        json={"shot_id": "shot_no_end", "tier": "draft"},
    )
    assert no_end.status_code == 422, no_end.text
    assert "start_anchor and end_anchor" in no_end.text

    # Negative: missing start_anchor -> 422
    no_start = client.post(
        f"/v1/film-manifests/{film_id}/generation-requests/validate",
        headers=headers,
        json={"shot_id": "shot_no_start", "tier": "draft"},
    )
    assert no_start.status_code == 422, no_start.text
    assert "start_anchor and end_anchor" in no_start.text

    # Positive: programmatic shot without anchors passes.
    prog = client.post(
        f"/v1/film-manifests/{film_id}/generation-requests/validate",
        headers=headers,
        json={"shot_id": "shot_prog", "tier": "draft"},
    )
    assert prog.status_code == 200, prog.text


@pytest.mark.db
def test_cross_tenant_isolation_returns_404_on_all_film_manifest_endpoints(client, make_tenant):
    _, headers_a = make_tenant(f"fm-iso-a-{uuid.uuid4().hex[:8]}")
    _, headers_b = make_tenant(f"fm-iso-b-{uuid.uuid4().hex[:8]}")

    refs_a = _register_full_reference_pack(client, headers_a)
    created = client.post(
        "/v1/film-manifests",
        headers=headers_a,
        json={
            "title": "Tenant A Secret Film",
            "brief_hash": "a" * 64,
            "timeline_revision": "tl-secret-1",
            "shot_plan": [_shot_with_refs(refs_a)],
        },
    )
    assert created.status_code == 201, created.text
    film_id = created.json()["film_id"]
    ref_id = refs_a["character"]["reference_id"]

    # Every cross-tenant read/write returns 404 (never 403, never leaks).
    for resp in (
        client.get(f"/v1/film-manifests/{film_id}", headers=headers_b),
        client.get(f"/v1/film-manifests/{film_id}?version=1", headers=headers_b),
        client.get(f"/v1/film-manifests/{film_id}/versions", headers=headers_b),
        client.post(f"/v1/film-manifests/{film_id}/versions", headers=headers_b, json={"change_note": "hijack"}),
        client.post(f"/v1/film-manifests/{film_id}/validate", headers=headers_b),
        client.post(
            f"/v1/film-manifests/{film_id}/generation-requests/validate",
            headers=headers_b,
            json={"shot_id": "shot_01"},
        ),
        client.get(f"/v1/film-manifests/references/{ref_id}", headers=headers_b),
        client.get(f"/v1/film-manifests/references/{ref_id}/versions", headers=headers_b),
        client.post(
            f"/v1/film-manifests/references/{ref_id}/versions",
            headers=headers_b,
            json={"rights": _rights(), "content_sha256": "b" * 64},
        ),
    ):
        assert resp.status_code == 404, f"expected 404, got {resp.status_code}: {resp.text}"

    # Tenant B listing sees zero manifests and zero references (no leakage).
    list_m = client.get("/v1/film-manifests", headers=headers_b)
    assert list_m.status_code == 200 and list_m.json()["manifests"] == []
    assert "Tenant A Secret Film" not in list_m.text

    list_r = client.get("/v1/film-manifests/references", headers=headers_b)
    assert list_r.status_code == 200 and list_r.json()["references"] == []

    # Tenant B cannot cite Tenant A's reference inside its own manifest (422 missing/inaccessible).
    cross_cite = client.post(
        "/v1/film-manifests",
        headers=headers_b,
        json={
            "title": "Tenant B Cross Cite",
            "brief_hash": "b" * 64,
            "timeline_revision": "tl-b-1",
            "shot_plan": [_shot_with_refs(refs_a)],
        },
    )
    assert cross_cite.status_code == 422, cross_cite.text
