"""How RelayPay writes an amount for a person. Amounts themselves are always integer paise."""


def format_rupees(paise: int) -> str:
    """``21_882_649`` as ``₹2,18,826.49``, grouped the Indian way like the console."""
    rupees, rest = divmod(abs(paise), 100)
    head, tail = str(rupees)[:-3], str(rupees)[-3:]
    groups = [tail]
    while head:
        head, group = head[:-2], head[-2:]
        groups.insert(0, group)
    return f"{'-' if paise < 0 else ''}₹{','.join(groups)}.{rest:02d}"
