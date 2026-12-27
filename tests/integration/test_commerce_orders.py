"""How the synthetic store settles an order from payment events that repeat, reorder or fail."""

import json
import uuid
from collections.abc import Iterator

import pytest
from relaypay.database import build_engine, build_session_factory
from relaypay.errors import RelayPayError
from relaypay.mock_commerce.models import CommerceAccount, CommerceOrder, CommercePaymentLink
from relaypay.mock_commerce.service import create_order, link_payment, synchronize_event
from sqlalchemy import update
from sqlalchemy.orm import Session, sessionmaker

from tests.support.db import commerce_database_url
from tests.support.overlap import overlapping

pytestmark = pytest.mark.integration

COMMERCE_URL = commerce_database_url()
APPLICATION = "commerce-orders-test"
CAPTURED, FAILED, REFUNDED = "payment.captured.v1", "payment.failed.v1", "refund.succeeded.v1"


class Order:
    """One 20,000-paise order of its own account."""

    def __init__(self, factory: sessionmaker[Session]) -> None:
        self.factory = factory
        account_id = f"commerce_{uuid.uuid4().hex}"
        with factory() as session, session.begin():
            session.add(
                CommerceAccount(public_id=account_id, name="Orders", signing_secret_digest=b"test")
            )
        self.order = create_order(
            factory,
            account_public_id=account_id,
            external_reference=uuid.uuid4().hex,
            total_amount=20_000,
        )

    def link(self, amount: int = 20_000, payment_id: str | None = None) -> str:
        payment_id = payment_id or f"pay_{uuid.uuid4().hex}"
        link_payment(
            self.factory,
            order_public_id=self.order.public_id,
            relaypay_payment_id=payment_id,
            amount=amount,
        )
        return payment_id

    def receive(self, payment_id: str, event_type: str, **fields: int) -> str:
        """Apply one event and return the order's status."""
        body = json.dumps({"paymentId": payment_id, "type": event_type, **fields}).encode()
        synchronize_event(self.factory, body, uuid.uuid4().hex)
        with self.factory() as session, session.begin():
            return session.get_one(CommerceOrder, self.order.id).status


@pytest.fixture
def order() -> Iterator[Order]:
    engine = build_engine(COMMERCE_URL, application_name=APPLICATION)
    try:
        yield Order(build_session_factory(engine))
    finally:
        engine.dispose()


def test_a_capture_that_arrives_after_its_refund_leaves_the_order_refunded(order: Order) -> None:
    payment = order.link()

    assert order.receive(payment, REFUNDED) == "REFUNDED"
    assert order.receive(payment, CAPTURED) == "REFUNDED"


def test_a_refund_before_the_other_payment_does_not_refund_the_whole_order(order: Order) -> None:
    first, second = order.link(10_000), order.link(10_000)

    assert order.receive(first, REFUNDED) == "OPEN"
    assert order.receive(first, CAPTURED) == "OPEN"
    assert order.receive(second, CAPTURED) == "PAID"
    assert order.receive(second, REFUNDED) == "REFUNDED"


def test_a_partial_refund_leaves_the_order_paid(order: Order) -> None:
    payment = order.link()
    assert order.receive(payment, CAPTURED) == "PAID"

    # The event carries the total refunded so far, so repeats and reordering do no harm.
    assert order.receive(payment, REFUNDED, refundedAmount=5_000) == "PAID"
    assert order.receive(payment, REFUNDED, refundedAmount=5_000) == "PAID"
    assert order.receive(payment, REFUNDED, refundedAmount=20_000) == "REFUNDED"
    assert order.receive(payment, REFUNDED, refundedAmount=5_000) == "REFUNDED"


def test_a_failed_payment_frees_its_amount_for_another(order: Order) -> None:
    failed = order.link()
    with pytest.raises(RelayPayError) as blocked:
        order.link()
    assert blocked.value.code == "COMMERCE_TOTAL_MISMATCH"  # it may still be captured

    assert order.receive(failed, FAILED) == "OPEN"
    assert order.receive(failed, FAILED) == "OPEN"
    assert order.receive(order.link(), CAPTURED) == "PAID"


@pytest.mark.parametrize("event_type", [CAPTURED, FAILED, REFUNDED])
def test_an_event_that_arrives_before_its_link_is_asked_for_again(
    order: Order, event_type: str
) -> None:
    payment = f"pay_{uuid.uuid4().hex}"
    with pytest.raises(RelayPayError) as early:
        order.receive(payment, event_type)
    assert early.value.code == "COMMERCE_PAYMENT_LINK_NOT_FOUND"  # the worker retries it

    order.link(payment_id=payment)

    expected = {CAPTURED: "PAID", FAILED: "OPEN", REFUNDED: "REFUNDED"}
    assert order.receive(payment, event_type) == expected[event_type]


def test_two_payments_that_arrive_together_pay_the_order(order: Order) -> None:
    first, second = order.link(12_000), order.link(8_000)

    def first_is_paid(session: Session) -> None:
        session.get_one(CommerceOrder, order.order.id, with_for_update=True)
        session.execute(
            update(CommercePaymentLink)
            .where(CommercePaymentLink.relaypay_payment_id == first)
            .values(status="PAID")
        )

    assert (
        overlapping(
            order.factory, APPLICATION, first_is_paid, lambda: order.receive(second, CAPTURED)
        )
        == "PAID"
    )


def test_a_refunded_order_can_be_paid_again(order: Order) -> None:
    first = order.link()
    order.receive(first, CAPTURED)
    assert order.receive(first, REFUNDED) == "REFUNDED"

    again = order.link()

    assert order.receive(again, CAPTURED) == "PAID"
    # A payment that holds the money is still protected against a second link.
    assert order.receive(again, FAILED) == "PAID"
    with pytest.raises(RelayPayError):
        order.link()
