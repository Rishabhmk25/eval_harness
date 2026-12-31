from importer import records


def test_split_row():
    assert list(records([b"k,v\nx,", b"y"])) == [{"k": "x", "v": "y"}]
