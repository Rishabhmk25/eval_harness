from allocation import distribute


def apply_credits(prices, credits):
    balances = prices.copy()
    audit = {}
    for ref, cents, ids in credits:
        amounts = distribute(cents, {i: prices[i] for i in ids})
        audit[ref] = amounts
        for line, credit in amounts.items():
            balances[line] -= credit
    return balances, audit
