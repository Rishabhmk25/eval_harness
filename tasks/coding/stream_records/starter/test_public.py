from stream import read_lines

def test_public_simple():
    assert list(read_lines([b'a\nb\n'])) == ['a', 'b']
