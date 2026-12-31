from search import openings


def test_short_window():
    assert openings([], "2026-01-01T10:00Z", "2026-01-01T10:20Z", 3, 2, 30) == []
