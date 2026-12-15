"""Versioned FilmManifest (persistent Film State) with locked references and anchor frames (VS-15-009).

Implements spec section 2 Mode B (character sheets, locations, props, wardrobes, start/end anchor
reference frames, persistent Film State) and the section 7 guardrail to preserve reference assets.

Invariants:
1. Immutability & versioning: `FilmManifest` and `FilmReferenceAsset` are frozen Pydantic models backed
   by append-only Postgres version rows (`film_manifest_versions`, `film_reference_assets`). Every
   change writes a new version (`version = latest + 1`) and never mutates an earlier version; ORM
   `before_update` hooks block accidental in-place mutation.
2. Locked references: character sheets (`character_sheet`), locations (`location`), props (`prop`),
   wardrobes (`wardrobe`), and anchor frames (`anchor_frame`) are registered with rights metadata
   (validated via `video_studio.timeline.Provenance.require_renderable`) and a 64-hex SHA-256 content
   hash. Every shot cites references by `(reference_id, version)` and pins their `sha256`. Any shot
   citing a missing, cross-tenant, wrong-category, or changed-hash reference fails validation.
3. Anchor frames & generation contract: each shot stores `start_anchor` and `end_anchor` as hashed
   reference assets (`anchor_frame`). `ShotGenerationRequestContract` rejects any generative (or
   hybrid) shot missing either anchor or referencing a missing/changed anchor.
4. Reuse without duplication: validates inline timelines through `video_studio.timeline.Timeline`
   (the single canonical timeline) and links to existing `jobs` / `films` rows and VS-14-001 chain
   outputs without adding a second timeline store or jobs database.
5. Strict tenant isolation: all lookups filter by `tenant_id`; cross-tenant reads raise 404.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Annotated, Any, Final, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from video_studio.db import (
    Film,
    FilmManifestRow,
    FilmManifestVersionRow,
    FilmReferenceAssetRow,
    Job,
    utcnow,
)
from video_studio.timeline import (
    LANDSCAPE_CANVAS,
    REFERENCE_ANALYSIS_ONLY,
    CanvasDimension,
    Provenance,
    Timeline,
)

SCHEMA_VERSION: Final = "film_manifest.v1"
DEFAULT_FORMAT_VERSION: Final = "film_manifest.v1"

SHA256_RE: Final = re.compile(r"^[a-f0-9]{64}$")
SHOT_ID_RE: Final = re.compile(r"^[a-z][a-z0-9_-]{1,63}$")
FORMAT_VERSION_RE: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,63}$")
MAX_INLINE_REF_BYTES: Final = 25 * 1024 * 1024

Sha256Hex = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
ShotId = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{1,63}$")]

ReferenceCategory = Literal["character_sheet", "location", "prop", "wardrobe", "anchor_frame"]
REFERENCE_CATEGORIES: Final[tuple[ReferenceCategory, ...]] = get_args(ReferenceCategory)

RightsBasis = Literal[
    "original",
    "licensed",
    "public_domain",
    "customer-owned",
    "cleared-commercial-license",
]
RIGHTS_BASES: Final[tuple[RightsBasis, ...]] = get_args(RightsBasis)

ShotMode = Literal["generative", "programmatic", "hybrid"]
SHOT_MODES: Final[tuple[ShotMode, ...]] = get_args(ShotMode)

GenerationTier = Literal["draft", "final"]
GENERATION_TIERS: Final[tuple[GenerationTier, ...]] = get_args(GenerationTier)

_SHOT_REF_FIELD_CATEGORIES: Final[tuple[tuple[str, ReferenceCategory], ...]] = (
    ("character_refs", "character_sheet"),
    ("location_refs", "location"),
    ("prop_refs", "prop"),
    ("wardrobe_refs", "wardrobe"),
)


class FilmManifestError(Exception):
    """Base error for film manifest and locked reference operations."""


class FilmManifestNotFoundError(FilmManifestError, LookupError):
    """Raised with strict HTTP 404 semantics for missing or cross-tenant film manifest resources."""


class FilmManifestValidationError(FilmManifestError, ValueError):
    """Raised with HTTP 422 semantics for invalid manifests, citations, rights, or generation contracts."""


class FilmManifestImmutabilityError(FilmManifestError, RuntimeError):
    """Raised if code ever attempts to mutate an immutable FilmManifest or ReferenceAsset version row."""


@event.listens_for(FilmManifestVersionRow, "before_update")
def _block_manifest_version_mutation(_mapper: Any, _connection: Any, target: FilmManifestVersionRow) -> None:
    raise FilmManifestImmutabilityError(
        f"FilmManifest version {target.film_id} v{target.version} is immutable and cannot be mutated; "
        "write a new version instead"
    )


@event.listens_for(FilmReferenceAssetRow, "before_update")
def _block_reference_asset_mutation(_mapper: Any, _connection: Any, target: FilmReferenceAssetRow) -> None:
    raise FilmManifestImmutabilityError(
        f"FilmReferenceAsset {target.reference_id} v{target.version} is immutable and cannot be mutated; "
        "register a new version instead"
    )


# ---------- Canonical hashing helpers ----------


def canonical_json_bytes(value: Any) -> bytes:
    """Deterministic UTF-8 JSON encoding used for brief, timeline, manifest, and contract SHA-256 hashes."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


def canonical_json_sha256(value: Any) -> str:
    """Compute a 64-character lowercase hex SHA-256 digest of a JSON-serializable object."""
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def sha256_bytes(data: bytes) -> str:
    """Compute a 64-character lowercase hex SHA-256 digest of raw bytes."""
    return hashlib.sha256(data).hexdigest()


def compute_brief_hash(brief: Mapping[str, Any]) -> str:
    """Deterministically hash a structured film brief."""
    return canonical_json_sha256(dict(brief))


def compute_timeline_revision(timeline: Timeline | Mapping[str, Any]) -> str:
    """Validate via canonical `video_studio.timeline.Timeline` and return its deterministic SHA-256 revision."""
    tl = timeline if isinstance(timeline, Timeline) else Timeline.model_validate(timeline)
    tl.require_renderable()
    return canonical_json_sha256(tl.model_dump(mode="json"))


# ---------- Immutable Pydantic domain models ----------


class ReferenceRights(BaseModel):
    """Documented asset rights metadata required for every locked reference asset (spec section 7)."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    basis: RightsBasis
    record_id: str = Field(min_length=3, max_length=128)
    license: str = Field(min_length=1, max_length=160)
    source: str = Field(default="tenant-registered", min_length=1, max_length=160)
    author: str | None = Field(default=None, max_length=200)
    human_checked: bool = False
    consent_attestation_sha256: Sha256Hex | None = None

    @model_validator(mode="after")
    def _check_renderable(self) -> ReferenceRights:
        if REFERENCE_ANALYSIS_ONLY in (self.source, self.license):
            raise ValueError("reference-analysis-only assets cannot be registered as production references")
        self.to_provenance().require_renderable()
        return self

    def to_provenance(self) -> Provenance:
        """Convert to canonical `video_studio.timeline.Provenance` so reference rights compose with timelines."""
        return Provenance(
            source=self.source,
            license=self.license,
            author=self.author,
            consent_attestation_sha256=self.consent_attestation_sha256,
        )


class FilmReferenceAsset(BaseModel):
    """Immutable registered version of a character sheet, location, prop, wardrobe, or anchor frame."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    id: uuid.UUID
    reference_id: uuid.UUID
    tenant_id: uuid.UUID
    version: int = Field(ge=1)
    category: ReferenceCategory
    name: str = Field(min_length=1, max_length=160)
    description: str = Field(default="", max_length=2000)
    content_sha256: Sha256Hex
    media_type: str = Field(default="application/octet-stream", min_length=1, max_length=128)
    size_bytes: int = Field(default=0, ge=0)
    storage_uri: str | None = Field(default=None, max_length=1000)
    rights: ReferenceRights
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class ReferenceCitation(BaseModel):
    """Reference pointer cited by a shot: identifies a locked reference by `(reference_id, version)` and hash."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    reference_id: uuid.UUID
    version: int = Field(ge=1)
    sha256: Sha256Hex | None = None
    role: str | None = Field(default=None, max_length=120)


class AnchorFrameRef(BaseModel):
    """Start or end anchor frame cited as a hashed reference asset (`anchor_frame`)."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    reference_id: uuid.UUID
    version: int = Field(ge=1)
    sha256: Sha256Hex | None = None


