import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import case, func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from relaypay.errors import RelayPayError
from relaypay.identity.environments import resolve_environment_id
from relaypay.ids import new_public_id, new_uuid
from relaypay.ledger.models import Journal, LedgerAccount, LedgerAccountBalance, Posting
from relaypay.merchant_balances.models import BalanceTransaction, MerchantAccount, SettlementItem
from relaypay.payments.models import Capture, PaymentIntent, Refund

JournalType = Literal["CAPTURE", "REFUND", "SETTLEMENT", "PAYOUT"]
Entry = tuple[LedgerAccount, Literal["DEBIT", "CREDIT"], int]


@dataclass(frozen=True, slots=True)
class JournalResult:
    journal_id: uuid.UUID
    public_id: str
    debit_total: int
    credit_total: int


def _find_account(
    session: Session,
    organisation_id: uuid.UUID,
    environment_id: uuid.UUID,
    code: str,
    merchant_account_id: uuid.UUID | None,
) -> LedgerAccount | None:
    return session.scalar(
        select(LedgerAccount).where(
            LedgerAccount.organisation_id == organisation_id,
            LedgerAccount.environment_id == environment_id,
            LedgerAccount.code == code,
            LedgerAccount.currency == "INR",
            LedgerAccount.merchant_account_id == merchant_account_id,  # None renders IS NULL
        )
    )


def account(
    session: Session,
    organisation_id: uuid.UUID,
    environment_id: uuid.UUID,
    code: str,
    *,
    merchant_account_id: uuid.UUID | None = None,
) -> LedgerAccount:
    item = _find_account(session, organisation_id, environment_id, code, merchant_account_id)
    if item is None:
        raise RelayPayError(
            code="LEDGER_ACCOUNT_MISSING",
            message="Required INR ledger account is missing",
            http_status=500,
            details={"account_code": code},
        )
    return item


def recompute_balance(session: Session, account_id: uuid.UUID) -> int:
    """Credits minus debits on one account, summed from its postings (the source of truth).

    Linear in the account's postings. Money paths read ``credit_balance`` instead; this is the
    fallback for platform accounts and the reference the stored totals are verified against.
    """
    value = session.scalar(
        select(
            func.coalesce(
                func.sum(case((Posting.side == "CREDIT", Posting.amount), else_=-Posting.amount)),
                0,
            )
        ).where(Posting.account_id == account_id)
    )
    return int(value or 0)


def credit_balance(session: Session, account_id: uuid.UUID) -> int:
    """Credits minus debits on one account: the stored running total, one primary-key read.

    Merchant-owned accounts always have a ``ledger_account_balances`` row (ADR-014), kept equal
    to ``recompute_balance`` by the posting trigger in the posting's own transaction. Platform
    accounts have none and are summed.
    """
    row = session.execute(
        select(LedgerAccountBalance.credit_total, LedgerAccountBalance.debit_total).where(
            LedgerAccountBalance.account_id == account_id
        )
    ).one_or_none()
    if row is None:
        return recompute_balance(session, account_id)
    return int(row.credit_total) - int(row.debit_total)


@dataclass(frozen=True, slots=True)
class BalanceDrift:
    """One account whose stored totals disagree with its postings (None: no stored row)."""

    account_id: uuid.UUID
    stored_credit_total: int | None
    stored_debit_total: int | None
    stored_posting_count: int | None
    ledger_credit_total: int
    ledger_debit_total: int
    ledger_posting_count: int


def balance_drift(session: Session) -> list[BalanceDrift]:
    """Every account where ``ledger_account_balances`` disagrees with the postings.

    Empty means every merchant-owned account has exactly one row equal to the sum of its
    postings, and no platform account has one. Scans every posting; for verification only.
    """
    rows = session.execute(text("SELECT * FROM relaypay_ledger_balance_drift()"))
    return [
        BalanceDrift(
            account_id=row.drifted_account_id,
            stored_credit_total=row.stored_credit_total,
            stored_debit_total=row.stored_debit_total,
            stored_posting_count=row.stored_posting_count,
            ledger_credit_total=row.ledger_credit_total,
            ledger_debit_total=row.ledger_debit_total,
            ledger_posting_count=row.ledger_posting_count,
        )
        for row in rows
    ]


