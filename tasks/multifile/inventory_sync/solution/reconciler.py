from updates import apply_batch


def reconcile(state, events):
    updated = apply_batch(state, events)
    changes = []
    for key in sorted(updated):
        before = state.get(key, (None, None))[1]
        after = updated[key][1]
        if before != after:
            changes.append((*key, before, after))
    return updated, changes
