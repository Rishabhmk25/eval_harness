from datetime import timedelta

from timeline import occupancy, utc


def openings(bookings, start, end, capacity, required, minutes):
    a, b = utc(start), utc(end)
    if b <= a or any(type(n) is not int or n <= 0 for n in (capacity, required, minutes)):
        raise ValueError("invalid query")
    free = a if required <= capacity else None
    windows = []
    for time, level in occupancy(bookings):
        if time < a or time >= b:
            continue
        if level + required <= capacity:
            if free is None:
                free = max(time, a)
        elif free is not None:
            if time > free:
                windows.append((free, time))
            free = None
    if free is not None:
        windows.append((free, b))
    return [(s, e) for s, e in windows if e - s >= timedelta(minutes=minutes)]
