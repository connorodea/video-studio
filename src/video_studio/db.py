import enum
import hashlib
import secrets
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from functools import lru_cache

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    text,
)
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from video_studio.config import get_settings

API_KEY_PREFIX = "vs_"


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    # Named constraints: Alembic cannot drop an unnamed constraint on downgrade.
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(column_0_label)s",
            "uq": "uq_%(table_name)s_%(column_0_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s",
            "pk": "pk_%(table_name)s",
        }
    )


class JobStatus(enum.StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


TERMINAL = {JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED}


class Tenant(Base):
    __tablename__ = "tenants"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(200))
    plan: Mapped[str] = mapped_column(String(32), default="free", server_default="free")
    stripe_customer_id: Mapped[str | None] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ApiKey(Base):
    __tablename__ = "api_keys"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Batch(Base):
    __tablename__ = "batches"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    template: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Experiment(Base):
    __tablename__ = "experiments"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    topic: Mapped[str] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ExperimentVariant(Base):
    __tablename__ = "experiment_variants"
    experiment_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("experiments.id", ondelete="CASCADE"), primary_key=True)
    key: Mapped[str] = mapped_column(String(1), primary_key=True)
    template: Mapped[str] = mapped_column(String(32))
    job_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"))


class ExperimentObservation(Base):
    __tablename__ = "experiment_observations"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    experiment_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("experiments.id", ondelete="CASCADE"), index=True)
    variant: Mapped[str] = mapped_column(String(1))
    impressions: Mapped[int] = mapped_column(Integer)
    views: Mapped[int] = mapped_column(Integer)
    watch_seconds: Mapped[float] = mapped_column()
    likes: Mapped[int] = mapped_column(Integer)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class UploadStatus(enum.StrEnum):
    PENDING = "pending"  # receiving chunks
    COMPLETING = "completing"  # all bytes received; the content check is running (no row lock held)
    READY = "ready"  # checked and usable as a job source
    REJECTED = "rejected"  # failed the content check; file deleted
    DELETED = "deleted"  # removed by the user or by a job purge


class Upload(Base):
    """A source video uploaded by a tenant. The file lives at ingest.source_path(); nothing user-named on disk."""

    __tablename__ = "uploads"
    __table_args__ = (Index("ix_uploads_tenant_created", "tenant_id", "created_at"),)
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"))
    filename: Mapped[str] = mapped_column(String(200))
    content_type: Mapped[str | None] = mapped_column(String(100))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    received_bytes: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    status: Mapped[UploadStatus] = mapped_column(
        Enum(UploadStatus, name="upload_status", values_callable=lambda e: [m.value for m in e]),
        default=UploadStatus.PENDING,
    )
    error: Mapped[str | None] = mapped_column(Text)
    container: Mapped[str | None] = mapped_column(String(16))
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    width: Mapped[int | None] = mapped_column(Integer)
    height: Mapped[int | None] = mapped_column(Integer)
    has_audio: Mapped[bool | None] = mapped_column(Boolean)
    sha256: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    check_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CaptionFont(Base):
    """A TTF/OTF font a tenant uploaded for its captions. The file lives at fonts.font_path(); nothing user-named on
    disk. `license_attestation` is the uploader's statement that they may use the font in videos."""

    __tablename__ = "caption_fonts"
    __table_args__ = (Index("ix_caption_fonts_tenant_created", "tenant_id", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(100))
    filename: Mapped[str] = mapped_column(String(200))
    format: Mapped[str] = mapped_column(String(8))
    family: Mapped[str] = mapped_column(String(200))
    size_bytes: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    license_attestation: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        UniqueConstraint("tenant_id", "idempotency_key", name="uq_jobs_tenant_idempotency"),
        Index("ix_jobs_tenant_created", "tenant_id", "created_at"),
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"))
    idempotency_key: Mapped[str | None] = mapped_column(String(128))
    topic: Mapped[str] = mapped_column(String(500))
    template: Mapped[str] = mapped_column(String(32), default="bold", server_default="bold")
    batch_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("batches.id", ondelete="SET NULL"), index=True)
    source_job_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("jobs.id", ondelete="SET NULL", name="fk_jobs_source_job_id")
    )
    # Set for caption jobs made from an uploaded video; `options` holds that job's CaptionOptions.
    source_upload_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("uploads.id", ondelete="SET NULL", name="fk_jobs_source_upload_id"), index=True
    )
    options: Mapped[dict | None] = mapped_column(JSON)
    status: Mapped[JobStatus] = mapped_column(
        Enum(JobStatus, name="job_status", values_callable=lambda e: [m.value for m in e]),
        default=JobStatus.QUEUED,
        index=True,
    )
    stage: Mapped[str | None] = mapped_column(String(32))
    progress: Mapped[float] = mapped_column(default=0.0, server_default="0")
    detail: Mapped[str | None] = mapped_column(String(160))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    cancel_requested: Mapped[bool] = mapped_column(default=False)
    error: Mapped[str | None] = mapped_column(Text)
    result: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Set when the user confirmed they downloaded the video and its files were deleted from the server.
    purged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The channel profile this job was made for; options["channel"] records which version (channels.job_snapshot).
    channel_profile_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("channel_profiles.id", ondelete="SET NULL", name="fk_jobs_channel_profile_id"), index=True
    )


