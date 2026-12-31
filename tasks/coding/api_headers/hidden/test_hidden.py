from api_headers import merge_headers


def test_replace():
    assert merge_headers({"ETag": "x"}, {"etag": "y"}) == {"etag": "y"}


def test_remove():
    assert merge_headers({"X": "v"}, {"x": None, "Z": ""}) == {"Z": ""}


def test_immutable():
    base = {"A": "1"}
    changes = {"A": "2", "a": "3"}
    assert merge_headers(base, changes) == {"a": "3"}
    assert base == {"A": "1"} and changes == {"A": "2", "a": "3"}
