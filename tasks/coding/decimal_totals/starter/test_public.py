from decimal import Decimal
from totals import sum_rounded

def test_public_basic():
    assert sum_rounded(['1.00', '2.50']) == Decimal('3.50')
