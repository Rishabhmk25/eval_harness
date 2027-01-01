from itertools import permutations

import pytest
from allocation import distribute
from invoice import apply_credits


def test_exact_remainders_independent_of_order():
    n = 10**30
    for order in permutations([("a", n), ("b", n + 1), ("c", n + 1)]):
        assert distribute(1, dict(order)) == {"a": 0, "b": 1, "c": 0}
    assert distribute(3 * n + 2, {"a": 1, "b": 1, "c": 1}) == {"a": n + 1, "b": n + 1, "c": n}
    assert distribute(0, {"a": 1}) == {"a": 0}


def test_reweight_after_each_discount_and_replay():
    prices = {"a": 10, "b": 10, "z": 0}
    ops = [
        ("x", 8, ["a"]),
        ("y", 6, iter(["b", "a", "a", "z"])),
        ("x", 8, ["a"]),
        ("z", 6, ["b", "a"]),
        ("y", 6, ["z", "a", "b"]),
    ]
    assert apply_credits(prices, iter(ops)) == (
        {"a": 0, "b": 0, "z": 0},
        {"x": {"a": 8}, "y": {"a": 1, "b": 5}, "z": {"a": 1, "b": 5}},
    )
    assert prices == {"a": 10, "b": 10, "z": 0}


def test_drop_zero_shares():
    assert apply_credits({"b": 3, "a": 3}, [("x", 1, ["b", "a"])]) == (
        {"b": 3, "a": 2},
        {"x": {"a": 1}},
    )


def test_reject_late_invalid_credit():
    for bad in [
        ("x", 2, ["a"]),
        ("x", 1, ["a", "b"]),
        ("y", 4, ["a"]),
        ("y", 1, ["z"]),
        ("y", 1, []),
        ("y", 0, ["b"]),
        ("x", True, ["a"]),
    ]:
        prices = {"a": 4, "b": 5}
        with pytest.raises(ValueError):
            apply_credits(prices, [("x", 1, ["a"]), bad])
        assert prices == {"a": 4, "b": 5}


def test_invalid_weights_and_prices():
    for bad in [False, 1.2, -3]:
        with pytest.raises(ValueError):
            distribute(bad, {"a": 1})
        with pytest.raises(ValueError):
            apply_credits({"a": bad}, [])
    for weights in [{}, {"a": True}, {"a": 0}, {"a": 1.0}]:
        with pytest.raises(ValueError):
            distribute(2, weights)
