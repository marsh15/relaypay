"""An administrator's Idempotency-Key is honoured, and the operator lists name what they show."""

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from relaypay.provider_operations.recovery import claim_specific_operation, recover_claim
from sqlalchemy.orm import Session, sessionmaker

from tests.support.db import relaypay_factory, require_postgres
from tests.support.fake_provider import FakeProvider, Outcome
from tests.support.operator_http import admin_client, console_user
from tests.support.world import (
    World,
    authorize,
    build_world,
    create_payment,
    fund_available,
    make_beneficiary,
    paid_payment,
    request_payout,
)

pytestmark = pytest.mark.integration


@pytest.fixture
def factory() -> Iterator[sessionmaker[Session]]:
    require_postgres()
    with relaypay_factory("admin-command-tests") as session_factory:
        yield session_factory


@pytest.fixture
def world(factory: sessionmaker[Session]) -> World:
    return build_world(factory, label="admin-commands")


@pytest.fixture
def admin(factory: sessionmaker[Session], world: World) -> Iterator[TestClient]:
    with admin_client(console_user(factory, world, role="ORGANISATION_ADMIN")) as client:
        yield client


def _url(world: World, path: str) -> str:
    return f"/api/admin/v1/environments/{world.environment_public_id}{path}"


def _policy(admin: TestClient, world: World, key: str, cutoff_hour: int) -> Any:
    return admin.post(
        _url(world, "/settlement-policies"),
        headers={"Idempotency-Key": key},
        json={
            "merchantAccountId": world.merchant_public_id,
            "timezone": "Asia/Kolkata",
            "cutoffHour": cutoff_hour,
            "cutoffMinute": 0,
            "settlementDelayDays": 1,
            "weekendHandling": "SKIP",
        },
    )


def test_a_late_retry_of_an_old_policy_does_not_bring_it_back(
    admin: TestClient, world: World
) -> None:
    first_key = uuid.uuid4().hex
    first = _policy(admin, world, first_key, 15)
    second = _policy(admin, world, uuid.uuid4().hex, 18)

    retried = _policy(admin, world, first_key, 15)

    assert (retried.status_code, retried.content) == (201, first.content)
    assert retried.headers["Idempotency-Replayed"] == "true"
    active = [
        item["id"]
        for item in admin.get(_url(world, "/settlement-policies")).json()
        if item["status"] == "ACTIVE"
    ]
    assert active == [second.json()["id"]]
    reused = _policy(admin, world, first_key, 9)
    assert (reused.status_code, reused.json()["error"]["code"]) == (409, "IDEMPOTENCY_KEY_REUSED")


def test_a_repeated_forecast_request_records_one_forecast(
    admin: TestClient, world: World, factory: sessionmaker[Session]
) -> None:
    assert _policy(admin, world, uuid.uuid4().hex, 23).status_code == 201
    url = _url(world, f"/merchant-accounts/{world.merchant_public_id}/settlement-forecasts")
    headers = {"Idempotency-Key": uuid.uuid4().hex}
    first = admin.post(url, headers=headers)
    paid_payment(factory, world, FakeProvider(), amount=70_000)
    assert admin.post(url, headers=headers).content == first.content


def test_an_administrator_sets_the_fee_of_later_captures(
    admin: TestClient, world: World, factory: sessionmaker[Session]
) -> None:
    """Fees existed in the ledger, but nothing except tests could create a fee schedule."""
    url = _url(world, f"/merchant-accounts/{world.merchant_public_id}/fee-schedules")
    terms = {"mdrBps": 200, "fixedPaise": 300, "minFeePaise": 100, "maxFeePaise": 5_000}
    key = {"Idempotency-Key": uuid.uuid4().hex}

    created = admin.post(url, headers=key, json=terms)

    assert created.status_code == 201, created.text
    assert admin.post(url, headers=key, json=terms).json()["version"] == 1
    paid_payment(factory, world, FakeProvider(), amount=100_000)
    balances = admin.get(
        _url(world, f"/merchant-accounts/{world.merchant_public_id}/balances")
    ).json()
    fee = 2_000 + 300
    assert balances["pending"] == 100_000 - fee - fee * 18 // 100
    listed = admin.get(_url(world, "/operations/fee-schedules")).json()["data"]
    assert [(item["version"], item["mdrBps"], item["gstBps"]) for item in listed] == [
        (1, 200, 1_800)
    ]
    for change, code in (
        ({"minFeePaise": 9_000}, "VALIDATION_ERROR"),
        ({"effectiveFrom": "2020-01-01T00:00:00Z"}, "FEE_SCHEDULE_IN_THE_PAST"),
    ):
        refused = admin.post(
            url, headers={"Idempotency-Key": uuid.uuid4().hex}, json=terms | change
        )
        assert (refused.status_code, refused.json()["error"]["code"]) == (422, code)


def test_operations_awaiting_review_can_be_found_and_cleared(
    admin: TestClient, world: World, factory: sessionmaker[Session]
) -> None:
    """Clearing one needs its id, which no list showed."""
    provider = FakeProvider(default=Outcome.PENDING)
    payment = create_payment(factory, world, amount=64_000)
    operation = authorize(factory, world, payment, provider)
    for _ in range(5):
        claim = claim_specific_operation(
            factory, organisation_id=world.organisation_id, operation_public_id=operation
        )
        recover_claim(
            factory,
            claim=claim,
            provider_account_id=world.provider_account_id,
            provider_signing_secret=world.provider_signing_secret,
            transport=provider,
        )

    queue = admin.get(
        _url(world, "/operations/provider-operations"), params={"status": "REQUIRES_REVIEW"}
    ).json()["data"]

    assert [
        (item["id"], item["kind"], item["amount"], item["paymentIntentId"], item["reviewReason"])
        for item in queue
    ] == [(operation, "AUTHORIZE", 64_000, payment, "PROVIDER_INDETERMINATE")]
    unknown = admin.get(
        _url(world, "/operations/provider-operations"), params={"status": "captured"}
    )
    assert unknown.json()["error"]["code"] == "VALIDATION_ERROR"


def test_the_audit_log_shows_what_happened_to_the_organisation_itself(
    admin: TestClient, world: World
) -> None:
    """Sign-ins and membership changes were stored where no list could read them."""
    entries = admin.get(_url(world, "/operations/audit-logs")).json()["data"]
    assert ("SESSION_LOGIN", "ORGANISATION") in {
        (item["action"], item["scope"]) for item in entries
    }


def test_lists_name_records_by_the_ids_their_pages_use(
    admin: TestClient, world: World, factory: sessionmaker[Session]
) -> None:
    fund_available(factory, world, FakeProvider(), 100_000)
    beneficiary = make_beneficiary(factory, world)
    request_payout(factory, world, beneficiary, 40_000)

    movements = admin.get(
        _url(world, f"/merchant-accounts/{world.merchant_public_id}/balance-transactions")
    ).json()
    journal = admin.get(_url(world, f"/journals/{movements[0]['journalId']}"))
    assert journal.status_code == 200, journal.text

    [payout] = admin.get(_url(world, "/operations/payouts")).json()["data"]
    assert (payout["merchantAccountId"], payout["beneficiaryId"], payout["attemptNumber"]) == (
        world.merchant_public_id,
        beneficiary,
        1,
    )
    [key] = admin.get(_url(world, "/operations/api-keys")).json()["data"]
    assert [
        (version["version"], version["prefix"], version["status"]) for version in key["versions"]
    ] == [(1, world.api_key.split(".", 1)[0], "ACTIVE")]
