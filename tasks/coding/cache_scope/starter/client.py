from cache import make_cache_key

def get_or_set(store, tenant, locale, item_id, compute):
    key = make_cache_key(tenant, locale, item_id)
    if key not in store:
        store[key] = compute()
    return store[key]
