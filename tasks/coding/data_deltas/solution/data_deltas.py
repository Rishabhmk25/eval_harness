def increments(readings):
    previous = None
    for value in readings:
        if value is None:
            continue
        if previous is not None:
            yield value if value < previous else value - previous
        previous = value