class LockedAssetReference(BaseModel):
    """Frozen inventory entry stored in `FilmManifest.asset_references` with its exact SHA-256 and rights."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    reference_id: uuid.UUID
    version: int = Field(ge=1)
    category: ReferenceCategory
    name: str = Field(min_length=1, max_length=160)
    sha256: Sha256Hex
    media_type: str = Field(default="application/octet-stream", min_length=1, max_length=128)
    size_bytes: int = Field(default=0, ge=0)
    storage_uri: str | None = Field(default=None, max_length=1000)
    rights: ReferenceRights


class ShotPlanItem(BaseModel):
    """One planned shot in a FilmManifest citing locked references and start/end anchor frames."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    shot_id: ShotId
    scene_id: ShotId | None = None
    mode: ShotMode = "generative"
    prompt: str = Field(min_length=1, max_length=2000)
    duration_ms: int = Field(gt=0, le=600_000)
    start_ms: int | None = Field(default=None, ge=0)
    camera: str = Field(default="locked", min_length=1, max_length=120)
    character_refs: tuple[ReferenceCitation, ...] = ()
    location_refs: tuple[ReferenceCitation, ...] = ()
    prop_refs: tuple[ReferenceCitation, ...] = ()
    wardrobe_refs: tuple[ReferenceCitation, ...] = ()
    start_anchor: AnchorFrameRef | None = None
    end_anchor: AnchorFrameRef | None = None
    timeline_clip_id: str | None = Field(default=None, max_length=128)
    notes: str = Field(default="", max_length=1000)

    @property
    def requires_anchors(self) -> bool:
        return self.mode in ("generative", "hybrid")

    @property
    def has_both_anchors(self) -> bool:
        return (
            self.start_anchor is not None
            and self.end_anchor is not None
            and self.start_anchor.sha256 is not None
            and self.end_anchor.sha256 is not None
        )


class PipelineChainRef(BaseModel):
    """Optional pointer to VS-14-001 character-explainer pipeline chain outputs (no duplicate pipeline schema)."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    pipeline_id: str = Field(default="character_explainer", min_length=1, max_length=80)
    episode_sha256: Sha256Hex | None = None
    brief_sha256: Sha256Hex | None = None
    cast_sha256: Sha256Hex | None = None
    script_sha256: Sha256Hex | None = None
    timing_sha256: Sha256Hex | None = None
    validation_ok: bool | None = None
    stage_outputs: dict[str, Sha256Hex] = Field(default_factory=dict)


class FilmManifest(BaseModel):
    """Immutable, versioned Film State snapshot (VS-15-009).

    Every change writes a new version row with an incremented `version` and recomputed `manifest_sha256`;
    earlier versions are never mutated.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    schema_version: Literal["film_manifest.v1"] = SCHEMA_VERSION
    film_id: uuid.UUID
    version: int = Field(ge=1)
    parent_version: int | None = Field(default=None, ge=1)
    tenant_id: uuid.UUID
    title: str = Field(min_length=1, max_length=200)
    brief: dict[str, Any] | None = None
    brief_hash: Sha256Hex
    format_version: str = Field(min_length=1, max_length=64)
    shot_plan: tuple[ShotPlanItem, ...] = Field(min_length=1)
    timeline_revision: str = Field(min_length=1, max_length=128)
    timeline_job_id: uuid.UUID | None = None
    film_record_id: uuid.UUID | None = None
    asset_references: tuple[LockedAssetReference, ...] = ()
    pipeline_chain_ref: PipelineChainRef | None = None
    manifest_sha256: Sha256Hex
    change_note: str = Field(default="", max_length=1000)
    created_at: datetime

    @field_validator("format_version")
    @classmethod
    def _check_format_version(cls, value: str) -> str:
        if not FORMAT_VERSION_RE.fullmatch(value):
            raise ValueError("format_version must match ^[A-Za-z0-9][A-Za-z0-9._:/-]{0,63}$")
        return value

    @model_validator(mode="after")
    def _check_manifest_invariants(self) -> FilmManifest:
        if self.parent_version is not None and self.parent_version >= self.version:
            raise ValueError("parent_version must be strictly less than version")
        seen_shots: set[str] = set()
        for shot in self.shot_plan:
            if shot.shot_id in seen_shots:
                raise ValueError(f"duplicate shot_id {shot.shot_id!r} in shot_plan")
            seen_shots.add(shot.shot_id)
        return self

    def shot(self, shot_id: str) -> ShotPlanItem:
        for item in self.shot_plan:
            if item.shot_id == shot_id:
                return item
        raise FilmManifestNotFoundError(f"shot {shot_id!r} not found in film manifest {self.film_id} v{self.version}")


def compute_manifest_sha256(
    *,
    tenant_id: uuid.UUID,
    film_id: uuid.UUID,
    version: int,
    parent_version: int | None,
    title: str,
    brief_hash: str,
    format_version: str,
    timeline_revision: str,
    timeline_job_id: uuid.UUID | None,
    film_record_id: uuid.UUID | None,
    shot_plan: Sequence[ShotPlanItem],
    asset_references: Sequence[LockedAssetReference],
    pipeline_chain_ref: PipelineChainRef | None,
) -> str:
    """Compute the deterministic content hash of one immutable FilmManifest version."""
    payload = {
        "schema_version": SCHEMA_VERSION,
        "tenant_id": str(tenant_id),
        "film_id": str(film_id),
        "version": version,
        "parent_version": parent_version,
        "title": title,
        "brief_hash": brief_hash,
        "format_version": format_version,
        "timeline_revision": timeline_revision,
        "timeline_job_id": str(timeline_job_id) if timeline_job_id else None,
        "film_record_id": str(film_record_id) if film_record_id else None,
        "shot_plan": [s.model_dump(mode="json") for s in shot_plan],
        "asset_references": [r.model_dump(mode="json") for r in asset_references],
        "pipeline_chain_ref": pipeline_chain_ref.model_dump(mode="json") if pipeline_chain_ref else None,
    }
    return canonical_json_sha256(payload)


