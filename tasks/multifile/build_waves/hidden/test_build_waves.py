from copy import deepcopy

import pytest
from dependencies import affected
from planner import waves


def test_reversed_chain_and_one_shot_input():
    graph = {str(n): [str(n - 1)] for n in range(1999, 0, -1)}
    graph["0"] = []
    assert affected(graph, iter(["0", "0"])) == set(graph)
    assert waves(graph, ["0"], 3) == [[str(n)] for n in range(2000)]


def test_ready_queue_is_reordered_between_waves():
    graph = {"a": ["d", "d", "cache"], "b": ["a", "e"], "cache": [], "d": [], "e": [], "z": []}
    original = deepcopy(graph)
    assert waves(graph, iter(["z", "e", "d"]), 2) == [["d", "e"], ["a", "z"], ["b"]]
    assert graph == original


def test_cycles_are_local_to_rebuild():
    graph = {"a": ["b"], "b": ["a"], "c": []}
    assert affected(graph, ["a"]) == {"a", "b"}
    assert waves(graph, ["c"], 2) == [["c"]]
    assert waves(graph, [], 1) == []
    with pytest.raises(ValueError):
        waves(graph, ["a", "c"], 2)


def test_bad_inputs():
    for width in (0, -1, True, 1.5):
        with pytest.raises(ValueError):
            waves({}, [], width)
    for graph, changes in [({"a": ["x"]}, []), ({}, ["x"])]:
        with pytest.raises(ValueError):
            affected(graph, changes)
        with pytest.raises(ValueError):
            waves(graph, changes, 1)
