"""Fixed, tenant-scoped deterministic queries behind every settlement answer.

These functions are the only source of numbers, calculation steps, citations,
and traces for settlement questions. Models never write SQL and never compute
financial values; they may only describe the results produced here.
"""

from __future__ import annotations

import hashlib
import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, time

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from relaypay.idempotency import canonical_json_bytes
from relaypay.merchant_balances.models import BalanceTransaction, SettlementItem, SettlementRun
from relaypay.money import format_rupees as rupees
from relaypay.payments.models import Capture, PaymentIntent, Refund
from relaypay.settlement_intelligence.models import (
    SettlementForecast,
    SettlementForecastItem,
    SettlementPolicy,
)
from relaypay.settlement_intelligence.windows import (
    PolicyWindow,
    arrival_date,
    business_date_of,
    cutoff_at,
    local_date_of,
    local_day_bounds,
    next_business_date,
    resolve_zone,
)

MAX_CITED_RECORDS = 100
RECORD_ID_PREFIXES = ("cap", "ref", "stl", "sfc", "sfi", "spv", "btx", "mac", "sqn")
FOREVER_START = datetime(2000, 1, 1, tzinfo=UTC)


@dataclass(frozen=True, slots=True)
class QueryScope:
    organisation_id: uuid.UUID
    environment_id: uuid.UUID
    merchant_account_id: uuid.UUID


@dataclass(frozen=True, slots=True)
class Citation:
    record_type: str
    record_id: str
    field_paths: tuple[str, ...]
    snapshot_sha256: str


@dataclass(frozen=True, slots=True)
class DeterministicResult:
    intent: str
    numbers: dict[str, int]
    dates: dict[str, str]
    calculation_steps: tuple[str, ...]
    citations: tuple[Citation, ...]
    trace: tuple[str, ...]
    required_citation_ids: tuple[str, ...]
    citations_truncated: bool = False
    # The payments the answer is about, for an operator to open. Not part of the narrative's brief.
    payments: tuple[dict[str, object], ...] = ()

    def payload(self) -> dict[str, object]:
        return {
            **({"payments": list(self.payments)} if self.payments else {}),
            "intent": self.intent,
            "numbers": dict(self.numbers),
            "dates": dict(self.dates),
            "calculationSteps": list(self.calculation_steps),
            "citations": [
                {
                    "recordType": citation.record_type,
                    "recordId": citation.record_id,
                    "fieldPaths": list(citation.field_paths),
                    "snapshotSha256": citation.snapshot_sha256,
                }
                for citation in self.citations
            ],
            "citationsTruncated": self.citations_truncated,
            "trace": list(self.trace),
        }


class _CitationList:
    """The citations of one answer, at most MAX_CITED_RECORDS in total.

    The narrative prompt repeats every citation, so an unbounded list would exhaust the model
    token budget. The numbers always cover every record, cited or not.
    """

    def __init__(self) -> None:
        self.items: list[Citation] = []
        self.required: list[str] = []
        self.truncated = False

    def add(self, *group: Citation, require: bool = True) -> bool:
        """Cite a group of records together, or none of them once the limit is reached.

        The group's first record is the one the narrative must cite when ``require`` is set.
        """
        if self.truncated or len(self.items) + len(group) > MAX_CITED_RECORDS:
            self.truncated = True
            return False
        self.items.extend(group)
        if require:
            self.required.append(group[0].record_id)
        return True


def record_digest(record_type: str, record_id: str, fields: dict[str, object]) -> str:
    """Deterministic digest over exactly the cited field values."""
    return (
        hashlib.sha256(
            canonical_json_bytes({"recordType": record_type, "recordId": record_id, **fields})
        )
        .digest()
        .hex()
    )


def _policy_citation(policy: SettlementPolicy, window: PolicyWindow) -> Citation:
    return Citation(
        record_type="settlement_policy",
        record_id=policy.public_id,
        field_paths=(
            "timezoneName",
            "cutoffHour",
            "cutoffMinute",
            "settlementDelayDays",
            "weekendHandling",
        ),
        snapshot_sha256=policy.policy_sha256.hex(),
    )


