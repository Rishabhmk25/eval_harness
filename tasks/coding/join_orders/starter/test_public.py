from enrich import enrich_orders

def test_public_match():
    out = enrich_orders([{'id': 1, 'cid': 'c1'}], [{'id': 'c1', 'name': 'Ada'}])
    assert out == [{'id': 1, 'cid': 'c1', 'customer': 'Ada'}]
