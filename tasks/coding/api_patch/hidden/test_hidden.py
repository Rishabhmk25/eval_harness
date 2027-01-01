from api_patch import apply_patch


def test_merge():
    assert apply_patch({"x": {"y": 1, "z": 2}}, {"x": {"z": None}}) == {"x": {"y": 1}}


def test_scalar():
    assert apply_patch(1, {"a": None}) == {}
    assert apply_patch({}, None) is None


def test_arrays():
    doc = {"a": [1]}
    p = {"b": [2]}
    out = apply_patch(doc, p)
    out["a"].clear()
    out["b"].clear()
    assert doc == {"a": [1]} and p == {"b": [2]}