def _capture_citation(capture: Capture) -> Citation:
    return Citation(
        record_type="capture",
        record_id=capture.public_id,
        field_paths=("amount", "capturedAt", "status"),
        snapshot_sha256=record_digest(
            "capture",
            capture.public_id,
            {
                "amount": capture.amount,
                "capturedAt": (capture.captured_at or FOREVER_START).isoformat(),
            },
        ),
    )


def _refund_citation(refund: Refund) -> Citation:
    return Citation(
        record_type="refund",
        record_id=refund.public_id,
        field_paths=("amount", "refundedAt", "status"),
        snapshot_sha256=record_digest(
            "refund",
            refund.public_id,
            {
                "amount": refund.amount,
                "refundedAt": (refund.refunded_at or FOREVER_START).isoformat(),
            },
        ),
    )


def _balance_transaction_citation(delta: BalanceTransaction) -> Citation:
    return Citation(
        record_type="balance_transaction",
        record_id=delta.public_id,
        field_paths=("pendingDelta", "availableDelta", "receivableDelta"),
        snapshot_sha256=record_digest(
            "balance_transaction",
            delta.public_id,
            {
                "pendingDelta": delta.pending_delta,
                "availableDelta": delta.available_delta,
                "receivableDelta": delta.receivable_delta,
            },
        ),
    )


def _unsettled_captures(
    session: Session,
    scope: QueryScope,
    *,
    max_captured_at: datetime,
) -> list[Capture]:
    # Captures carry no merchant column; the merchant is the payment intent's.
    # An environment can hold several merchant accounts, so every capture and
    # refund query joins through the intent to stay inside the asked merchant.
    return list(
        session.scalars(
            select(Capture)
            .join(PaymentIntent, PaymentIntent.id == Capture.payment_intent_id)
            .outerjoin(SettlementItem, SettlementItem.capture_id == Capture.id)
            .where(
                Capture.organisation_id == scope.organisation_id,
                Capture.environment_id == scope.environment_id,
                PaymentIntent.merchant_account_id == scope.merchant_account_id,
                Capture.status == "SUCCEEDED",
                Capture.captured_at <= max_captured_at,
                SettlementItem.id.is_(None),
            )
            .order_by(Capture.captured_at, Capture.id)
        ).all()
    )


def _receivable_balance(session: Session, scope: QueryScope, *, as_of: datetime) -> int:
    return int(
        session.scalar(
            select(func.coalesce(func.sum(BalanceTransaction.receivable_delta), 0)).where(
                BalanceTransaction.organisation_id == scope.organisation_id,
                BalanceTransaction.environment_id == scope.environment_id,
                BalanceTransaction.merchant_account_id == scope.merchant_account_id,
                BalanceTransaction.created_at <= as_of,
            )
        )
        or 0
    )


def _succeeded_refunds(
    session: Session, scope: QueryScope, *, start: datetime, end: datetime
) -> list[Refund]:
    return list(
        session.scalars(
            select(Refund)
            .join(PaymentIntent, PaymentIntent.id == Refund.payment_intent_id)
            .where(
                Refund.organisation_id == scope.organisation_id,
                Refund.environment_id == scope.environment_id,
                PaymentIntent.merchant_account_id == scope.merchant_account_id,
                Refund.status == "SUCCEEDED",
                Refund.refunded_at > start,
                Refund.refunded_at <= end,
            )
            .order_by(Refund.refunded_at, Refund.id)
        ).all()
    )


def _taken_from_pending(session: Session, refunds: list[Refund]) -> list[tuple[Refund, int]]:
    """Pair each refund with the paise it took from the pending payable; drop those that took none.

    Settlement falls only by this, not by the refund's full amount: the merchant's net is less
    than the gross, and a settled capture has nothing left in pending.
    """
    taken = dict(
        session.execute(
            select(BalanceTransaction.journal_id, -BalanceTransaction.pending_delta).where(
                BalanceTransaction.journal_id.in_([refund.journal_id for refund in refunds]),
                BalanceTransaction.transaction_type == "REFUND",
                BalanceTransaction.pending_delta < 0,
            )
        )
        .tuples()
        .all()
    )
    return [(refund, taken[refund.journal_id]) for refund in refunds if refund.journal_id in taken]


