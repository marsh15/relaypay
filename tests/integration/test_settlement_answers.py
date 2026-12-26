"""What the settlement answers say when a day went differently from its forecast."""

import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from relaypay.agent_runtime.models import WorkflowRun, WorkflowStep
from relaypay.contracts import EmptyCommand
from relaypay.errors import RelayPayError
from relaypay.idempotency import build_fingerprint
from relaypay.identity.models import Environment, Organisation
from relaypay.identity.security import Principal
from relaypay.merchant_balances.models import MerchantAccount
from relaypay.merchant_balances.service import run_settlement
from relaypay.money import format_rupees
from relaypay.settlement_intelligence import execution, service
from relaypay.settlement_intelligence.models import SettlementForecast, SettlementQuestion
from relaypay.settlement_intelligence.service import (
    PolicyWindow,
    create_policy,
    ensure_default_policy,
    record_pre_cutoff_forecast,
)
from relaypay.settlement_intelligence.windows import resolve_zone
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from tests.integration.test_m13_settlement_intelligence import (
    QUESTION_ARRIVAL,
    QUESTION_LOWER,
    QUESTION_UNSETTLED,
    QUESTION_UNSUPPORTED,
    _answer_numbers,
    _ask,
    _organisation,
    _successful_capture,
    _successful_refund,
)
from tests.support.db import relaypay_factory, require_postgres
from tests.support.m13_clock import SCENARIO_ANCHOR

pytestmark = pytest.mark.integration

Tenant = tuple[Organisation, Environment, MerchantAccount]


@pytest.fixture
def factory() -> Iterator[sessionmaker[Session]]:
    require_postgres()
    with relaypay_factory("settlement-answers") as session_factory:
        yield session_factory


@pytest.fixture
def tenant(factory: sessionmaker[Session]) -> Tenant:
    return _organisation(factory, "Settlement answers")


def _scope(tenant: Tenant) -> dict[str, uuid.UUID]:
    organisation, environment, account = tenant
    return {
        "organisation_id": organisation.id,
        "environment_id": environment.id,
        "merchant_account_id": account.id,
    }


def _midday_policy(
    factory: sessionmaker[Session], tenant: Tenant, *, cutoff_hour: int
) -> PolicyWindow:
    """A policy in a zone where it is about midday now.

    Settlement runs are stamped by the real clock, so this keeps the run, the forecast and the
    question on one local day whenever the suite runs.
    """
    hours_to_midday = 12 - datetime.now(UTC).hour
    window = PolicyWindow(f"Etc/GMT{-hours_to_midday:+d}", cutoff_hour, 0, 1, "INCLUDE")
    with factory() as session, session.begin():
        create_policy(session, **_scope(tenant), window=window)
    return window


def _today_at(window: PolicyWindow, hour: int) -> datetime:
    today = datetime.now(resolve_zone(window)).date()
    return datetime.combine(today, time(hour), tzinfo=resolve_zone(window))


def _forecast(
    factory: sessionmaker[Session], tenant: Tenant, moment: datetime
) -> SettlementForecast:
    with factory() as session, session.begin():
        policy = ensure_default_policy(session, **_scope(tenant))
        forecast = record_pre_cutoff_forecast(session, **_scope(tenant), policy=policy, now=moment)
        session.expunge(forecast)
        return forecast


def _settle(factory: sessionmaker[Session], tenant: Tenant) -> None:
    organisation, environment, account = tenant
    run_settlement(
        factory,
        principal=Principal(
            kind="SESSION",
            organisation_id=organisation.id,
            organisation_public_id=organisation.public_id,
            environment_id=None,
            environment_public_id=None,
            display_name="Settlement operator",
            scopes=frozenset(),
            membership_role="ORGANISATION_ADMIN",
            user_id=uuid.uuid4(),
        ),
        environment_public_id=environment.public_id,
        merchant_public_id=account.public_id,
        idempotency_key=f"settle-{uuid.uuid4().hex}",
        fingerprint=build_fingerprint(
            api_version="admin-v1",
            method="POST",
            route_template="/settlements",
            path_params={},
            body=EmptyCommand(),
        ),
        key_pepper="settlement-answers-pepper",
    )


