def distribute(cents, weights):
    if type(cents) is not int or cents < 0:
        raise ValueError("invalid cents")
    if not weights or any(type(w) is not int or w <= 0 for w in weights.values()):
        raise ValueError("invalid weights")
    denominator = sum(weights.values())
    shares = {}
    order = []
    for key, weight in weights.items():
        shares[key], rem = divmod(cents * weight, denominator)
        order.append((-rem, key))
    for _, key in sorted(order)[: cents - sum(shares.values())]:
        shares[key] += 1
    return shares
