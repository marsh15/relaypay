"""A hung webhook receiver must not hold the shared poller loop for a whole batch."""

import uuid

import pytest
from relaypay.event_delivery import delivery


class Clock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def monotonic(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    value = Clock()
    monkeypatch.setattr(delivery.time, "monotonic", value.monotonic)
    monkeypatch.setattr(
        delivery,
        "claim_delivery",
        lambda factory: delivery.DeliveryClaim(uuid.uuid4(), uuid.uuid4()),
    )
    return value


def _run(clock: Clock, monkeypatch: pytest.MonkeyPatch, *, seconds: float, budget: float) -> int:
    def deliver(*args: object, **kwargs: object) -> bool:
        clock.now += seconds
        return True

    monkeypatch.setattr(delivery, "deliver_claim", deliver)
    return delivery.run_delivery_batch(
        None,  # type: ignore[arg-type]
        encryption_key="unused",
        transport=None,  # type: ignore[arg-type]
        time_budget_seconds=budget,
    )


def test_a_hung_receiver_ends_the_batch_at_the_time_budget(
    clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = clock.now
    assert _run(clock, monkeypatch, seconds=2.0, budget=3.0) == 2
    assert clock.now - started == 4.0  # the budget plus at most one request


def test_a_fast_receiver_still_gets_a_full_batch(
    clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _run(clock, monkeypatch, seconds=0.005, budget=3.0) == 500


def test_a_spent_budget_still_sends_one_delivery(
    clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _run(clock, monkeypatch, seconds=1.0, budget=0.0) == 1
