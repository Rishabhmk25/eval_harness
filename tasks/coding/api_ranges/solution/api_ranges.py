def byte_range(header, size):
    import re

    match = re.fullmatch(r"bytes=([0-9]*)-([0-9]*)", header)
    if not match or size <= 0:
        return None
    left, right = match.groups()
    if not left:
        return (max(0, size - int(right)), size) if right and int(right) > 0 else None
    start = int(left)
    stop = min(size, int(right) + 1) if right else size
    return (start, stop) if start < stop else None
