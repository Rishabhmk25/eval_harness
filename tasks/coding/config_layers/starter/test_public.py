from layers import merge_config

def test_public_precedence():
    assert merge_config({'a': 1}, {'a': 2}, {'b': 3}) == {'a': 2, 'b': 3}
