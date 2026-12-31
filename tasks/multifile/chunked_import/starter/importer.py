from lines import physical_lines


def records(chunks):
    it = iter(physical_lines(chunks))
    header = next(it).strip().split(",")
    for line in it:
        yield dict(zip(header, line.strip().split(","), strict=False))
