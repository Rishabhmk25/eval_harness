def pivot(records):
    rows = {}
    for row, col, value in records:
        rows.setdefault(row, {})[col] = value
    return list(rows), list(rows.items())
