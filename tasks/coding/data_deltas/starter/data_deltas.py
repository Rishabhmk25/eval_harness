def increments(readings):
    for a, b in zip(readings, readings[1:]):
        yield b - a
