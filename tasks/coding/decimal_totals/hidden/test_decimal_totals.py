from decimal import Decimal
from totals import sum_rounded

def test_half_unit_boundary():
    assert sum_rounded(['1.005', '2.025']) == Decimal('3.04')

def test_negative_refund():
    assert sum_rounded(['10.00', '-1.005']) == Decimal('8.99')