PROVIDER_CLEARING = "PROVIDER_CLEARING_ASSET"
PLATFORM_FEE_REVENUE = "PLATFORM_FEE_REVENUE"
GST_PAYABLE = "GST_PAYABLE_LIABILITY"
_PLATFORM_ACCOUNTS = {
    PROVIDER_CLEARING: ("ASSET", "Provider clearing"),
    PLATFORM_FEE_REVENUE: ("INCOME", "Platform fee revenue"),
    GST_PAYABLE: ("LIABILITY", "GST payable on platform fees"),
}


def platform_account(
    session: Session, organisation_id: uuid.UUID, environment_id: uuid.UUID, code: str
) -> LedgerAccount:
    """Return an environment-wide account, creating it on first use.

    No setup step creates these accounts, so a new organisation can take its first payment. The
    unique index makes two first uses safe.
    """
    existing = _find_account(session, organisation_id, environment_id, code, None)
    if existing is not None:
        return existing
    account_type, name = _PLATFORM_ACCOUNTS[code]
    session.execute(
        pg_insert(LedgerAccount)
        .values(
            id=new_uuid(),
            organisation_id=organisation_id,
            environment_id=environment_id,
            merchant_account_id=None,
            code=code,
            name=name,
            account_type=account_type,
            currency="INR",
        )
        .on_conflict_do_nothing(
            index_elements=["organisation_id", "environment_id", "code", "currency"],
            index_where=LedgerAccount.merchant_account_id.is_(None),
        )
    )
    return account(session, organisation_id, environment_id, code)


def post_journal(
    session: Session,
    *,
    organisation_id: uuid.UUID,
    environment_id: uuid.UUID,
    merchant_account_id: uuid.UUID,
    provider_operation_id: uuid.UUID | None,
    journal_type: JournalType,
    reference_type: str,
    reference_id: uuid.UUID,
    entries: list[Entry],
) -> JournalResult:
    [result] = post_journals(
        session,
        organisation_id=organisation_id,
        environment_id=environment_id,
        merchant_account_id=merchant_account_id,
        provider_operation_id=provider_operation_id,
        journal_type=journal_type,
        reference_type=reference_type,
        journals=[(reference_id, entries)],
    )
    return result


def post_journals(
    session: Session,
    *,
    organisation_id: uuid.UUID,
    environment_id: uuid.UUID,
    merchant_account_id: uuid.UUID,
    provider_operation_id: uuid.UUID | None,
    journal_type: JournalType,
    reference_type: str,
    journals: Sequence[tuple[uuid.UUID, list[Entry]]],
) -> list[JournalResult]:
    """Post one journal per ``(reference_id, entries)``, in order, with one flush for them all."""
    rows: list[Journal] = []
    results: list[JournalResult] = []
    for reference_id, entries in journals:
        debit_total = sum(amount for _, side, amount in entries if side == "DEBIT")
        credit_total = sum(amount for _, side, amount in entries if side == "CREDIT")
        if debit_total <= 0 or debit_total != credit_total:
            raise ValueError("journal entries must be positive and balanced")
        if any(amount <= 0 for _, _, amount in entries):
            raise ValueError("journal entries must be positive")
        journal = Journal(
            id=new_uuid(),
            public_id=new_public_id("jrn"),
            organisation_id=organisation_id,
            environment_id=environment_id,
            merchant_account_id=merchant_account_id,
            provider_operation_id=provider_operation_id,
            journal_type=journal_type,
            reference_type=reference_type,
            reference_id=reference_id,
            currency="INR",
        )
        rows.append(journal)
        results.append(JournalResult(journal.id, journal.public_id, debit_total, credit_total))
    session.add_all(rows)
    session.flush()
    session.add_all(
        [
            Posting(
                organisation_id=organisation_id,
                environment_id=environment_id,
                journal_id=result.journal_id,
                account_id=ledger_account.id,
                side=side,
                amount=amount,
                currency="INR",
            )
            for result, (_, entries) in zip(results, journals, strict=True)
            for ledger_account, side, amount in entries
        ]
    )
    return results


