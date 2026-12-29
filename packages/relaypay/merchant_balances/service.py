import hashlib
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import batched

from sqlalchemy import and_, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from relaypay.errors import RelayPayError, not_found
from relaypay.idempotency import Fingerprint, canonical_json_bytes, digest_secret
from relaypay.identity.models import Environment
from relaypay.identity.security import Principal
from relaypay.identity.service import append_audit, require_organisation_admin
from relaypay.ids import new_public_id, new_uuid
from relaypay.ledger.models import Journal, LedgerAccount
from relaypay.ledger.service import (
    Entry,
    account,
    add_balance_transaction,
    credit_balance,
    post_journals,
)
from relaypay.merchant_balances.models import (
    BalanceTransaction,
    MerchantAccount,
    SettlementItem,
    SettlementRun,
)
from relaypay.payments.models import Capture, PaymentIntent, Refund

ACCOUNT_TEMPLATES = (
    ("PENDING_PAYABLE_LIABILITY", "Pending merchant payable", "LIABILITY"),
    ("AVAILABLE_PAYABLE_LIABILITY", "Available merchant payable", "LIABILITY"),
    ("PAYOUT_CLEARING_ASSET", "Payout clearing", "ASSET"),
    ("MERCHANT_RECEIVABLE_ASSET", "Merchant receivable", "ASSET"),
)

# Captures a settlement run posts at a time. SQLAlchemy sends at most 1,000 rows in one INSERT, so
# a larger chunk would save no round trips and only hold more rows in memory.
SETTLEMENT_CHUNK = 1_000


@dataclass(frozen=True, slots=True)
class MerchantBalances:
    pending: int
    available: int
    receivable: int
    reserved: int
    payout_eligible: int


@dataclass(frozen=True, slots=True)
class SettlementResult:
    status_code: int
    body: bytes
    replayed: bool


def _environment(session: Session, principal: Principal, public_id: str) -> Environment:
    item = session.scalar(
        select(Environment).where(
            Environment.organisation_id == principal.organisation_id,
            Environment.public_id == public_id,
            Environment.status == "ACTIVE",
        )
    )
    if item is None:
        raise not_found("Environment")
    return item


def create_merchant_account(
    session: Session,
    *,
    organisation_id: uuid.UUID,
    environment_id: uuid.UUID,
    reference: str,
    name: str,
    is_default: bool,
) -> MerchantAccount:
    if is_default:
        existing_default = session.scalar(
            select(MerchantAccount)
            .where(
                MerchantAccount.organisation_id == organisation_id,
                MerchantAccount.environment_id == environment_id,
                MerchantAccount.is_default.is_(True),
                MerchantAccount.status == "ACTIVE",
            )
            .with_for_update()
        )
        if existing_default is not None:
            raise RelayPayError(
                code="DEFAULT_MERCHANT_ACCOUNT_EXISTS",
                message="The environment already has an active default merchant account",
                http_status=409,
            )
    merchant = MerchantAccount(
        id=new_uuid(),
        public_id=new_public_id("mac"),
        organisation_id=organisation_id,
        environment_id=environment_id,
        reference=reference,
        name=name,
        currency="INR",
        is_default=is_default,
        status="ACTIVE",
    )
    session.add(merchant)
    session.flush()
    session.add_all(
        [
            LedgerAccount(
                organisation_id=organisation_id,
                environment_id=environment_id,
                merchant_account_id=merchant.id,
                code=code,
                name=account_name,
                account_type=account_type,
                currency="INR",
            )
            for code, account_name, account_type in ACCOUNT_TEMPLATES
        ]
    )
    return merchant


def ensure_default_merchant_account(
    session: Session, *, organisation_id: uuid.UUID, environment_id: uuid.UUID
) -> MerchantAccount:
    active_default = select(MerchantAccount).where(
        MerchantAccount.organisation_id == organisation_id,
        MerchantAccount.environment_id == environment_id,
        MerchantAccount.is_default.is_(True),
        MerchantAccount.status == "ACTIVE",
    )
    merchant = session.scalar(active_default)
    if merchant is not None:
        return merchant
    try:
        with session.begin_nested():
            return create_merchant_account(
                session,
                organisation_id=organisation_id,
                environment_id=environment_id,
                reference="default",
                name="Default",
                is_default=True,
            )
    except (IntegrityError, RelayPayError):
        # A concurrent request created the default account first, so use that one.
        merchant = session.scalar(active_default)
        if merchant is None:
            raise
        return merchant


