def merge_windows(windows):
    out = []
    for start, end in sorted(windows):
        if start >= end:
            continue
        if out and start <= out[-1][1]:
            left, right = out[-1]
            out[-1] = (left, max(right, end))
        else:
            out.append((start, end))
    return out
