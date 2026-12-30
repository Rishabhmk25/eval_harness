def make_cache_key(tenant: str, locale: str, item_id: str) -> str:
    return f'{locale}:{item_id}'
