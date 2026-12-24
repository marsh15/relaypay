"""Settlement policies, forecasts and questions when requests overlap or stop half way."""

import hashlib
import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from relaypay.agent_runtime.contracts import ModelRequest, ModelResult
from relaypay.agent_runtime.models import PricingVersion, PromptVersion
from relaypay.contracts import EmptyCommand
from relaypay.idempotency import build_fingerprint
from relaypay.identity.models import Environment, Organisation
from relaypay.identity.security import Principal
from relaypay.merchant_balances.models import MerchantAccount
from relaypay.merchant_balances.service import (
    derive_balances,
    ensure_default_merchant_account,
    run_settlement,
)
from relaypay.settlement_intelligence.models import (
    SettlementForecast,
    SettlementForecastItem,
    SettlementPolicy,
    SettlementQuestion,
)
from relaypay.settlement_intelligence.provider import SettlementFakeProvider
from relaypay.settlement_intelligence.service import (
    PolicyWindow,
    _ensure_fake_pricing,
    _ensure_prompt_version,
    answer_question,
    create_policy,
    ensure_daily_forecast,
    ensure_default_policy,
    record_pre_cutoff_forecast,
)
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from tests.integration.test_m13_settlement_intelligence import (
    QUESTION_ARRIVAL,
    QUESTION_LOWER,
    QUESTION_UNSETTLED,
    _answer_numbers,
    _ask,
    _organisation,
    _successful_capture,
    _successful_refund,
)
from tests.support.db import relaypay_factory, require_postgres
from tests.support.m13_clock import SCENARIO_ANCHOR, scenario_moments
from tests.support.overlap import overlapping

pytestmark = [pytest.mark.integration, pytest.mark.concurrency]

APPLICATION = "operator-settlement-workflow"
Tenant = tuple[Organisation, Environment, MerchantAccount]


@pytest.fixture
def factory() -> Iterator[sessionmaker[Session]]:
    require_postgres()
    with relaypay_factory(APPLICATION, pool_size=8) as session_factory:
        yield session_factory


@pytest.fixture
def tenant(factory: sessionmaker[Session]) -> Tenant:
    return _organisation(factory, "Operator settlement workflow")


def _scope(tenant: Tenant) -> dict[str, uuid.UUID]:
    organisation, environment, account = tenant
    return {
        "organisation_id": organisation.id,
        "environment_id": environment.id,
        "merchant_account_id": account.id,
    }


def _window(cutoff_hour: int) -> PolicyWindow:
    return PolicyWindow("Asia/Kolkata", cutoff_hour, 0, 1, "SKIP")


def _forecast(session: Session, tenant: Tenant, now: datetime) -> SettlementForecast:
    policy = ensure_default_policy(session, **_scope(tenant))
    return record_pre_cutoff_forecast(session, **_scope(tenant), policy=policy, now=now)


def test_overlapping_policies_get_consecutive_versions(
    factory: sessionmaker[Session], tenant: Tenant
) -> None:
    def create(cutoff_hour: int) -> int:
        with factory() as session, session.begin():
            return create_policy(session, **_scope(tenant), window=_window(cutoff_hour)).version

    second = overlapping(
        factory,
        APPLICATION,
        lambda session: create_policy(session, **_scope(tenant), window=_window(15)),
        lambda: create(16),
    )
    assert second == 2
    with factory() as session, session.begin():
        stored = session.scalars(
            select(SettlementPolicy)
            .where(SettlementPolicy.merchant_account_id == tenant[2].id)
            .order_by(SettlementPolicy.version)
        ).all()
        assert [(item.cutoff_hour, item.status) for item in stored] == [
            (15, "RETIRED"),
            (16, "ACTIVE"),
        ]


def test_the_default_policy_never_retires_one_configured_meanwhile(
    factory: sessionmaker[Session], tenant: Tenant
) -> None:
    def default() -> int:
        with factory() as session, session.begin():
            return ensure_default_policy(session, **_scope(tenant)).cutoff_hour

    configured = overlapping(
        factory,
        APPLICATION,
        lambda session: create_policy(session, **_scope(tenant), window=_window(15)),
        default,
    )
    assert configured == 15


def test_overlapping_forecasts_share_one_sequence(
    factory: sessionmaker[Session], tenant: Tenant
) -> None:
    organisation, environment, _ = tenant
    now = SCENARIO_ANCHOR
    with factory() as session, session.begin():
        ensure_default_policy(session, **_scope(tenant))

    def record() -> int:
        with factory() as session, session.begin():
            return _forecast(session, tenant, now).sequence

    with factory() as session, session.begin():
        assert _forecast(session, tenant, now).sequence == 1
    _successful_capture(factory, organisation, environment, 5_000, now - timedelta(hours=1))

    # Both see the new capture. The second replays the first one's forecast of it.
    assert overlapping(factory, APPLICATION, lambda s: _forecast(s, tenant, now), record) == 2
    with factory() as session, session.begin():
        sequences = session.scalars(
            select(SettlementForecast.sequence)
            .where(SettlementForecast.merchant_account_id == tenant[2].id)
            .order_by(SettlementForecast.sequence)
        ).all()
        assert sequences == [1, 2]


