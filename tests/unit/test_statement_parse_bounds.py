"""Deeply nested statement JSON is refused as malformed input (422), not a 500."""

import json

import pytest
from relaypay.errors import RelayPayError
from relaypay.reconciliation.service import MAX_STATEMENT_BYTES, parse_statement


def test_deeply_nested_json_is_malformed_not_a_server_error() -> None:
    depth = 500_000  # exhausts the parser's recursion limit; json.loads raised RecursionError
    body = b'{"items":' + b"[" * depth + b"]" * depth + b"}"
    assert len(body) <= MAX_STATEMENT_BYTES
    with pytest.raises(RelayPayError) as refused:
        parse_statement(body, "JSON")
    assert (refused.value.code, refused.value.http_status) == ("INVALID_STATEMENT", 422)
    assert refused.value.message == "Statement JSON is malformed"


def _item(**changes: object) -> dict[str, object]:
    return {
        "providerItemId": "p1",
        "stableKey": "capture:pay_1",
        "operationKind": "CAPTURE",
        "amount": 100,
        "currency": "INR",
        "status": "SUCCEEDED",
        "occurredAt": "2026-11-18T10:00:00+00:00",
        **changes,
    }


def _json(*items: dict[str, object]) -> bytes:
    return json.dumps({"items": list(items)}).encode()


def _assert_refused(body: bytes, fragment: str) -> None:
    with pytest.raises(RelayPayError) as refused:
        parse_statement(body, "JSON")
    assert (refused.value.code, refused.value.http_status) == ("INVALID_STATEMENT", 422)
    assert fragment in refused.value.message


def test_an_integer_too_long_to_parse_is_malformed() -> None:
    body = _json(_item(amount=0)).replace(b'"amount": 0', b'"amount": ' + b"9" * 4_301)
    _assert_refused(body, "malformed")


def test_amounts_and_charges_must_fit_the_database_column() -> None:
    largest = 2**63 - 1
    parsed = parse_statement(
        _json(_item(amount=largest, feeAmount=largest, taxAmount=largest)), "JSON"
    )
    assert (parsed[0].amount, parsed[0].fee_amount, parsed[0].tax_amount) == (largest,) * 3
    _assert_refused(_json(_item(amount=largest + 1)), "amount")
    _assert_refused(_json(_item(feeAmount=largest + 1, taxAmount=0)), "feeAmount")
    _assert_refused(_json(_item(feeAmount=0, taxAmount=largest + 1)), "taxAmount")


@pytest.mark.parametrize("field", ["providerItemId", "stableKey"])
@pytest.mark.parametrize("character", ["\x00", "\ud800"])
def test_escaped_characters_postgresql_cannot_store_are_refused(field: str, character: str) -> None:
    # json.dumps escapes both, so the raw bytes hold neither character.
    _assert_refused(_json(_item(**{field: f"id{character}"})), field)


def test_currency_must_be_ascii_letters() -> None:
    _assert_refused(_json(_item(currency="ÀÉÎ")), "currency")


@pytest.mark.parametrize(
    ("fee", "tax", "expected"),
    [(200, 36, (200, 36)), (0, 0, (0, 0)), (None, None, (None, None)), ("200", "036", (200, 36))],
)
def test_fee_and_tax_are_optional_fields(
    fee: object, tax: object, expected: tuple[int | None, int | None]
) -> None:
    item = parse_statement(_json(_item(feeAmount=fee, taxAmount=tax)), "JSON")[0]
    assert (item.fee_amount, item.tax_amount) == expected


def test_fee_and_tax_come_together_or_not_at_all() -> None:
    _assert_refused(_json(_item(feeAmount=1)), "fields")
    _assert_refused(_json(_item(taxAmount=1)), "fields")


@pytest.mark.parametrize("value", [-1, True, 1.5, "", "-1", "+1", " 1", "1" * 19])
def test_an_invalid_charge_is_refused(value: object) -> None:
    _assert_refused(_json(_item(feeAmount=value, taxAmount=0)), "feeAmount")
