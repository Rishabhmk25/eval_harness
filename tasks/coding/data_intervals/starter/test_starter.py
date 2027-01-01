from data_intervals import merge_windows


def test_order():
    assert merge_windows([(8, 9), (1, 4)]) == [(1, 4), (8, 9)]
