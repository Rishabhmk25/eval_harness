def read_lines(chunks):
    buf = ''
    for chunk in chunks:
        buf += chunk.decode('utf-8')
        while '\n' in buf:
            line, buf = buf.split('\n', 1)
            yield line
    if buf:
        yield buf
