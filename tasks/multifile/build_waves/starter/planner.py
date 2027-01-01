from dependencies import affected


def waves(graph, changed, width):
    dirty = sorted(affected(graph, changed))
    return [dirty[i : i + width] for i in range(0, len(dirty), width)]