def _pending_refunds(
    session: Session, scope: QueryScope, *, end: datetime
) -> list[tuple[Refund, int]]:
    """Refunds of unsettled captures, each with the paise it took from the pending payable.

    A settlement run subtracts exactly this from the capture. Whatever the refund drew from
    available or booked as receivable is not in pending, so refunds that took nothing from it
    are left out.
    """
    return [
        (refund, -pending_delta)
        for refund, pending_delta in session.execute(
            select(Refund, BalanceTransaction.pending_delta)
            .join(BalanceTransaction, BalanceTransaction.journal_id == Refund.journal_id)
            .outerjoin(SettlementItem, SettlementItem.capture_id == Refund.capture_id)
            .where(
                Refund.organisation_id == scope.organisation_id,
                Refund.environment_id == scope.environment_id,
                Refund.status == "SUCCEEDED",
                Refund.refunded_at <= end,
                BalanceTransaction.merchant_account_id == scope.merchant_account_id,
                BalanceTransaction.transaction_type == "REFUND",
                BalanceTransaction.pending_delta < 0,
                SettlementItem.id.is_(None),
            )
            .order_by(Refund.refunded_at, Refund.id)
        ).all()
    ]


def _refunded_by_capture(
    session: Session, scope: QueryScope, *, end: datetime
) -> dict[uuid.UUID, int]:
    """What succeeded refunds took from the pending payable of each unsettled capture."""
    refunded: dict[uuid.UUID, int] = {}
    for refund, taken in _pending_refunds(session, scope, end=end):
        refunded[refund.capture_id] = refunded.get(refund.capture_id, 0) + taken
    return refunded


def _policy_numbers(window: PolicyWindow) -> dict[str, int]:
    return {
        "cutoffHour": window.cutoff_hour,
        "cutoffMinute": window.cutoff_minute,
        "settlementDelayDays": window.settlement_delay_days,
    }


