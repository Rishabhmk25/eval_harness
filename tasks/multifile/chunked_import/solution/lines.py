import codecs


def physical_lines(chunks):
    decoder = codecs.getincrementaldecoder("utf-8-sig")()
    fragments = []
    try:
        for chunk in chunks:
            pieces = decoder.decode(chunk).split("\n")
            for part in pieces[:-1]:
                fragments.append(part)
                yield "".join(fragments) + "\n"
                fragments.clear()
            fragments.append(pieces[-1])
        fragments.append(decoder.decode(b"", final=True))
        if decoder.getstate()[0]:
            raise ValueError("incomplete UTF-8 prefix")
        tail = "".join(fragments)
        if tail:
            yield tail
    except UnicodeDecodeError as exc:
        raise ValueError("invalid UTF-8") from exc
