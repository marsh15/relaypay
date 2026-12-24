import uuid
from datetime import datetime
from typing import Literal

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from relaypay.database import Base
from relaypay.fees import models as _fee_models  # noqa: F401  # registers captures' FK target
from relaypay.model_mixins import CreatedAtMixin, UpdatedAtMixin, UUIDPrimaryKeyMixin


class Customer(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "customers"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organisation_id", "environment_id"],
            ["environments.organisation_id", "environments.id"],
        ),
        UniqueConstraint("organisation_id", "environment_id", "id"),
        UniqueConstraint("organisation_id", "environment_id", "merchant_customer_reference"),
        UniqueConstraint("organisation_id", "id"),
    )

    public_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    organisation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organisations.id"), nullable=False
    )
    environment_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    merchant_customer_reference: Mapped[str] = mapped_column(String(128), nullable=False)
    display_name: Mapped[str | None] = mapped_column(String(128))


class PaymentIntent(UUIDPrimaryKeyMixin, UpdatedAtMixin, Base):
    __tablename__ = "payment_intents"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organisation_id", "environment_id"],
            ["environments.organisation_id", "environments.id"],
        ),
        ForeignKeyConstraint(
            ["organisation_id", "customer_id"], ["customers.organisation_id", "customers.id"]
        ),
        ForeignKeyConstraint(
            ["organisation_id", "environment_id", "customer_id"],
            ["customers.organisation_id", "customers.environment_id", "customers.id"],
        ),
        ForeignKeyConstraint(
            ["organisation_id", "environment_id", "merchant_account_id"],
            [
                "merchant_accounts.organisation_id",
                "merchant_accounts.environment_id",
                "merchant_accounts.id",
            ],
        ),
        UniqueConstraint("organisation_id", "environment_id", "id"),
        UniqueConstraint("organisation_id", "environment_id", "merchant_reference"),
        UniqueConstraint("organisation_id", "id"),
        CheckConstraint("amount > 0"),
        CheckConstraint("currency = 'INR'"),
        CheckConstraint(
            "status IN ('created', 'requires_action', 'authorised', 'captured', "
            "'partially_refunded', 'refunded', 'failed', 'expired', 'cancelled')",
            name="payment_intents_status_check",
        ),
        Index("ix_payment_intents_organisation_created", "organisation_id", "created_at"),
        Index(
            "ix_payment_intents_scope_status_created_id",
            "organisation_id",
            "environment_id",
            "status",
            text("created_at DESC"),
            "id",
        ),
        Index(
            "ix_payment_intents_scope_created_id",
            "organisation_id",
            "environment_id",
            "created_at",
            "id",
        ),
    )

    public_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    organisation_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    environment_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    customer_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    merchant_account_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    merchant_reference: Mapped[str] = mapped_column(String(128), nullable=False)
    amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="INR")
    # Written only by payments.transitions.transition(); a trigger enforces the transition table.
    # The Python-side default keeps hand-built rows (tests, fixtures) valid; service code sets it
    # through transitions.record_creation(), which also writes the initial history row.
    status: Mapped[
        Literal[
            "created",
            "requires_action",
            "authorised",
            "captured",
            "partially_refunded",
            "refunded",
            "failed",
            "expired",
            "cancelled",
        ]
    ] = mapped_column(String(24), nullable=False, default="created")
    status_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )


class PaymentStatusHistory(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """Immutable record of every payment status change (trigger from migration 0001)."""

    __tablename__ = "payment_status_history"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organisation_id", "environment_id", "payment_intent_id"],
            [
                "payment_intents.organisation_id",
                "payment_intents.environment_id",
                "payment_intents.id",
            ],
        ),
        UniqueConstraint("payment_intent_id", "status_version"),
        CheckConstraint("status_version >= 0"),
        CheckConstraint(
            "to_status IN ('created', 'requires_action', 'authorised', 'captured', "
            "'partially_refunded', 'refunded', 'failed', 'expired', 'cancelled')",
            name="payment_status_history_to_status_check",
        ),
        CheckConstraint(
            "from_status IS NULL OR from_status IN ('created', 'requires_action', 'authorised', "
            "'captured', 'partially_refunded', 'refunded', 'failed', 'expired', 'cancelled')",
            name="payment_status_history_from_status_check",
        ),
    )

    organisation_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    environment_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    payment_intent_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    from_status: Mapped[str | None] = mapped_column(String(24))
    to_status: Mapped[
        Literal[
            "created",
            "requires_action",
            "authorised",
            "captured",
            "partially_refunded",
            "refunded",
            "failed",
            "expired",
            "cancelled",
        ]
    ] = mapped_column(String(24), nullable=False)
    reason: Mapped[str] = mapped_column(String(64), nullable=False)
    actor: Mapped[str] = mapped_column(String(64), nullable=False)
    status_version: Mapped[int] = mapped_column(Integer, nullable=False)


