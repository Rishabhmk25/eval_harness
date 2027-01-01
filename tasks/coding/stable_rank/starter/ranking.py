def rank_page(items, page: int, size: int):
    start = page * size
    return items[start:start + size]