def add_balance_transaction(
    session: Session,
    *,
    organisation_id: uuid.UUID,
    environment_id: uuid.UUID,
    merchant_account_id: uuid.UUID,
    journal_id: uuid.UUID,
    transaction_type: JournalType,
    pending_delta: int = 0,
    available_delta: int = 0,
    receivable_delta: int = 0,
    payout_clearing_delta: int = 0,
) -> BalanceTransaction:
    transaction = BalanceTransaction(
        id=new_uuid(),
        public_id=new_public_id("btx"),
        organisation_id=organisation_id,
        environment_id=environment_id,
        merchant_account_id=merchant_account_id,
        journal_id=journal_id,
        transaction_type=transaction_type,
        pending_delta=pending_delta,
        available_delta=available_delta,
        receivable_delta=receivable_delta,
        payout_clearing_delta=payout_clearing_delta,
        currency="INR",
    )
    session.add(transaction)
    return transaction


def post_capture_journal(
    session: Session,
    *,
    organisation_id: uuid.UUID,
    environment_id: uuid.UUID | None = None,
    provider_operation_id: uuid.UUID,
    capture_id: uuid.UUID,
    amount: int,
    fee_amount: int = 0,
    gst_amount: int = 0,
) -> JournalResult:
    """Post one capture: Dr provider clearing (gross); Cr pending payable (net), fee, GST."""
    net = amount - fee_amount - gst_amount
    if fee_amount < 0 or gst_amount < 0 or net < 0:
        raise ValueError("capture fee split must be non-negative and within the gross amount")
    resolved_environment_id = resolve_environment_id(
        session, organisation_id=organisation_id, environment_id=environment_id
    )
    merchant_account_id = session.scalar(
        select(PaymentIntent.merchant_account_id)
        .join(Capture, Capture.payment_intent_id == PaymentIntent.id)
        .where(Capture.id == capture_id)
    )
    if merchant_account_id is None:
        raise RuntimeError("capture payment merchant account is missing")
    entries: list[Entry] = [
        (
            platform_account(session, organisation_id, resolved_environment_id, PROVIDER_CLEARING),
            "DEBIT",
            amount,
        )
    ]
    if net:
        pending = account(
            session,
            organisation_id,
            resolved_environment_id,
            "PENDING_PAYABLE_LIABILITY",
            merchant_account_id=merchant_account_id,
        )
        entries.append((pending, "CREDIT", net))
    if fee_amount:
        fee_account = platform_account(
            session, organisation_id, resolved_environment_id, PLATFORM_FEE_REVENUE
        )
        entries.append((fee_account, "CREDIT", fee_amount))
    if gst_amount:
        gst_account = platform_account(
            session, organisation_id, resolved_environment_id, GST_PAYABLE
        )
        entries.append((gst_account, "CREDIT", gst_amount))
    result = post_journal(
        session,
        organisation_id=organisation_id,
        environment_id=resolved_environment_id,
        merchant_account_id=merchant_account_id,
        provider_operation_id=provider_operation_id,
        journal_type="CAPTURE",
        reference_type="CAPTURE",
        reference_id=capture_id,
        entries=entries,
    )
    # Fee and GST can take the whole capture. The merchant's balances then do not move, and a
    # balance transaction must move at least one of them.
    if net:
        add_balance_transaction(
            session,
            organisation_id=organisation_id,
            environment_id=resolved_environment_id,
            merchant_account_id=merchant_account_id,
            journal_id=result.journal_id,
            transaction_type="CAPTURE",
            pending_delta=net,
        )
    return result