def test_overlapping_daily_forecasts_record_one(
    factory: sessionmaker[Session], tenant: Tenant
) -> None:
    now = SCENARIO_ANCHOR
    with factory() as session, session.begin():
        ensure_default_policy(session, **_scope(tenant))

    def daily(session: Session) -> SettlementForecast | None:
        return ensure_daily_forecast(session, **_scope(tenant), now=now)

    def second() -> SettlementForecast | None:
        with factory() as session, session.begin():
            return daily(session)

    assert overlapping(factory, APPLICATION, daily, second) is None


def test_overlapping_first_reads_share_one_default_account(
    factory: sessionmaker[Session], tenant: Tenant
) -> None:
    organisation, environment, account = tenant
    with factory() as session, session.begin():
        existing = session.get_one(MerchantAccount, account.id)
        existing.status = "DISABLED"
        existing.reference = "retired-default"
    created: list[uuid.UUID] = []

    def ensure(session: Session) -> uuid.UUID:
        item = ensure_default_merchant_account(
            session, organisation_id=organisation.id, environment_id=environment.id
        )
        created.append(item.id)
        return item.id

    def second() -> uuid.UUID:
        with factory() as session, session.begin():
            return ensure(session)

    winner = overlapping(factory, APPLICATION, ensure, second)
    assert created == [winner, winner]


def test_forecast_and_answers_equal_what_the_settlement_run_credits(
    factory: sessionmaker[Session], tenant: Tenant
) -> None:
    organisation, environment, account = tenant
    now = datetime.now(UTC)
    captures = [
        _successful_capture(
            factory,
            organisation,
            environment,
            10_000,
            now - timedelta(minutes=minutes),
            **fees,
        )
        for minutes, fees in (
            (30, {"fee_amount": 236, "gst_amount": 42}),
            (20, {}),
            (10, {}),
        )
    ]
    # 9,722 of this refund comes from the capture's net; the other 278 from elsewhere.
    _successful_refund(
        factory, organisation, environment, captures[0], 10_000, now - timedelta(minutes=5)
    )
    _successful_refund(
        factory, organisation, environment, captures[1], 4_000, now - timedelta(minutes=5)
    )
    # Balance rows are stamped by the database clock, so ask after they were written.
    asked_at = datetime.now(UTC) + timedelta(seconds=1)
    with factory() as session, session.begin():
        forecast = _forecast(session, tenant, asked_at)
        refund_items = session.scalars(
            select(SettlementForecastItem.amount)
            .where(
                SettlementForecastItem.forecast_id == forecast.id,
                SettlementForecastItem.item_type == "REFUND",
            )
            .order_by(SettlementForecastItem.amount)
        ).all()
        assert refund_items == [-9_722, -4_000]
    unsettled = _answer_numbers(
        _ask(factory, organisation, environment, account, QUESTION_UNSETTLED, "u", asked_at)[0]
    )
    arrival = _answer_numbers(
        _ask(factory, organisation, environment, account, QUESTION_ARRIVAL, "a", asked_at)[0]
    )

    principal = Principal(
        kind="SESSION",
        organisation_id=organisation.id,
        organisation_public_id=organisation.public_id,
        environment_id=None,
        environment_public_id=None,
        display_name="Settlement operator",
        scopes=frozenset(),
        membership_role="ORGANISATION_ADMIN",
        user_id=uuid.uuid4(),
    )
    with factory() as session, session.begin():
        before = derive_balances(session, session.get_one(MerchantAccount, account.id))
    run_settlement(
        factory,
        principal=principal,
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
        key_pepper="operator-settlement-pepper",
    )
    with factory() as session, session.begin():
        after = derive_balances(session, session.get_one(MerchantAccount, account.id))

    settled = before.pending - after.pending
    credited = after.available - before.available
    assert (settled, credited) == (16_000, 16_000 - 278)
    assert forecast.capture_total - forecast.refund_total == settled
    assert forecast.receivable_offset_total == 278
    assert forecast.expected_settlement_amount == credited
    assert arrival["expectedSettlement"] == credited
    assert (unsettled["unsettledCount"], unsettled["unsettledTotal"]) == (2, settled)


