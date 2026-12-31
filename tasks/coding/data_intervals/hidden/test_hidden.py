from data_intervals import merge_windows


def test_nested():
    assert merge_windows([(0, 9), (1, 3), (7, 11)]) == [(0, 11)]


def test_touch():
    assert merge_windows([(-2, 0), (0, 2), (2, 4)]) == [(-2, 4)]


def test_empty():
    items = [(5, 5), (4, 0), (2, 3)]
    assert merge_windows(items) == [(2, 3)]
    assert items == [(5, 5), (4, 0), (2, 3)]