def compute_generation_input_sha256(
    *,
    manifest_id: uuid.UUID,
    manifest_version: int,
    manifest_sha256: str,
    shot_id: str,
    mode: ShotMode,
    prompt: str,
    duration_ms: int,
    width: int,
    height: int,
    tier: GenerationTier,
    provider: str,
    model: str,
    config: Mapping[str, Any],
    start_anchor: AnchorFrameRef | None,
    end_anchor: AnchorFrameRef | None,
    references: Sequence[LockedAssetReference],
) -> str:
    """Compute the deterministic input hash for a shot generation request contract."""
    return canonical_json_sha256(
        {
            "manifest_id": str(manifest_id),
            "manifest_version": manifest_version,
            "manifest_sha256": manifest_sha256,
            "shot_id": shot_id,
            "mode": mode,
            "prompt": prompt,
            "duration_ms": duration_ms,
            "width": width,
            "height": height,
            "tier": tier,
            "provider": provider,
            "model": model,
            "config": dict(config),
            "start_anchor": start_anchor.model_dump(mode="json") if start_anchor else None,
            "end_anchor": end_anchor.model_dump(mode="json") if end_anchor else None,
            "references": [r.model_dump(mode="json") for r in references],
        }
    )


class ShotGenerationRequestContract(BaseModel):
    """Reference-aware shot generation request contract (VS-15-009 -> consumed by VS-15-010).

    Strictly rejects any generative (or hybrid) shot that does not carry both a start and an end
    anchor frame as hashed reference assets.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    manifest_id: uuid.UUID
    manifest_version: int = Field(ge=1)
    manifest_sha256: Sha256Hex
    shot_id: ShotId
    mode: ShotMode
    prompt: str = Field(min_length=1, max_length=2000)
    duration_ms: int = Field(gt=0, le=600_000)
    width: CanvasDimension = LANDSCAPE_CANVAS[0]
    height: CanvasDimension = LANDSCAPE_CANVAS[1]
    tier: GenerationTier = "draft"
    provider: str = Field(default="unassigned", min_length=1, max_length=80)
    model: str = Field(default="unassigned", min_length=1, max_length=160)
    config: dict[str, Any] = Field(default_factory=dict)
    start_anchor: AnchorFrameRef | None = None
    end_anchor: AnchorFrameRef | None = None
    references: tuple[LockedAssetReference, ...] = ()
    input_sha256: Sha256Hex

    @model_validator(mode="after")
    def _enforce_anchors_and_reference_hashes(self) -> ShotGenerationRequestContract:
        by_key = {(r.reference_id, r.version): r for r in self.references}
        if self.mode in ("generative", "hybrid"):
            if self.start_anchor is None or self.end_anchor is None:
                raise ValueError(
                    f"generative shot {self.shot_id!r} requires both start_anchor and end_anchor "
                    "hashed reference assets"
                )
            for label, anchor in (("start_anchor", self.start_anchor), ("end_anchor", self.end_anchor)):
                if not anchor.sha256 or not SHA256_RE.fullmatch(anchor.sha256):
                    raise ValueError(f"generative shot {self.shot_id!r} {label} must include a 64-hex sha256")
                locked = by_key.get((anchor.reference_id, anchor.version))
                if locked is None:
                    raise ValueError(
                        f"generative shot {self.shot_id!r} {label} "
                        f"({anchor.reference_id} v{anchor.version}) missing from locked references"
                    )
                if locked.category != "anchor_frame":
                    raise ValueError(
                        f"generative shot {self.shot_id!r} {label} must reference an 'anchor_frame' asset, "
                        f"got {locked.category!r}"
                    )
                if locked.sha256 != anchor.sha256:
                    raise ValueError(
                        f"generative shot {self.shot_id!r} {label} sha256 mismatch "
                        f"(shot={anchor.sha256}, locked={locked.sha256})"
                    )
        expected_hash = compute_generation_input_sha256(
            manifest_id=self.manifest_id,
            manifest_version=self.manifest_version,
            manifest_sha256=self.manifest_sha256,
            shot_id=self.shot_id,
            mode=self.mode,
            prompt=self.prompt,
            duration_ms=self.duration_ms,
            width=self.width,
            height=self.height,
            tier=self.tier,
            provider=self.provider,
            model=self.model,
            config=self.config,
            start_anchor=self.start_anchor,
            end_anchor=self.end_anchor,
            references=self.references,
        )
        if self.input_sha256 != expected_hash:
            raise ValueError("input_sha256 does not match the canonical generation request payload")
        return self


def build_generation_request_contract(
    manifest: FilmManifest,
    shot_id: str,
    *,
    tier: GenerationTier = "draft",
    provider: str = "unassigned",
    model: str = "unassigned",
    width: int = LANDSCAPE_CANVAS[0],
    height: int = LANDSCAPE_CANVAS[1],
    config: Mapping[str, Any] | None = None,
) -> ShotGenerationRequestContract:
    """Build and strictly validate a `ShotGenerationRequestContract` from an immutable `FilmManifest`.

    Raises `FilmManifestValidationError` when a generative/hybrid shot lacks both hashed anchor frames
    or when any cited reference is missing from `manifest.asset_references` or has a mismatched hash.
    """
    shot = manifest.shot(shot_id)
    by_key = {(r.reference_id, r.version): r for r in manifest.asset_references}
    used: dict[tuple[uuid.UUID, int], LockedAssetReference] = {}

    for field_name, expected_cat in _SHOT_REF_FIELD_CATEGORIES:
        for cite in getattr(shot, field_name):
            locked = by_key.get((cite.reference_id, cite.version))
            if locked is None:
                raise FilmManifestValidationError(
                    f"shot {shot.shot_id!r} cites missing reference {cite.reference_id} v{cite.version}"
                )
            if locked.category != expected_cat:
                raise FilmManifestValidationError(
                    f"shot {shot.shot_id!r} {field_name} cites {locked.category!r} reference "
                    f"(expected {expected_cat!r})"
                )
            if cite.sha256 is not None and cite.sha256 != locked.sha256:
                raise FilmManifestValidationError(
                    f"shot {shot.shot_id!r} reference {cite.reference_id} v{cite.version} hash mismatch"
                )
            used[(locked.reference_id, locked.version)] = locked

    for label, anchor in (("start_anchor", shot.start_anchor), ("end_anchor", shot.end_anchor)):
        if anchor is None:
            continue
        locked = by_key.get((anchor.reference_id, anchor.version))
        if locked is None:
            raise FilmManifestValidationError(
                f"shot {shot.shot_id!r} {label} {anchor.reference_id} v{anchor.version} missing from manifest assets"
            )
        if locked.category != "anchor_frame":
            raise FilmManifestValidationError(
                f"shot {shot.shot_id!r} {label} must reference category 'anchor_frame', got {locked.category!r}"
            )
        if anchor.sha256 is not None and anchor.sha256 != locked.sha256:
            raise FilmManifestValidationError(
                f"shot {shot.shot_id!r} {label} {anchor.reference_id} v{anchor.version} hash mismatch"
            )
        used[(locked.reference_id, locked.version)] = locked

    ordered_refs = tuple(sorted(used.values(), key=lambda r: (r.category, str(r.reference_id), r.version)))
    cfg = dict(config or {})
    input_hash = compute_generation_input_sha256(
        manifest_id=manifest.film_id,
        manifest_version=manifest.version,
        manifest_sha256=manifest.manifest_sha256,
        shot_id=shot.shot_id,
        mode=shot.mode,
        prompt=shot.prompt,
        duration_ms=shot.duration_ms,
        width=width,
        height=height,
        tier=tier,
        provider=provider,
        model=model,
        config=cfg,
        start_anchor=shot.start_anchor,
        end_anchor=shot.end_anchor,
        references=ordered_refs,
    )
    try:
        return ShotGenerationRequestContract(
            manifest_id=manifest.film_id,
            manifest_version=manifest.version,
            manifest_sha256=manifest.manifest_sha256,
            shot_id=shot.shot_id,
            mode=shot.mode,
            prompt=shot.prompt,
            duration_ms=shot.duration_ms,
            width=width,
            height=height,
            tier=tier,
            provider=provider,
            model=model,
            config=cfg,
            start_anchor=shot.start_anchor,
            end_anchor=shot.end_anchor,
            references=ordered_refs,
            input_sha256=input_hash,
        )
    except ValidationError as exc:
        raise FilmManifestValidationError(str(exc)) from exc


# ---------- Row <-> Model serialization ----------


def _row_to_reference_asset(row: FilmReferenceAssetRow) -> FilmReferenceAsset:
    return FilmReferenceAsset(
        id=row.id,
        reference_id=row.reference_id,
        tenant_id=row.tenant_id,
        version=row.version,
        category=row.category,  # type: ignore[arg-type]
        name=row.name,
        description=row.description,
        content_sha256=row.content_sha256,
        media_type=row.media_type,
        size_bytes=row.size_bytes,
        storage_uri=row.storage_uri,
        rights=ReferenceRights.model_validate(row.rights_metadata),
        metadata=dict(row.asset_metadata or {}),
        created_at=row.created_at,
    )


def _row_to_manifest(row: FilmManifestVersionRow, *, film_record_id: uuid.UUID | None) -> FilmManifest:
    return FilmManifest(
        film_id=row.film_id,
        version=row.version,
        parent_version=row.parent_version,
        tenant_id=row.tenant_id,
        title=row.title,
        brief=row.brief,
        brief_hash=row.brief_hash,
        format_version=row.format_version,
        shot_plan=tuple(ShotPlanItem.model_validate(s) for s in (row.shot_plan or [])),
        timeline_revision=row.timeline_revision,
        timeline_job_id=row.timeline_job_id,
        film_record_id=film_record_id,
        asset_references=tuple(LockedAssetReference.model_validate(a) for a in (row.asset_references or [])),
        pipeline_chain_ref=PipelineChainRef.model_validate(row.pipeline_chain_ref) if row.pipeline_chain_ref else None,
        manifest_sha256=row.manifest_sha256,
        change_note=row.change_note,
        created_at=row.created_at,
    )


def _manifest_to_dict(manifest: FilmManifest, *, latest_version: int | None = None) -> dict[str, Any]:
    out = manifest.model_dump(mode="json")
    if latest_version is not None:
        out["latest_version"] = latest_version
    return out


# ---------- Reference Asset DB Operations ----------


def _resolve_content_hash_and_size(
    *,
    content_sha256: str | None,
    content_b64: str | None,
    size_bytes: int | None,
) -> tuple[str, int]:
    decoded_size: int | None = None
    computed_sha: str | None = None
    if content_b64 is not None:
        try:
            raw = base64.b64decode(content_b64, validate=True)
        except ValueError as exc:
            raise FilmManifestValidationError("content_b64 must be valid base64") from exc
        if len(raw) == 0:
            raise FilmManifestValidationError("content_b64 must not be empty")
        if len(raw) > MAX_INLINE_REF_BYTES:
            raise FilmManifestValidationError(f"inline reference payload exceeds {MAX_INLINE_REF_BYTES} bytes")
        computed_sha = sha256_bytes(raw)
        decoded_size = len(raw)

    if content_sha256 is not None:
        norm = content_sha256.strip().lower()
        if not SHA256_RE.fullmatch(norm):
            raise FilmManifestValidationError("content_sha256 must be a 64-character lowercase hex SHA-256")
        if computed_sha is not None and norm != computed_sha:
            raise FilmManifestValidationError(
                f"content_sha256 ({norm}) does not match decoded content_b64 sha256 ({computed_sha})"
            )
        final_sha = norm
    elif computed_sha is not None:
        final_sha = computed_sha
    else:
        raise FilmManifestValidationError("either content_sha256 or content_b64 must be provided")

    final_size = decoded_size if decoded_size is not None else (size_bytes if size_bytes is not None else 0)
    if final_size < 0:
        raise FilmManifestValidationError("size_bytes must be >= 0")
    return final_sha, int(final_size)


def _validate_rights(rights_in: ReferenceRights | Mapping[str, Any]) -> ReferenceRights:
    try:
        return rights_in if isinstance(rights_in, ReferenceRights) else ReferenceRights.model_validate(rights_in)
    except ValidationError as exc:
        raise FilmManifestValidationError(str(exc)) from exc


def register_reference_asset_db(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    category: ReferenceCategory,
    name: str,
    rights: ReferenceRights | Mapping[str, Any],
    content_sha256: str | None = None,
    content_b64: str | None = None,
    description: str = "",
    media_type: str = "application/octet-stream",
    size_bytes: int | None = None,
    storage_uri: str | None = None,
    metadata: Mapping[str, Any] | None = None,
    reference_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Register version 1 of a locked reference asset (character sheet, location, prop, wardrobe, or anchor frame)."""
    if category not in REFERENCE_CATEGORIES:
        raise FilmManifestValidationError(f"category must be one of {', '.join(REFERENCE_CATEGORIES)}")
    clean_name = " ".join(str(name).split()).strip()
    if not clean_name or len(clean_name) > 160:
        raise FilmManifestValidationError("name must be 1..160 non-empty characters")
    parsed_rights = _validate_rights(rights)
    sha, final_size = _resolve_content_hash_and_size(
        content_sha256=content_sha256,
        content_b64=content_b64,
        size_bytes=size_bytes,
    )
    ref_id = reference_id or uuid.uuid4()
    existing = db.execute(
        select(FilmReferenceAssetRow.id)
        .where(FilmReferenceAssetRow.tenant_id == tenant_id, FilmReferenceAssetRow.reference_id == ref_id)
        .limit(1)
    ).first()
    if existing is not None:
        raise FilmManifestValidationError(
            f"reference_id {ref_id} already exists; use add_reference_asset_version_db to write a new version"
        )

    row = FilmReferenceAssetRow(
        tenant_id=tenant_id,
        reference_id=ref_id,
        version=1,
        category=category,
        name=clean_name,
        description=str(description or "").strip(),
        content_sha256=sha,
        media_type=str(media_type or "application/octet-stream").strip(),
        size_bytes=final_size,
        storage_uri=storage_uri,
        rights_metadata=parsed_rights.model_dump(mode="json"),
        asset_metadata=dict(metadata or {}),
        created_at=utcnow(),
    )
    db.add(row)
    db.flush()
    return _row_to_reference_asset(row).model_dump(mode="json")


