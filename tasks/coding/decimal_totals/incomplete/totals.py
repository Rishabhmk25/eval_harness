from decimal import Decimal, ROUND_HALF_EVEN

def sum_rounded(amounts: list[str]) -> Decimal:
    q = Decimal('0.01')
    return sum((Decimal(a).quantize(q, rounding=ROUND_HALF_EVEN) for a in amounts), Decimal('0.00'))
