def affected(graph, changed):
    reverse = {name: set() for name in graph}
    for name, deps in graph.items():
        for dep in deps:
            if dep not in graph:
                raise ValueError(dep)
            reverse[dep].add(name)
    todo = list(changed)
    result = set()
    while todo:
        item = todo.pop()
        if item not in graph:
            raise ValueError(item)
        if item not in result:
            result.add(item)
            todo.extend(reverse[item])
    return result