class Authorization(UUIDPrimaryKeyMixin, UpdatedAtMixin, Base):
    __tablename__ = "authorizations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organisation_id", "environment_id"],
            ["environments.organisation_id", "environments.id"],
        ),
        ForeignKeyConstraint(
            ["organisation_id", "payment_intent_id"],
            ["payment_intents.organisation_id", "payment_intents.id"],
        ),
        ForeignKeyConstraint(
            ["organisation_id", "environment_id", "payment_intent_id"],
            [
                "payment_intents.organisation_id",
                "payment_intents.environment_id",
                "payment_intents.id",
            ],
        ),
        ForeignKeyConstraint(
            ["organisation_id", "provider_operation_id"],
            ["provider_operations.organisation_id", "provider_operations.id"],
            deferrable=True,
            initially="DEFERRED",
        ),
        ForeignKeyConstraint(
            ["organisation_id", "environment_id", "provider_operation_id"],
            [
                "provider_operations.organisation_id",
                "provider_operations.environment_id",
                "provider_operations.id",
            ],
            deferrable=True,
            initially="DEFERRED",
        ),
        UniqueConstraint("organisation_id", "environment_id", "id"),
        UniqueConstraint("organisation_id", "id"),
        UniqueConstraint("organisation_id", "payment_intent_id"),
        UniqueConstraint("provider_operation_id"),
        CheckConstraint("amount > 0"),
        CheckConstraint("currency = 'INR'"),
        CheckConstraint("status IN ('PROCESSING', 'SUCCEEDED', 'FAILED', 'REQUIRES_REVIEW')"),
        CheckConstraint(
            "(status = 'SUCCEEDED' AND authorized_at IS NOT NULL AND failure_code IS NULL) OR "
            "(status = 'FAILED' AND authorized_at IS NULL AND failure_code IS NOT NULL) OR "
            "(status IN ('PROCESSING', 'REQUIRES_REVIEW') AND authorized_at IS NULL)"
        ),
        CheckConstraint(
            "next_action IS NULL OR status IN ('PROCESSING', 'REQUIRES_REVIEW')",
            name="authorizations_next_action_check",
        ),
        CheckConstraint("hold_seconds > 0", name="authorizations_hold_seconds_check"),
        CheckConstraint(
            "(status = 'SUCCEEDED') = (expires_at IS NOT NULL)", name="authorizations_expiry_check"
        ),
        Index(
            "ix_authorizations_expiry", "expires_at", postgresql_where=text("status = 'SUCCEEDED'")
        ),
    )

    public_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    organisation_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    environment_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    payment_intent_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    provider_operation_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="INR")
    status: Mapped[Literal["PROCESSING", "SUCCEEDED", "FAILED", "REQUIRES_REVIEW"]] = mapped_column(
        String(24), nullable=False, default="PROCESSING"
    )
    failure_code: Mapped[str | None] = mapped_column(String(64))
    authorized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    hold_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=604_800)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # What the customer is being asked to do (UPI collect); cleared when the authorization settles.
    next_action: Mapped[dict[str, object] | None] = mapped_column(JSONB(none_as_null=True))


