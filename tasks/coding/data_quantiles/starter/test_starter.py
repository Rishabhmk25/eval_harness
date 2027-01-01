from data_quantiles import quantile


def test_middle():
    assert quantile([3, 1, 2], 0.5) == 2