def why_lower_settlement(
    session: Session,
    *,
    scope: QueryScope,
    policy: SettlementPolicy,
    window: PolicyWindow,
    question_date: date,
    as_of: datetime,
) -> DeterministicResult:
    """Compare the settlement that arrived with the latest pre-cutoff forecast."""
    numbers: dict[str, int] = _policy_numbers(window)
    steps: list[str] = []
    trace: list[str] = [
        f"query:latest_forecast filters=(scope, business_date={question_date.isoformat()}) "
        "order=(sequence desc)"
    ]
    citations = _CitationList()
    citations.add(_policy_citation(policy, window))

    forecast = session.scalar(
        select(SettlementForecast)
        .where(
            SettlementForecast.organisation_id == scope.organisation_id,
            SettlementForecast.environment_id == scope.environment_id,
            SettlementForecast.merchant_account_id == scope.merchant_account_id,
            SettlementForecast.business_date == question_date,
        )
        .order_by(SettlementForecast.sequence.desc())
        .limit(1)
    )
    numbers["forecastAvailable"] = 1 if forecast is not None else 0
    if forecast is not None:
        numbers["forecastCaptureTotal"] = forecast.capture_total
        numbers["forecastRefundTotal"] = forecast.refund_total
        numbers["forecastReceivableOffsetTotal"] = forecast.receivable_offset_total
        numbers["forecastExpectedSettlement"] = forecast.expected_settlement_amount
        citations.add(
            Citation(
                record_type="settlement_forecast",
                record_id=forecast.public_id,
                field_paths=(
                    "captureTotal",
                    "refundTotal",
                    "receivableOffsetTotal",
                    "expectedSettlementAmount",
                    "businessDate",
                ),
                snapshot_sha256=forecast.snapshot_sha256.hex(),
            )
        )
        steps.append(
            f"Latest pre-cutoff forecast {forecast.public_id} (sequence {forecast.sequence}) "
            f"expected settlement {rupees(forecast.expected_settlement_amount)} from "
            f"{forecast.capture_count} captures."
        )
    else:
        steps.append(
            f"No immutable pre-cutoff forecast exists for {question_date.isoformat()}; "
            f"the forecast baseline is zero."
        )

    day_start, day_end = local_day_bounds(window, question_date)
    trace.append(
        "query:settled_today join=(settlement_runs, settlement_items, balance_transactions by "
        "journal) filters=(scope, completed_at within local day)"
    )
    runs_today = (
        SettlementRun.organisation_id == scope.organisation_id,
        SettlementRun.environment_id == scope.environment_id,
        SettlementRun.merchant_account_id == scope.merchant_account_id,
        SettlementRun.status == "COMPLETED",
        SettlementRun.completed_at >= day_start,
        SettlementRun.completed_at < day_end,
    )
    settled_rows = session.execute(
        select(
            SettlementRun,
            func.sum(SettlementItem.amount),
            func.sum(BalanceTransaction.available_delta),
        )
        .join(SettlementItem, SettlementItem.settlement_run_id == SettlementRun.id)
        .join(BalanceTransaction, BalanceTransaction.journal_id == SettlementItem.journal_id)
        .where(*runs_today)
        .group_by(SettlementRun.id)
        .order_by(SettlementRun.created_at, SettlementRun.id)
    ).all()
    # The forecast is after the receivable offset, so compare it with what the runs credited.
    settled_before_offset = sum(int(amount) for _, amount, _ in settled_rows)
    actual_settlement = sum(int(credited) for _, _, credited in settled_rows)
    receivable_offset = settled_before_offset - actual_settlement
    numbers["actualSettlement"] = actual_settlement
    numbers["actualReceivableOffsetTotal"] = receivable_offset
    numbers["settledRunCount"] = len(settled_rows)
    for run, amount, _ in settled_rows:
        if not citations.add(
            Citation(
                record_type="settlement_run",
                record_id=run.public_id,
                field_paths=("settledAmount", "status", "completedAt"),
                snapshot_sha256=(run.response_sha256 or b"").hex()
                or record_digest("settlement_run", run.public_id, {"settledAmount": int(amount)}),
            )
        ):
            break
    steps.append(
        f"Completed settlement runs in the local day settled {rupees(settled_before_offset)}, "
        f"kept {rupees(receivable_offset)} of it to repay merchant receivable from refunds, and "
        f"credited {rupees(actual_settlement)}."
    )

    if forecast is not None:
        forecast_captures = session.execute(
            select(
                Capture.id,
                SettlementForecastItem.amount,
                SettlementItem.amount,
                SettlementRun.completed_at,
            )
            .join(SettlementForecastItem, SettlementForecastItem.capture_id == Capture.id)
            .outerjoin(SettlementItem, SettlementItem.capture_id == Capture.id)
            .outerjoin(SettlementRun, SettlementRun.id == SettlementItem.settlement_run_id)
            .where(
                SettlementForecastItem.organisation_id == scope.organisation_id,
                SettlementForecastItem.environment_id == scope.environment_id,
                SettlementForecastItem.forecast_id == forecast.id,
                SettlementForecastItem.item_type == "CAPTURE",
            )
        ).all()
        forecast_capture_ids = {capture_id for capture_id, *_ in forecast_captures}
        late_refunds = _taken_from_pending(
            session,
            [
                refund
                for refund in _succeeded_refunds(
                    session, scope, start=forecast.created_at, end=as_of
                )
                if refund.capture_id in forecast_capture_ids
            ],
        )
        late_refund_total = sum(taken for _, taken in late_refunds)
        numbers["lateRefundTotal"] = late_refund_total
        numbers["lateRefundCount"] = len(late_refunds)
        for refund, _ in late_refunds:
            if not citations.add(_refund_citation(refund), require=False):
                break
        steps.append(
            f"Refunds succeeded after the forecast was recorded reduced the outcome by "
            f"{rupees(late_refund_total)} across {len(late_refunds)} refunds."
        )
        amounts: defaultdict[str, list[int]] = defaultdict(list)
        # What the day's runs settled beyond the forecast. A capture that fits no line is left for
        # the unexplained remainder.
        line = case(
            (Capture.captured_at > forecast.cutoff_at, "afterCutoffCapture"),
            (SettlementRun.completed_at <= forecast.created_at, "settledBeforeForecast"),
            (Capture.captured_at > forecast.created_at, "lateCapture"),
            else_="",
        )
        for capture_id, key, amount in session.execute(
            select(Capture.id, line, SettlementItem.amount)
            .join(SettlementItem, SettlementItem.capture_id == Capture.id)
            .join(SettlementRun, SettlementRun.id == SettlementItem.settlement_run_id)
            .where(*runs_today)
        ).all():
            if capture_id not in forecast_capture_ids:
                amounts[key].append(amount)
        refunded = _refunded_by_capture(session, scope, end=as_of)
        for capture_id, forecast_amount, settled_amount, completed_at in forecast_captures:
            if completed_at is None:
                remaining = forecast_amount - refunded.get(capture_id, 0)
                if remaining > 0:
                    amounts["notSettled"].append(remaining)
            elif completed_at < day_start:
                amounts["settledEarlier"].append(settled_amount)
            elif completed_at >= day_end:
                amounts["notSettled"].append(settled_amount)
        for key, text in (
            ("lateCapture", "Captures made after the forecast but before the cutoff added"),
            (
                "afterCutoffCapture",
                "Captures made after the cutoff but settled the same local day added",
            ),
            (
                "settledBeforeForecast",
                "Runs of the day that finished before the forecast was recorded had settled",
            ),
            ("settledEarlier", "Of the forecast, runs of an earlier day had already settled"),
            ("notSettled", "Of the forecast, the day's runs did not settle"),
        ):
            numbers[f"{key}Total"] = sum(amounts[key])
            numbers[f"{key}Count"] = len(amounts[key])
            steps.append(f"{text} {rupees(sum(amounts[key]))} across {len(amounts[key])} captures.")
        offset_change = receivable_offset - forecast.receivable_offset_total
        numbers["receivableOffsetDelta"] = offset_change
        steps.append(
            f"The runs kept {rupees(receivable_offset)} for merchant receivable where the forecast "
            f"expected {rupees(forecast.receivable_offset_total)}, a difference of "
            f"{rupees(offset_change)}."
        )
        delta = actual_settlement - forecast.expected_settlement_amount
        numbers["settlementDelta"] = delta
        steps.append(
            f"Settlement delta: actual {rupees(actual_settlement)} minus forecast "
            f"{rupees(forecast.expected_settlement_amount)} equals {rupees(delta)}."
        )
        unexplained = delta - (
            numbers["lateCaptureTotal"]
            + numbers["afterCutoffCaptureTotal"]
            + numbers["settledBeforeForecastTotal"]
            - late_refund_total
            - numbers["settledEarlierTotal"]
            - numbers["notSettledTotal"]
            - offset_change
        )
        numbers["unexplainedDelta"] = unexplained
        if unexplained:
            steps.append(f"{rupees(unexplained)} of the delta is not explained by these records.")
    else:
        numbers["settlementDelta"] = actual_settlement

    dates = {
        "questionDate": question_date.isoformat(),
        "asOf": as_of.isoformat(),
    }
    return DeterministicResult(
        intent="SETTLEMENT_LOWER",
        numbers=numbers,
        dates=dates,
        calculation_steps=tuple(steps),
        citations=tuple(citations.items),
        trace=tuple(trace),
        required_citation_ids=tuple(citations.required),
        citations_truncated=citations.truncated,
    )


