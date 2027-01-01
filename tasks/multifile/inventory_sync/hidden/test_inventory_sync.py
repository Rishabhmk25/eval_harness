import pytest
from reconciler import reconcile
from updates import apply_batch


def test_tombstone_survives_next_batch():
    s = apply_batch({}, [("a", "x", 3, None), ("a", "x", 2, 20)])
    assert s == {("a", "x"): (3, None)}
    assert reconcile(s, iter([("a", "x", 1, 1)])) == (s, [])
    assert reconcile(s, [("a", "x", 4, 0)])[1] == [("a", "x", None, 0)]


def test_ordering_and_net_effects():
    state = {("z", "x"): (1, 0), ("a", "x"): (1, 4)}
    events = [
        ("z", "x", 2, None),
        ("a", "x", 4, 4),
        ("a", "x", 2, 5),
        ("b", "y", 0, 2),
        ("b", "y", 0, 2),
        ("a", "y", 3, 0),
        ("c", "x", 4, None),
    ]
    new, diff = reconcile(state, iter(events))
    assert diff == [("a", "y", None, 0), ("b", "y", None, 2), ("z", "x", 0, None)]
    assert state == {("z", "x"): (1, 0), ("a", "x"): (1, 4)}
    assert new[("a", "x")] == (4, 4)
    assert new[("c", "x")] == (4, None)
    assert reconcile(new, events) == (new, [])


def test_conflict_even_when_overtaken():
    state = {("a", "x"): (5, 4)}
    for bad in [[(2, 0), (8, 2), (2, None)], [(8, 1), (5, 0)], [(7, 3), (7, 4)]]:
        with pytest.raises(ValueError):
            reconcile(state, (("a", "x", v, c) for v, c in bad))
        assert state == {("a", "x"): (5, 4)}


def test_reject_invalid_stale_data():
    for bad in [-1, 0.1, True, "1"]:
        for v, c in [(bad, 1), (0, bad)]:
            with pytest.raises(ValueError):
                apply_batch({("a", "x"): (2, 4)}, [("a", "x", v, c)])