class Capture(UUIDPrimaryKeyMixin, UpdatedAtMixin, Base):
    __tablename__ = "captures"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organisation_id", "environment_id"],
            ["environments.organisation_id", "environments.id"],
        ),
        ForeignKeyConstraint(
            ["organisation_id", "payment_intent_id"],
            ["payment_intents.organisation_id", "payment_intents.id"],
        ),
        ForeignKeyConstraint(
            ["organisation_id", "environment_id", "payment_intent_id"],
            [
                "payment_intents.organisation_id",
                "payment_intents.environment_id",
                "payment_intents.id",
            ],
        ),
        ForeignKeyConstraint(
            ["organisation_id", "authorization_id"],
            ["authorizations.organisation_id", "authorizations.id"],
        ),
        ForeignKeyConstraint(
            ["organisation_id", "environment_id", "authorization_id"],
            [
                "authorizations.organisation_id",
                "authorizations.environment_id",
                "authorizations.id",
            ],
        ),
        ForeignKeyConstraint(
            ["organisation_id", "provider_operation_id"],
            ["provider_operations.organisation_id", "provider_operations.id"],
            deferrable=True,
            initially="DEFERRED",
        ),
        ForeignKeyConstraint(
            ["organisation_id", "environment_id", "provider_operation_id"],
            [
                "provider_operations.organisation_id",
                "provider_operations.environment_id",
                "provider_operations.id",
            ],
            deferrable=True,
            initially="DEFERRED",
        ),
        ForeignKeyConstraint(
            ["organisation_id", "journal_id"], ["journals.organisation_id", "journals.id"]
        ),
        ForeignKeyConstraint(
            ["organisation_id", "environment_id", "journal_id"],
            ["journals.organisation_id", "journals.environment_id", "journals.id"],
        ),
        ForeignKeyConstraint(
            ["organisation_id", "environment_id", "fee_schedule_version_id"],
            [
                "fee_schedule_versions.organisation_id",
                "fee_schedule_versions.environment_id",
                "fee_schedule_versions.id",
            ],
            name="captures_fee_schedule_version_fkey",
        ),
        UniqueConstraint("organisation_id", "environment_id", "id"),
        UniqueConstraint("organisation_id", "id"),
        UniqueConstraint("organisation_id", "payment_intent_id"),
        UniqueConstraint("provider_operation_id"),
        UniqueConstraint("journal_id"),
        CheckConstraint("amount > 0"),
        CheckConstraint("currency = 'INR'"),
        CheckConstraint("status IN ('PROCESSING', 'SUCCEEDED', 'FAILED', 'REQUIRES_REVIEW')"),
        CheckConstraint(
            "(status = 'SUCCEEDED' AND captured_at IS NOT NULL AND journal_id IS NOT NULL "
            "AND failure_code IS NULL) OR "
            "(status = 'FAILED' AND captured_at IS NULL AND journal_id IS NULL "
            "AND failure_code IS NOT NULL) OR "
            "(status IN ('PROCESSING', 'REQUIRES_REVIEW') AND captured_at IS NULL "
            "AND journal_id IS NULL)"
        ),
        CheckConstraint(
            "fee_amount >= 0 AND gst_amount >= 0 AND fee_amount + gst_amount <= amount",
            name="captures_fee_split_check",
        ),
        CheckConstraint(
            "fee_schedule_version_id IS NOT NULL OR (fee_amount = 0 AND gst_amount = 0)",
            name="captures_fee_schedule_check",
        ),
    )

    public_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    organisation_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    environment_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    payment_intent_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    authorization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    provider_operation_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    journal_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="INR")
    status: Mapped[Literal["PROCESSING", "SUCCEEDED", "FAILED", "REQUIRES_REVIEW"]] = mapped_column(
        String(24), nullable=False, default="PROCESSING"
    )
    failure_code: Mapped[str | None] = mapped_column(String(64))
    captured_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    fee_amount: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    gst_amount: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    fee_schedule_version_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)

    @property
    def net_amount(self) -> int:
        """What the merchant is owed for this capture: gross minus platform fee and GST."""
        return self.amount - self.fee_amount - self.gst_amount


