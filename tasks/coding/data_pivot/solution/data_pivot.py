def pivot(records):
    columns = {}
    rows = {}
    for row, col, value in records:
        columns[col] = None
        cells = rows.setdefault(row, {})
        if value is not None:
            cells[col] = cells.get(col, 0) + value
    return list(columns), [(key, [cells.get(c) for c in columns]) for key, cells in rows.items()]
