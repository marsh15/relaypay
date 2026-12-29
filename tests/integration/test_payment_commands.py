import threading
import uuid
from collections.abc import Iterator

import pytest
from relaypay.contracts import PaymentIntentCreate
from relaypay.database import build_engine, build_session_factory
from relaypay.errors import RelayPayError
from relaypay.idempotency import Fingerprint, build_fingerprint, digest_secret
from relaypay.identity.models import Organisation
from relaypay.ids import new_public_id
from relaypay.payments.models import Customer
from relaypay.payments.service import (
    HTTPResult,
    create_payment_intent,
)
from relaypay.provider_operations.models import IdempotencyRecord
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from tests.support.db import relaypay_database_url

pytestmark = pytest.mark.integration

DATABASE_URL = relaypay_database_url()
KEY_PEPPER = "payment-command-test-pepper"


@pytest.fixture
def factory() -> Iterator[sessionmaker[Session]]:
    engine = build_engine(DATABASE_URL, application_name="payment-command-tests")
    session_factory = build_session_factory(engine)
    yield session_factory
    engine.dispose()


@pytest.fixture
def merchant(factory: sessionmaker[Session]) -> tuple[uuid.UUID, Customer]:
    with factory() as session, session.begin():
        organisation = Organisation(
            public_id=new_public_id("org"), name="Payment command tests", status="ACTIVE"
        )
        session.add(organisation)
        session.flush()
        customer = Customer(
            public_id=new_public_id("cus"),
            organisation_id=organisation.id,
            merchant_customer_reference=f"customer-{uuid.uuid4().hex}",
            display_name="Synthetic customer",
        )
        session.add(customer)
    return organisation.id, customer


def _payment_payload(
    customer: Customer, merchant_reference: str, amount: int = 100_000
) -> PaymentIntentCreate:
    return PaymentIntentCreate(
        customer_id=customer.public_id,
        merchant_reference=merchant_reference,
        amount=amount,
        currency="INR",
    )


def _payment_fingerprint(payload: PaymentIntentCreate) -> Fingerprint:
    return build_fingerprint(
        api_version="v1",
        method="POST",
        route_template="/payment_intents",
        path_params={},
        body=payload,
    )


def test_payment_creation_replays_exact_bytes_and_rejects_a_reused_key(
    factory: sessionmaker[Session], merchant: tuple[uuid.UUID, Customer]
) -> None:
    organisation_id, customer = merchant
    payload = _payment_payload(customer, f"order-{uuid.uuid4().hex}")
    fingerprint = _payment_fingerprint(payload)
    key = f"payment-key-{uuid.uuid4().hex}"

    created = create_payment_intent(
        factory,
        organisation_id=organisation_id,
        payload=payload,
        idempotency_key=key,
        fingerprint=fingerprint,
        key_pepper=KEY_PEPPER,
    )
    replayed = create_payment_intent(
        factory,
        organisation_id=organisation_id,
        payload=payload,
        idempotency_key=key,
        fingerprint=fingerprint,
        key_pepper=KEY_PEPPER,
    )
    assert replayed.status_code == created.status_code == 201
    assert replayed.body == created.body
    assert replayed.headers["Idempotency-Replayed"] == "true"

    changed = payload.model_copy(update={"amount": payload.amount + 1})
    with pytest.raises(RelayPayError) as reused:
        create_payment_intent(
            factory,
            organisation_id=organisation_id,
            payload=changed,
            idempotency_key=key,
            fingerprint=_payment_fingerprint(changed),
            key_pepper=KEY_PEPPER,
        )
    assert reused.value.code == "IDEMPOTENCY_KEY_REUSED"


def test_different_keys_same_merchant_reference_race_commits_no_losing_key(
    factory: sessionmaker[Session], merchant: tuple[uuid.UUID, Customer]
) -> None:
    organisation_id, customer = merchant
    payload = _payment_payload(customer, f"reference-race-{uuid.uuid4().hex}")
    fingerprint = _payment_fingerprint(payload)
    keys = [f"key-a-{uuid.uuid4().hex}", f"key-b-{uuid.uuid4().hex}"]
    barrier = threading.Barrier(2)
    outcomes: list[int | str] = []
    outcome_lock = threading.Lock()

    def worker(key: str) -> None:
        barrier.wait()
        try:
            value: int | str = create_payment_intent(
                factory,
                organisation_id=organisation_id,
                payload=payload,
                idempotency_key=key,
                fingerprint=fingerprint,
                key_pepper=KEY_PEPPER,
            ).status_code
        except RelayPayError as error:
            value = error.code
        with outcome_lock:
            outcomes.append(value)

    threads = [threading.Thread(target=worker, args=(key,)) for key in keys]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert sorted(outcomes, key=str) == sorted([201, "MERCHANT_REFERENCE_CONFLICT"], key=str)
    with factory() as session, session.begin():
        digests = [digest_secret(key, KEY_PEPPER) for key in keys]
        assert (
            session.scalar(
                select(func.count())
                .select_from(IdempotencyRecord)
                .where(
                    IdempotencyRecord.organisation_id == organisation_id,
                    IdempotencyRecord.key_digest.in_(digests),
                )
            )
            == 1
        )


def test_a_payment_stored_before_the_amount_limit_still_replays(
    factory: sessionmaker[Session],
    merchant: tuple[uuid.UUID, Customer],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    organisation_id, customer = merchant

    def create(amount: int) -> HTTPResult:
        payload = PaymentIntentCreate(
            customer_id=customer.public_id, merchant_reference="large", amount=amount
        )
        return create_payment_intent(
            factory,
            organisation_id=organisation_id,
            payload=payload,
            idempotency_key="limit-replay",
            fingerprint=build_fingerprint(
                api_version="v1",
                method="POST",
                route_template="/payment_intents",
                path_params={},
                body=payload,
            ),
            key_pepper=KEY_PEPPER,
        )

    first = create(5_000)
    monkeypatch.setattr("relaypay.payments.service.MAX_PAYMENT_AMOUNT", 1_000)
    again = create(5_000)
    assert (again.status_code, again.body, again.replayed) == (201, first.body, True)
    with pytest.raises(RelayPayError) as reused:
        create(6_000)
    assert reused.value.code == "IDEMPOTENCY_KEY_REUSED"
