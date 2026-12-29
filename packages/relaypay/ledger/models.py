import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from relaypay.database import Base
from relaypay.model_mixins import CreatedAtMixin, UUIDPrimaryKeyMixin


class LedgerAccount(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "ledger_accounts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organisation_id", "environment_id"],
            ["environments.organisation_id", "environments.id"],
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
        UniqueConstraint("organisation_id", "id"),
        CheckConstraint("account_type IN ('ASSET', 'LIABILITY', 'INCOME')"),
        CheckConstraint("currency = 'INR'"),
        Index(
            "uq_ledger_accounts_global_code",
            "organisation_id",
            "environment_id",
            "code",
            "currency",
            unique=True,
            postgresql_where=text("merchant_account_id IS NULL"),
        ),
        Index(
            "uq_ledger_accounts_merchant_code",
            "organisation_id",
            "environment_id",
            "merchant_account_id",
            "code",
            "currency",
            unique=True,
            postgresql_where=text("merchant_account_id IS NOT NULL"),
        ),
    )

    organisation_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    environment_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    merchant_account_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    code: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    account_type: Mapped[str] = mapped_column(String(16), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="INR")


class Journal(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "journals"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organisation_id", "environment_id"],
            ["environments.organisation_id", "environments.id"],
        ),
        ForeignKeyConstraint(
            ["organisation_id", "environment_id", "merchant_account_id"],
            [
                "merchant_accounts.organisation_id",
                "merchant_accounts.environment_id",
                "merchant_accounts.id",
            ],
        ),
        ForeignKeyConstraint(
            ["organisation_id", "provider_operation_id"],
            ["provider_operations.organisation_id", "provider_operations.id"],
        ),
        ForeignKeyConstraint(
            ["organisation_id", "environment_id", "provider_operation_id"],
            [
                "provider_operations.organisation_id",
                "provider_operations.environment_id",
                "provider_operations.id",
            ],
        ),
        UniqueConstraint("organisation_id", "environment_id", "id"),
        UniqueConstraint("organisation_id", "id"),
        UniqueConstraint("provider_operation_id"),
        UniqueConstraint("organisation_id", "environment_id", "journal_type", "reference_id"),
        # created_at leads so this never competes with the foreign-key lookups; see migration 0033.
        Index("ix_journals_created_scope", "created_at", "organisation_id", "environment_id"),
        CheckConstraint(
            "journal_type IN "
            "('CAPTURE', 'REFUND', 'COMPENSATION', 'OPENING', 'SETTLEMENT', 'PAYOUT')"
        ),
        CheckConstraint("currency = 'INR'"),
    )

    public_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    organisation_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    environment_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    merchant_account_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    provider_operation_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    journal_type: Mapped[str] = mapped_column(String(16), nullable=False)
    reference_type: Mapped[str] = mapped_column(String(32), nullable=False)
    reference_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="INR")
    posted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class Posting(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    __tablename__ = "postings"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organisation_id", "environment_id"],
            ["environments.organisation_id", "environments.id"],
        ),
        ForeignKeyConstraint(
            ["organisation_id", "journal_id"], ["journals.organisation_id", "journals.id"]
        ),
        ForeignKeyConstraint(
            ["organisation_id", "environment_id", "journal_id"],
            ["journals.organisation_id", "journals.environment_id", "journals.id"],
        ),
        ForeignKeyConstraint(
            ["organisation_id", "account_id"],
            ["ledger_accounts.organisation_id", "ledger_accounts.id"],
        ),
        ForeignKeyConstraint(
            ["organisation_id", "environment_id", "account_id"],
            [
                "ledger_accounts.organisation_id",
                "ledger_accounts.environment_id",
                "ledger_accounts.id",
            ],
        ),
        UniqueConstraint("organisation_id", "environment_id", "id"),
        CheckConstraint("side IN ('DEBIT', 'CREDIT')"),
        CheckConstraint("amount > 0"),
        CheckConstraint("currency = 'INR'"),
        Index("ix_postings_account_created", "organisation_id", "account_id", "created_at", "id"),
        # Balance reads sum one account's postings by account_id alone; without this they seq-scan.
        Index("ix_postings_account_balance", "account_id", postgresql_include=["side", "amount"]),
        # The deferred journal-balance trigger sums one journal's postings at every commit.
        Index(
            "ix_postings_journal",
            "journal_id",
            postgresql_include=["side", "amount", "currency"],
        ),
    )

    organisation_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    environment_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    journal_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    account_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="INR")


class LedgerAccountBalance(Base):
    """Running totals of one merchant-owned ledger account's postings (migration 0035, ADR-014).

    A cache of the ledger, never a source of truth: database triggers create the row with the
    account and add every posting to it in the posting's own statement, and a guard trigger plus
    revoked privileges stop anything else from writing it. Read it; do not add or change rows.
    ``relaypay_ledger_balance_drift()`` lists any account where it disagrees with the postings.
    """

    __tablename__ = "ledger_account_balances"
    __table_args__ = (
        ForeignKeyConstraint(
            ["organisation_id", "environment_id", "account_id"],
            [
                "ledger_accounts.organisation_id",
                "ledger_accounts.environment_id",
                "ledger_accounts.id",
            ],
        ),
        CheckConstraint("credit_total >= 0"),
        CheckConstraint("debit_total >= 0"),
        CheckConstraint("posting_count >= 0"),
    )

    account_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    organisation_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    environment_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    credit_total: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    debit_total: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    posting_count: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