def unsettled_payments(
    session: Session,
    *,
    scope: QueryScope,
    policy: SettlementPolicy,
    window: PolicyWindow,
    question_date: date,
    as_of: datetime,
) -> DeterministicResult:
    numbers = _policy_numbers(window)
    refunded = _refunded_by_capture(session, scope, end=as_of)
    # Owed to the merchant: net of fees and GST, less what refunds already took back. A fully
    # refunded capture has nothing left to settle, and no run will ever settle it.
    owed = [
        (capture, capture.net_amount - refunded.get(capture.id, 0))
        for capture in _unsettled_captures(session, scope, max_captured_at=as_of)
    ]
    captures = [capture for capture, remaining in owed if remaining > 0]
    numbers["unsettledCount"] = len(captures)
    numbers["unsettledTotal"] = sum(remaining for _, remaining in owed if remaining > 0)
    steps = [
        "Selected succeeded captures in scope with no settlement item.",
        "Subtracted what succeeded refunds took from pending and dropped captures with "
        "nothing left to settle.",
        f"Summed {rupees(numbers['unsettledTotal'])} across {len(captures)} unsettled captures.",
    ]
    citations = _CitationList()
    citations.add(_policy_citation(policy, window))
    arrivals: set[str] = set()
    intents = {
        intent.id: intent
        for intent in session.scalars(
            select(PaymentIntent).where(
                PaymentIntent.id.in_([capture.payment_intent_id for capture in captures])
            )
        )
    }
    payments: list[dict[str, object]] = []
    for capture, remaining in owed:
        if remaining <= 0:
            continue
        if not citations.add(_capture_citation(capture)):
            break
        arrival: str | None = None
        if capture.captured_at is not None:
            arrival = arrival_date(
                window, business_date_of(window, capture.captured_at)
            ).isoformat()
            arrivals.add(arrival)
        intent = intents[capture.payment_intent_id]
        payments.append(
            {
                "paymentIntentId": intent.public_id,
                "merchantReference": intent.merchant_reference,
                "amount": remaining,
                "expectedArrival": arrival,
            }
        )
    if captures:
        steps.append(
            f"Applied policy {policy.public_id} to each capture: expected arrival is the "
            f"business date plus T+{window.settlement_delay_days} with weekends "
            f"{window.weekend_handling}."
        )
    dates = {
        "questionDate": question_date.isoformat(),
        "asOf": as_of.isoformat(),
    }
    for value in sorted(arrivals):
        dates.setdefault("expectedArrival", value)
    return DeterministicResult(
        intent="UNSETTLED_PAYMENTS",
        numbers=numbers,
        dates=dates,
        calculation_steps=tuple(steps),
        citations=tuple(citations.items),
        trace=(
            "query:unsettled_captures join=(settlement_items is null) filters=(scope, "
            "status=SUCCEEDED, captured_at<=as_of)",
            "query:refund_balance_impact join=(refunds, balance_transactions by journal) "
            "filters=(scope, capture unsettled, refunded_at<=as_of)",
        ),
        required_citation_ids=tuple(citations.required),
        citations_truncated=citations.truncated,
        payments=tuple(payments),
    )


