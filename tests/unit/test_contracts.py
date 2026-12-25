from typing import Any

import pytest
from pydantic_core import ValidationError
from relaypay.contracts import PaymentIntentCreate, StrictRequest


def test_payment_intent_rejects_unknown_fields() -> None:
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        PaymentIntentCreate.model_validate(
            {
                "customer_id": "cus_" + "a" * 32,
                "merchant_reference": "order-1",
                "amount": 1000,
                "currency": "INR",
                "unexpected": True,
            }
        )


def test_payment_intent_rejects_coerced_amount() -> None:
    with pytest.raises(ValidationError, match="valid integer"):
        PaymentIntentCreate.model_validate(
            {
                "customer_id": "cus_" + "a" * 32,
                "merchant_reference": "order-1",
                "amount": "1000",
                "currency": "INR",
            }
        )


@pytest.mark.parametrize("value", ["\x00", "\ud800", float("nan"), float("inf"), float("-inf")])
def test_values_the_database_cannot_hold_are_refused_wherever_they_are(value: object) -> None:
    class Report(StrictRequest):
        evidence: dict[str, Any]

    for evidence in ({"seen": value}, {"list": [1, {"deep": value}]}):
        with pytest.raises(ValidationError, match="cannot be stored"):
            Report(evidence=evidence)
    assert Report(evidence={"seen": ["₹", 1.5, None, True]})
