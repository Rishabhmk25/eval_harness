from api_query import query


def test_repeat():
    assert query({"tag": ["a", None, "b"], "empty": []}) == "tag=a&tag=b"


def test_escape():
    assert query({"a b": "café&+"}) == "a%20b=caf%C3%A9%26%2B"


def test_falsey():
    assert query({"a": None, "b": 0, "c": ""}) == "b=0&c="