def _why_lower(
    factory: sessionmaker[Session], tenant: Tenant, moment: datetime
) -> tuple[dict[str, int], str]:
    payload, _ = _ask(factory, *tenant, QUESTION_LOWER, uuid.uuid4().hex, moment)
    return _answer_numbers(payload), _narrative(payload)


def _narrative(payload: dict[str, object]) -> str:
    answer = payload["answer"]
    assert isinstance(answer, dict)
    return str(answer["narrative"])


def _dates(payload: dict[str, object]) -> dict[str, str]:
    answer = payload["answer"]
    assert isinstance(answer, dict)
    dates = answer["dates"]
    assert isinstance(dates, dict)
    return dates


def test_the_day_is_compared_after_the_refund_offset_like_the_forecast(
    factory: sessionmaker[Session], tenant: Tenant
) -> None:
    organisation, environment, _ = tenant
    _midday_policy(factory, tenant, cutoff_hour=18)
    now = datetime.now(UTC)
    refunded = _successful_capture(
        factory,
        organisation,
        environment,
        10_000,
        now - timedelta(minutes=30),
        fee_amount=236,
        gst_amount=42,
    )
    _successful_capture(factory, organisation, environment, 10_000, now - timedelta(minutes=20))
    # The merchant bears the whole refund: 9,722 from pending, and 278 it now owes.
    _successful_refund(
        factory, organisation, environment, refunded, 10_000, now - timedelta(minutes=10)
    )
    # Balance rows are stamped by the database clock, so look after they were written.
    looked_at = datetime.now(UTC) + timedelta(seconds=1)
    assert _forecast(factory, tenant, looked_at).expected_settlement_amount == 9_722
    _settle(factory, tenant)

    numbers, narrative = _why_lower(factory, tenant, looked_at)

    # The run settled 10,000 and credited 9,722 of it, exactly what the forecast expected.
    assert (numbers["actualSettlement"], numbers["settlementDelta"]) == (9_722, 0)
    assert numbers["actualReceivableOffsetTotal"] == 278
    assert numbers["unexplainedDelta"] == 0
    assert f"kept back {format_rupees(278)} the merchant owed for refunds" in narrative
    assert narrative.startswith(
        "It is not lower. The completed runs today credited ₹97.22, exactly"
    )


def test_captures_after_the_cutoff_settled_the_same_day_are_explained(
    factory: sessionmaker[Session], tenant: Tenant
) -> None:
    organisation, environment, _ = tenant
    window = _midday_policy(factory, tenant, cutoff_hour=10)
    _successful_capture(factory, organisation, environment, 10_000, _today_at(window, 8))
    _forecast(factory, tenant, _today_at(window, 9))
    _successful_capture(factory, organisation, environment, 7_000, _today_at(window, 11))
    _settle(factory, tenant)

    numbers, narrative = _why_lower(factory, tenant, datetime.now(UTC))

    assert (numbers["actualSettlement"], numbers["settlementDelta"]) == (17_000, 7_000)
    assert (numbers["afterCutoffCaptureCount"], numbers["afterCutoffCaptureTotal"]) == (1, 7_000)
    assert numbers["unexplainedDelta"] == 0
    assert "after the cutoff" in narrative


def test_captures_settled_the_evening_before_are_explained(
    factory: sessionmaker[Session], tenant: Tenant
) -> None:
    organisation, environment, _ = tenant
    window = _midday_policy(factory, tenant, cutoff_hour=10)
    _successful_capture(factory, organisation, environment, 10_000, _today_at(window, 8))
    # Just after today's cutoff the worker forecasts tomorrow, today's unsettled capture included.
    now = datetime.now(UTC)
    forecast = _forecast(factory, tenant, now)
    assert forecast.business_date == _today_at(window, 0).date() + timedelta(days=1)
    _settle(factory, tenant)

    numbers, narrative = _why_lower(factory, tenant, now + timedelta(days=1))

    assert (numbers["actualSettlement"], numbers["settlementDelta"]) == (0, -10_000)
    assert (numbers["settledEarlierCount"], numbers["settledEarlierTotal"]) == (1, 10_000)
    assert numbers["unexplainedDelta"] == 0
    assert f"earlier settlement run had already settled {format_rupees(10_000)}" in narrative


