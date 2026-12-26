"""The frozen /api/v1 gate notices every kind of change that could break a client."""

import copy
import json
from collections.abc import Callable
from typing import Any

import pytest

from scripts.check_api_compatibility import CURRENT, FROZEN, incompatibilities

PAYMENTS = "/api/v1/payment_intents"


def _add_required_field(contract: dict[str, Any]) -> None:
    schema = contract["components"]["schemas"]["PaymentIntentCreate"]
    schema["properties"]["tax_id"] = {"type": "string"}
    schema["required"].append("tax_id")


def _rename_answer_field(contract: dict[str, Any]) -> None:
    properties = contract["components"]["schemas"]["PaymentIntentPage"]["properties"]
    properties["cursor"] = properties.pop("nextCursor")


def _remove_route(contract: dict[str, Any]) -> None:
    del contract["paths"][PAYMENTS]["get"]


def _change_success_status(contract: dict[str, Any]) -> None:
    responses = contract["paths"][PAYMENTS]["post"]["responses"]
    responses["200"] = responses.pop("201")


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (_add_required_field, f"POST {PAYMENTS}: changed requestBody"),
        (_rename_answer_field, f"GET {PAYMENTS}: changed the 200 answer"),
        (_remove_route, f"GET {PAYMENTS}: removed"),
        (_change_success_status, f"POST {PAYMENTS}: no longer answers 201"),
    ],
)
def test_a_breaking_change_is_reported(
    change: Callable[[dict[str, Any]], None], message: str
) -> None:
    frozen, current = json.loads(FROZEN.read_text()), json.loads(CURRENT.read_text())
    assert incompatibilities(frozen, current) == []

    changed = copy.deepcopy(current)
    change(changed)

    assert message in incompatibilities(frozen, changed)
