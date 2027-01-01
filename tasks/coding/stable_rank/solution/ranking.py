def rank_page(items, page: int, size: int):
    ordered = sorted(items, key=lambda x: (-x['score'], x['id']))
    start = page * size
    return ordered[start:start + size]