def create_admin_merchant_account(
    session: Session,
    *,
    principal: Principal,
    environment_public_id: str,
    reference: str,
    name: str,
) -> MerchantAccount:
    require_organisation_admin(principal)
    environment = _environment(session, principal, environment_public_id)
    ensure_default_merchant_account(
        session, organisation_id=principal.organisation_id, environment_id=environment.id
    )
    try:
        with session.begin_nested():
            merchant = create_merchant_account(
                session,
                organisation_id=principal.organisation_id,
                environment_id=environment.id,
                reference=reference,
                name=name,
                is_default=False,
            )
    except IntegrityError as error:
        raise RelayPayError(
            code="MERCHANT_ACCOUNT_REFERENCE_CONFLICT",
            message="The merchant account reference already exists",
            http_status=409,
        ) from error
    append_audit(
        session,
        principal=principal,
        environment_id=environment.id,
        action="MERCHANT_ACCOUNT_CREATED",
        target_type="MERCHANT_ACCOUNT",
        target_id=merchant.public_id,
        details={"reference": reference},
    )
    return merchant


def default_merchant_account_id(
    session: Session, *, organisation_id: uuid.UUID, environment_id: uuid.UUID
) -> uuid.UUID:
    return ensure_default_merchant_account(
        session, organisation_id=organisation_id, environment_id=environment_id
    ).id


def _scoped_merchant(
    session: Session,
    *,
    organisation_id: uuid.UUID,
    environment_id: uuid.UUID,
    merchant_public_id: str,
    lock: bool = False,
) -> MerchantAccount:
    statement = select(MerchantAccount).where(
        MerchantAccount.organisation_id == organisation_id,
        MerchantAccount.environment_id == environment_id,
        MerchantAccount.public_id == merchant_public_id,
        MerchantAccount.status == "ACTIVE",
    )
    merchant = session.scalar(statement.with_for_update() if lock else statement)
    if merchant is None:
        raise not_found("Merchant account")
    return merchant


def _account_balance(session: Session, ledger_account: LedgerAccount) -> int:
    # The stored running total (ADR-014); ``recompute_balance`` is the ledger sum it equals.
    credit_normal = credit_balance(session, ledger_account.id)
    # LIABILITY and INCOME are credit-normal; ASSET is debit-normal.
    return (
        credit_normal if ledger_account.account_type in {"LIABILITY", "INCOME"} else -credit_normal
    )


def reserved_payout_amount(session: Session, merchant_account_id: uuid.UUID) -> int:
    """Sum of live payout reservations (paise) held against a merchant's AVAILABLE balance.

    Callers that act on the result must hold the merchant-account row lock, so reservations
    cannot change between this read and their posting.
    """
    from relaypay.payouts.models import PayoutReservationHistory

    reserved = int(
        session.scalar(
            select(func.coalesce(func.sum(PayoutReservationHistory.amount_delta), 0)).where(
                PayoutReservationHistory.merchant_account_id == merchant_account_id
            )
        )
        or 0
    )
    if reserved < 0:
        raise RuntimeError("payout reservation history cannot derive a negative reservation")
    return reserved


def derive_balances(session: Session, merchant: MerchantAccount) -> MerchantBalances:
    pending = _account_balance(
        session,
        account(
            session,
            merchant.organisation_id,
            merchant.environment_id,
            "PENDING_PAYABLE_LIABILITY",
            merchant_account_id=merchant.id,
        ),
    )
    available = _account_balance(
        session,
        account(
            session,
            merchant.organisation_id,
            merchant.environment_id,
            "AVAILABLE_PAYABLE_LIABILITY",
            merchant_account_id=merchant.id,
        ),
    )
    receivable = _account_balance(
        session,
        account(
            session,
            merchant.organisation_id,
            merchant.environment_id,
            "MERCHANT_RECEIVABLE_ASSET",
            merchant_account_id=merchant.id,
        ),
    )
    reserved = reserved_payout_amount(session, merchant.id)
    # A refund taken while a payout held the funds is booked to the receivable. If that payout
    # then fails, the released funds are owed to the platform first, not payable again.
    eligible = max(available - reserved - max(receivable, 0), 0)
    return MerchantBalances(pending, available, receivable, reserved, eligible)


def list_admin_merchant_accounts(
    session: Session,
    *,
    principal: Principal,
    environment_public_id: str,
    limit: int = 500,
) -> list[MerchantAccount]:
    environment = _environment(session, principal, environment_public_id)
    ensure_default_merchant_account(
        session, organisation_id=principal.organisation_id, environment_id=environment.id
    )
    return list(
        session.scalars(
            select(MerchantAccount)
            .where(
                MerchantAccount.organisation_id == principal.organisation_id,
                MerchantAccount.environment_id == environment.id,
            )
            # The default account, then newest first, so the cap drops the oldest others.
            .order_by(
                MerchantAccount.is_default.desc(),
                MerchantAccount.created_at.desc(),
                MerchantAccount.id.desc(),
            )
            .limit(limit)
        )
    )


