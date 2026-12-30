from decimal import Decimal, ROUND_HALF_UP

def sum_rounded(amounts: list[str]) -> Decimal:
    q = Decimal('0.01')
    return sum((Decimal(a).quantize(q, rounding=ROUND_HALF_UP) for a in amounts), Decimal('0.00'))
