def affected(graph, changed):
    result = set(changed)
    for name, deps in graph.items():
        if result.intersection(deps):
            result.add(name)
    return result
