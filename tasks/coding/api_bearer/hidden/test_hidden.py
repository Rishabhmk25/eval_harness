from api_bearer import parse_auth


def test_spaces():
    assert parse_auth("bEaReR   x+~/._-==") == "x+~/._-=="


def test_reject():
    for value in [
        "Basic abc",
        "Bearer ",
        "Bearer abc def",
        "Bearer a=b",
        "Bearer z\n",
        "Bearer α",
        "Bearer =",
        "Bearer x,y",
    ]:
        assert parse_auth(value) is None
