from planner import waves


def test_link_after_compile():
    assert waves({"obj": ["src"], "src": []}, ["src"], 2) == [["src"], ["obj"]]
