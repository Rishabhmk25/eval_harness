from datetime import datetime


def utc(value):
    return datetime.fromisoformat(value)


def occupancy(bookings):
    for start, end, seats in sorted(bookings):
        yield utc(start), seats
        yield utc(end), 0
