from data_csv import parse_rows


def test_plain():
    assert parse_rows("a,b\n1,2") == [["a", "b"], ["1", "2"]]
