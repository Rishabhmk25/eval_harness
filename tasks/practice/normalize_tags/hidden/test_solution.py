from solution import normalize_tags


def test_empty_input() -> None:
    assert normalize_tags([]) == []


def test_strip_and_lowercase() -> None:
    assert normalize_tags(["  Python ", "\tPyTest\n"]) == ["python", "pytest"]


def test_remove_empties() -> None:
    assert normalize_tags(["", "   ", "\t\n", "ok"]) == ["ok"]


def test_mixed_case_duplicates_preserve_first_order() -> None:
    assert normalize_tags(["Alpha", "beta", " alpha ", "BETA", "gamma", "Gamma"]) == [
        "alpha",
        "beta",
        "gamma",
    ]
