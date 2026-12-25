from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ProviderObservation:
    status_code: int
    body: bytes
    headers: dict[str, str]


def storable_code(code: str) -> str:
    """A counterparty's decline code as our 64-character columns hold it.

    The exact answer is kept in the evidence bytes. Refusing a long code instead would leave a
    declined request unresolved for ever.
    """
    return "".join(filter(str.isprintable, code))[:64] or "DECLINED"
