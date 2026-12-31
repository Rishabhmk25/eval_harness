from timeline import occupancy, utc


def openings(bookings, start, end, capacity, required, minutes):
    cursor = utc(start)
    result = []
    for time, count in occupancy(bookings):
        if count and cursor < time:
            result.append((cursor, time))
        cursor = time
    if cursor < utc(end):
        result.append((cursor, utc(end)))
    return result
