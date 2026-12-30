def enrich_orders(orders, customers):
    lookup = {}
    for c in customers:
        cid = c['id']
        if cid in lookup:
            raise ValueError(f'duplicate customer id: {cid}')
        lookup[cid] = c['name']
    return [{**o, 'customer': lookup.get(o['cid'])} for o in orders]
