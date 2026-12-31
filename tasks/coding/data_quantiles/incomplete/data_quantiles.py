def quantile(values, p):
    items = sorted(v for v in values if v is not None)
    return items[int((len(items) - 1) * p)] if items else None
