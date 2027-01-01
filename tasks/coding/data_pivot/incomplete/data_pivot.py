def pivot(records):
    columns = {}
    rows = {}
    for row, col, value in records:
        columns[col] = None
        rows.setdefault(row, {})[col] = value
    return list(columns), [(key, [cells.get(c) for c in columns]) for key, cells in rows.items()]
