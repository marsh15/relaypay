"""The payment status table: the documented pairs, and the migrations must not drift from it."""

import importlib.util
import re
from pathlib import Path
from types import ModuleType

import pytest
from relaypay.errors import RelayPayError
from relaypay.payments import transitions
from relaypay.payments.models import PaymentIntent
from relaypay.payments.transitions import ALLOWED, PaymentStatus, transition

ROOT = Path(__file__).resolve().parents[2]
VERSIONS = ROOT / "migrations" / "relaypay" / "versions"

S = PaymentStatus

# Written out independently of ALLOWED so a slip in the table cannot hide in the test.
LEGAL: dict[PaymentStatus, set[PaymentStatus]] = {
    S.CREATED: {S.REQUIRES_ACTION, S.AUTHORISED, S.FAILED},
    S.REQUIRES_ACTION: {S.AUTHORISED, S.FAILED},
    S.AUTHORISED: {S.CAPTURED, S.CANCELLED, S.EXPIRED, S.FAILED},
    S.CAPTURED: {S.PARTIALLY_REFUNDED, S.REFUNDED},
    S.PARTIALLY_REFUNDED: {S.PARTIALLY_REFUNDED, S.REFUNDED},
    S.REFUNDED: set(),
    S.FAILED: set(),
    S.EXPIRED: set(),
    S.CANCELLED: set(),
}


def _migration(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, VERSIONS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_allowed_is_exactly_the_documented_thirteen_pairs() -> None:
    expected = {(a.value, b.value) for a, targets in LEGAL.items() for b in targets}
    assert len(expected) == 13
    assert expected == ALLOWED


class _FakeSession:
    """Never reached: the stale and illegal checks run before any write."""


def test_transition_rejects_stale_view_and_illegal_pair(monkeypatch: pytest.MonkeyPatch) -> None:
    payment = PaymentIntent()
    payment.status = S.CREATED.value
    payment.status_version = 3

    monkeypatch.setattr(transitions, "_lock_versions", lambda session, payment_id: ("created", 4))
    with pytest.raises(RelayPayError) as stale:
        transition(_FakeSession(), payment, S.AUTHORISED, reason="X", actor="TEST")  # type: ignore[arg-type]
    assert stale.value.code == "PAYMENT_STATE_STALE"

    monkeypatch.setattr(transitions, "_lock_versions", lambda session, payment_id: ("created", 3))
    with pytest.raises(RelayPayError) as illegal:
        transition(_FakeSession(), payment, S.CAPTURED, reason="X", actor="TEST")  # type: ignore[arg-type]
    assert illegal.value.code == "ILLEGAL_PAYMENT_TRANSITION"
    assert illegal.value.details == {"from": "created", "to": "captured"}
    assert payment.status == "created" and payment.status_version == 3


def test_migration_statuses_match_enum() -> None:
    assert tuple(_migration("0019_payment_state_machine").STATUSES) == tuple(
        status.value for status in PaymentStatus
    )


def test_trigger_function_sql_inlines_exactly_allowed() -> None:
    """Parse the SQL the migration actually executes, not just its Python constant."""
    migration = _migration("0039_fewer_states")
    sql = migration.transition_function_sql(migration.ALLOWED_TRANSITIONS)
    block = sql[sql.index("VALUES") : sql.index("AS allowed")]
    pairs = re.findall(r"\('([a-z_]+)', '([a-z_]+)'\)", block)
    assert len(pairs) == len(set(pairs))
    assert frozenset(pairs) == ALLOWED
    assert "ERRCODE = 'RP001'" in sql
