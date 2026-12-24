"""Display formatting shared by notifications, alerts and score explanations."""

from decimal import Decimal


def format_inr(amount: float | Decimal | int) -> str:
    """Indian digit grouping: 1234567.5 -> "₹12,34,568"."""
    value = round(float(amount))
    sign = "-" if value < 0 else ""
    digits = str(abs(value))
    if len(digits) > 3:
        head, tail = digits[:-3], digits[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        digits = ",".join(groups) + "," + tail
    return f"{sign}₹{digits}"
