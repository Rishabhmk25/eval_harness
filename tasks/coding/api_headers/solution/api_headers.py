def merge_headers(base, updates):
    headers = {}
    for source in (base, updates):
        for key, value in source.items():
            headers[key.lower()] = (key, value)
    return {key: value for key, value in headers.values() if value is not None}
