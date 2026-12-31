from data_quantiles import quantile


def test_interpolation():
    values = [8, None, 0, 4, 12]
    assert quantile(values, 0.25) == 3
    assert values == [8, None, 0, 4, 12]


def test_bounds():
    assert quantile([None], 1) is None
    assert quantile([4], 1) == 4
    assert quantile([3, 1], 0) == 1


def test_bad():
    import pytest

    for p in [-0.1, 1.2, float("nan")]:
        with pytest.raises(ValueError):
            quantile([], p)
