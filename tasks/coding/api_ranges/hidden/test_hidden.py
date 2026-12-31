from api_ranges import byte_range


def test_suffix():
    assert byte_range("bytes=-2", 5) == (3, 5)
    assert byte_range("bytes=-20", 5) == (0, 5)


def test_clip():
    assert byte_range("bytes=2-", 5) == byte_range("bytes=2-99", 5) == (2, 5)


def test_invalid():
    for h in [
        "bytes=4-3",
        "bytes=5-",
        "bytes=-0",
        "bytes=0-1,3-4",
        "items=1-2",
        "bytes=١-2",
        "bytes=-",
    ]:
        assert byte_range(h, 5) is None
    assert byte_range("bytes=-2", 0) is None