def read_admin_balances(
    session: Session,
    *,
    principal: Principal,
    environment_public_id: str,
    merchant_public_id: str,
) -> tuple[MerchantAccount, MerchantBalances]:
    environment = _environment(session, principal, environment_public_id)
    merchant = _scoped_merchant(
        session,
        organisation_id=principal.organisation_id,
        environment_id=environment.id,
        merchant_public_id=merchant_public_id,
    )
    return merchant, derive_balances(session, merchant)


def list_balance_transactions(
    session: Session,
    *,
    principal: Principal,
    environment_public_id: str,
    merchant_public_id: str,
    limit: int = 500,
) -> list[BalanceTransaction]:
    environment = _environment(session, principal, environment_public_id)
    merchant = _scoped_merchant(
        session,
        organisation_id=principal.organisation_id,
        environment_id=environment.id,
        merchant_public_id=merchant_public_id,
    )
    return list(
        session.scalars(
            select(BalanceTransaction)
            .where(BalanceTransaction.merchant_account_id == merchant.id)
            .order_by(BalanceTransaction.created_at.desc(), BalanceTransaction.id.desc())
            .limit(limit)
        )
    )


def _run_settlement_transaction(
    session: Session,
    *,
    principal: Principal,
    environment_public_id: str,
    merchant_public_id: str,
    key_digest: bytes,
    fingerprint: Fingerprint,
) -> SettlementResult:
    require_organisation_admin(principal)
    environment = _environment(session, principal, environment_public_id)
    existing = session.scalar(
        select(SettlementRun).where(
            SettlementRun.organisation_id == principal.organisation_id,
            SettlementRun.environment_id == environment.id,
            SettlementRun.idempotency_key_digest == key_digest,
        )
    )
    if existing is not None:
        if existing.fingerprint_sha256 != fingerprint.sha256:
            raise RelayPayError(
                code="IDEMPOTENCY_KEY_REUSED",
                message="The idempotency key was already used for a different request",
                http_status=409,
            )
        if existing.response_bytes is None:
            raise RelayPayError(
                code="SETTLEMENT_IN_PROGRESS",
                message="The settlement is still processing",
                http_status=409,
            )
        return SettlementResult(200, existing.response_bytes, True)

    merchant = _scoped_merchant(
        session,
        organisation_id=principal.organisation_id,
        environment_id=environment.id,
        merchant_public_id=merchant_public_id,
        lock=True,
    )
    run = SettlementRun(
        id=new_uuid(),
        public_id=new_public_id("stl"),
        organisation_id=principal.organisation_id,
        environment_id=environment.id,
        merchant_account_id=merchant.id,
        idempotency_key_digest=key_digest,
        fingerprint_sha256=fingerprint.sha256,
        status="PROCESSING",
        settled_amount=0,
    )
    session.add(run)
    session.flush()
    # What refunds already took from each capture's pending amount. The merchant lock taken above
    # is also taken by every refund that posts, so this cannot change during the run.
    refunded = (
        select(func.coalesce(func.sum(-BalanceTransaction.pending_delta), 0))
        .select_from(Refund)
        .join(
            Journal,
            and_(
                Journal.organisation_id == Refund.organisation_id,
                Journal.environment_id == Refund.environment_id,
                Journal.journal_type == "REFUND",
                Journal.reference_id == Refund.id,
            ),
        )
        .join(BalanceTransaction, BalanceTransaction.journal_id == Journal.id)
        .where(
            Refund.organisation_id == Capture.organisation_id,
            Refund.payment_intent_id == Capture.payment_intent_id,
        )
        .correlate(Capture)
        .scalar_subquery()
    )
    unsettled = Capture.amount - Capture.fee_amount - Capture.gst_amount - refunded
    # Not filtered on the amount: PostgreSQL would then sum the refunds of every capture ever
    # settled. FOR NO KEY UPDATE: a refund being created holds a foreign-key lock on its capture,
    # which must neither block this run nor drop the capture from it.
    captures = session.execute(
        select(Capture, unsettled)
        .join(PaymentIntent, PaymentIntent.id == Capture.payment_intent_id)
        .outerjoin(SettlementItem, SettlementItem.capture_id == Capture.id)
        .where(
            Capture.organisation_id == principal.organisation_id,
            Capture.environment_id == environment.id,
            Capture.status == "SUCCEEDED",
            PaymentIntent.merchant_account_id == merchant.id,
            SettlementItem.id.is_(None),
        )
        .order_by(Capture.captured_at, Capture.id)
        .with_for_update(key_share=True, of=Capture)
    ).all()
    pending_account = account(
        session,
        principal.organisation_id,
        environment.id,
        "PENDING_PAYABLE_LIABILITY",
        merchant_account_id=merchant.id,
    )
    receivable_account = account(
        session,
        principal.organisation_id,
        environment.id,
        "MERCHANT_RECEIVABLE_ASSET",
        merchant_account_id=merchant.id,
    )
    available_account = account(
        session,
        principal.organisation_id,
        environment.id,
        "AVAILABLE_PAYABLE_LIABILITY",
        merchant_account_id=merchant.id,
    )
    # Settlement credits only touch this merchant's receivable account, so the
    # per-item recompute derive_balances() would perform collapses to a running
    # subtraction of each item's receivable_offset (clamped at zero).
    receivable_balance = max(derive_balances(session, merchant).receivable, 0)
    settled_amount = 0
    item_bodies: list[dict[str, object]] = []
    # Nothing is left of a capture that was refunded in full.
    unsettled_captures = [(capture, int(left)) for capture, left in captures if left > 0]
    for chunk in batched(unsettled_captures, SETTLEMENT_CHUNK):
        offsets: list[int] = []
        entries_by_capture: list[tuple[uuid.UUID, list[Entry]]] = []
        for capture, amount in chunk:
            receivable_offset = min(receivable_balance, amount)
            available_credit = amount - receivable_offset
            entries: list[Entry] = [(pending_account, "DEBIT", amount)]
            if receivable_offset:
                entries.append((receivable_account, "CREDIT", receivable_offset))
            if available_credit:
                entries.append((available_account, "CREDIT", available_credit))
            offsets.append(receivable_offset)
            entries_by_capture.append((capture.id, entries))
            receivable_balance -= receivable_offset
        journals = post_journals(
            session,
            organisation_id=principal.organisation_id,
            environment_id=environment.id,
            merchant_account_id=merchant.id,
            provider_operation_id=None,
            journal_type="SETTLEMENT",
            reference_type="CAPTURE",
            journals=entries_by_capture,
        )
        for (capture, amount), receivable_offset, journal in zip(
            chunk, offsets, journals, strict=True
        ):
            session.add(
                SettlementItem(
                    organisation_id=principal.organisation_id,
                    environment_id=environment.id,
                    settlement_run_id=run.id,
                    capture_id=capture.id,
                    journal_id=journal.journal_id,
                    amount=amount,
                    currency="INR",
                )
            )
            add_balance_transaction(
                session,
                organisation_id=principal.organisation_id,
                environment_id=environment.id,
                merchant_account_id=merchant.id,
                journal_id=journal.journal_id,
                transaction_type="SETTLEMENT",
                pending_delta=-amount,
                available_delta=amount - receivable_offset,
                receivable_delta=-receivable_offset,
            )
            settled_amount += amount
            item_bodies.append({"captureId": capture.public_id, "amount": amount})
        # Written rows can then leave memory before the next chunk is built.
        session.flush()

    body = canonical_json_bytes(
        {
            "id": run.public_id,
            "merchantAccountId": merchant.public_id,
            "status": "COMPLETED",
            "settledAmount": settled_amount,
            "currency": "INR",
            "items": item_bodies,
        }
    )
    run.status = "COMPLETED"
    run.settled_amount = settled_amount
    run.response_bytes = body
    run.response_sha256 = hashlib.sha256(body).digest()
    run.completed_at = datetime.now(UTC)
    append_audit(
        session,
        principal=principal,
        environment_id=environment.id,
        action="SETTLEMENT_COMPLETED",
        target_type="SETTLEMENT_RUN",
        target_id=run.public_id,
        details={"merchantAccountId": merchant.public_id, "settledAmount": settled_amount},
    )
    return SettlementResult(201, body, False)


def run_settlement(
    factory: sessionmaker[Session],
    *,
    principal: Principal,
    environment_public_id: str,
    merchant_public_id: str,
    idempotency_key: str,
    fingerprint: Fingerprint,
    key_pepper: str,
) -> SettlementResult:
    key_digest = digest_secret(idempotency_key, key_pepper)
    try:
        with factory() as session, session.begin():
            return _run_settlement_transaction(
                session,
                principal=principal,
                environment_public_id=environment_public_id,
                merchant_public_id=merchant_public_id,
                key_digest=key_digest,
                fingerprint=fingerprint,
            )
    except IntegrityError:
        with factory() as session, session.begin():
            return _run_settlement_transaction(
                session,
                principal=principal,
                environment_public_id=environment_public_id,
                merchant_public_id=merchant_public_id,
                key_digest=key_digest,
                fingerprint=fingerprint,
            )
