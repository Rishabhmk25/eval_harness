from api_patch import apply_patch


def test_replace():
    assert apply_patch({"a": 1}, {"a": 2}) == {"a": 2}
