import pytest
from enrich import enrich_orders

def test_preserves_missing_lookup():
    out = enrich_orders([{'id': 1, 'cid': 'missing'}], [])
    assert out == [{'id': 1, 'cid': 'missing', 'customer': None}]

def test_rejects_duplicate_lookup_key():
    with pytest.raises(ValueError):
        enrich_orders([], [{'id': 'c1', 'name': 'A'}, {'id': 'c1', 'name': 'B'}])
