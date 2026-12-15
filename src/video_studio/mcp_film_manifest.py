"""MCP tools for versioned FilmManifest (Film State) and locked reference assets (VS-15-009).

Every tool delegates to the real HTTP API via `Client` with the caller's API key, so tenant isolation,
immutable versioning, reference hash checks, and anchor frame validation apply identically across REST, CLI, and MCP.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import Field

ReferenceCategory = Literal["character_sheet", "location", "prop", "wardrobe", "anchor_frame"]
GenerationTier = Literal["draft", "final"]


def register(server, make_client, validate_uuid) -> None:
    @server.tool()
    def register_film_reference(
        category: Annotated[
            ReferenceCategory,
            Field(description="Reference category: character_sheet, location, prop, wardrobe, or anchor_frame."),
        ],
        name: Annotated[str, Field(min_length=1, max_length=160, description="Human-readable reference name.")],
        rights: Annotated[
            dict[str, Any],
            Field(description="Rights metadata object ({basis, record_id, license, source, author, human_checked})."),
        ],
        content_sha256: Annotated[
            str | None,
            Field(description="64-character lowercase hex SHA-256 content hash."),
        ] = None,
        content_b64: Annotated[
            str | None,
            Field(description="Optional base64-encoded reference asset bytes (hashed server-side)."),
        ] = None,
        description: Annotated[str, Field(description="Optional reference description.")] = "",
        media_type: Annotated[str, Field(description="MIME media type (e.g. image/png).")] = "application/octet-stream",
        size_bytes: Annotated[
            int | None, Field(ge=0, description="Optional byte length when passing content_sha256.")
        ] = None,
        storage_uri: Annotated[str | None, Field(description="Optional storage URI or asset pointer.")] = None,
        metadata: Annotated[dict[str, Any] | None, Field(description="Optional metadata object.")] = None,
    ) -> dict:
        """Register version 1 of a locked character sheet, location, prop, wardrobe, or anchor frame reference."""
        body: dict[str, Any] = {
            "category": category,
            "name": name,
            "rights": rights,
            "description": description,
            "media_type": media_type,
        }
        if content_sha256 is not None:
            body["content_sha256"] = content_sha256
        if content_b64 is not None:
            body["content_b64"] = content_b64
        if size_bytes is not None:
            body["size_bytes"] = size_bytes
        if storage_uri is not None:
            body["storage_uri"] = storage_uri
        if metadata is not None:
            body["metadata"] = metadata
        return make_client().register_film_reference(body)

    @server.tool()
    def list_film_references(
        category: Annotated[ReferenceCategory | None, Field(description="Optional reference category filter.")] = None,
        reference_id: Annotated[str | None, Field(description="Optional reference UUID filter.")] = None,
        latest_only: Annotated[bool, Field(description="Return latest version per reference_id when true.")] = True,
        limit: Annotated[int, Field(ge=1, le=500, description="Maximum references to return (1-500).")] = 100,
    ) -> dict:
        """List this tenant's locked film reference assets."""
        return make_client().list_film_references(
            category=category,
            reference_id=validate_uuid(reference_id, "reference_id") if reference_id is not None else None,
            latest_only=latest_only,
            limit=limit,
        )

    @server.tool()
    def get_film_reference(
        reference_id: Annotated[str, Field(description="Locked reference UUID.")],
        version: Annotated[int | None, Field(ge=1, description="Optional immutable version number.")] = None,
    ) -> dict:
        """Read one locked film reference asset version (404 cross-tenant)."""
        return make_client().get_film_reference(validate_uuid(reference_id, "reference_id"), version=version)

    @server.tool()
    def list_film_reference_versions(
        reference_id: Annotated[str, Field(description="Locked reference UUID.")],
    ) -> dict:
        """List every immutable version of one locked film reference asset (404 cross-tenant)."""
        return make_client().list_film_reference_versions(validate_uuid(reference_id, "reference_id"))

    @server.tool()
    def add_film_reference_version(
        reference_id: Annotated[str, Field(description="Existing locked reference UUID.")],
        rights: Annotated[dict[str, Any], Field(description="Rights metadata object for the new version.")],
        content_sha256: Annotated[
            str | None, Field(description="64-character lowercase hex SHA-256 content hash.")
        ] = None,
        content_b64: Annotated[str | None, Field(description="Optional base64-encoded bytes.")] = None,
        name: Annotated[str | None, Field(description="Optional updated display name.")] = None,
        description: Annotated[str | None, Field(description="Optional updated description.")] = None,
        media_type: Annotated[str | None, Field(description="Optional updated MIME type.")] = None,
        size_bytes: Annotated[int | None, Field(ge=0, description="Optional byte length.")] = None,
        storage_uri: Annotated[str | None, Field(description="Optional updated storage URI.")] = None,
        metadata: Annotated[dict[str, Any] | None, Field(description="Optional metadata object.")] = None,
    ) -> dict:
        """Append a new immutable version to a locked film reference asset without mutating earlier versions."""
        rid = validate_uuid(reference_id, "reference_id")
        body: dict[str, Any] = {"rights": rights}
        if content_sha256 is not None:
            body["content_sha256"] = content_sha256
        if content_b64 is not None:
            body["content_b64"] = content_b64
        if name is not None:
            body["name"] = name
        if description is not None:
            body["description"] = description
        if media_type is not None:
            body["media_type"] = media_type
        if size_bytes is not None:
            body["size_bytes"] = size_bytes
        if storage_uri is not None:
            body["storage_uri"] = storage_uri
        if metadata is not None:
            body["metadata"] = metadata
        return make_client().add_film_reference_version(rid, body)

    @server.tool()
    def create_film_manifest(
        title: Annotated[str, Field(min_length=1, max_length=200, description="Film title.")],
        shot_plan: Annotated[list[dict[str, Any]], Field(min_length=1, description="Ordered list of shot_plan items.")],
        brief: Annotated[dict[str, Any] | None, Field(description="Optional structured brief JSON object.")] = None,
        brief_hash: Annotated[str | None, Field(description="Optional 64-hex SHA-256 brief hash.")] = None,
        format_version: Annotated[str, Field(description="Format version string.")] = "film_manifest.v1",
        timeline_revision: Annotated[str | None, Field(description="Canonical timeline revision identifier.")] = None,
        timeline: Annotated[
            dict[str, Any] | None, Field(description="Optional canonical Timeline JSON object.")
        ] = None,
        timeline_job_id: Annotated[str | None, Field(description="Optional linked production job UUID.")] = None,
        film_record_id: Annotated[str | None, Field(description="Optional linked films table UUID.")] = None,
        pipeline_chain_ref: Annotated[
            dict[str, Any] | None, Field(description="Optional VS-14-001 pipeline chain output hashes.")
        ] = None,
        change_note: Annotated[str, Field(description="Change note for v1.")] = "initial version",
    ) -> dict:
        """Create immutable version 1 of a FilmManifest after verifying locked reference citations and anchors."""
        body: dict[str, Any] = {
            "title": title,
            "shot_plan": shot_plan,
            "format_version": format_version,
            "change_note": change_note,
        }
        if brief is not None:
            body["brief"] = brief
        if brief_hash is not None:
            body["brief_hash"] = brief_hash
        if timeline_revision is not None:
            body["timeline_revision"] = timeline_revision
        if timeline is not None:
            body["timeline"] = timeline
        if timeline_job_id is not None:
            body["timeline_job_id"] = validate_uuid(timeline_job_id, "timeline_job_id")
        if film_record_id is not None:
            body["film_record_id"] = validate_uuid(film_record_id, "film_record_id")
        if pipeline_chain_ref is not None:
            body["pipeline_chain_ref"] = pipeline_chain_ref
        return make_client().create_film_manifest(body)

    @server.tool()
    def list_film_manifests(
        limit: Annotated[int, Field(ge=1, le=500, description="Maximum film manifests to return (1-500).")] = 100,
    ) -> dict:
        """List this tenant's versioned film manifests (latest immutable version per film)."""
        return make_client().list_film_manifests(limit=limit)

    @server.tool()
    def get_film_manifest(
        film_id: Annotated[str, Field(description="Film manifest UUID.")],
        version: Annotated[int | None, Field(ge=1, description="Optional immutable version number.")] = None,
    ) -> dict:
        """Read immutable Film State for a film manifest (404 cross-tenant)."""
        return make_client().get_film_manifest(validate_uuid(film_id, "film_id"), version=version)

    @server.tool()
    def list_film_manifest_versions(
        film_id: Annotated[str, Field(description="Film manifest UUID.")],
    ) -> dict:
        """List every immutable version of one FilmManifest in ascending version order (404 cross-tenant)."""
        return make_client().list_film_manifest_versions(validate_uuid(film_id, "film_id"))

    @server.tool()
    def create_film_manifest_version(
        film_id: Annotated[str, Field(description="Film manifest UUID.")],
        title: Annotated[str | None, Field(description="Optional updated title.")] = None,
        shot_plan: Annotated[list[dict[str, Any]] | None, Field(description="Optional updated shot_plan.")] = None,
        brief: Annotated[dict[str, Any] | None, Field(description="Optional updated brief object.")] = None,
        brief_hash: Annotated[str | None, Field(description="Optional updated 64-hex brief hash.")] = None,
        format_version: Annotated[str | None, Field(description="Optional updated format version.")] = None,
        timeline_revision: Annotated[str | None, Field(description="Optional updated timeline revision.")] = None,
        timeline: Annotated[
            dict[str, Any] | None, Field(description="Optional updated canonical Timeline JSON.")
        ] = None,
        timeline_job_id: Annotated[str | None, Field(description="Optional linked production job UUID.")] = None,
        pipeline_chain_ref: Annotated[dict[str, Any] | None, Field(description="Optional VS-14-001 chain ref.")] = None,
        change_note: Annotated[str, Field(description="Reason for creating this new immutable version.")] = "",
    ) -> dict:
        """Write a new immutable FilmManifest version without mutating any earlier version."""
        fid = validate_uuid(film_id, "film_id")
        body: dict[str, Any] = {"change_note": change_note}
        if title is not None:
            body["title"] = title
        if shot_plan is not None:
            body["shot_plan"] = shot_plan
        if brief is not None:
            body["brief"] = brief
        if brief_hash is not None:
            body["brief_hash"] = brief_hash
        if format_version is not None:
            body["format_version"] = format_version
        if timeline_revision is not None:
            body["timeline_revision"] = timeline_revision
        if timeline is not None:
            body["timeline"] = timeline
        if timeline_job_id is not None:
            body["timeline_job_id"] = validate_uuid(timeline_job_id, "timeline_job_id")
        if pipeline_chain_ref is not None:
            body["pipeline_chain_ref"] = pipeline_chain_ref
        return make_client().create_film_manifest_version(fid, body)

    @server.tool()
    def validate_film_manifest(
        film_id: Annotated[str, Field(description="Film manifest UUID.")],
        version: Annotated[int | None, Field(ge=1, description="Optional immutable version number.")] = None,
    ) -> dict:
        """Re-verify an immutable FilmManifest version against locked references and anchor frames."""
        return make_client().validate_film_manifest(validate_uuid(film_id, "film_id"), version=version)

    @server.tool()
    def validate_film_generation_request(
        film_id: Annotated[str, Field(description="Film manifest UUID.")],
        shot_id: Annotated[str, Field(description="Shot ID from shot_plan.")],
        version: Annotated[int | None, Field(ge=1, description="Optional immutable version number.")] = None,
        tier: Annotated[GenerationTier, Field(description="Generation tier: draft or final.")] = "draft",
        provider: Annotated[str, Field(description="Provider adapter name.")] = "unassigned",
        model: Annotated[str, Field(description="Model identifier.")] = "unassigned",
        width: Annotated[int, Field(ge=240, le=4096, description="Even pixel width.")] = 1920,
        height: Annotated[int, Field(ge=240, le=4096, description="Even pixel height.")] = 1080,
        config: Annotated[dict[str, Any] | None, Field(description="Optional provider config object.")] = None,
    ) -> dict:
        """Validate and build a ShotGenerationRequestContract (rejects generative shots without both anchors)."""
        fid = validate_uuid(film_id, "film_id")
        body: dict[str, Any] = {
            "shot_id": shot_id,
            "tier": tier,
            "provider": provider,
            "model": model,
            "width": width,
            "height": height,
        }
        if version is not None:
            body["version"] = version
        if config is not None:
            body["config"] = config
        return make_client().validate_film_generation_request(fid, body)
