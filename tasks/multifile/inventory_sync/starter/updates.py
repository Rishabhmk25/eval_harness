def apply_batch(state, events):
    result = state.copy()
    for shop, sku, version, count in events:
        if count:
            result[shop, sku] = (version, count)
        else:
            result.pop((shop, sku), None)
    return result
