def parse_rows(text):
    import csv
    from io import StringIO

    return [row for row in csv.reader(StringIO(text, newline="")) if row]
