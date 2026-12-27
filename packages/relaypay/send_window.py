"""The rule for every request that is recorded before it is sent (ADR-002, ADR-011)."""

from datetime import UTC, datetime, timedelta

# How long after it was recorded a request may still leave. The "not found" grace periods must stay
# longer than this plus one request, which ``Settings`` enforces for the provider and the bank.
SEND_WINDOW = timedelta(seconds=30)


def send_window_passed(recorded_at: datetime) -> bool:
    """Whether this process slept so long after recording a send that it must not send any more.

    A "not found" may have settled the matter meanwhile, so sending now could charge a customer
    whose payment is failed, or pay twice. Nothing has left yet, so a lookup can still decide.
    """
    return datetime.now(UTC) - recorded_at > SEND_WINDOW
