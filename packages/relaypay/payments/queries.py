"""Merchant reads added by /api/v2: customers, refunds, and payments with their status."""

import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from relaypay.contracts import (
    CustomerPage,
    CustomerView,
    PaymentIntentPageV2,
    PaymentIntentSummaryV2,
    PaymentStatus,
    RefundPage,
    RefundView,
)
from relaypay.errors import not_found
from relaypay.pagination import newest_page
from relaypay.payments.models import Customer, PaymentIntent, Refund
from relaypay.provider_operations.models import ProviderOperation


def _customer_view(customer: Customer) -> CustomerView:
    return CustomerView(
        id=customer.public_id,
        merchantCustomerReference=customer.merchant_customer_reference,
        displayName=customer.display_name,
        createdAt=customer.created_at.isoformat(),
    )


def read_customer(
    session: Session, *, organisation_id: uuid.UUID, environment_id: uuid.UUID, public_id: str
) -> CustomerView:
    customer = session.scalar(
        select(Customer).where(
            Customer.organisation_id == organisation_id,
            Customer.environment_id == environment_id,
            Customer.public_id == public_id,
        )
    )
    if customer is None:
        raise not_found("Customer")
    return _customer_view(customer)


def list_customers(
    session: Session,
    *,
    organisation_id: uuid.UUID,
    environment_id: uuid.UUID,
    merchant_customer_reference: str | None,
    limit: int,
    after: str | None,
    cursor_secret: str,
) -> CustomerPage:
    statement = select(Customer).where(
        Customer.organisation_id == organisation_id, Customer.environment_id == environment_id
    )
    if merchant_customer_reference is not None:
        statement = statement.where(
            Customer.merchant_customer_reference == merchant_customer_reference
        )
    customers, next_cursor = newest_page(
        session,
        statement,
        Customer,
        limit=limit,
        after=after,
        filters={"list": "customers", "merchantCustomerReference": merchant_customer_reference},
        secret=cursor_secret,
    )
    return CustomerPage(data=[_customer_view(item) for item in customers], nextCursor=next_cursor)


def list_payments_by_status(
    session: Session,
    *,
    organisation_id: uuid.UUID,
    environment_id: uuid.UUID,
    status: PaymentStatus | None,
    merchant_reference: str | None,
    limit: int,
    after: str | None,
    cursor_secret: str,
) -> PaymentIntentPageV2:
    statement = select(PaymentIntent).where(
        PaymentIntent.organisation_id == organisation_id,
        PaymentIntent.environment_id == environment_id,
    )
    if status is not None:
        statement = statement.where(PaymentIntent.status == status)
    if merchant_reference is not None:
        statement = statement.where(PaymentIntent.merchant_reference == merchant_reference)
    payments, next_cursor = newest_page(
        session,
        statement,
        PaymentIntent,
        limit=limit,
        after=after,
        filters={"list": "payments", "status": status, "merchantReference": merchant_reference},
        secret=cursor_secret,
    )
    customer_ids: dict[uuid.UUID, str] = dict(
        session.execute(
            select(Customer.id, Customer.public_id).where(
                Customer.id.in_({payment.customer_id for payment in payments})
            )
        )
        .tuples()
        .all()
    )
    return PaymentIntentPageV2(
        data=[
            PaymentIntentSummaryV2(
                id=payment.public_id,
                merchantReference=payment.merchant_reference,
                customerId=customer_ids[payment.customer_id],
                amount=payment.amount,
                currency="INR",
                status=payment.status,
                createdAt=payment.created_at.isoformat(),
            )
            for payment in payments
        ],
        nextCursor=next_cursor,
    )


def _iso(moment: datetime | None) -> str | None:
    return None if moment is None else moment.isoformat()


def list_refunds(
    session: Session,
    *,
    organisation_id: uuid.UUID,
    environment_id: uuid.UUID,
    payment_public_id: str,
    limit: int,
    after: str | None,
    cursor_secret: str,
) -> RefundPage:
    payment_id = session.scalar(
        select(PaymentIntent.id).where(
            PaymentIntent.organisation_id == organisation_id,
            PaymentIntent.environment_id == environment_id,
            PaymentIntent.public_id == payment_public_id,
        )
    )
    if payment_id is None:
        raise not_found("Payment intent")
    refunds, next_cursor = newest_page(
        session,
        select(Refund).where(
            Refund.organisation_id == organisation_id, Refund.payment_intent_id == payment_id
        ),
        Refund,
        limit=limit,
        after=after,
        filters={"list": "refunds", "paymentIntentId": payment_public_id},
        secret=cursor_secret,
    )
    operation_ids: dict[uuid.UUID, str] = dict(
        session.execute(
            select(ProviderOperation.id, ProviderOperation.public_id).where(
                ProviderOperation.id.in_({refund.provider_operation_id for refund in refunds})
            )
        )
        .tuples()
        .all()
    )
    return RefundPage(
        data=[
            RefundView(
                id=refund.public_id,
                paymentIntentId=payment_public_id,
                merchantRefundReference=refund.merchant_refund_reference,
                operationId=operation_ids[refund.provider_operation_id],
                amount=refund.amount,
                currency="INR",
                status=refund.status,
                failureCode=refund.failure_code,
                createdAt=refund.created_at.isoformat(),
                refundedAt=_iso(refund.refunded_at),
            )
            for refund in refunds
        ],
        nextCursor=next_cursor,
    )
