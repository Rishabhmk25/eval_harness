from updates import apply_batch


def reconcile(state, events):
    changes = []
    for shop, sku, _version, count in events:
        old = state.get((shop, sku), (None, None))[1]
        changes.append((shop, sku, old, count))
    return apply_batch(state, events), changes
