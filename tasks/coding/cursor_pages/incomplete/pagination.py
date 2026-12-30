def collect_all(fetch_page):
    result = []
    cursor = None
    while True:
        items, next_cursor = fetch_page(cursor)
        if not items:
            break
        result.extend(items)
        if next_cursor is None:
            break
        cursor = next_cursor
    return result
