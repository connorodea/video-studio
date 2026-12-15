"""REST API routes for versioned FilmManifest and locked reference assets (VS-15-009).

Locked references (character sheets, locations, props, wardrobes, anchor frames):
  POST /v1/film-manifests/references                         register v1 of a locked reference asset
  GET  /v1/film-manifests/references                         list tenant-owned locked reference assets
  GET  /v1/film-manifests/references/{reference_id}          read one reference version (404 cross-tenant)
  GET  /v1/film-manifests/references/{reference_id}/versions list all immutable versions (404 cross-tenant)
  POST /v1/film-manifests/references/{reference_id}/versions write a new immutable version (404 cross-tenant)

Immutable versioned FilmManifest (persistent Film State):
  POST /v1/film-manifests                                        create FilmManifest v1
  GET  /v1/film-manifests                                        list tenant-owned film manifests
  GET  /v1/film-manifests/{film_id}                              read film state (optional ?version=N; 404 cross-tenant)
  GET  /v1/film-manifests/{film_id}/versions                     list all immutable versions (404 cross-tenant)
  POST /v1/film-manifests/{film_id}/versions                     write a new immutable version (404 cross-tenant)
  POST /v1/film-manifests/{film_id}/validate                     re-verify citations/anchors/hashes (404 cross-tenant)
  POST /v1/film-manifests/{film_id}/generation-requests/validate validate generation contract (422 if missing anchors)
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field

from video_studio import film_manifest as fm
from video_studio.api import DbSession, TenantId
from video_studio.observability import audit
from video_studio.timeline import LANDSCAPE_CANVAS, CanvasDimension

router = APIRouter()


class FilmReferenceRegisterIn(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    category: fm.ReferenceCategory
    name: str = Field(min_length=1, max_length=160)
    rights: fm.ReferenceRights
    content_sha256: fm.Sha256Hex | None = None
    content_b64: str | None = None
    description: str = Field(default="", max_length=2000)
    media_type: str = Field(default="application/octet-stream", min_length=1, max_length=128)
    size_bytes: int | None = Field(default=None, ge=0)
    storage_uri: str | None = Field(default=None, max_length=1000)
    metadata: dict[str, Any] = Field(default_factory=dict)
    reference_id: uuid.UUID | None = None


class FilmReferenceVersionIn(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    rights: fm.ReferenceRights
    content_sha256: fm.Sha256Hex | None = None
    content_b64: str | None = None
    name: str | None = Field(default=None, min_length=1, max_length=160)
    description: str | None = Field(default=None, max_length=2000)
    media_type: str | None = Field(default=None, min_length=1, max_length=128)
    size_bytes: int | None = Field(default=None, ge=0)
    storage_uri: str | None = Field(default=None, max_length=1000)
    metadata: dict[str, Any] | None = None


class FilmManifestCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    title: str = Field(min_length=1, max_length=200)
    shot_plan: list[dict[str, Any]] = Field(min_length=1)
    brief: dict[str, Any] | None = None
    brief_hash: fm.Sha256Hex | None = None
    format_version: str = Field(default=fm.DEFAULT_FORMAT_VERSION, min_length=1, max_length=64)
    timeline_revision: str | None = Field(default=None, min_length=1, max_length=128)
    timeline: dict[str, Any] | None = None
    timeline_job_id: uuid.UUID | None = None
    film_record_id: uuid.UUID | None = None
    pipeline_chain_ref: dict[str, Any] | None = None
    change_note: str = Field(default="initial version", max_length=1000)


class FilmManifestVersionCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    title: str | None = Field(default=None, min_length=1, max_length=200)
    shot_plan: list[dict[str, Any]] | None = Field(default=None, min_length=1)
    brief: dict[str, Any] | None = None
    brief_hash: fm.Sha256Hex | None = None
    format_version: str | None = Field(default=None, min_length=1, max_length=64)
    timeline_revision: str | None = Field(default=None, min_length=1, max_length=128)
    timeline: dict[str, Any] | None = None
    timeline_job_id: uuid.UUID | None = None
    pipeline_chain_ref: dict[str, Any] | None = None
    change_note: str = Field(default="", max_length=1000)


class ShotGenerationValidateIn(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    shot_id: fm.ShotId
    version: int | None = Field(default=None, ge=1)
    tier: fm.GenerationTier = "draft"
    provider: str = Field(default="unassigned", min_length=1, max_length=80)
    model: str = Field(default="unassigned", min_length=1, max_length=160)
    width: CanvasDimension = LANDSCAPE_CANVAS[0]
    height: CanvasDimension = LANDSCAPE_CANVAS[1]
    config: dict[str, Any] = Field(default_factory=dict)


def _raise_http(exc: Exception) -> None:
    if isinstance(exc, fm.FilmManifestNotFoundError):
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    if isinstance(exc, (fm.FilmManifestValidationError, ValueError)):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    if isinstance(exc, fm.FilmManifestImmutabilityError):
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    raise exc


# ---------- Locked Reference Asset routes ----------


@router.post("/v1/film-manifests/references", status_code=status.HTTP_201_CREATED)
def register_film_reference(body: FilmReferenceRegisterIn, tenant_id: TenantId, db: DbSession) -> dict[str, Any]:
    """Register version 1 of a locked character sheet, location, prop, wardrobe, or anchor frame reference."""
    try:
        out = fm.register_reference_asset_db(
            db,
            tenant_id=tenant_id,
            category=body.category,
            name=body.name,
            rights=body.rights,
            content_sha256=body.content_sha256,
            content_b64=body.content_b64,
            description=body.description,
            media_type=body.media_type,
            size_bytes=body.size_bytes,
            storage_uri=body.storage_uri,
            metadata=body.metadata,
            reference_id=body.reference_id,
        )
    except (fm.FilmManifestValidationError, ValueError) as exc:
        db.rollback()
        _raise_http(exc)
    db.commit()
    audit(
        "film_reference.registered",
        reference_id=out["reference_id"],
        version=out["version"],
        category=out["category"],
    )
    return out


@router.get("/v1/film-manifests/references")
def list_film_references(
    tenant_id: TenantId,
    db: DbSession,
    category: fm.ReferenceCategory | None = None,
    reference_id: uuid.UUID | None = None,
    latest_only: bool = True,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> dict[str, Any]:
    """List this tenant's locked film reference assets."""
    try:
        items = fm.list_reference_assets_db(
            db,
            tenant_id=tenant_id,
            category=category,
            reference_id=reference_id,
            latest_only=latest_only,
            limit=limit,
        )
    except (fm.FilmManifestValidationError, ValueError) as exc:
        _raise_http(exc)
    return {"count": len(items), "references": items, "schema_version": fm.SCHEMA_VERSION}