def _refund_sources(
    session: Session,
    *,
    refund: Refund,
    merchant_account_id: uuid.UUID,
) -> tuple[int, int, int]:
    settled = session.scalar(
        select(func.coalesce(func.sum(SettlementItem.amount), 0)).where(
            SettlementItem.capture_id == refund.capture_id
        )
    )
    prior_pending_refunds = session.scalar(
        select(func.coalesce(func.sum(-BalanceTransaction.pending_delta), 0))
        .join(Journal, Journal.id == BalanceTransaction.journal_id)
        .join(Refund, Refund.id == Journal.reference_id)
        .where(
            BalanceTransaction.merchant_account_id == merchant_account_id,
            BalanceTransaction.transaction_type == "REFUND",
            Refund.payment_intent_id == refund.payment_intent_id,
        )
    )
    captured = session.get(Capture, refund.capture_id)
    if captured is None:
        raise RuntimeError("refund capture is missing")
    # Pending holds the merchant's net; with the RETAIN policy the merchant bears the whole
    # refund, so any amount beyond its remaining payable falls to the receivable.
    pending = max(captured.net_amount - int(settled or 0) - int(prior_pending_refunds or 0), 0)
    available_account = account(
        session,
        refund.organisation_id,
        refund.environment_id,
        "AVAILABLE_PAYABLE_LIABILITY",
        merchant_account_id=merchant_account_id,
    )
    available = credit_balance(session, available_account.id)
    # Funds reserved for in-flight payouts are not the refund's to take: draw only on the
    # unreserved (payout-eligible) part of AVAILABLE and book the rest to the receivable.
    # Local import: merchant_balances.service imports this module at load time.
    from relaypay.merchant_balances.service import reserved_payout_amount

    unreserved = max(available - reserved_payout_amount(session, merchant_account_id), 0)
    pending_use = min(refund.amount, pending)
    available_use = min(refund.amount - pending_use, unreserved)
    return pending_use, available_use, refund.amount - pending_use - available_use


def post_refund_journal(
    session: Session,
    *,
    organisation_id: uuid.UUID,
    environment_id: uuid.UUID | None = None,
    provider_operation_id: uuid.UUID,
    refund_id: uuid.UUID,
    amount: int,
) -> JournalResult:
    resolved_environment_id = resolve_environment_id(
        session, organisation_id=organisation_id, environment_id=environment_id
    )
    refund = session.scalar(select(Refund).where(Refund.id == refund_id))
    if refund is None or refund.amount != amount:
        raise RuntimeError("refund accounting resource is missing or inconsistent")
    merchant_account_id = session.scalar(
        select(PaymentIntent.merchant_account_id).where(
            PaymentIntent.id == refund.payment_intent_id
        )
    )
    if merchant_account_id is None:
        raise RuntimeError("refund payment merchant account is missing")
    # The payable sourcing below reads live posting sums and payout reservations, so this
    # transaction must serialize against the other writers of either (run_settlement,
    # create_payout, retry), which all take the same merchant-account row lock first.
    session.scalar(
        select(MerchantAccount).where(MerchantAccount.id == merchant_account_id).with_for_update()
    )
    pending_use, available_use, receivable_use = _refund_sources(
        session, refund=refund, merchant_account_id=merchant_account_id
    )
    entries: list[Entry] = []
    if pending_use:
        entries.append(
            (
                account(
                    session,
                    organisation_id,
                    resolved_environment_id,
                    "PENDING_PAYABLE_LIABILITY",
                    merchant_account_id=merchant_account_id,
                ),
                "DEBIT",
                pending_use,
            )
        )
    if available_use:
        entries.append(
            (
                account(
                    session,
                    organisation_id,
                    resolved_environment_id,
                    "AVAILABLE_PAYABLE_LIABILITY",
                    merchant_account_id=merchant_account_id,
                ),
                "DEBIT",
                available_use,
            )
        )
    if receivable_use:
        entries.append(
            (
                account(
                    session,
                    organisation_id,
                    resolved_environment_id,
                    "MERCHANT_RECEIVABLE_ASSET",
                    merchant_account_id=merchant_account_id,
                ),
                "DEBIT",
                receivable_use,
            )
        )
    entries.append(
        (
            platform_account(session, organisation_id, resolved_environment_id, PROVIDER_CLEARING),
            "CREDIT",
            amount,
        )
    )
    result = post_journal(
        session,
        organisation_id=organisation_id,
        environment_id=resolved_environment_id,
        merchant_account_id=merchant_account_id,
        provider_operation_id=provider_operation_id,
        journal_type="REFUND",
        reference_type="REFUND",
        reference_id=refund_id,
        entries=entries,
    )
    add_balance_transaction(
        session,
        organisation_id=organisation_id,
        environment_id=resolved_environment_id,
        merchant_account_id=merchant_account_id,
        journal_id=result.journal_id,
        transaction_type="REFUND",
        pending_delta=-pending_use,
        available_delta=-available_use,
        receivable_delta=receivable_use,
    )
    return result
