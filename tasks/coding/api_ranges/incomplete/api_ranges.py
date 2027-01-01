def byte_range(header, size):
    start, end = header.removeprefix("bytes=").split("-")
    return int(start), min(size, int(end) + 1 if end else size)
