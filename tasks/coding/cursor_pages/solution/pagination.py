def collect_all(fetch_page):
    result = []
    cursor = None
    while True:
        items, next_cursor = fetch_page(cursor)
        result.extend(items)
        if next_cursor is None:
            return result
        cursor = next_cursor
