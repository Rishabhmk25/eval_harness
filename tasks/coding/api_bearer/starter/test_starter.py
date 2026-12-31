from api_bearer import parse_auth


def test_case():
    assert parse_auth("Bearer Case42") == "Case42"
