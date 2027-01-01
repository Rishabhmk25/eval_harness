def enrich_orders(orders, customers):
    lookup = {c['id']: c['name'] for c in customers}
    return [{**o, 'customer': lookup.get(o['cid'])} for o in orders]
