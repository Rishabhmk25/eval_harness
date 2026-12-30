from layers import merge_config

def test_explicit_false_and_zero_survive():
    res = merge_config({'flag': True, 'retries': 5}, {'flag': False}, {'retries': 0})
    assert res == {'flag': False, 'retries': 0}

def test_none_does_not_erase():
    assert merge_config({'a': 1}, {'a': None}, {}) == {'a': 1}
