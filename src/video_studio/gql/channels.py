"""Channels slice: channel profiles and publications through the REST handlers."""

import uuid
from datetime import datetime
from typing import Any

import strawberry
from graphql import GraphQLError
from pydantic import BaseModel, ValidationError
from strawberry.scalars import JSON

from video_studio import channel_api, publication_api
from video_studio.db import PublicationState
from video_studio.gql.context import Info, rest


def _body[M: BaseModel](model: type[M], **fields: Any) -> M:
    """Build a REST request body; fields left UNSET stay out of it, as if a JSON key were absent."""
    try:
        return model(**{k: v for k, v in fields.items() if v is not strawberry.UNSET})
    except ValidationError as exc:
        raise GraphQLError(str(exc), extensions={"code": "INVALID", "status": 422}) from exc


@strawberry.type
class Channel:
    id: uuid.UUID
    slug: str
    name: str
    version: int
    youtube_channel_id: str | None
    credential: JSON
    config: JSON
    created_at: datetime
    updated_at: datetime

    @classmethod
    def of(cls, out: channel_api.ChannelOut) -> "Channel":
        return cls(**out.model_dump())


@strawberry.type
class ChannelVersion:
    version: int
    config: JSON
    created_at: datetime


@strawberry.type
class Publication:
    id: uuid.UUID
    channel_id: uuid.UUID
    job_id: uuid.UUID | None
    state: str
    metadata: JSON
    metadata_version: int
    artifact_sha256: str
    approved_metadata_version: int | None
    approved_at: datetime | None
    publish_at: datetime | None
    publish_at_local: str | None
    display_timezone: str
    external_video_id: str | None
    has_upload_session: bool
    attempts: int
    next_attempt_at: datetime | None
    last_error: str | None
    last_error_kind: str | None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def of(cls, out: publication_api.PublicationOut) -> "Publication":
        data = out.model_dump()
        data["state"] = out.state.value
        return cls(**data)


@strawberry.type
class ChannelQuery:
    @strawberry.field
    def channels(self, info: Info) -> list[Channel]:
        return [Channel.of(o) for o in rest(channel_api.list_channels, info.context.tenant_id, info.context.db)]

    @strawberry.field
    def channel(self, info: Info, id: uuid.UUID) -> Channel:
        return Channel.of(rest(channel_api.get_channel, id, info.context.tenant_id, info.context.db))

    @strawberry.field
    def channel_version(self, info: Info, id: uuid.UUID, version: int) -> ChannelVersion:
        row = rest(channel_api.get_channel_version, id, version, info.context.tenant_id, info.context.db)
        return ChannelVersion(**row)

    @strawberry.field
    def publications(
        self, info: Info, channel_id: uuid.UUID | None = None, state: str | None = None, limit: int = 100
    ) -> list[Publication]:
        if not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500")
        try:
            wanted = PublicationState(state) if state is not None else None
        except ValueError as exc:
            raise ValueError(f"unknown publication state {state!r}") from exc
        outs = rest(
            publication_api.list_publications,
            info.context.tenant_id,
            info.context.db,
            channel_id=channel_id,
            state=wanted,
            limit=limit,
        )
        return [Publication.of(o) for o in outs]

    @strawberry.field
    def publication(self, info: Info, id: uuid.UUID) -> Publication:
        return Publication.of(rest(publication_api.get_publication, id, info.context.tenant_id, info.context.db))


@strawberry.type
class ChannelMutation:
    @strawberry.mutation
    def create_channel(
        self,
        info: Info,
        slug: str,
        name: str,
        youtube_channel_id: str | None = strawberry.UNSET,
        config: JSON | None = strawberry.UNSET,
    ) -> Channel:
        body = _body(
            channel_api.ChannelCreate, slug=slug, name=name, youtube_channel_id=youtube_channel_id, config=config
        )
        return Channel.of(rest(channel_api.create_channel, body, info.context.tenant_id, info.context.db))

    @strawberry.mutation
    def update_channel(
        self,
        info: Info,
        id: uuid.UUID,
        name: str | None = strawberry.UNSET,
        youtube_channel_id: str | None = strawberry.UNSET,
        config: JSON | None = strawberry.UNSET,
    ) -> Channel:
        body = _body(channel_api.ChannelPatch, name=name, youtube_channel_id=youtube_channel_id, config=config)
        return Channel.of(rest(channel_api.patch_channel, id, body, info.context.tenant_id, info.context.db))

    @strawberry.mutation
    def submit_publication(self, info: Info, id: uuid.UUID) -> Publication:
        out = rest(publication_api.submit_publication, id, info.context.tenant_id, info.context.db)
        return Publication.of(out)

    @strawberry.mutation
    def approve_publication(
        self, info: Info, id: uuid.UUID, metadata_version: int, artifact_sha256: str
    ) -> Publication:
        body = _body(publication_api.Approval, metadata_version=metadata_version, artifact_sha256=artifact_sha256)
        out = rest(publication_api.approve_publication, id, body, info.context.tenant_id, info.context.db)
        return Publication.of(out)

    @strawberry.mutation
    def schedule_publication(self, info: Info, id: uuid.UUID, publish_at: datetime | None) -> Publication:
        """Set publish_at, or clear it with null (REST PATCH with only publish_at)."""
        body = _body(publication_api.PublicationPatch, publish_at=publish_at)
        out = rest(publication_api.patch_publication, id, body, info.context.tenant_id, info.context.db)
        return Publication.of(out)


QUERY = ChannelQuery
MUTATION = ChannelMutation
