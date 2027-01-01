from data_pivot import pivot


def test_one():
    assert pivot([("A", "x", 1)]) == (["x"], [("A", [1])])
