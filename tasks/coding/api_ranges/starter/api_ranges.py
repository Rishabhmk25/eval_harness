def byte_range(header, size):
    start, end = header.split("=")[1].split("-")
    return int(start), int(end)
