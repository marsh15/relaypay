import pytest
from relaypay.money import format_rupees


@pytest.mark.parametrize(
    ("paise", "text"),
    [
        (0, "₹0.00"),
        (5, "₹0.05"),
        (99_999, "₹999.99"),
        (100_000, "₹1,000.00"),
        (21_882_649, "₹2,18,826.49"),
        (1_000_000_000_00, "₹1,00,00,00,000.00"),
        (-4_000, "-₹40.00"),
    ],
)
def test_an_amount_is_grouped_the_indian_way(paise: int, text: str) -> None:
    assert format_rupees(paise) == text