def add_reference_asset_version_db(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    reference_id: uuid.UUID,
    rights: ReferenceRights | Mapping[str, Any],
    content_sha256: str | None = None,
    content_b64: str | None = None,
    name: str | None = None,
    description: str | None = None,
    media_type: str | None = None,
    size_bytes: int | None = None,
    storage_uri: str | None = None,
    metadata: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Append a new immutable version (`latest + 1`) of an existing tenant reference asset (never mutates earlier)."""
    latest = db.execute(
        select(FilmReferenceAssetRow)
        .where(FilmReferenceAssetRow.tenant_id == tenant_id, FilmReferenceAssetRow.reference_id == reference_id)
        .order_by(FilmReferenceAssetRow.version.desc())
        .limit(1)
        .with_for_update()
    ).scalar_one_or_none()
    if latest is None:
        raise FilmManifestNotFoundError("reference asset not found")

    parsed_rights = _validate_rights(rights)
    sha, final_size = _resolve_content_hash_and_size(
        content_sha256=content_sha256,
        content_b64=content_b64,
        size_bytes=size_bytes,
    )
    clean_name = " ".join(str(name).split()).strip() if name is not None else latest.name
    if not clean_name or len(clean_name) > 160:
        raise FilmManifestValidationError("name must be 1..160 non-empty characters")

    row = FilmReferenceAssetRow(
        tenant_id=tenant_id,
        reference_id=reference_id,
        version=latest.version + 1,
        category=latest.category,
        name=clean_name,
        description=str(description).strip() if description is not None else latest.description,
        content_sha256=sha,
        media_type=str(media_type).strip() if media_type is not None else latest.media_type,
        size_bytes=final_size,
        storage_uri=storage_uri if storage_uri is not None else latest.storage_uri,
        rights_metadata=parsed_rights.model_dump(mode="json"),
        asset_metadata=dict(metadata) if metadata is not None else dict(latest.asset_metadata or {}),
        created_at=utcnow(),
    )
    db.add(row)
    db.flush()
    return _row_to_reference_asset(row).model_dump(mode="json")


def list_reference_assets_db(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    category: ReferenceCategory | None = None,
    reference_id: uuid.UUID | None = None,
    latest_only: bool = True,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """List tenant-owned locked reference assets (latest version per reference_id by default)."""
    if category is not None and category not in REFERENCE_CATEGORIES:
        raise FilmManifestValidationError(f"category must be one of {', '.join(REFERENCE_CATEGORIES)}")
    q = select(FilmReferenceAssetRow).where(FilmReferenceAssetRow.tenant_id == tenant_id)
    if category is not None:
        q = q.where(FilmReferenceAssetRow.category == category)
    if reference_id is not None:
        q = q.where(FilmReferenceAssetRow.reference_id == reference_id)
    q = q.order_by(FilmReferenceAssetRow.created_at.desc(), FilmReferenceAssetRow.version.desc())
    rows = db.execute(q).scalars().all()
    if latest_only:
        seen: set[uuid.UUID] = set()
        filtered: list[FilmReferenceAssetRow] = []
        for r in rows:
            if r.reference_id not in seen:
                seen.add(r.reference_id)
                filtered.append(r)
        rows = filtered
    return [_row_to_reference_asset(r).model_dump(mode="json") for r in rows[:limit]]


def get_reference_asset_db(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    reference_id: uuid.UUID,
    version: int | None = None,
) -> dict[str, Any]:
    """Fetch one locked reference asset version (latest when version is None; strict 404 cross-tenant)."""
    q = select(FilmReferenceAssetRow).where(
        FilmReferenceAssetRow.tenant_id == tenant_id,
        FilmReferenceAssetRow.reference_id == reference_id,
    )
    if version is not None:
        q = q.where(FilmReferenceAssetRow.version == version)
    else:
        q = q.order_by(FilmReferenceAssetRow.version.desc()).limit(1)
    row = db.execute(q).scalar_one_or_none()
    if row is None:
        raise FilmManifestNotFoundError("reference asset not found")
    return _row_to_reference_asset(row).model_dump(mode="json")


def list_reference_asset_versions_db(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    reference_id: uuid.UUID,
) -> list[dict[str, Any]]:
    """List all immutable versions of one tenant-owned reference asset in ascending version order (404 cross-tenant)."""
    rows = (
        db.execute(
            select(FilmReferenceAssetRow)
            .where(
                FilmReferenceAssetRow.tenant_id == tenant_id,
                FilmReferenceAssetRow.reference_id == reference_id,
            )
            .order_by(FilmReferenceAssetRow.version.asc())
        )
        .scalars()
        .all()
    )
    if not rows:
        raise FilmManifestNotFoundError("reference asset not found")
    return [_row_to_reference_asset(r).model_dump(mode="json") for r in rows]


# ---------- Reference Resolution & Validation Helpers ----------


def _load_tenant_references(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    keys: set[tuple[uuid.UUID, int]],
) -> dict[tuple[uuid.UUID, int], FilmReferenceAssetRow]:
    if not keys:
        return {}
    ref_ids = {ref_id for ref_id, _ in keys}
    rows = (
        db.execute(
            select(FilmReferenceAssetRow).where(
                FilmReferenceAssetRow.tenant_id == tenant_id,
                FilmReferenceAssetRow.reference_id.in_(ref_ids),
            )
        )
        .scalars()
        .all()
    )
    return {(r.reference_id, r.version): r for r in rows}


def _resolve_and_lock_shots(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    raw_shots: Sequence[ShotPlanItem | Mapping[str, Any]],
) -> tuple[tuple[ShotPlanItem, ...], tuple[LockedAssetReference, ...]]:
    """Validate every shot's cited references and anchor frames against the tenant's locked registry.

    Returns pinned shots (with resolved `sha256` on every citation and anchor) plus the deduplicated
    sorted `LockedAssetReference` inventory for `FilmManifest.asset_references`.
    """
    if not raw_shots:
        raise FilmManifestValidationError("shot_plan must contain at least one shot")

    parsed_shots: list[ShotPlanItem] = []
    seen_shot_ids: set[str] = set()
    needed_keys: set[tuple[uuid.UUID, int]] = set()
    for idx, raw in enumerate(raw_shots):
        try:
            shot = raw if isinstance(raw, ShotPlanItem) else ShotPlanItem.model_validate(raw)
        except ValidationError as exc:
            raise FilmManifestValidationError(f"shot_plan[{idx}]: {exc}") from exc
        if shot.shot_id in seen_shot_ids:
            raise FilmManifestValidationError(f"duplicate shot_id {shot.shot_id!r} in shot_plan")
        seen_shot_ids.add(shot.shot_id)
        parsed_shots.append(shot)
        for field_name, _ in _SHOT_REF_FIELD_CATEGORIES:
            for cite in getattr(shot, field_name):
                needed_keys.add((cite.reference_id, cite.version))
        if shot.start_anchor is not None:
            needed_keys.add((shot.start_anchor.reference_id, shot.start_anchor.version))
        if shot.end_anchor is not None:
            needed_keys.add((shot.end_anchor.reference_id, shot.end_anchor.version))

    registry = _load_tenant_references(db, tenant_id=tenant_id, keys=needed_keys)
    errors: list[str] = []
    locked_map: dict[tuple[uuid.UUID, int], LockedAssetReference] = {}
    pinned_shots: list[ShotPlanItem] = []

    def _check_and_lock(
        *,
        shot_id: str,
        slot: str,
        ref_id: uuid.UUID,
        version: int,
        expected_category: ReferenceCategory,
        expected_sha256: str | None,
    ) -> FilmReferenceAssetRow | None:
        row = registry.get((ref_id, version))
        if row is None:
            errors.append(f"shot {shot_id!r} {slot} cites missing or inaccessible reference {ref_id} v{version}")
            return None
        if row.category != expected_category:
            errors.append(
                f"shot {shot_id!r} {slot} cites reference {ref_id} v{version} of category "
                f"{row.category!r} (expected {expected_category!r})"
            )
            return None
        if expected_sha256 is not None and expected_sha256 != row.content_sha256:
            errors.append(
                f"shot {shot_id!r} {slot} reference {ref_id} v{version} hash changed "
                f"(cited={expected_sha256}, registered={row.content_sha256})"
            )
            return None
        try:
            rights = ReferenceRights.model_validate(row.rights_metadata)
        except ValidationError as exc:
            errors.append(f"shot {shot_id!r} {slot} reference {ref_id} v{version} has invalid rights: {exc}")
            return None
        key = (row.reference_id, row.version)
        if key not in locked_map:
            locked_map[key] = LockedAssetReference(
                reference_id=row.reference_id,
                version=row.version,
                category=row.category,  # type: ignore[arg-type]
                name=row.name,
                sha256=row.content_sha256,
                media_type=row.media_type,
                size_bytes=row.size_bytes,
                storage_uri=row.storage_uri,
                rights=rights,
            )
        return row

    for shot in parsed_shots:
        updated_fields: dict[str, Any] = {}
        for field_name, expected_cat in _SHOT_REF_FIELD_CATEGORIES:
            pinned_cites: list[ReferenceCitation] = []
            for cite in getattr(shot, field_name):
                row = _check_and_lock(
                    shot_id=shot.shot_id,
                    slot=field_name,
                    ref_id=cite.reference_id,
                    version=cite.version,
                    expected_category=expected_cat,
                    expected_sha256=cite.sha256,
                )
                if row is not None:
                    pinned_cites.append(
                        ReferenceCitation(
                            reference_id=row.reference_id,
                            version=row.version,
                            sha256=row.content_sha256,
                            role=cite.role,
                        )
                    )
            updated_fields[field_name] = tuple(pinned_cites)

        for anchor_field in ("start_anchor", "end_anchor"):
            anchor: AnchorFrameRef | None = getattr(shot, anchor_field)
            if anchor is None:
                updated_fields[anchor_field] = None
                continue
            row = _check_and_lock(
                shot_id=shot.shot_id,
                slot=anchor_field,
                ref_id=anchor.reference_id,
                version=anchor.version,
                expected_category="anchor_frame",
                expected_sha256=anchor.sha256,
            )
            if row is not None:
                updated_fields[anchor_field] = AnchorFrameRef(
                    reference_id=row.reference_id,
                    version=row.version,
                    sha256=row.content_sha256,
                )

        if not errors:
            pinned_shots.append(shot.model_copy(update=updated_fields))

    if errors:
        raise FilmManifestValidationError("; ".join(errors))

    ordered_assets = tuple(sorted(locked_map.values(), key=lambda r: (r.category, str(r.reference_id), r.version)))
    return tuple(pinned_shots), ordered_assets


def _verify_optional_links(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    timeline_job_id: uuid.UUID | None,
    film_record_id: uuid.UUID | None,
) -> None:
    if timeline_job_id is not None:
        job = db.execute(
            select(Job.id).where(Job.id == timeline_job_id, Job.tenant_id == tenant_id)
        ).scalar_one_or_none()
        if job is None:
            raise FilmManifestNotFoundError("timeline job not found")
    if film_record_id is not None:
        film_row = db.execute(
            select(Film.id).where(Film.id == film_record_id, Film.tenant_id == tenant_id)
        ).scalar_one_or_none()
        if film_row is None:
            raise FilmManifestNotFoundError("film not found")


def _resolve_brief_and_hash(
    *,
    brief: Mapping[str, Any] | None,
    brief_hash: str | None,
) -> tuple[dict[str, Any] | None, str]:
    brief_dict = dict(brief) if brief is not None else None
    computed = compute_brief_hash(brief_dict) if brief_dict is not None else None
    if brief_hash is not None:
        norm = brief_hash.strip().lower()
        if not SHA256_RE.fullmatch(norm):
            raise FilmManifestValidationError("brief_hash must be a 64-character lowercase hex SHA-256")
        if computed is not None and norm != computed:
            raise FilmManifestValidationError(
                f"brief_hash ({norm}) does not match canonical sha256 of brief ({computed})"
            )
        return brief_dict, norm
    if computed is not None:
        return brief_dict, computed
    raise FilmManifestValidationError("either brief or brief_hash must be provided")


def _resolve_timeline_revision(
    *,
    timeline: Timeline | Mapping[str, Any] | None,
    timeline_revision: str | None,
) -> str:
    computed: str | None = None
    if timeline is not None:
        try:
            computed = compute_timeline_revision(timeline)
        except (ValidationError, ValueError) as exc:
            raise FilmManifestValidationError(f"invalid timeline: {exc}") from exc
    if timeline_revision is not None:
        rev = timeline_revision.strip()
        if not rev or len(rev) > 128:
            raise FilmManifestValidationError("timeline_revision must be 1..128 non-empty characters")
        if computed is not None and rev != computed:
            raise FilmManifestValidationError(
                f"timeline_revision ({rev}) does not match canonical sha256 of timeline ({computed})"
            )
        return rev
    if computed is not None:
        return computed
    raise FilmManifestValidationError("either timeline_revision or timeline must be provided")


def _parse_pipeline_chain_ref(raw: PipelineChainRef | Mapping[str, Any] | None) -> PipelineChainRef | None:
    if raw is None:
        return None
    try:
        return raw if isinstance(raw, PipelineChainRef) else PipelineChainRef.model_validate(raw)
    except ValidationError as exc:
        raise FilmManifestValidationError(f"invalid pipeline_chain_ref: {exc}") from exc


# ---------- FilmManifest DB Operations ----------


def create_film_manifest_db(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    title: str,
    shot_plan: Sequence[ShotPlanItem | Mapping[str, Any]],
    brief: Mapping[str, Any] | None = None,
    brief_hash: str | None = None,
    format_version: str = DEFAULT_FORMAT_VERSION,
    timeline_revision: str | None = None,
    timeline: Timeline | Mapping[str, Any] | None = None,
    timeline_job_id: uuid.UUID | None = None,
    film_record_id: uuid.UUID | None = None,
    pipeline_chain_ref: PipelineChainRef | Mapping[str, Any] | None = None,
    change_note: str = "initial version",
) -> dict[str, Any]:
    """Create a new FilmManifest at immutable version 1."""
    clean_title = " ".join(str(title).split()).strip()
    if not clean_title or len(clean_title) > 200:
        raise FilmManifestValidationError("title must be 1..200 non-empty characters")
    if not FORMAT_VERSION_RE.fullmatch(format_version):
        raise FilmManifestValidationError("format_version must match ^[A-Za-z0-9][A-Za-z0-9._:/-]{0,63}$")

    _verify_optional_links(
        db,
        tenant_id=tenant_id,
        timeline_job_id=timeline_job_id,
        film_record_id=film_record_id,
    )
    brief_dict, resolved_brief_hash = _resolve_brief_and_hash(brief=brief, brief_hash=brief_hash)
    resolved_tl_rev = _resolve_timeline_revision(timeline=timeline, timeline_revision=timeline_revision)
    parsed_chain = _parse_pipeline_chain_ref(pipeline_chain_ref)
    pinned_shots, locked_assets = _resolve_and_lock_shots(db, tenant_id=tenant_id, raw_shots=shot_plan)

    now = utcnow()
    film_id = uuid.uuid4()
    manifest_hash = compute_manifest_sha256(
        tenant_id=tenant_id,
        film_id=film_id,
        version=1,
        parent_version=None,
        title=clean_title,
        brief_hash=resolved_brief_hash,
        format_version=format_version,
        timeline_revision=resolved_tl_rev,
        timeline_job_id=timeline_job_id,
        film_record_id=film_record_id,
        shot_plan=pinned_shots,
        asset_references=locked_assets,
        pipeline_chain_ref=parsed_chain,
    )

    header = FilmManifestRow(
        id=film_id,
        tenant_id=tenant_id,
        title=clean_title,
        latest_version=1,
        timeline_job_id=timeline_job_id,
        film_record_id=film_record_id,
        created_at=now,
        updated_at=now,
    )
    ver_row = FilmManifestVersionRow(
        film_id=film_id,
        tenant_id=tenant_id,
        version=1,
        parent_version=None,
        title=clean_title,
        brief_hash=resolved_brief_hash,
        brief=brief_dict,
        format_version=format_version,
        timeline_revision=resolved_tl_rev,
        timeline_job_id=timeline_job_id,
        shot_plan=[s.model_dump(mode="json") for s in pinned_shots],
        asset_references=[a.model_dump(mode="json") for a in locked_assets],
        pipeline_chain_ref=parsed_chain.model_dump(mode="json") if parsed_chain else None,
        manifest_sha256=manifest_hash,
        change_note=str(change_note or "").strip()[:1000],
        created_at=now,
    )
    db.add(header)
    db.flush()
    db.add(ver_row)
    db.flush()
    manifest = _row_to_manifest(ver_row, film_record_id=header.film_record_id)
    return _manifest_to_dict(manifest, latest_version=header.latest_version)


def create_film_manifest_version_db(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    film_id: uuid.UUID,
    title: str | None = None,
    shot_plan: Sequence[ShotPlanItem | Mapping[str, Any]] | None = None,
    brief: Mapping[str, Any] | None = None,
    brief_hash: str | None = None,
    format_version: str | None = None,
    timeline_revision: str | None = None,
    timeline: Timeline | Mapping[str, Any] | None = None,
    timeline_job_id: uuid.UUID | None = None,
    pipeline_chain_ref: PipelineChainRef | Mapping[str, Any] | None = None,
    change_note: str = "",
) -> dict[str, Any]:
    """Write a brand-new immutable version (`latest + 1`) of a FilmManifest without mutating earlier versions."""
    header = db.execute(
        select(FilmManifestRow)
        .where(FilmManifestRow.id == film_id, FilmManifestRow.tenant_id == tenant_id)
        .with_for_update()
    ).scalar_one_or_none()
    if header is None:
        raise FilmManifestNotFoundError("film manifest not found")

    parent_row = db.execute(
        select(FilmManifestVersionRow).where(
            FilmManifestVersionRow.film_id == film_id,
            FilmManifestVersionRow.tenant_id == tenant_id,
            FilmManifestVersionRow.version == header.latest_version,
        )
    ).scalar_one_or_none()
    if parent_row is None:
        raise FilmManifestNotFoundError("film manifest version not found")

    next_title = " ".join(str(title).split()).strip() if title is not None else parent_row.title
    if not next_title or len(next_title) > 200:
        raise FilmManifestValidationError("title must be 1..200 non-empty characters")

    next_format = format_version if format_version is not None else parent_row.format_version
    if not FORMAT_VERSION_RE.fullmatch(next_format):
        raise FilmManifestValidationError("format_version must match ^[A-Za-z0-9][A-Za-z0-9._:/-]{0,63}$")

    next_job_id = timeline_job_id if timeline_job_id is not None else parent_row.timeline_job_id
    _verify_optional_links(db, tenant_id=tenant_id, timeline_job_id=next_job_id, film_record_id=None)

    if brief is not None or brief_hash is not None:
        next_brief, next_brief_hash = _resolve_brief_and_hash(brief=brief, brief_hash=brief_hash)
    else:
        next_brief = parent_row.brief
        next_brief_hash = parent_row.brief_hash

    if timeline is not None or timeline_revision is not None:
        next_tl_rev = _resolve_timeline_revision(timeline=timeline, timeline_revision=timeline_revision)
    else:
        next_tl_rev = parent_row.timeline_revision

    if pipeline_chain_ref is not None:
        next_chain = _parse_pipeline_chain_ref(pipeline_chain_ref)
    elif parent_row.pipeline_chain_ref is not None:
        next_chain = PipelineChainRef.model_validate(parent_row.pipeline_chain_ref)
    else:
        next_chain = None

    raw_shots = shot_plan if shot_plan is not None else (parent_row.shot_plan or [])
    pinned_shots, locked_assets = _resolve_and_lock_shots(db, tenant_id=tenant_id, raw_shots=raw_shots)

    next_version = header.latest_version + 1
    now = utcnow()
    manifest_hash = compute_manifest_sha256(
        tenant_id=tenant_id,
        film_id=film_id,
        version=next_version,
        parent_version=header.latest_version,
        title=next_title,
        brief_hash=next_brief_hash,
        format_version=next_format,
        timeline_revision=next_tl_rev,
        timeline_job_id=next_job_id,
        film_record_id=header.film_record_id,
        shot_plan=pinned_shots,
        asset_references=locked_assets,
        pipeline_chain_ref=next_chain,
    )

    ver_row = FilmManifestVersionRow(
        film_id=film_id,
        tenant_id=tenant_id,
        version=next_version,
        parent_version=header.latest_version,
        title=next_title,
        brief_hash=next_brief_hash,
        brief=next_brief,
        format_version=next_format,
        timeline_revision=next_tl_rev,
        timeline_job_id=next_job_id,
        shot_plan=[s.model_dump(mode="json") for s in pinned_shots],
        asset_references=[a.model_dump(mode="json") for a in locked_assets],
        pipeline_chain_ref=next_chain.model_dump(mode="json") if next_chain else None,
        manifest_sha256=manifest_hash,
        change_note=str(change_note or "").strip()[:1000],
        created_at=now,
    )
    db.add(ver_row)
    header.latest_version = next_version
    header.title = next_title
    header.timeline_job_id = next_job_id
    header.updated_at = now
    db.flush()

    manifest = _row_to_manifest(ver_row, film_record_id=header.film_record_id)
    return _manifest_to_dict(manifest, latest_version=header.latest_version)


def list_film_manifests_db(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """List this tenant's film manifests (latest immutable version for each film)."""
    headers = (
        db.execute(
            select(FilmManifestRow)
            .where(FilmManifestRow.tenant_id == tenant_id)
            .order_by(FilmManifestRow.updated_at.desc())
            .limit(limit)
        )
        .scalars()
        .all()
    )
    if not headers:
        return []
    film_ids = [h.id for h in headers]
    versions = (
        db.execute(
            select(FilmManifestVersionRow).where(
                FilmManifestVersionRow.tenant_id == tenant_id,
                FilmManifestVersionRow.film_id.in_(film_ids),
            )
        )
        .scalars()
        .all()
    )
    by_film_ver = {(v.film_id, v.version): v for v in versions}
    out: list[dict[str, Any]] = []
    for h in headers:
        ver_row = by_film_ver.get((h.id, h.latest_version))
        if ver_row is None:
            continue
        manifest = _row_to_manifest(ver_row, film_record_id=h.film_record_id)
        out.append(_manifest_to_dict(manifest, latest_version=h.latest_version))
    return out


def _load_manifest_and_header(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    film_id: uuid.UUID,
    version: int | None = None,
) -> tuple[FilmManifestRow, FilmManifest]:
    header = db.execute(
        select(FilmManifestRow).where(FilmManifestRow.id == film_id, FilmManifestRow.tenant_id == tenant_id)
    ).scalar_one_or_none()
    if header is None:
        raise FilmManifestNotFoundError("film manifest not found")
    target_version = version if version is not None else header.latest_version
    ver_row = db.execute(
        select(FilmManifestVersionRow).where(
            FilmManifestVersionRow.film_id == film_id,
            FilmManifestVersionRow.tenant_id == tenant_id,
            FilmManifestVersionRow.version == target_version,
        )
    ).scalar_one_or_none()
    if ver_row is None:
        raise FilmManifestNotFoundError("film manifest version not found")
    return header, _row_to_manifest(ver_row, film_record_id=header.film_record_id)


def get_film_manifest_db(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    film_id: uuid.UUID,
    version: int | None = None,
) -> dict[str, Any]:
    """Read one immutable FilmManifest version (latest when version is omitted; strict 404 cross-tenant)."""
    header, manifest = _load_manifest_and_header(db, tenant_id=tenant_id, film_id=film_id, version=version)
    return _manifest_to_dict(manifest, latest_version=header.latest_version)


def list_film_manifest_versions_db(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    film_id: uuid.UUID,
) -> list[dict[str, Any]]:
    """List every immutable version of one FilmManifest in ascending version order (strict 404 cross-tenant)."""
    header = db.execute(
        select(FilmManifestRow).where(FilmManifestRow.id == film_id, FilmManifestRow.tenant_id == tenant_id)
    ).scalar_one_or_none()
    if header is None:
        raise FilmManifestNotFoundError("film manifest not found")
    rows = (
        db.execute(
            select(FilmManifestVersionRow)
            .where(
                FilmManifestVersionRow.film_id == film_id,
                FilmManifestVersionRow.tenant_id == tenant_id,
            )
            .order_by(FilmManifestVersionRow.version.asc())
        )
        .scalars()
        .all()
    )
    return [
        _manifest_to_dict(
            _row_to_manifest(r, film_record_id=header.film_record_id), latest_version=header.latest_version
        )
        for r in rows
    ]


def validate_film_manifest_db(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    film_id: uuid.UUID,
    version: int | None = None,
) -> dict[str, Any]:
    """Re-verify an immutable FilmManifest version against the live tenant reference registry and hash invariants."""
    _, manifest = _load_manifest_and_header(db, tenant_id=tenant_id, film_id=film_id, version=version)
    errors: list[str] = []

    expected_manifest_hash = compute_manifest_sha256(
        tenant_id=manifest.tenant_id,
        film_id=manifest.film_id,
        version=manifest.version,
        parent_version=manifest.parent_version,
        title=manifest.title,
        brief_hash=manifest.brief_hash,
        format_version=manifest.format_version,
        timeline_revision=manifest.timeline_revision,
        timeline_job_id=manifest.timeline_job_id,
        film_record_id=manifest.film_record_id,
        shot_plan=manifest.shot_plan,
        asset_references=manifest.asset_references,
        pipeline_chain_ref=manifest.pipeline_chain_ref,
    )
    if manifest.manifest_sha256 != expected_manifest_hash:
        errors.append(
            f"manifest_sha256 mismatch (stored={manifest.manifest_sha256}, computed={expected_manifest_hash})"
        )

    needed_keys: set[tuple[uuid.UUID, int]] = {(a.reference_id, a.version) for a in manifest.asset_references}
    for shot in manifest.shot_plan:
        for field_name, _ in _SHOT_REF_FIELD_CATEGORIES:
            for cite in getattr(shot, field_name):
                needed_keys.add((cite.reference_id, cite.version))
        if shot.start_anchor is not None:
            needed_keys.add((shot.start_anchor.reference_id, shot.start_anchor.version))
        if shot.end_anchor is not None:
            needed_keys.add((shot.end_anchor.reference_id, shot.end_anchor.version))

    registry = _load_tenant_references(db, tenant_id=tenant_id, keys=needed_keys)

    for asset in manifest.asset_references:
        row = registry.get((asset.reference_id, asset.version))
        if row is None:
            errors.append(f"asset_references entry {asset.reference_id} v{asset.version} is missing from registry")
            continue
        if row.category != asset.category:
            errors.append(
                f"asset_references entry {asset.reference_id} v{asset.version} category mismatch "
                f"(manifest={asset.category!r}, registry={row.category!r})"
            )
        if row.content_sha256 != asset.sha256:
            errors.append(
                f"asset_references entry {asset.reference_id} v{asset.version} sha256 changed "
                f"(manifest={asset.sha256}, registry={row.content_sha256})"
            )

    shot_readiness: list[dict[str, Any]] = []
    for shot in manifest.shot_plan:
        shot_errors: list[str] = []
        for field_name, expected_cat in _SHOT_REF_FIELD_CATEGORIES:
            for cite in getattr(shot, field_name):
                row = registry.get((cite.reference_id, cite.version))
                if row is None:
                    shot_errors.append(f"{field_name}: missing reference {cite.reference_id} v{cite.version}")
                elif row.category != expected_cat:
                    shot_errors.append(f"{field_name}: wrong category {row.category!r} (expected {expected_cat!r})")
                elif cite.sha256 is not None and row.content_sha256 != cite.sha256:
                    shot_errors.append(f"{field_name}: reference {cite.reference_id} v{cite.version} sha256 changed")
        for anchor_label in ("start_anchor", "end_anchor"):
            anchor: AnchorFrameRef | None = getattr(shot, anchor_label)
            if anchor is None:
                continue
            row = registry.get((anchor.reference_id, anchor.version))
            if row is None:
                shot_errors.append(f"{anchor_label}: missing reference {anchor.reference_id} v{anchor.version}")
            elif row.category != "anchor_frame":
                shot_errors.append(f"{anchor_label}: wrong category {row.category!r} (expected 'anchor_frame')")
            elif anchor.sha256 is not None and row.content_sha256 != anchor.sha256:
                shot_errors.append(f"{anchor_label}: reference {anchor.reference_id} v{anchor.version} sha256 changed")

        errors.extend(f"shot {shot.shot_id!r}: {msg}" for msg in shot_errors)
        gen_ready = (not shot_errors) and (not shot.requires_anchors or shot.has_both_anchors)
        shot_readiness.append(
            {
                "shot_id": shot.shot_id,
                "mode": shot.mode,
                "has_start_anchor": shot.start_anchor is not None,
                "has_end_anchor": shot.end_anchor is not None,
                "generation_ready": gen_ready,
                "errors": shot_errors,
            }
        )

    return {
        "ok": len(errors) == 0,
        "film_id": str(manifest.film_id),
        "version": manifest.version,
        "manifest_sha256": manifest.manifest_sha256,
        "errors": errors,
        "shot_readiness": shot_readiness,
    }


def build_generation_request_contract_db(
    db: Session,
    *,
    tenant_id: uuid.UUID,
    film_id: uuid.UUID,
    shot_id: str,
    version: int | None = None,
    tier: GenerationTier = "draft",
    provider: str = "unassigned",
    model: str = "unassigned",
    width: int = LANDSCAPE_CANVAS[0],
    height: int = LANDSCAPE_CANVAS[1],
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate live reference integrity + shot anchors and return a locked `ShotGenerationRequestContract`."""
    _, manifest = _load_manifest_and_header(db, tenant_id=tenant_id, film_id=film_id, version=version)
    validation = validate_film_manifest_db(db, tenant_id=tenant_id, film_id=film_id, version=manifest.version)
    if not validation["ok"]:
        raise FilmManifestValidationError("; ".join(validation["errors"]))
    contract = build_generation_request_contract(
        manifest,
        shot_id,
        tier=tier,
        provider=provider,
        model=model,
        width=width,
        height=height,
        config=config,
    )
    return contract.model_dump(mode="json")
