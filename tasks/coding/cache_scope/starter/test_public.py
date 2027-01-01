from cache import make_cache_key

def test_public_distinct_items():
    assert make_cache_key('t1', 'en', 'a') != make_cache_key('t1', 'en', 'b')
