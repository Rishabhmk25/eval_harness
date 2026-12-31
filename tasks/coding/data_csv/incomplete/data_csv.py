def parse_rows(text):
    import csv

    return list(csv.reader(text.splitlines()))
