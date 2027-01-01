from allocation import distribute


def apply_credits(prices, credits):
    if any(type(n) is not int or n < 0 for n in prices.values()):
        raise ValueError("invalid price")
    balances = dict(prices)
    audit = {}
    seen = {}
    for ref, cents, ids in credits:
        targets = frozenset(ids)
        if not targets or not targets.issubset(balances):
            raise ValueError("unknown line")
        if type(cents) is not int or cents <= 0:
            raise ValueError("invalid credit")
        if ref in seen:
            if seen[ref] != (cents, targets):
                raise ValueError("conflicting credit")
            continue
        seen[ref] = (cents, targets)
        weights = {k: balances[k] for k in targets if balances[k]}
        if cents > sum(weights.values()):
            raise ValueError("insufficient balance")
        shares = distribute(cents, weights)
        audit[ref] = {k: n for k, n in shares.items() if n}
        for key, n in shares.items():
            balances[key] -= n
    return balances, audit
