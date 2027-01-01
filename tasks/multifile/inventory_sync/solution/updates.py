from copy import deepcopy


def apply_batch(state, events):
    result = deepcopy(state)
    seen = {(key, ver): count for key, (ver, count) in state.items()}
    for shop, sku, version, count in events:
        if type(version) is not int or version < 0:
            raise ValueError("version")
        if count is not None and (type(count) is not int or count < 0):
            raise ValueError("count")
        key = (shop, sku)
        marker = (key, version)
        if marker in seen and seen[marker] != count:
            raise ValueError("conflict")
        seen[marker] = count
        if key not in result or result[key][0] < version:
            result[key] = (version, count)
    return result
