from enrich import enrich_orders

def run_pipeline(orders, customers):
    return enrich_orders(orders, customers)
