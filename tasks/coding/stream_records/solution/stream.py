import codecs

def read_lines(chunks):
    decoder = codecs.getincrementaldecoder('utf-8')()
    buf = ''
    for chunk in chunks:
        buf += decoder.decode(chunk, final=False)
        while '\n' in buf:
            line, buf = buf.split('\n', 1)
            yield line
    buf += decoder.decode(b'', final=True)
    if buf:
        yield buf
