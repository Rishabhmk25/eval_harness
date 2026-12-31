from data_pivot import pivot


def test_duplicate():
    assert pivot([("A", "x", 2), ("A", "x", -2), ("A", "x", None)]) == (["x"], [("A", [0])])


def test_axes():
    assert pivot(iter([("B", "z", None), ("A", "a", 0), ("B", "a", 4)])) == (
        ["z", "a"],
        [("B", [None, 4]), ("A", [None, 0])],
    )


def test_empty():
    assert pivot([]) == ([], [])
