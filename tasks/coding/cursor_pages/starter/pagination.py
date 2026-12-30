def collect_all(fetch_page):
    items, _ = fetch_page(None)
    return list(items)
