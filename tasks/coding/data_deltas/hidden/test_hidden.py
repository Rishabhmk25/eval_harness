from data_deltas import increments


def test_reset():
    assert list(increments([8, 2, 2, 0, 3])) == [2, 0, 0, 3]


def test_gaps():
    assert list(increments(iter([None, 0, None, 4, None, 1]))) == [4, 1]


def test_lazy():
    def source():
        yield 5
        yield 7
        raise AssertionError("read ahead")

    assert next(increments(source())) == 2
