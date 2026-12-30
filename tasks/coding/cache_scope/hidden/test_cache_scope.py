from cache import make_cache_key

def test_same_item_two_tenants():
    assert make_cache_key('acme', 'en', '42') != make_cache_key('beta', 'en', '42')

def test_same_item_two_locales():
    assert make_cache_key('acme', 'en', '42') != make_cache_key('acme', 'fr', '42')

def test_delimiter_collision_safe():
    assert make_cache_key('a:b', 'c', 'd') != make_cache_key('a', 'b:c', 'd')
