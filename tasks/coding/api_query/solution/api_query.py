def query(params):
    from urllib.parse import urlencode, quote

    pairs = []
    for key, value in params.items():
        for item in value if isinstance(value, list) else [value]:
            if item is not None:
                pairs.append((key, item))
    return urlencode(pairs, quote_via=quote)
