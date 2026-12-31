from dependencies import affected


def waves(graph, changed, width):
    if type(width) is not int or width < 1:
        raise ValueError("invalid width")
    pending = affected(graph, changed)
    reverse = {k: [] for k in pending}
    counts = {}
    for name in pending:
        deps = pending.intersection(graph[name])
        counts[name] = len(deps)
        for dep in deps:
            reverse[dep].append(name)
    ready = {k for k in pending if counts[k] == 0}
    result = []
    while pending:
        if not ready:
            raise ValueError("cyclic rebuild")
        batch = sorted(ready)[:width]
        result.append(batch)
        ready.difference_update(batch)
        pending.difference_update(batch)
        for name in batch:
            for child in reverse[name]:
                counts[child] -= 1
                if not counts[child]:
                    ready.add(child)
    return result
