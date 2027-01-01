def merge_windows(windows):
    out = []
    for start, end in sorted(windows):
        if out and start < out[-1][1]:
            out[-1] = (out[-1][0], end)
        else:
            out.append((start, end))
    return out
