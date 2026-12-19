"""Deeply nested statement JSON is refused as malformed input (422), not a 500."""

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