def test_captures_settled_before_the_latest_forecast_are_not_called_late(
    factory: sessionmaker[Session], tenant: Tenant
) -> None:
    organisation, environment, _ = tenant
    _midday_policy(factory, tenant, cutoff_hour=18)
    now = datetime.now(UTC)
    _successful_capture(factory, organisation, environment, 9_000, now - timedelta(minutes=30))
    _settle(factory, tenant)
    # The operator records a forecast again once the first run is done: nothing is left to settle.
    asked_at = datetime.now(UTC) + timedelta(seconds=1)
    assert _forecast(factory, tenant, asked_at).expected_settlement_amount == 0

    numbers, narrative = _why_lower(factory, tenant, asked_at)

    assert (numbers["settlementDelta"], numbers["lateCaptureTotal"]) == (9_000, 0)
    assert (numbers["settledBeforeForecastCount"], numbers["settledBeforeForecastTotal"]) == (
        1,
        9_000,
    )
    assert numbers["unexplainedDelta"] == 0
    assert f"had already settled {format_rupees(9_000)} before that forecast" in narrative


def test_a_day_without_a_run_is_explained_by_what_is_still_unsettled(
    factory: sessionmaker[Session], tenant: Tenant
) -> None:
    organisation, environment, _ = tenant
    morning = SCENARIO_ANCHOR - timedelta(hours=2)
    capture = _successful_capture(factory, organisation, environment, 25_000, morning)
    _forecast(factory, tenant, SCENARIO_ANCHOR)
    _successful_refund(
        factory, organisation, environment, capture, 5_000, SCENARIO_ANCHOR + timedelta(minutes=1)
    )
    # Not in the forecast and not settled, so it explains nothing about today's difference.
    _successful_capture(
        factory, organisation, environment, 3_000, SCENARIO_ANCHOR + timedelta(minutes=2)
    )

    numbers, narrative = _why_lower(factory, tenant, SCENARIO_ANCHOR + timedelta(hours=1))

    assert (numbers["settlementDelta"], numbers["lateRefundTotal"]) == (-25_000, 5_000)
    assert (numbers["notSettledCount"], numbers["notSettledTotal"]) == (1, 20_000)
    assert (numbers["lateCaptureTotal"], numbers["unexplainedDelta"]) == (0, 0)
    assert f"{format_rupees(20_000)} of the forecast has not been settled" in narrative
    assert narrative.startswith("The completed runs today credited ₹0.00, ₹250.00 less than the")


def test_a_difference_no_record_explains_is_stated_in_words(
    factory: sessionmaker[Session], tenant: Tenant
) -> None:
    organisation, environment, _ = tenant
    _midday_policy(factory, tenant, cutoff_hour=18)
    now = datetime.now(UTC)
    capture = _successful_capture(
        factory, organisation, environment, 10_000, now - timedelta(minutes=30)
    )
    _forecast(factory, tenant, now)
    # Dated before the forecast, so the answer cannot tell that the forecast never saw it.
    _successful_refund(
        factory, organisation, environment, capture, 4_000, now - timedelta(minutes=5)
    )
    _settle(factory, tenant)

    numbers, narrative = _why_lower(factory, tenant, datetime.now(UTC))

    assert (numbers["settlementDelta"], numbers["lateRefundTotal"]) == (-4_000, 0)
    assert numbers["unexplainedDelta"] == -4_000
    assert f"{format_rupees(-4_000)} of the difference is not explained" in narrative


