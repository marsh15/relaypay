"""The shared signature helpers never raise on caller-supplied input."""

from datetime import UTC, datetime

import pytest
from relaypay.signatures import constant_time_equal, parse_signed_timestamp


@pytest.mark.parametrize(
    ("supplied", "expected", "equal"),
    [
        ("abc", "abc", True),
        ("abc", "abd", False),
        ("é", "abc", False),  # hmac.compare_digest(str, str) raises TypeError here
        ("\ud800", "abc", False),  # lone surrogate
        (b"abc", "abc", True),
        ("", "abc", False),
    ],
)
def test_constant_time_equal_handles_any_input(
    supplied: str | bytes, expected: str, equal: bool
) -> None:
    assert constant_time_equal(supplied, expected) is equal


def test_parse_signed_timestamp_accepts_plain_unix_seconds() -> None:
    assert parse_signed_timestamp("1797433658") == datetime.fromtimestamp(1797433658, tz=UTC)


@pytest.mark.parametrize(
    "text",
    ["", "+1797433658", " 1797433658 ", "179_7433658", "-1", "1.5", "١٢", str(2**62), "9" * 12],
)
def test_parse_signed_timestamp_rejects_everything_else(text: str) -> None:
    assert parse_signed_timestamp(text) is None
