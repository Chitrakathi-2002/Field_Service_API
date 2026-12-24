"""Rupee amounts for documents: exact to the paisa with Indian grouping, and in words."""

from decimal import ROUND_HALF_UP, Decimal

_ONES = (
    "Zero One Two Three Four Five Six Seven Eight Nine Ten Eleven Twelve Thirteen Fourteen "
    "Fifteen Sixteen Seventeen Eighteen Nineteen"
).split()
_TENS = "- - Twenty Thirty Forty Fifty Sixty Seventy Eighty Ninety".split()


def _paise(amount: Decimal | int | float) -> int:
    return int((Decimal(str(amount)) * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def inr(amount: Decimal | int | float, symbol: str = "₹") -> str:
    """1234567.5 -> "₹12,34,567.50" (``format_inr`` rounds to whole rupees)."""
    paise = _paise(amount)
    rupees, rest = divmod(abs(paise), 100)
    head, tail = str(rupees)[:-3], str(rupees)[-3:]
    groups = [tail]
    while head:
        groups.insert(0, head[-2:])
        head = head[:-2]
    return f"{'-' if paise < 0 else ''}{symbol}{','.join(groups)}.{rest:02d}"


def _words(n: int) -> str:
    if n < 20:
        return _ONES[n]
    if n < 100:
        return _TENS[n // 10] + (f" {_ONES[n % 10]}" if n % 10 else "")
    size, name = next(
        (size, name)
        for size, name in ((10**7, "Crore"), (10**5, "Lakh"), (1000, "Thousand"), (100, "Hundred"))
        if n >= size
    )
    rest = n % size
    return f"{_words(n // size)} {name}" + (f" {_words(rest)}" if rest else "")


def rupees_in_words(amount: Decimal | int | float) -> str:
    """1250.5 -> "Rupees One Thousand Two Hundred Fifty and Fifty Paise Only"."""
    rupees, paise = divmod(_paise(amount), 100)
    text = f"Rupees {_words(rupees)}"
    if paise:
        text += f" and {_words(paise)} Paise"
    return f"{text} Only"
