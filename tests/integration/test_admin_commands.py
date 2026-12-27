"""An administrator's Idempotency-Key is honoured, and the operator lists name what they show."""

import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from relaypay.contracts import EmptyCommand
from relaypay.fees.service import active_fee_schedule
from relaypay.idempotency import build_fingerprint
from relaypay.identity.admin_commands import run_admin_command
from relaypay.identity.models import AdminCommandAnswer
from relaypay.provider_operations.recovery import claim_specific_operation, recover_claim
from sqlalchemy import delete
from sqlalchemy.exc import DBAPIError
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
    settle,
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


def test_a_new_forecast_lists_what_is_unsettled_now(
    admin: TestClient, world: World, factory: sessionmaker[Session]
) -> None:
    """Two customers who pay the same price used to look like a repeated request."""
    assert _policy(admin, world, uuid.uuid4().hex, 23).status_code == 201
    url = _url(world, f"/merchant-accounts/{world.merchant_public_id}/settlement-forecasts")

    def forecast() -> tuple[int, set[str]]:
        made = admin.post(url, headers={"Idempotency-Key": uuid.uuid4().hex}).json()
        detail = admin.get(_url(world, f"/settlement-forecasts/{made['id']}")).json()
        return made["sequence"], {item["captureId"] for item in detail["items"]}

    paid_payment(factory, world, FakeProvider(), amount=49_900)
    _, settled = forecast()
    settle(factory, world)
    paid_payment(factory, world, FakeProvider(), amount=49_900)
    sequence, unsettled = forecast()

    assert sequence == 2
    assert len(unsettled) == 1 and unsettled.isdisjoint(settled)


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


def test_the_fee_list_says_which_version_each_account_pays(
    admin: TestClient, world: World, factory: sessionmaker[Session]
) -> None:
    """The rule is not obvious from the versions: a later one can start first."""
    url = _url(world, f"/merchant-accounts/{world.merchant_public_id}/fee-schedules")
    account = {"merchantAccountId": world.merchant_public_id}

    def append(mdr_bps: int, starts_in_days: int | None) -> None:
        body: dict[str, object] = {"mdrBps": mdr_bps}
        if starts_in_days is not None:
            starts = datetime.now(UTC) + timedelta(days=starts_in_days)
            body["effectiveFrom"] = starts.isoformat()
        response = admin.post(url, headers={"Idempotency-Key": uuid.uuid4().hex}, json=body)
        assert response.status_code == 201, response.text

    def statuses(**filters: str) -> dict[int, str]:
        rows = admin.get(_url(world, "/operations/fee-schedules"), params=account | filters)
        return {item["version"]: item["status"] for item in rows.json()["data"]}

    append(200, None)
    append(210, 10)
    append(220, 5)
    assert statuses() == {1: "IN_EFFECT", 2: "REPLACED", 3: "SCHEDULED"}
    append(230, None)
    assert statuses() == {1: "REPLACED", 2: "REPLACED", 3: "REPLACED", 4: "IN_EFFECT"}
    assert statuses(status="IN_EFFECT") == {4: "IN_EFFECT"}
    with factory() as session, session.begin():
        applied = active_fee_schedule(session, world.merchant_account_id)
        assert applied is not None and applied.version == 4


def test_lists_can_be_narrowed_to_one_merchant_account(
    admin: TestClient, world: World, factory: sessionmaker[Session]
) -> None:
    fund_available(factory, world, FakeProvider(), 100_000)
    request_payout(factory, world, make_beneficiary(factory, world), 40_000)
    other = admin.post(
        _url(world, "/merchant-accounts"), json={"reference": "second", "name": "Second"}
    ).json()["id"]

    def listed(resource: str, account: str) -> Any:
        return admin.get(
            _url(world, f"/operations/{resource}"), params={"merchantAccountId": account}
        )

    for resource in ("payments", "payouts", "settlements"):
        assert len(listed(resource, world.merchant_public_id).json()["data"]) == 1, resource
        assert listed(resource, other).json()["data"] == [], resource
    [run] = listed("settlements", world.merchant_public_id).json()["data"]
    assert run["merchantAccountId"] == world.merchant_public_id
    unknown = listed("payouts", "mac_" + "0" * 32)
    assert (unknown.status_code, unknown.json()["error"]["code"]) == (404, "RESOURCE_NOT_FOUND")
    unsupported = listed("journals", world.merchant_public_id)
    assert unsupported.json()["error"]["code"] == "VALIDATION_ERROR"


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


def test_a_command_repeated_while_the_first_copy_still_runs_takes_effect_once(
    factory: sessionmaker[Session], world: World
) -> None:
    scope = (world.organisation_id, world.environment_id)
    ran: list[str] = []

    def send(name: str, meanwhile: Callable[[], object] = lambda: None) -> tuple[bytes, bool]:
        def command(*_: object) -> dict[str, object]:
            ran.append(name)
            if len(ran) == 1:
                meanwhile()
            return {"answeredBy": name}

        return run_admin_command(
            factory,
            scope=lambda _: scope,
            idempotency_key="sent-twice",
            key_pepper="admin-command-tests-pepper",
            fingerprint=build_fingerprint(
                api_version="admin-v1",
                method="POST",
                route_template="/settlement-policies",
                path_params={},
                body=EmptyCommand(),
            ),
            command=command,
        )

    answers: list[tuple[bytes, bool]] = []
    slow = send("the slow copy", meanwhile=lambda: answers.append(send("the quick copy")))

    assert answers == [(b'{"answeredBy":"the quick copy"}', False)]
    assert slow == (b'{"answeredBy":"the quick copy"}', True)
    assert ran == ["the slow copy", "the quick copy"]  # the slow copy's work was rolled back
    with (
        factory() as session,
        pytest.raises(DBAPIError) as refused,
        session.begin(),
    ):
        session.execute(
            delete(AdminCommandAnswer).where(
                AdminCommandAnswer.environment_id == world.environment_id
            )
        )
    assert getattr(refused.value.orig, "sqlstate", None) == "55000"  # a stored answer never changes