@router.get("/v1/film-manifests/references/{reference_id}")
def get_film_reference(
    reference_id: uuid.UUID,
    tenant_id: TenantId,
    db: DbSession,
    version: Annotated[int | None, Query(ge=1)] = None,
) -> dict[str, Any]:
    """Read one locked reference asset (latest or explicit version; strict 404 cross-tenant)."""
    try:
        return fm.get_reference_asset_db(db, tenant_id=tenant_id, reference_id=reference_id, version=version)
    except fm.FilmManifestNotFoundError as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.get("/v1/film-manifests/references/{reference_id}/versions")
def list_film_reference_versions(reference_id: uuid.UUID, tenant_id: TenantId, db: DbSession) -> dict[str, Any]:
    """List every immutable version of one locked reference asset (strict 404 cross-tenant)."""
    try:
        versions = fm.list_reference_asset_versions_db(db, tenant_id=tenant_id, reference_id=reference_id)
    except fm.FilmManifestNotFoundError as exc:
        _raise_http(exc)
    return {"reference_id": str(reference_id), "count": len(versions), "versions": versions}


@router.post("/v1/film-manifests/references/{reference_id}/versions", status_code=status.HTTP_201_CREATED)
def add_film_reference_version(
    reference_id: uuid.UUID,
    body: FilmReferenceVersionIn,
    tenant_id: TenantId,
    db: DbSession,
) -> dict[str, Any]:
    """Write a new immutable version of an existing locked reference asset without mutating earlier versions."""
    try:
        out = fm.add_reference_asset_version_db(
            db,
            tenant_id=tenant_id,
            reference_id=reference_id,
            rights=body.rights,
            content_sha256=body.content_sha256,
            content_b64=body.content_b64,
            name=body.name,
            description=body.description,
            media_type=body.media_type,
            size_bytes=body.size_bytes,
            storage_uri=body.storage_uri,
            metadata=body.metadata,
        )
    except (fm.FilmManifestNotFoundError, fm.FilmManifestValidationError, ValueError) as exc:
        db.rollback()
        _raise_http(exc)
    db.commit()
    audit(
        "film_reference.version_created",
        reference_id=out["reference_id"],
        version=out["version"],
        category=out["category"],
    )
    return out


# ---------- Versioned FilmManifest (Film State) routes ----------