def test_forecast_question_and_arrival_agree_after_a_friday_cutoff(
    factory: sessionmaker[Session], tenant: Tenant
) -> None:
    organisation, environment, _ = tenant
    friday_evening = datetime(2026, 10, 23, 18, tzinfo=ZoneInfo("Asia/Kolkata"))
    _successful_capture(factory, organisation, environment, 10_000, friday_evening)

    # The default policy skips weekends: Friday evening belongs to Monday and arrives on Tuesday.
    forecast = _forecast(factory, tenant, friday_evening)
    assert forecast.business_date == date(2026, 10, 26)
    assert forecast.expected_arrival_date == date(2026, 10, 27)
    unsettled, _ = _ask(factory, *tenant, QUESTION_UNSETTLED, "u", friday_evening)
    assert _dates(unsettled)["expectedArrival"] == "2026-10-27"
    answer = unsettled["answer"]
    assert isinstance(answer, dict)
    [payment] = answer["payments"]
    assert payment["paymentIntentId"].startswith("pay_") and payment["merchantReference"]
    assert (payment["amount"], payment["expectedArrival"]) == (10_000, "2026-10-27")
    arrival, _ = _ask(factory, *tenant, QUESTION_ARRIVAL, "a", friday_evening)
    assert _narrative(arrival).startswith("The next business date, 2026-10-26, is expected")
    calculated = arrival["answer"]
    assert isinstance(calculated, dict)
    assert calculated["calculationSteps"][0].startswith("The next business date is 2026-10-26")
    assert _dates(arrival)["businessDate"] == "2026-10-26"
    assert _dates(arrival)["expectedArrival"] == "2026-10-27"


def test_nothing_unsettled_names_no_arrival_date(
    factory: sessionmaker[Session], tenant: Tenant
) -> None:
    payload, _ = _ask(factory, *tenant, QUESTION_UNSETTLED, "u", SCENARIO_ANCHOR)

    assert _answer_numbers(payload)["unsettledCount"] == 0
    assert "expectedArrival" not in _dates(payload)
    assert _narrative(payload) == "No captured payment is waiting to be settled."


@pytest.mark.parametrize("question", [QUESTION_UNSETTLED, QUESTION_UNSUPPORTED])
def test_a_question_over_its_token_budget_fails_together_with_its_run(
    factory: sessionmaker[Session],
    tenant: Tenant,
    monkeypatch: pytest.MonkeyPatch,
    question: str,
) -> None:
    monkeypatch.setattr(service, "QUESTION_TOKEN_BUDGET", 100)

    with pytest.raises(RelayPayError) as error:
        _ask(factory, *tenant, question, "u", SCENARIO_ANCHOR)

    assert (error.value.code, error.value.http_status) == ("MODEL_BUDGET_EXHAUSTED", 422)
    with factory() as session, session.begin():
        stored = session.scalars(
            select(SettlementQuestion).where(SettlementQuestion.organisation_id == tenant[0].id)
        ).one()
        run = session.get_one(WorkflowRun, stored.workflow_run_id)
        assert (stored.status, run.status) == ("FAILED", "FAILED")
        assert stored.answer == {"failureCode": "MODEL_BUDGET_EXHAUSTED"}
        assert run.completed_at is not None
        steps = session.scalars(select(WorkflowStep).where(WorkflowStep.workflow_run_id == run.id))
        assert {step.status for step in steps} == {"DEAD_LETTER"}


def test_one_merchants_failing_forecast_does_not_stop_the_others(
    factory: sessionmaker[Session], tenant: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    healthy = _organisation(factory, "Settlement answers beside a failing merchant")
    for account in (tenant, healthy):
        with factory() as session, session.begin():
            ensure_default_policy(session, **_scope(account))
    real = execution.ensure_daily_forecast

    def flaky(session: Session, **kwargs: Any) -> SettlementForecast | None:
        if kwargs["merchant_account_id"] == tenant[2].id:
            raise ValueError("simulated failure for one merchant")
        if kwargs["merchant_account_id"] != healthy[2].id:
            return None  # the batch is global; leave other tests' merchants alone
        return real(session, **kwargs)

    monkeypatch.setattr(execution, "ensure_daily_forecast", flaky)
    assert execution.run_forecast_batch(factory, now=SCENARIO_ANCHOR) == 1

    with factory() as session, session.begin():
        recorded = session.scalars(
            select(SettlementForecast.merchant_account_id).where(
                SettlementForecast.merchant_account_id.in_([tenant[2].id, healthy[2].id])
            )
        ).all()
    assert recorded == [healthy[2].id]