def refund_cash_impact(
    session: Session,
    *,
    scope: QueryScope,
    policy: SettlementPolicy,
    window: PolicyWindow,
    question_date: date,
    as_of: datetime,
) -> DeterministicResult:
    numbers = _policy_numbers(window)
    # The cash-impact window is the local calendar day containing the answer
    # moment, clamped to that moment; it never reaches into the future.
    day_start = datetime.combine(
        local_date_of(window, as_of), time.min, tzinfo=resolve_zone(window)
    )
    window_end = as_of
    refunds = _succeeded_refunds(session, scope, start=day_start, end=window_end)
    numbers["refundCount"] = len(refunds)
    numbers["refundTotal"] = sum(refund.amount for refund in refunds)
    reduces_pending = 0
    draws_available = 0
    creates_receivable = 0
    citations = _CitationList()
    citations.add(_policy_citation(policy, window))
    deltas_by_journal: dict[uuid.UUID | None, list[BalanceTransaction]] = {}
    if refunds:
        for delta in session.scalars(
            select(BalanceTransaction).where(
                BalanceTransaction.organisation_id == scope.organisation_id,
                BalanceTransaction.environment_id == scope.environment_id,
                BalanceTransaction.merchant_account_id == scope.merchant_account_id,
                BalanceTransaction.journal_id.in_([refund.journal_id for refund in refunds]),
                BalanceTransaction.transaction_type == "REFUND",
            )
        ).all():
            deltas_by_journal.setdefault(delta.journal_id, []).append(delta)
    # Every refund counts toward the sums, including those past the citation limit.
    for refund in refunds:
        deltas = deltas_by_journal.get(refund.journal_id, [])
        for delta in deltas:
            reduces_pending += abs(delta.pending_delta)
            draws_available += abs(delta.available_delta)
            creates_receivable += delta.receivable_delta
        if not citations.truncated:
            citations.add(
                _refund_citation(refund), *(_balance_transaction_citation(item) for item in deltas)
            )
    numbers["reducesPendingPayable"] = reduces_pending
    numbers["drawsAvailablePayable"] = draws_available
    numbers["createsReceivable"] = creates_receivable
    steps = [
        f"Selected refunds that succeeded between local midnight {day_start.isoformat()} "
        f"and {window_end.isoformat()}.",
        "Joined each refund journal to its immutable balance transaction projection.",
        f"Cash impact: {rupees(reduces_pending)} reduced pending payable, "
        f"{rupees(draws_available)} drew from available payable, and "
        f"{rupees(creates_receivable)} created merchant receivable.",
    ]
    return DeterministicResult(
        intent="REFUND_IMPACT",
        numbers=numbers,
        dates={
            "questionDate": question_date.isoformat(),
            "windowStart": day_start.isoformat(),
            "windowEnd": window_end.isoformat(),
        },
        calculation_steps=tuple(steps),
        citations=tuple(citations.items),
        trace=(
            "query:refund_balance_impact join=(refunds, balance_transactions by journal) "
            "filters=(scope, status=SUCCEEDED, refunded_at in local day)",
        ),
        required_citation_ids=tuple(citations.required),
        citations_truncated=citations.truncated,
    )


