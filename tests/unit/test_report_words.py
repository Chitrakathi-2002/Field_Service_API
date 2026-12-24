from decimal import Decimal

import pytest

from app.reports.words import inr, rupees_in_words


@pytest.mark.parametrize(
    ("amount", "figures", "words"),
    [
        ("0", "₹0.00", "Rupees Zero Only"),
        ("7.05", "₹7.05", "Rupees Seven and Five Paise Only"),
        ("999", "₹999.00", "Rupees Nine Hundred Ninety Nine Only"),
        ("1250.50", "₹1,250.50", "Rupees One Thousand Two Hundred Fifty and Fifty Paise Only"),
        ("100000", "₹1,00,000.00", "Rupees One Lakh Only"),
        (
            "1234567.89",
            "₹12,34,567.89",
            "Rupees Twelve Lakh Thirty Four Thousand Five Hundred Sixty Seven and Eighty Nine "
            "Paise Only",
        ),
        ("9999999999.99", "₹9,99,99,99,999.99", None),
    ],
)
def test_amounts_in_figures_and_words(amount: str, figures: str, words: str | None) -> None:
    assert inr(Decimal(amount)) == figures
    if words:
        assert rupees_in_words(Decimal(amount)) == words