def test_a_late_refund_counts_only_what_it_took_from_pending(
    factory: sessionmaker[Session], tenant: Tenant
) -> None:
    organisation, environment, account = tenant
    moments = scenario_moments(SCENARIO_ANCHOR)
    capture = _successful_capture(
        factory,
        organisation,
        environment,
        10_000,
        moments.early_capture,
        fee_amount=236,
        gst_amount=42,
    )
    with factory() as session, session.begin():
        assert _forecast(session, tenant, SCENARIO_ANCHOR).expected_settlement_amount == 9_722
    _successful_refund(factory, organisation, environment, capture, 10_000, moments.refund)

    answer, _ = _ask(
        factory, organisation, environment, account, QUESTION_LOWER, "l", moments.question
    )
    numbers = _answer_numbers(answer)

    # The forecast expected 9,722, so the refund cannot have lowered it by 10,000.
    assert (numbers["lateRefundCount"], numbers["lateRefundTotal"]) == (1, 9_722)


def test_a_question_after_cutoff_is_about_today_and_does_not_replay_tomorrow(
    factory: sessionmaker[Session], tenant: Tenant
) -> None:
    organisation, environment, account = tenant
    zone = ZoneInfo("Asia/Kolkata")
    today = SCENARIO_ANCHOR.astimezone(zone).date()  # Thursday; the default cutoff is 17:00

    def ask(day: date, hour: int, key: str) -> tuple[dict[str, object], bool]:
        moment = datetime.combine(day, time(hour), tzinfo=zone)
        return _ask(
            factory, organisation, environment, account, QUESTION_LOWER, key, moment.astimezone(UTC)
        )

    evening, _ = ask(today, 18, "evening")
    answer = evening["answer"]
    assert isinstance(answer, dict)
    assert answer["dates"]["questionDate"] == today.isoformat()
    late, late_replayed = ask(today, 23, "late")
    assert late_replayed and late["id"] == evening["id"]
    morning, morning_replayed = ask(today + timedelta(days=1), 10, "morning")
    assert not morning_replayed and morning["id"] != evening["id"]


def test_an_interrupted_question_is_answered_on_retry(
    factory: sessionmaker[Session], tenant: Tenant
) -> None:
    organisation, environment, account = tenant

    class DiesWhileNarrating(SettlementFakeProvider):
        calls = 0

        def generate_structured(self, request: ModelRequest) -> ModelResult:
            self.calls += 1
            if self.calls == 2:
                raise RuntimeError("process killed")
            return super().generate_structured(request)

    class AnsweredElsewhere(SettlementFakeProvider):
        """Another retry finishes the same question while this one is still being answered."""

        winner: dict[str, object] | None = None

        def generate_structured(self, request: ModelRequest) -> ModelResult:
            if self.winner is None:
                self.winner, _ = ask(SettlementFakeProvider(), "winner")
            return super().generate_structured(request)

    def ask(provider: SettlementFakeProvider, key: str) -> tuple[dict[str, object], bool]:
        return answer_question(
            factory,
            **_scope(tenant),
            organisation_public_id=organisation.public_id,
            environment_public_id=environment.public_id,
            question_text=QUESTION_UNSETTLED,
            idempotency_key_digest=hashlib.sha256(key.encode()).digest(),
            provider=provider,
            now=SCENARIO_ANCHOR,
        )

    with pytest.raises(RuntimeError, match="process killed"):
        ask(DiesWhileNarrating(), "first")
    retrying = AnsweredElsewhere()
    loser, _ = ask(retrying, "retry")
    assert loser == retrying.winner
    assert loser["status"] == "ANSWERED"
    replay, replayed = ask(SettlementFakeProvider(), "again")
    assert replayed and replay == loser
    with factory() as session, session.begin():
        assert (
            session.scalar(
                select(func.count())
                .select_from(SettlementQuestion)
                .where(SettlementQuestion.merchant_account_id == account.id)
            )
            == 1
        )


def test_shared_prompt_and_price_rows_tolerate_two_first_writers(
    factory: sessionmaker[Session], tenant: Tenant
) -> None:
    organisation, environment, _ = tenant
    name = f"prompt-{uuid.uuid4().hex}"
    model = f"model-{uuid.uuid4().hex}"

    def prompt(session: Session) -> None:
        _ensure_prompt_version(
            session,
            organisation_id=organisation.id,
            environment_id=environment.id,
            name=name,
            template="Describe the result.",
        )

    def price(session: Session) -> str:
        return _ensure_fake_pricing(session, provider="fake", model_id=model).public_id

    def second_prompt() -> None:
        with factory() as session, session.begin():
            prompt(session)

    def second_price() -> str:
        with factory() as session, session.begin():
            return price(session)

    overlapping(factory, APPLICATION, prompt, second_prompt)
    shared = overlapping(factory, APPLICATION, price, second_price)
    with factory() as session, session.begin():
        assert session.scalars(select(PromptVersion).where(PromptVersion.name == name)).one()
        stored = session.scalars(
            select(PricingVersion).where(PricingVersion.model_id == model)
        ).one()
        assert stored.public_id == shared
