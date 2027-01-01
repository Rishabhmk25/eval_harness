from api_ranges import byte_range


def test_inclusive():
    assert byte_range("bytes=1-3", 8) == (1, 4)
