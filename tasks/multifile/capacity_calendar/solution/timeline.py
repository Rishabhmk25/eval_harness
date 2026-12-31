from collections import defaultdict
from datetime import UTC, datetime


def utc(value):
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        raise ValueError("missing offset")
    return dt.astimezone(UTC)


def occupancy(bookings):
    delta = defaultdict(int)
    for start, end, seats in bookings:
        a, b = utc(start), utc(end)
        if b <= a or type(seats) is not int or seats <= 0:
            raise ValueError("invalid booking")
        delta[a] += seats
        delta[b] -= seats
    level = 0
    for time in sorted(delta):
        if delta[time]:
            level += delta[time]
            yield time, level
