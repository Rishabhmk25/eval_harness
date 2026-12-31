def merge_headers(base, updates):
    return {k: v for k, v in {**base, **updates}.items() if v is not None}
