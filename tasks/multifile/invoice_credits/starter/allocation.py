def distribute(cents, weights):
    total = sum(weights.values())
    return {key: round(cents * weight / total) for key, weight in weights.items()}
