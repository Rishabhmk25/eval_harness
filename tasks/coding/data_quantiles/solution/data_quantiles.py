def quantile(values, p):
    if not 0 <= p <= 1:
        raise ValueError("invalid probability")
    items = sorted(v for v in values if v is not None)
    if not items:
        return None
    position = (len(items) - 1) * p
    lo = int(position)
    if position == lo:
        return items[lo]
    return items[lo] + (items[lo + 1] - items[lo]) * (position - lo)
