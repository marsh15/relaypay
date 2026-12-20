"""Malformed inbound webhook headers are refused with the documented 4xx before any storage.

Before the shared helpers, a non-ASCII signature raised TypeError from hmac.compare_digest and
a timestamp such as 2**62 raised OSError from datetime.fromtimestamp; both escaped as a 500.
"""

import hashlib
import hmac
import time
from datetime import UTC, datetime
from typing import Any

import pytest
from relaypay.connectors.service import accept_inbound_webhook
from relaypay.errors import RelayPayError
from relaypay.psp.inbox import verify_simulator_webhook

SECRET = "unit-test-secret"
BODY = b'{"paymentId":"pay_x","type":"payment.captured.v1"}'


def _signed(timestamp: str, body: bytes = BODY) -> str:
    return (
        "v1="
        + hmac.new(SECRET.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    )


def _no_database(*_: Any, **__: Any) -> Any:
    raise AssertionError("refused input must not reach the database")


def _cases() -> list[tuple[dict[str, str], str, int]]:
    # Built when each test runs, not at collection: a slow suite would otherwise push the
    # timestamp outside the 300-second replay window before the case runs.
    now = str(int(time.time()))
    return [
        (
            {"event_id": "evt_1", "timestamp": now, "signature": "v1=é"},
            "INVALID_WEBHOOK_SIGNATURE",
            401,
        ),
        (
            {"event_id": "evt_1", "timestamp": str(2**62), "signature": _signed(str(2**62))},
            "INVALID_WEBHOOK_TIMESTAMP",
            401,
        ),
        (
            {"event_id": "evt_1", "timestamp": "+" + now, "signature": _signed("+" + now)},
            "INVALID_WEBHOOK_TIMESTAMP",
            401,
        ),
        (
            {"event_id": "evt_1", "timestamp": f" {now} ", "signature": _signed(f" {now} ")},
            "INVALID_WEBHOOK_TIMESTAMP",
            401,
        ),
        (
            {"event_id": "e" * 129, "timestamp": now, "signature": _signed(now)},
            "INVALID_WEBHOOK_EVENT_ID",
            400,
        ),
    ]


CASE_IDS = [code for _, code, _ in _cases()]


@pytest.mark.parametrize("index", range(len(CASE_IDS)), ids=CASE_IDS)
def test_connector_inbound_refuses_malformed_headers(index: int) -> None:
    case, code, status = _cases()[index]
    with pytest.raises(RelayPayError) as refused:
        accept_inbound_webhook(
            _no_database,  # type: ignore[arg-type]
            connector_public_id="con_" + "0" * 32,
            provider_event_id=case["event_id"],
            timestamp_text=case["timestamp"],
            signature=case["signature"],
            body=BODY,
            secret=SECRET,
            replay_seconds=300,
        )
    assert (refused.value.code, refused.value.http_status) == (code, status)


@pytest.mark.parametrize("index", range(len(CASE_IDS)), ids=CASE_IDS)
def test_psp_inbox_refuses_malformed_headers(index: int) -> None:
    case, code, status = _cases()[index]
    headers = {
        "x-provider-event-id": case["event_id"],
        "x-provider-timestamp": case["timestamp"],
        "x-provider-signature": case["signature"],
    }
    with pytest.raises(RelayPayError) as refused:
        verify_simulator_webhook(
            headers, BODY, secret=SECRET, replay_seconds=300, now=datetime.now(UTC)
        )
    assert (refused.value.code, refused.value.http_status) == (code, status)
