from dataclasses import dataclass
from datetime import UTC, datetime, timedelta


@dataclass(frozen=True, slots=True)
class ProviderObservation:
    status_code: int
    body: bytes
    headers: dict[str, str]


# How long after its recorded send a request may still leave (ADR-011). The not-found grace period
# must stay longer than this plus one request, which ``Settings`` enforces.
SEND_WINDOW = timedelta(seconds=30)


def send_window_passed(sent_at: datetime) -> bool:
    """Whether this process slept so long after recording a send that it must not send any more.

    A signed "not found" may have failed the operation meanwhile, and sending now would charge a
    customer whose payment is failed. Nothing has left yet, so a lookup can still decide.
    """
    return datetime.now(UTC) - sent_at > SEND_WINDOW


def storable_code(code: str) -> str:
    """A counterparty's decline code as our 64-character columns hold it.

    The exact answer is kept in the evidence bytes. Refusing a long code instead would leave a
    declined request unresolved for ever.
    """
    return "".join(filter(str.isprintable, code))[:64] or "DECLINED"
