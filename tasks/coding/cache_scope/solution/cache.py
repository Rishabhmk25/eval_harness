def make_cache_key(tenant: str, locale: str, item_id: str) -> tuple[str, str, str]:
    return (tenant, locale, item_id)
