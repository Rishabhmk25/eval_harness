def read_lines(chunks):
    for chunk in chunks:
        for line in chunk.decode('utf-8').splitlines():
            yield line
