import csv

from lines import physical_lines


def records(chunks):
    rows = csv.reader(physical_lines(chunks), strict=True)
    try:
        header = next(rows, None)
        if not header or "" in header or len(set(header)) != len(header):
            raise ValueError("invalid header")
        for row in rows:
            if row:
                yield dict(zip(header, row, strict=False))
    except csv.Error as exc:
        raise ValueError("invalid CSV") from exc
