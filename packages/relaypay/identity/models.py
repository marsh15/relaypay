import uuid
from datetime import datetime
from typing import Literal

from sqlalchemy import (
    ARRAY,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from relaypay.database import Base
from relaypay.model_mixins import CreatedAtMixin, UpdatedAtMixin, UUIDPrimaryKeyMixin


class Organisation(UUIDPrimaryKeyMixin, UpdatedAtMixin, Base):
    __tablename__ = "organisations"
    __table_args__ = (
        UniqueConstraint("id", "public_id"),
        CheckConstraint("status IN ('ACTIVE', 'DISABLED')"),
    )

    public_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[Literal["ACTIVE", "DISABLED"]] = mapped_column(
        String(16), nullable=False, default="ACTIVE"
    )


class Environment(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "environments"
    __table_args__ = (
        UniqueConstraint("organisation_id", "id"),
        UniqueConstraint("organisation_id", "environment_type"),
        CheckConstraint("environment_type IN ('TEST', 'LIVE_LIKE')"),
        CheckConstraint("status IN ('ACTIVE', 'DISABLED')"),
    )

    public_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    organisation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organisations.id"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    environment_type: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[Literal["ACTIVE", "DISABLED"]] = mapped_column(
        String(16), nullable=False, default="ACTIVE"
    )
    organisation: Mapped[Organisation] = relationship()


class User(UUIDPrimaryKeyMixin, UpdatedAtMixin, Base):
    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("email_normalized"),
        CheckConstraint("platform_role IN ('PLATFORM_ADMIN', 'STANDARD')"),
        CheckConstraint("status IN ('ACTIVE', 'DISABLED')"),
    )

    email_normalized: Mapped[str] = mapped_column(String(320), nullable=False)
    display_name: Mapped[str] = mapped_column(String(128), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(512), nullable=False)
    platform_role: Mapped[str] = mapped_column(String(24), nullable=False, default="STANDARD")
    status: Mapped[Literal["ACTIVE", "DISABLED"]] = mapped_column(
        String(16), nullable=False, default="ACTIVE"
    )


class OrganisationMembership(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "organisation_memberships"
    __table_args__ = (
        UniqueConstraint("organisation_id", "user_id"),
        CheckConstraint(
            "role IN ('ORGANISATION_ADMIN', 'DEVELOPER', 'VIEWER', "
            "'OPERATIONS_ANALYST', 'APPROVER')"
        ),
        CheckConstraint("status IN ('ACTIVE', 'DISABLED')"),
    )

    organisation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organisations.id"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    role: Mapped[str] = mapped_column(String(24), nullable=False)
    status: Mapped[Literal["ACTIVE", "DISABLED"]] = mapped_column(
        String(16), nullable=False, default="ACTIVE"
    )


class SessionRecord(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "sessions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organisation_id", "user_id"],
            ["organisation_memberships.organisation_id", "organisation_memberships.user_id"],
        ),
        Index(
            "ix_sessions_active_expiry", "expires_at", postgresql_where=text("revoked_at IS NULL")
        ),
    )

    organisation_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    token_digest: Mapped[bytes] = mapped_column(LargeBinary, unique=True, nullable=False)
    csrf_digest: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class APIKey(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "api_keys"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organisation_id", "environment_id"],
            ["environments.organisation_id", "environments.id"],
        ),
        UniqueConstraint("organisation_id", "environment_id", "id"),
        CheckConstraint("status IN ('ACTIVE', 'REVOKED')"),
        CheckConstraint("rate_limit_rps IS NULL OR rate_limit_rps > 0"),
        CheckConstraint("rate_limit_burst IS NULL OR rate_limit_burst > 0"),
        Index("ix_api_keys_environment_status", "organisation_id", "environment_id", "status"),
    )

    public_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    organisation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organisations.id"), nullable=False
    )
    environment_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    scopes: Mapped[list[str]] = mapped_column(ARRAY(String(64)), nullable=False)
    status: Mapped[Literal["ACTIVE", "REVOKED"]] = mapped_column(
        String(16), nullable=False, default="ACTIVE"
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # NULL means the deployment default (API_RATE_LIMIT_RPS / API_RATE_LIMIT_BURST).
    rate_limit_rps: Mapped[int | None] = mapped_column()
    rate_limit_burst: Mapped[int | None] = mapped_column()


class ApiRateLimitState(Base):
    """GCRA theoretical arrival time per limiter key. UNLOGGED: a crash resets everyone's budget."""

    __tablename__ = "api_rate_limit_state"
    __table_args__ = {"prefixes": ["UNLOGGED"]}  # noqa: RUF012

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    tat: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class APIKeyVersion(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "api_key_versions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organisation_id", "environment_id", "api_key_id"],
            ["api_keys.organisation_id", "api_keys.environment_id", "api_keys.id"],
        ),
        UniqueConstraint("api_key_id", "version"),
        CheckConstraint("version > 0"),
        CheckConstraint("status IN ('PENDING', 'ACTIVE', 'REVOKED')"),
        Index(
            "uq_api_key_versions_one_active",
            "api_key_id",
            unique=True,
            postgresql_where=text("status = 'ACTIVE'"),
        ),
    )

    organisation_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    environment_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    api_key_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    public_prefix: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    secret_digest: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    status: Mapped[Literal["PENDING", "ACTIVE", "REVOKED"]] = mapped_column(
        String(16), nullable=False
    )
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AuditRecord(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "audit_records"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organisation_id", "environment_id"],
            ["environments.organisation_id", "environments.id"],
        ),
        CheckConstraint("actor_type IN ('USER', 'API_KEY', 'SYSTEM', 'COMMAND')"),
        Index("ix_audit_records_scope_created", "organisation_id", "environment_id", "created_at"),
        # Unlike the one above, this also orders entries that belong to no environment.
        Index("ix_audit_records_created_scope", "created_at", "organisation_id", "environment_id"),
    )

    public_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    organisation_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    environment_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    actor_type: Mapped[str] = mapped_column(String(16), nullable=False)
    actor_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    target_type: Mapped[str] = mapped_column(String(64), nullable=False)
    target_id: Mapped[str] = mapped_column(String(128), nullable=False)
    details: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False, default=dict)


class AdminCommandAnswer(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """What an administrator's command answered, returned again to every repeat of its key."""

    __tablename__ = "admin_command_answers"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organisation_id", "environment_id"],
            ["environments.organisation_id", "environments.id"],
        ),
        UniqueConstraint("organisation_id", "environment_id", "key_digest"),
        CheckConstraint("octet_length(key_digest) = 32"),
        CheckConstraint("octet_length(fingerprint_sha256) = 32"),
    )

    organisation_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    environment_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    key_digest: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    fingerprint_sha256: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    response_bytes: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
