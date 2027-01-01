from data_deltas import increments


def test_simple():
    assert list(increments([2, 5, 9])) == [3, 4]