class ChannelProfile(Base):
    """One YouTube channel a tenant runs (docs/CHANNELS.md). The editable settings live in versions."""

    __tablename__ = "channel_profiles"
    __table_args__ = (UniqueConstraint("tenant_id", "slug", name="uq_channel_profiles_tenant_slug"),)
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), index=True)
    slug: Mapped[str] = mapped_column(String(48))
    name: Mapped[str] = mapped_column(String(200))
    version: Mapped[int] = mapped_column(Integer, default=1)
    # The external channel this profile publishes to ("UC..."), and the channel the sealed credential was
    # verified against. They must match before the credential is used.
    youtube_channel_id: Mapped[str | None] = mapped_column(String(24))
    credential_sealed: Mapped[str | None] = mapped_column(Text)
    credential_channel_id: Mapped[str | None] = mapped_column(String(24))
    credential_bound_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ChannelProfileVersion(Base):
    """An immutable copy of a profile's settings. Rows are only ever added."""

    __tablename__ = "channel_profile_versions"
    profile_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("channel_profiles.id", ondelete="CASCADE"), primary_key=True
    )
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    config: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class VoiceboxConnection(Base):
    """A tenant's own Voicebox server (docs/VOICEBOX.md). One per tenant; the token is sealed by tenant_secrets."""

    __tablename__ = "voicebox_connections"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True)
    base_url: Mapped[str] = mapped_column(String(2048))
    token_sealed: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PublicationState(enum.StrEnum):
    """Lifecycle of one publication (docs/PUBLICATIONS.md)."""

    DRAFT = "draft"
    AWAITING_REVIEW = "awaiting_review"
    APPROVED = "approved"
    UPLOADING = "uploading"
    PROCESSING = "processing"
    SCHEDULED = "scheduled"
    PUBLISHED = "published"
    FAILED = "failed"
    CANCELED = "canceled"
    RECONCILIATION_REQUIRED = "reconciliation_required"


class Publication(Base):
    """The intent to put one rendered video on one channel, and everything known about that attempt.

    The partial unique index allows one live (not canceled) publication per channel and artifact checksum, so a
    duplicate request or a duplicate task delivery cannot create a second record for the same intent.
    """

    __tablename__ = "publications"
    __table_args__ = (
        Index(
            "uq_publications_live_intent",
            "channel_profile_id",
            "artifact_sha256",
            unique=True,
            postgresql_where=text("state <> 'canceled'"),
        ),
        Index("ix_publications_tenant_created", "tenant_id", "created_at"),
        Index("ix_publications_state_next", "state", "next_attempt_at"),
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"))
    channel_profile_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("channel_profiles.id", ondelete="RESTRICT", name="fk_publications_channel_profile_id")
    )
    job_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("jobs.id", ondelete="SET NULL", name="fk_publications_job_id"), index=True
    )
    state: Mapped[PublicationState] = mapped_column(
        Enum(PublicationState, name="publication_state", values_callable=lambda e: [m.value for m in e]),
        default=PublicationState.DRAFT,
    )
    artifact_path: Mapped[str] = mapped_column(String(1024))
    artifact_sha256: Mapped[str] = mapped_column(String(64))
    # Title, description, tags, privacy and disclosures as they will be sent. Every material edit bumps the version.
    meta: Mapped[dict] = mapped_column("metadata", JSON)
    metadata_version: Mapped[int] = mapped_column(Integer, default=1)
    # UTC. None means "publish when processing finishes" (privacy from the metadata); set means YouTube publishAt.
    publish_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The channel's IANA timezone when the publication was planned, for display and DST explanations.
    display_timezone: Mapped[str] = mapped_column(String(64), default="UTC")
    approved_metadata_version: Mapped[int | None] = mapped_column(Integer)
    approved_artifact_sha256: Mapped[str | None] = mapped_column(String(64))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Resumable upload session URI, sealed with tenant_secrets: it accepts bytes without OAuth.
    upload_session_sealed: Mapped[str | None] = mapped_column(Text)
    external_video_id: Mapped[str | None] = mapped_column(String(32))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    claimed_by: Mapped[str | None] = mapped_column(String(128))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
    last_error_kind: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


@lru_cache
def get_engine() -> Engine:
    return create_engine(get_settings().database_url, pool_pre_ping=True)


@lru_cache
def _sessionmaker() -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(), expire_on_commit=False)


@contextmanager
def session_scope() -> Iterator[Session]:
    session = _sessionmaker()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def get_session() -> Iterator[Session]:
    with session_scope() as s:
        yield s


def hash_key(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def create_tenant(db: Session, name: str, plan: str = "free") -> tuple[Tenant, str]:
    """Create a tenant with one API key. The raw key is returned once and never stored."""
    from video_studio.quotas import PLANS

    if plan not in PLANS:
        raise ValueError(f"unknown plan {plan!r}; choose one of {', '.join(PLANS)}")
    tenant = Tenant(name=name, plan=plan)
    db.add(tenant)
    db.flush()
    raw = API_KEY_PREFIX + secrets.token_urlsafe(32)
    db.add(ApiKey(tenant_id=tenant.id, key_hash=hash_key(raw)))
    db.flush()
    return tenant, raw
