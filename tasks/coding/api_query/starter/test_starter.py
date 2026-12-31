from api_query import query


def test_simple():
    assert query({"id": 2}) == "id=2"
