from api_headers import merge_headers


def test_add():
    assert merge_headers({"A": "1"}, {"B": "2"}) == {"A": "1", "B": "2"}
