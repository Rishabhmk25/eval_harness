def increments(readings):
    last = None
    for value in readings:
        if value is not None:
            if last is not None:
                yield max(0, value - last)
            last = value