@router.post("/v1/film-manifests", status_code=status.HTTP_201_CREATED)
def create_film_manifest(body: FilmManifestCreateIn, tenant_id: TenantId, db: DbSession) -> dict[str, Any]:
    """Create a new immutable FilmManifest (version 1) after verifying all cited references and anchors."""
    try:
        out = fm.create_film_manifest_db(
            db,
            tenant_id=tenant_id,
            title=body.title,
            shot_plan=body.shot_plan,
            brief=body.brief,
            brief_hash=body.brief_hash,
            format_version=body.format_version,
            timeline_revision=body.timeline_revision,
            timeline=body.timeline,
            timeline_job_id=body.timeline_job_id,
            film_record_id=body.film_record_id,
            pipeline_chain_ref=body.pipeline_chain_ref,
            change_note=body.change_note,
        )
    except (fm.FilmManifestNotFoundError, fm.FilmManifestValidationError, ValueError) as exc:
        db.rollback()
        _raise_http(exc)
    db.commit()
    audit("film_manifest.created", film_id=out["film_id"], version=out["version"], sha256=out["manifest_sha256"])
    return out


@router.get("/v1/film-manifests")
def list_film_manifests(
    tenant_id: TenantId,
    db: DbSession,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> dict[str, Any]:
    """List this tenant's film manifests (latest immutable version per film)."""
    items = fm.list_film_manifests_db(db, tenant_id=tenant_id, limit=limit)
    return {"count": len(items), "manifests": items, "schema_version": fm.SCHEMA_VERSION}


@router.get("/v1/film-manifests/{film_id}")
def get_film_manifest(
    film_id: uuid.UUID,
    tenant_id: TenantId,
    db: DbSession,
    version: Annotated[int | None, Query(ge=1)] = None,
) -> dict[str, Any]:
    """Read immutable Film State for a film (latest or explicit version; strict 404 cross-tenant)."""
    try:
        return fm.get_film_manifest_db(db, tenant_id=tenant_id, film_id=film_id, version=version)
    except fm.FilmManifestNotFoundError as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.get("/v1/film-manifests/{film_id}/versions")
def list_film_manifest_versions(film_id: uuid.UUID, tenant_id: TenantId, db: DbSession) -> dict[str, Any]:
    """List every immutable version of one FilmManifest in ascending version order (strict 404 cross-tenant)."""
    try:
        versions = fm.list_film_manifest_versions_db(db, tenant_id=tenant_id, film_id=film_id)
    except fm.FilmManifestNotFoundError as exc:
        _raise_http(exc)
    return {"film_id": str(film_id), "count": len(versions), "versions": versions}


@router.post("/v1/film-manifests/{film_id}/versions", status_code=status.HTTP_201_CREATED)
def create_film_manifest_version(
    film_id: uuid.UUID,
    body: FilmManifestVersionCreateIn,
    tenant_id: TenantId,
    db: DbSession,
) -> dict[str, Any]:
    """Write a new immutable FilmManifest version without ever mutating earlier versions (strict 404 cross-tenant)."""
    try:
        out = fm.create_film_manifest_version_db(
            db,
            tenant_id=tenant_id,
            film_id=film_id,
            title=body.title,
            shot_plan=body.shot_plan,
            brief=body.brief,
            brief_hash=body.brief_hash,
            format_version=body.format_version,
            timeline_revision=body.timeline_revision,
            timeline=body.timeline,
            timeline_job_id=body.timeline_job_id,
            pipeline_chain_ref=body.pipeline_chain_ref,
            change_note=body.change_note,
        )
    except (
        fm.FilmManifestNotFoundError,
        fm.FilmManifestValidationError,
        fm.FilmManifestImmutabilityError,
        ValueError,
    ) as exc:
        db.rollback()
        _raise_http(exc)
    db.commit()
    audit(
        "film_manifest.version_created",
        film_id=out["film_id"],
        version=out["version"],
        sha256=out["manifest_sha256"],
    )
    return out


@router.post("/v1/film-manifests/{film_id}/validate")
def validate_film_manifest(
    film_id: uuid.UUID,
    tenant_id: TenantId,
    db: DbSession,
    version: Annotated[int | None, Query(ge=1)] = None,
) -> dict[str, Any]:
    """Re-validate an immutable FilmManifest version against the live tenant reference registry (404 cross-tenant)."""
    try:
        return fm.validate_film_manifest_db(db, tenant_id=tenant_id, film_id=film_id, version=version)
    except fm.FilmManifestNotFoundError as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")


@router.post("/v1/film-manifests/{film_id}/generation-requests/validate")
def validate_film_generation_request(
    film_id: uuid.UUID,
    body: ShotGenerationValidateIn,
    tenant_id: TenantId,
    db: DbSession,
) -> dict[str, Any]:
    """Validate and build a locked ShotGenerationRequestContract (rejects generative shots without both anchors)."""
    try:
        return fm.build_generation_request_contract_db(
            db,
            tenant_id=tenant_id,
            film_id=film_id,
            shot_id=body.shot_id,
            version=body.version,
            tier=body.tier,
            provider=body.provider,
            model=body.model,
            width=body.width,
            height=body.height,
            config=body.config,
        )
    except (fm.FilmManifestNotFoundError, fm.FilmManifestValidationError, ValueError) as exc:
        _raise_http(exc)
    raise AssertionError("unreachable")
