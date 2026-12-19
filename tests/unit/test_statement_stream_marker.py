"""The daily import refuses a provider statement stream that ends without its end marker.

A provider error after the 200 response ends the chunked body early but cleanly, so without
the marker a truncated statement would be imported as if it were whole.
"""

import json

import pytest

from apps.worker.poller import statement_rows

ROWS = [json.dumps({"stableKey": f"k{n}", "amount": 100}) for n in range(3)]


def _marker(count: int) -> str:
    return json.dumps({"endOfStatement": True, "itemCount": count})


def test_a_complete_stream_yields_every_row() -> None:
    rows = list(statement_rows(iter([*ROWS, _marker(3)])))
    assert [row["stableKey"] for row in rows] == ["k0", "k1", "k2"]


def test_an_empty_statement_still_needs_its_marker() -> None:
    assert list(statement_rows(iter([_marker(0)]))) == []
    with pytest.raises(ValueError, match="before its end marker"):
        list(statement_rows(iter([])))


def test_a_stream_cut_short_is_refused() -> None:
    with pytest.raises(ValueError, match="before its end marker"):
        list(statement_rows(iter(ROWS[:1])))


@pytest.mark.parametrize(
    "marker",
    [_marker(2), _marker(4), json.dumps({"endOfStatement": "yes", "itemCount": 3})],
)
def test_a_marker_that_disagrees_with_the_rows_is_refused(marker: str) -> None:
    with pytest.raises(ValueError, match="does not match"):
        list(statement_rows(iter([*ROWS, marker])))


def test_rows_after_the_marker_are_refused() -> None:
    with pytest.raises(ValueError, match="after its end marker"):
        list(statement_rows(iter([*ROWS, _marker(3), ROWS[0]])))
