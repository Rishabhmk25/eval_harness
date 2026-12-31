from datetime import UTC, datetime

import pytest
from search import openings
from timeline import occupancy


def t(h):
    return datetime(2025, 1, 1, h, tzinfo=UTC)


def s(h):
    return t(h).isoformat()


def test_simultaneous_utc_and_offsets():
    rows = [("2025-01-01T13:00+02:00", s(12), 3), (s(10), s(11), 3), (s(9), s(12), 1)]
    result = list(occupancy(iter(rows)))
    assert result == [(t(9), 1), (t(10), 4), (t(12), 0)]
    assert all(x.utcoffset().total_seconds() == 0 for x, _ in result)


def test_clip_merge_and_threshold():
    rows = [(s(8), s(10), 4), (s(11), s(13), 1), (s(12), s(14), 1), (s(13), s(20), 3)]
    assert openings(iter(rows), s(9), s(15), 4, 2, 180) == [(t(10), t(13))]
    assert openings(rows, s(9), s(15), 4, 2, 181) == []


def test_overbooked_and_unavailable():
    assert openings([(s(1), s(19), 6)], s(8), s(18), 4, 1, 1) == []
    assert openings([], s(8), s(18), 1, 2, 1) == []
    assert openings([(s(1), s(5), 9)], s(8), s(18), 4, 4, 1) == [(t(8), t(18))]


def test_noncontiguous():
    rows = [(s(11), s(12), 2), (s(9), s(10), 1)]
    assert openings(rows, s(8), s(14), 2, 2, 60) == [(t(8), t(9)), (t(10), t(11)), (t(12), t(14))]


def test_invalid():
    for row in [
        (s(1), s(1), 1),
        (s(5), s(2), 3),
        ("2025-01-01T10:00", s(11), 1),
        (s(1), s(2), True),
    ]:
        with pytest.raises(ValueError):
            openings([row], s(12), s(15), 4, 2, 60)
    for caps in [(1, 0, 2), (True, 1, 1), (1, 1, -1), (1.5, 1, 1)]:
        with pytest.raises(ValueError):
            openings([], s(9), s(10), *caps)