class Void(UUIDPrimaryKeyMixin, UpdatedAtMixin, Base):
    """Release of an authorization hold at the provider; never posts to the ledger."""

    __tablename__ = "voids"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organisation_id", "environment_id"],
            ["environments.organisation_id", "environments.id"],
        ),
        ForeignKeyConstraint(
            ["organisation_id", "environment_id", "payment_intent_id"],
            [
                "payment_intents.organisation_id",
                "payment_intents.environment_id",
                "payment_intents.id",
            ],
        ),
        ForeignKeyConstraint(
            ["organisation_id", "environment_id", "authorization_id"],
            [
                "authorizations.organisation_id",
                "authorizations.environment_id",
                "authorizations.id",
            ],
        ),
        ForeignKeyConstraint(
            ["organisation_id", "environment_id", "provider_operation_id"],
            [
                "provider_operations.organisation_id",
                "provider_operations.environment_id",
                "provider_operations.id",
            ],
            deferrable=True,
            initially="DEFERRED",
        ),
        UniqueConstraint("organisation_id", "environment_id", "id"),
        UniqueConstraint("organisation_id", "payment_intent_id"),
        UniqueConstraint("provider_operation_id"),
        CheckConstraint("amount > 0", name="voids_amount_check"),
        CheckConstraint("currency = 'INR'", name="voids_currency_check"),
        CheckConstraint(
            "status IN ('PROCESSING', 'SUCCEEDED', 'FAILED', 'REQUIRES_REVIEW')",
            name="voids_status_check",
        ),
        CheckConstraint(
            "(status = 'SUCCEEDED' AND voided_at IS NOT NULL AND failure_code IS NULL) OR "
            "(status = 'FAILED' AND voided_at IS NULL AND failure_code IS NOT NULL) OR "
            "(status IN ('PROCESSING', 'REQUIRES_REVIEW') AND voided_at IS NULL)",
            name="voids_status_fields_check",
        ),
    )

    public_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    organisation_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    environment_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    payment_intent_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    authorization_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    provider_operation_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="INR")
    status: Mapped[Literal["PROCESSING", "SUCCEEDED", "FAILED", "REQUIRES_REVIEW"]] = mapped_column(
        String(24), nullable=False, default="PROCESSING"
    )
    failure_code: Mapped[str | None] = mapped_column(String(64))
    voided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Refund(UUIDPrimaryKeyMixin, UpdatedAtMixin, Base):
    __tablename__ = "refunds"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organisation_id", "environment_id"],
            ["environments.organisation_id", "environments.id"],
        ),
        ForeignKeyConstraint(
            ["organisation_id", "payment_intent_id"],
            ["payment_intents.organisation_id", "payment_intents.id"],
        ),
        ForeignKeyConstraint(
            ["organisation_id", "environment_id", "payment_intent_id"],
            [
                "payment_intents.organisation_id",
                "payment_intents.environment_id",
                "payment_intents.id",
            ],
        ),
        ForeignKeyConstraint(
            ["organisation_id", "capture_id"], ["captures.organisation_id", "captures.id"]
        ),
        ForeignKeyConstraint(
            ["organisation_id", "environment_id", "capture_id"],
            ["captures.organisation_id", "captures.environment_id", "captures.id"],
        ),
        ForeignKeyConstraint(
            ["organisation_id", "provider_operation_id"],
            ["provider_operations.organisation_id", "provider_operations.id"],
            deferrable=True,
            initially="DEFERRED",
        ),
        ForeignKeyConstraint(
            ["organisation_id", "environment_id", "provider_operation_id"],
            [
                "provider_operations.organisation_id",
                "provider_operations.environment_id",
                "provider_operations.id",
            ],
            deferrable=True,
            initially="DEFERRED",
        ),
        ForeignKeyConstraint(
            ["organisation_id", "journal_id"], ["journals.organisation_id", "journals.id"]
        ),
        ForeignKeyConstraint(
            ["organisation_id", "environment_id", "journal_id"],
            ["journals.organisation_id", "journals.environment_id", "journals.id"],
        ),
        UniqueConstraint("organisation_id", "environment_id", "id"),
        UniqueConstraint("organisation_id", "id"),
        UniqueConstraint("provider_operation_id"),
        UniqueConstraint("journal_id"),
        CheckConstraint("amount > 0"),
        CheckConstraint("currency = 'INR'"),
        CheckConstraint("status IN ('PROCESSING', 'SUCCEEDED', 'FAILED', 'REQUIRES_REVIEW')"),
        CheckConstraint(
            "(status = 'SUCCEEDED' AND refunded_at IS NOT NULL AND journal_id IS NOT NULL "
            "AND failure_code IS NULL) OR "
            "(status = 'FAILED' AND refunded_at IS NULL AND journal_id IS NULL "
            "AND failure_code IS NOT NULL) OR "
            "(status IN ('PROCESSING', 'REQUIRES_REVIEW') AND refunded_at IS NULL "
            "AND journal_id IS NULL)"
        ),
        Index(
            "uq_refunds_merchant_reference",
            "organisation_id",
            "environment_id",
            "merchant_refund_reference",
            unique=True,
            postgresql_where=text("merchant_refund_reference IS NOT NULL"),
        ),
        Index("ix_refunds_payment_status", "organisation_id", "payment_intent_id", "status"),
    )

    public_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    organisation_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    environment_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    payment_intent_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    capture_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    provider_operation_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    journal_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    merchant_refund_reference: Mapped[str | None] = mapped_column(String(128))
    amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="INR")
    status: Mapped[Literal["PROCESSING", "SUCCEEDED", "FAILED", "REQUIRES_REVIEW"]] = mapped_column(
        String(24), nullable=False, default="PROCESSING"
    )
    failure_code: Mapped[str | None] = mapped_column(String(64))
    refunded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