def expected_arrival_tomorrow(
    session: Session,
    *,
    scope: QueryScope,
    policy: SettlementPolicy,
    window: PolicyWindow,
    question_date: date,
    as_of: datetime,
) -> DeterministicResult:
    # "Tomorrow" is the next settlement business date after the operator's
    # local calendar day, independent of the cutoff roll-forward.
    local_today = local_date_of(window, as_of)
    business_date = next_business_date(window, local_today)
    cutoff = cutoff_at(window, business_date)
    arrival = arrival_date(window, business_date)
    numbers = _policy_numbers(window)
    captures = _unsettled_captures(session, scope, max_captured_at=cutoff)
    # Settlement pays the merchant's net (gross minus platform fee and GST).
    capture_total = sum(capture.net_amount for capture in captures)
    refunds = _pending_refunds(session, scope, end=cutoff)
    refund_total = sum(taken for _, taken in refunds)
    receivable = _receivable_balance(session, scope, as_of=as_of)
    offset = min(receivable, max(0, capture_total - refund_total))
    expected = capture_total - refund_total - offset
    numbers["expectedCaptureTotal"] = capture_total
    numbers["expectedCaptureCount"] = len(captures)
    numbers["expectedRefundTotal"] = refund_total
    numbers["openReceivable"] = receivable
    numbers["receivableOffsetTotal"] = offset
    numbers["expectedSettlement"] = expected
    steps = [
        f"The next business date is {business_date.isoformat()}, with cutoff {cutoff.isoformat()}.",
        f"Eligible unsettled captures total {rupees(capture_total)} "
        f"across {len(captures)} captures.",
        f"Succeeded refunds took {rupees(refund_total)} of those captures back from pending.",
        f"Open receivable of {rupees(receivable)} offsets the payout by {rupees(offset)}.",
        f"Expected settlement: {rupees(capture_total)} - {rupees(refund_total)} - "
        f"{rupees(offset)} = {rupees(expected)} arriving {arrival.isoformat()}.",
    ]
    citations = _CitationList()
    citations.add(_policy_citation(policy, window))
    for capture in captures:
        if not citations.add(_capture_citation(capture)):
            break
    for refund, _ in refunds:
        if not citations.add(_refund_citation(refund), require=False):
            break
    return DeterministicResult(
        intent="ARRIVAL_TOMORROW",
        numbers=numbers,
        dates={
            "questionDate": question_date.isoformat(),
            "businessDate": business_date.isoformat(),
            "cutoffAt": cutoff.isoformat(),
            "expectedArrival": arrival.isoformat(),
        },
        calculation_steps=tuple(steps),
        citations=tuple(citations.items),
        trace=(
            "query:unsettled_captures join=(settlement_items is null) filters=(scope, "
            "captured_at<=next_cutoff)",
        ),
        required_citation_ids=tuple(citations.required),
        citations_truncated=citations.truncated,
    )


INTENT_QUERIES = {
    "SETTLEMENT_LOWER": why_lower_settlement,
    "UNSETTLED_PAYMENTS": unsettled_payments,
    "REFUND_IMPACT": refund_cash_impact,
    "ARRIVAL_TOMORROW": expected_arrival_tomorrow,
}
